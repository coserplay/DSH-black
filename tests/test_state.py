"""S9 statecore tests: 15 A10 scenarios (durable commit, checkpoints, crash recovery)."""
import errno
import fcntl
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from statecore.durability import CommitLog, _scan_wal, canonical, sha256_text
from statecore.background import BackgroundLifecycle
from statecore.resume import summary
from statecore.kill import spawn_writer

PKG_PARENT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class StateCoreTest(unittest.TestCase):
    def _log(self, d):
        return CommitLog(d)

    # 01
    def test_01_kill9_mid_write(self):
        with tempfile.TemporaryDirectory() as d:
            ready = os.path.join(d, "ready")
            p = spawn_writer(d, n=2000000, delay_ms=0.0, ready_file=ready)
            wal = os.path.join(d, "wal.jsonl")
            deadline = time.time() + 15
            try:
                while time.time() < deadline:
                    if os.path.exists(ready) and os.path.exists(wal) and os.path.getsize(wal) > 2000:
                        break
                    time.sleep(0.005)
                p.kill()
                p.wait(timeout=10)
            finally:
                if p.poll() is None:
                    p.kill()
                    p.wait(timeout=10)
            log = CommitLog(d)
            rec = log.recover()
            self.assertIn("to_txid", rec)
            evs = rec["state"].get("events", [])
            self.assertEqual(len(evs), rec["to_txid"])
            self.assertEqual([e["i"] for e in evs], list(range(len(evs))))
            r = log.append({"op": "event", "event": {"i": len(evs), "payload": "after"}})
            self.assertEqual(r["txid"], rec["to_txid"] + 1)
            rec2 = CommitLog(d).recover()
            self.assertEqual(len(rec2["state"]["events"]), rec["to_txid"] + 1)

    # 02
    def test_02_exception_mid_write(self):
        with tempfile.TemporaryDirectory() as d:
            log = CommitLog(d)
            log.append({"op": "set", "key": "a", "value": 1})
            log.append({"op": "set", "key": "b", "value": 2})
            real_write = os.write
            writes = []

            def bad_write(fd, data):
                writes.append(len(bytes(data)))
                if len(writes) == 1:
                    raw = bytes(data)
                    real_write(fd, raw[: max(1, len(raw) // 3)])
                    raise OSError(errno.ENOSPC, "injected mid-write failure")
                return real_write(fd, data)

            with mock.patch("statecore.durability.os.write", side_effect=bad_write):
                with self.assertRaises(OSError):
                    log.append({"op": "set", "key": "c", "value": 3})
            rec = log.recover()
            self.assertEqual(rec["to_txid"], 2)
            self.assertEqual(rec["state"], {"a": 1, "b": 2})
            self.assertGreater(rec["truncated_bytes"], 0)
            self.assertEqual(log.append({"op": "set", "key": "c", "value": 4})["txid"], 3)

    # 03
    def test_03_wal_truncated_tail(self):
        with tempfile.TemporaryDirectory() as d:
            log = CommitLog(d)
            for i in range(3):
                log.append({"op": "set", "key": "k%d" % i, "value": i})
            size = os.path.getsize(log.wal_path)
            with open(log.wal_path, "r+b") as fh:
                fh.truncate(size - 12)
            rec = log.recover()
            self.assertEqual(rec["to_txid"], 2)
            self.assertEqual(rec["state"], {"k0": 0, "k1": 1})
            self.assertGreater(rec["truncated_bytes"], 0)
            self.assertEqual(log.append({"op": "set", "key": "k2", "value": 99})["txid"], 3)
            self.assertEqual(CommitLog(d).recover()["state"], {"k0": 0, "k1": 1, "k2": 99})

    # 04
    def test_04_disk_full(self):
        with tempfile.TemporaryDirectory() as d:
            log = CommitLog(d)
            log.append({"op": "set", "key": "a", "value": 1})
            log.append({"op": "set", "key": "b", "value": 2})

            def enospc(fd, data):
                raise OSError(errno.ENOSPC, "No space left on device")

            with mock.patch("statecore.durability.os.write", side_effect=enospc):
                with self.assertRaises(OSError):
                    log.append({"op": "set", "key": "c", "value": 3})
            rec = log.recover()
            self.assertEqual(rec["to_txid"], 2)
            self.assertEqual(rec["state"], {"a": 1, "b": 2})
            self.assertEqual(log.append({"op": "set", "key": "d", "value": 4})["txid"], 3)

    # 05
    def test_05_single_file_corrupt(self):
        with tempfile.TemporaryDirectory() as d:
            log = CommitLog(d)
            for i in range(2):
                log.append({"op": "event", "event": {"i": i}})
            log.checkpoint()            # primary txid 2 (bak copy of same)
            log.append({"op": "event", "event": {"i": 2}})
            log.checkpoint()            # bak <- txid 2, primary txid 3
            with open(log.ckpt_path, "w", encoding="utf-8") as fh:
                fh.write("{corrupt-json")
            rec = log.recover()
            self.assertEqual(rec["to_txid"], 3)
            self.assertEqual(len(rec["state"]["events"]), 3)
            self.assertEqual(rec["from"], 2)
            self.assertIn("checkpoint_recovered_from_backup", rec["notes"])

    # 06
    def test_06_manifest_corrupt(self):
        with tempfile.TemporaryDirectory() as d:
            log = CommitLog(d)
            log.append({"op": "set", "key": "x", "value": "1"})
            log.append({"op": "set", "key": "y", "value": "2"})
            log.checkpoint()
            os.unlink(log.ckpt_bak_path)
            with open(log.ckpt_path, "w", encoding="utf-8") as fh:
                fh.write('{"version":1,"to_txid":"oops"}')
            rec = log.recover()
            self.assertEqual(rec["to_txid"], 2)
            self.assertEqual(rec["state"], {"x": "1", "y": "2"})
            self.assertEqual(rec["from"], 0)  # full replay from genesis
            self.assertTrue(any("checkpoint_primary" in n for n in rec["notes"]))

    # 07
    def test_07_double_replica_bad(self):
        with tempfile.TemporaryDirectory() as d:
            log = CommitLog(d)
            log.append({"op": "event", "event": {"i": 0}})
            log.append({"op": "event", "event": {"i": 1}})
            log.checkpoint()
            log.append({"op": "event", "event": {"i": 2}})
            log.checkpoint()
            for p in (log.ckpt_path, log.ckpt_bak_path):
                with open(p, "w", encoding="utf-8") as fh:
                    fh.write("garbage")
            rec = log.recover()
            self.assertEqual(rec["to_txid"], 3)
            self.assertEqual([e["i"] for e in rec["state"]["events"]], [0, 1, 2])
            self.assertTrue(any("checkpoint_backup_corrupt" in n for n in rec["notes"]))

    # 08
    def test_08_background_checkpoint(self):
        with tempfile.TemporaryDirectory() as d:
            log = CommitLog(d)
            log.append({"op": "set", "key": "a", "value": 1})
            log.append({"op": "set", "key": "b", "value": 2})
            lifecycle = BackgroundLifecycle(log)
            receipt = lifecycle.on_background()
            self.assertEqual(receipt["to_txid"], 2)
            self.assertTrue(lifecycle.in_background)
            self.assertTrue(os.path.exists(log.ckpt_path))
            with open(log.ckpt_path, "r", encoding="utf-8") as fh:
                self.assertEqual(json.load(fh)["to_txid"], 2)
            log.append({"op": "set", "key": "c", "value": 3})
            rec = lifecycle.on_resume()
            self.assertFalse(lifecycle.in_background)
            self.assertEqual(rec["state"], {"a": 1, "b": 2, "c": 3})
            self.assertEqual(rec["from"], 2)

    # 09
    def test_09_cold_resume_summary(self):
        with tempfile.TemporaryDirectory() as d:
            log = CommitLog(d)
            log.append({"op": "set", "key": "a", "value": 1})
            log.append({"op": "set", "key": "b", "value": 2})
            log.checkpoint()
            log.append({"op": "set", "key": "c", "value": 3})
            s = summary(d)
            self.assertEqual(set(s.keys()), {"to_txid", "from", "notes"})
            self.assertEqual(s["to_txid"], 3)
            self.assertEqual(s["from"], 2)
            self.assertIsInstance(s["notes"], list)
            self.assertIn("resumed_from_checkpoint=2", s["notes"])

    # 10
    def test_10_continue_after_recovery(self):
        with tempfile.TemporaryDirectory() as d:
            log = CommitLog(d)
            log.append({"op": "incr", "key": "n", "by": 1})
            log.append({"op": "incr", "key": "n", "by": 1})
            rec = log.recover()
            self.assertEqual(rec["state"], {"n": 2})
            log.append({"op": "incr", "key": "n", "by": 1})
            rec2 = CommitLog(d).recover()
            self.assertEqual(rec2["state"], {"n": 3})
            self.assertEqual(rec2["to_txid"], 3)
            records, valid_end, total, notes = _scan_wal(log.wal_path)
            self.assertEqual([r["txid"] for r in records], [1, 2, 3])
            self.assertEqual(valid_end, total)
            self.assertEqual(notes, [])

    # 11
    def test_11_concurrent_writers(self):
        with tempfile.TemporaryDirectory() as d:
            p1 = spawn_writer(d, n=25, delay_ms=0.0)
            p2 = spawn_writer(d, n=25, delay_ms=0.0)
            self.assertEqual(p1.wait(timeout=30), 0)
            self.assertEqual(p2.wait(timeout=30), 0)
            rec = CommitLog(d).recover()
            self.assertEqual(rec["to_txid"], 50)
            evs = rec["state"]["events"]
            self.assertEqual(len(evs), 50)
            self.assertEqual(sorted(e["i"] for e in evs), sorted(list(range(25)) * 2))
            records, valid_end, total, notes = _scan_wal(os.path.join(d, "wal.jsonl"))
            self.assertEqual([r["txid"] for r in records], list(range(1, 51)))
            self.assertEqual(valid_end, total)
            self.assertEqual(notes, [])

    # 12
    def test_12_replay_idempotent(self):
        with tempfile.TemporaryDirectory() as d:
            log = CommitLog(d)
            for i in range(3):
                log.append({"op": "set", "key": "k%d" % i, "value": i})
            log.checkpoint()
            log.append({"op": "set", "key": "k3", "value": 3})
            log.append({"op": "delete", "key": "k1"})
            r1 = log.recover()
            r2 = log.recover()
            self.assertEqual(canonical(r1["state"]), canonical(r2["state"]))
            self.assertEqual(r1["to_txid"], r2["to_txid"])
            self.assertEqual(r1["state"], {"k0": 0, "k2": 2, "k3": 3})
            self.assertEqual(r2["from"], 3)
            self.assertEqual(r2["replayed"], 2)

    # 13
    def test_13_clock_rollback(self):
        with tempfile.TemporaryDirectory() as d:
            log = CommitLog(d)
            with mock.patch("statecore.durability.time.time", side_effect=[1000.0, 900.0, 800.0]):
                for i in range(3):
                    log.append({"op": "set", "key": "k%d" % i, "value": i})
            rec = log.recover()
            self.assertEqual(rec["to_txid"], 3)
            self.assertEqual(rec["state"], {"k0": 0, "k1": 1, "k2": 2})
            records, valid_end, total, notes = _scan_wal(log.wal_path)
            self.assertEqual([r["ts"] for r in records], [1000.0, 900.0, 800.0])
            self.assertEqual(valid_end, total)
            self.assertEqual(notes, [])
            self.assertEqual(log.append({"op": "set", "key": "k3", "value": 3})["txid"], 4)

    # 14
    def test_14_export_import(self):
        with tempfile.TemporaryDirectory() as d, tempfile.TemporaryDirectory() as d2:
            log = CommitLog(d)
            log.append({"op": "event", "event": {"i": 0}})
            log.append({"op": "event", "event": {"i": 1}})
            log.append({"op": "set", "key": "name", "value": "DSH black"})
            log.checkpoint()
            path = os.path.join(d2, "export.json")
            doc = log.export_json(path)
            target = os.path.join(d2, "restored")
            newlog = CommitLog.import_json(target, path)
            rec = newlog.recover()
            self.assertEqual(sha256_text(canonical(rec["state"])), doc["state_sha256"])
            self.assertEqual(rec["state"], log.recover()["state"])
            self.assertEqual(newlog.append({"op": "incr", "key": "n", "by": 1})["txid"], 3)
            self.assertEqual(CommitLog(target).recover()["state"]["n"], 1)
            with open(path, "r", encoding="utf-8") as fh:
                bad = json.load(fh)
            bad["state"]["name"] = "tampered"
            with open(path, "w", encoding="utf-8") as fh:
                json.dump(bad, fh)
            with self.assertRaises(ValueError):
                CommitLog.import_json(os.path.join(d2, "third"), path)

    # 15
    def test_15_multiprocess_lock(self):
        with tempfile.TemporaryDirectory() as d:
            held = os.path.join(d, "held")
            code = (
                "import sys, os, time, fcntl\n"
                "sys.path.insert(0, %r)\n"
                "from statecore.durability import CommitLog\n"
                "log = CommitLog(%r)\n"
                "fh = open(log.lock_path, 'a+')\n"
                "fcntl.flock(fh.fileno(), fcntl.LOCK_EX)\n"
                "open(%r, 'w').write('held')\n"
                "time.sleep(0.4)\n"
                "fcntl.flock(fh.fileno(), fcntl.LOCK_UN)\n"
                "fh.close()\n"
                "log.append({'op': 'set', 'key': 'child', 'value': 'yes'})\n"
            ) % (PKG_PARENT, d, held)
            proc = subprocess.Popen([sys.executable, "-c", code], cwd=PKG_PARENT)
            try:
                deadline = time.time() + 10
                while not os.path.exists(held) and time.time() < deadline:
                    time.sleep(0.005)
                self.assertTrue(os.path.exists(held), "child never acquired the lock")
                log = CommitLog(d)
                t0 = time.monotonic()
                log.append({"op": "set", "key": "parent", "value": "yes"})
                elapsed = time.monotonic() - t0
                self.assertGreaterEqual(elapsed, 0.2, "append did not wait for the process lock")
                self.assertEqual(proc.wait(timeout=10), 0)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=10)
            rec = log.recover()
            self.assertEqual(rec["state"].get("child"), "yes")
            self.assertEqual(rec["state"].get("parent"), "yes")
            self.assertEqual(rec["to_txid"], 2)


if __name__ == "__main__":
    unittest.main()
