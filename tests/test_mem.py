"""Tests for memcore (S2 memory persistence). Covers A29's 15 scenarios."""
import copy
import errno
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from memcore import (  # noqa: E402
    ExportFormatError,
    MemoryStore,
    StoreLockedError,
    canonical_json,
    sha256,
)
from memcore.common import (  # noqa: E402
    GENESIS_PREV,
    apply_ops,
    atomic_write,
    fsync_dir,
    normalize_entry,
)
from memcore.export import HEADER_PREFIX, write_export  # noqa: E402
from memcore.health import quarantine, repair, salvage, verify  # noqa: E402
from memcore.journal import Journal, make_record, record_hash, scan_wal  # noqa: E402
from memcore.snapshot import check_pair  # noqa: E402


class TempDirMixin:
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()


def _entry(eid, content="x", ts=1, etype="memory"):
    return normalize_entry(
        {"id": eid, "type": etype, "content": content, "ts": ts, "tags": []},
        prev=None,
        now=ts,
    )


class CommonTest(TempDirMixin, unittest.TestCase):
    def test_canonical_json_and_sha256(self):
        obj = {"b": 1, "a": "中文", "n": [1, 2]}
        text = canonical_json(obj)
        self.assertEqual(text, '{"a":"中文","b":1,"n":[1,2]}')
        self.assertEqual(canonical_json({"a": "中文", "b": 1, "n": [1, 2]}), text)
        self.assertEqual(
            sha256("abc"),
            "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
        )
        self.assertEqual(sha256("abc"), sha256(b"abc"))
        self.assertEqual(sha256("中文"), sha256("中文".encode("utf-8")))

    def test_atomic_write_roundtrip(self):
        target = self.tmp / "a" / "b" / "state.json"
        atomic_write(target, "hello 世界")
        self.assertEqual(target.read_bytes(), "hello 世界".encode("utf-8"))
        atomic_write(target, b'{"v":2}')
        self.assertEqual(target.read_bytes(), b'{"v":2}')
        self.assertEqual([p.name for p in target.parent.iterdir()], ["state.json"])

    def test_atomic_write_half_tmp_does_not_pollute_target(self):
        target = self.tmp / "state.json"
        atomic_write(target, b"original")
        before = sorted(os.listdir(self.tmp))
        with mock.patch("memcore.common.os.fsync", side_effect=RuntimeError("disk gone")):
            with self.assertRaises(RuntimeError):
                atomic_write(target, b"new-data-that-fails-before-rename")
        self.assertEqual(target.read_bytes(), b"original")
        self.assertEqual(sorted(os.listdir(self.tmp)), before)

    def test_fsync_dir(self):
        fsync_dir(self.tmp)  # must not raise
        fsync_dir(str(self.tmp))


class JournalTest(TempDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.wal = self.tmp / "wal.log"

    def _rec(self, txid, prev, eid=None):
        return make_record(
            txid, 1000 + txid, prev, [{"op": "put", "entry": _entry(eid or f"m{txid}")}]
        )

    def test_record_hash_and_append_chain(self):
        r1 = self._rec(1, GENESIS_PREV)
        expected = sha256(
            canonical_json(
                {"txid": 1, "ts": 1001, "prev": GENESIS_PREV, "ops": r1["ops"]}
            )
        )
        self.assertEqual(r1["hash"], expected)
        self.assertEqual(
            r1["hash"], record_hash(1, 1001, GENESIS_PREV, r1["ops"])
        )
        j = Journal(self.wal)
        j.append(r1)
        r2 = self._rec(2, r1["hash"])
        j.append(r2)
        res = scan_wal(self.wal)
        self.assertEqual([r["txid"] for r in res["records"]], [1, 2])
        self.assertIsNone(res["bad"])
        self.assertEqual(res["notes"], [])
        j2 = Journal(self.wal)
        self.assertEqual(j2.last_txid, 2)
        self.assertEqual(j2.last_hash, r2["hash"])
        self.assertEqual(j2.records[1]["prev"], r1["hash"])

    def test_scan_wal_truncated_tail_notes(self):
        j = Journal(self.wal)
        r1 = self._rec(1, GENESIS_PREV)
        j.append(r1)
        r2 = self._rec(2, r1["hash"])
        j.append(r2)
        good_size = self.wal.stat().st_size
        partial = b'{"txid":3,"ts":1003,'
        with open(self.wal, "ab") as fh:
            fh.write(partial)
        loaded = Journal(self.wal)
        self.assertEqual([r["txid"] for r in loaded.records], [1, 2])
        self.assertIsNotNone(loaded.bad)
        self.assertEqual(len(loaded.notes), 1)
        self.assertEqual(loaded.notes[0], "wal truncated at txid=3")
        self.assertEqual(loaded.valid_end, good_size)
        self.assertTrue(loaded.truncate_tail())
        self.assertEqual(self.wal.stat().st_size, good_size)
        again = Journal(self.wal)
        self.assertEqual(again.notes, [])
        self.assertIsNone(again.bad)
        self.assertEqual([r["txid"] for r in again.records], [1, 2])

    def test_scan_wal_hash_mismatch_and_chain_break(self):
        r1 = self._rec(1, GENESIS_PREV)
        r2 = self._rec(2, r1["hash"])
        bad_hash = copy.deepcopy(r2)
        bad_hash["hash"] = ("0" if bad_hash["hash"][0] != "0" else "1") + bad_hash["hash"][1:]
        self.wal.write_text(
            canonical_json(r1) + "\n" + canonical_json(bad_hash) + "\n",
            encoding="utf-8",
        )
        res = scan_wal(self.wal)
        self.assertEqual([r["txid"] for r in res["records"]], [1])
        self.assertIsNotNone(res["bad"])
        self.assertIn("hash", res["bad"]["reason"])
        self.assertIn("wal truncated at txid=2", res["notes"][0])

        wrong_prev = make_record(
            2, 1002, "f" * 64, [{"op": "put", "entry": _entry("m2")}]
        )
        self.wal.write_text(
            canonical_json(r1) + "\n" + canonical_json(wrong_prev) + "\n",
            encoding="utf-8",
        )
        res2 = scan_wal(self.wal)
        self.assertEqual([r["txid"] for r in res2["records"]], [1])
        self.assertIn("prev", res2["bad"]["reason"])
        self.assertIn("wal truncated at txid=2", res2["notes"][0])

    def test_apply_ops_replay_idempotent(self):
        entry = _entry("m1", "same")
        rec = make_record(1, 10, GENESIS_PREV, [{"op": "put", "entry": entry}])
        entries = {}
        apply_ops(entries, rec["ops"])
        first = copy.deepcopy(entries)
        apply_ops(entries, rec["ops"])
        self.assertEqual(entries, first)
        self.assertEqual(entries["m1"]["sha256"], sha256("same"))


class StoreTest(TempDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.root = self.tmp / "mem"

    def _new(self, root=None, **kw):
        st = MemoryStore(root or self.root, **kw)
        self.addCleanup(st.close)
        return st

    def test_put_get_list_receipt_and_schema(self):
        st = self._new()
        receipt = st.put(
            {
                "id": "m1",
                "type": "memory",
                "content": "你好 hello",
                "tags": ["x", "y"],
                "ts": 1234,
            }
        )
        self.assertEqual(receipt["txid"], 1)
        self.assertEqual(receipt["id"], "m1")
        self.assertEqual(receipt["sha256"], sha256("你好 hello"))
        self.assertEqual(len(receipt["hash"]), 64)
        self.assertEqual(st.receipt(), receipt)
        self.assertEqual(st.receipt(1), receipt)

        entry = st.get("m1")
        self.assertEqual(
            set(entry.keys()),
            {"id", "type", "content", "tags", "ts", "rev", "deleted", "sha256"},
        )
        self.assertEqual(entry["type"], "memory")
        self.assertEqual(entry["tags"], ["x", "y"])
        self.assertEqual(entry["ts"], 1234)
        self.assertEqual(entry["rev"], 1)
        self.assertFalse(entry["deleted"])
        self.assertEqual(entry["sha256"], sha256("你好 hello"))
        self.assertIsNone(st.get("missing"))

        state = json.loads((self.root / "state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["schema_version"], 1)
        self.assertEqual(state["txid"], 1)
        self.assertEqual(state["entries"]["m1"]["content"], "你好 hello")

        lines = (self.root / "wal.log").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        rec = json.loads(lines[0])
        self.assertEqual(rec["txid"], 1)
        self.assertEqual(rec["prev"], GENESIS_PREV)
        self.assertEqual(rec["ops"][0]["op"], "put")
        self.assertEqual(
            rec["hash"], record_hash(rec["txid"], rec["ts"], rec["prev"], rec["ops"])
        )

        st.close()
        st2 = self._new()
        self.assertEqual(st2.get("m1")["content"], "你好 hello")
        self.assertEqual([e["id"] for e in st2.list()], ["m1"])
        self.assertTrue(st2.verify()["ok"])

    def test_delete_tombstone(self):
        st = self._new()
        st.put({"id": "m1", "content": "keepme", "ts": 5})
        r = st.delete("m1")
        self.assertEqual(r["txid"], 2)
        self.assertEqual(r["id"], "m1")
        self.assertIsNone(st.get("m1"))
        self.assertEqual(st.list(), [])
        visible = st.list(include_deleted=True)
        self.assertEqual(len(visible), 1)
        self.assertTrue(visible[0]["deleted"])
        self.assertEqual(visible[0]["content"], "keepme")
        self.assertEqual(visible[0]["rev"], 2)
        self.assertEqual(visible[0]["sha256"], sha256("keepme"))
        with self.assertRaises(KeyError):
            st.delete("nope")
        self.assertTrue(st.verify()["ok"])

        st.close()
        st2 = self._new()
        self.assertIsNone(st2.get("m1"))
        self.assertEqual(len(st2.list(include_deleted=True)), 1)
        self.assertTrue(st2.verify()["ok"])
        # put resurrects with rev continuing past the tombstone
        st2.put({"id": "m1", "content": "back"})
        self.assertEqual(st2.get("m1")["rev"], 3)
        self.assertFalse(st2.get("m1")["deleted"])
        self.assertTrue(st2.verify()["ok"])

    def test_validation_defaults(self):
        st = self._new()
        st.put({"id": "m1", "content": "plain"})
        e = st.get("m1")
        self.assertEqual(e["type"], "memory")
        self.assertEqual(e["tags"], [])
        self.assertEqual(e["rev"], 1)
        self.assertFalse(e["deleted"])
        self.assertIsInstance(e["ts"], int)
        with self.assertRaises(ValueError):
            st.put({"id": "m2", "content": "x", "type": "bogus"})
        with self.assertRaises(ValueError):
            st.put({"id": "", "content": "x"})
        with self.assertRaises(ValueError):
            st.put({"id": "m3", "content": 5})
        st.put({"id": "core1", "content": "c", "type": "core"})
        self.assertEqual(st.get("core1")["type"], "core")

    def test_scenario_02_runtimeerror_crash_no_partial_state(self):
        st = self._new()
        st.put({"id": "a1", "content": "one"})
        state_before = (self.root / "state.json").read_bytes()

        def crashing_append(journal_self, record):
            line = (canonical_json(record) + "\n").encode("utf-8")
            with open(journal_self.path, "ab") as fh:
                fh.write(line[: max(1, len(line) // 2)])
                fh.flush()
            raise RuntimeError("injected crash mid-put")

        with mock.patch.object(Journal, "append", crashing_append):
            with self.assertRaises(RuntimeError):
                st.put({"id": "bad", "content": "boom"})
        self.assertIsNone(st.get("bad"))
        self.assertEqual(st.txid, 1)
        self.assertEqual((self.root / "state.json").read_bytes(), state_before)
        # txid continues without gap
        st.put({"id": "a2", "content": "two"})
        self.assertEqual(st.txid, 2)
        st.close()
        st2 = self._new()
        self.assertIsNone(st2.get("bad"))
        self.assertEqual(st2.txid, 2)
        self.assertEqual([e["id"] for e in st2.list()], ["a1", "a2"])
        self.assertTrue(st2.verify()["ok"])

    def test_scenario_03_powerloss_truncated_wal_tail(self):
        st = self._new()
        st.put({"id": "a", "content": "A"})
        st.put({"id": "b", "content": "B"})
        state_after_2 = (self.root / "state.json").read_bytes()
        st.put({"id": "c", "content": "C"})
        st.close()
        # Power loss before the 3rd commit's state write: state at txid 2 and a
        # half-written WAL tail for txid 3.
        (self.root / "state.json").write_bytes(state_after_2)
        wal_path = self.root / "wal.log"
        lines = wal_path.read_bytes().split(b"\n")
        bad = lines[-2][: len(lines[-2]) // 2]
        wal_path.write_bytes(b"\n".join(lines[:-2] + [bad]))

        st2 = self._new()
        self.assertEqual(st2.txid, 2)
        self.assertIsNone(st2.get("c"))
        self.assertEqual([e["id"] for e in st2.list()], ["a", "b"])
        self.assertTrue(
            any("wal truncated at txid=3" in n for n in st2.notes), st2.notes
        )
        self.assertTrue(st2.verify()["ok"], st2.verify()["problems"])
        st2.put({"id": "d", "content": "D"})
        self.assertEqual(st2.txid, 3)

    def test_scenario_04_enospc(self):
        st = self._new()
        st.put({"id": "a", "content": "A"})
        state_before = (self.root / "state.json").read_bytes()
        wal_before = (self.root / "wal.log").read_bytes()
        real_write = os.write

        def enospc(fd, data):
            real_write(fd, bytes(data)[: max(1, len(data) // 2)])
            raise OSError(errno.ENOSPC, "No space left on device")

        with mock.patch("memcore.journal.os.write", side_effect=enospc):
            with self.assertRaises(OSError) as ctx:
                st.put({"id": "b", "content": "B"})
        self.assertEqual(ctx.exception.errno, errno.ENOSPC)
        self.assertIsNone(st.get("b"))
        self.assertEqual(st.txid, 1)
        self.assertEqual((self.root / "state.json").read_bytes(), state_before)
        self.assertEqual((self.root / "wal.log").read_bytes(), wal_before)
        st.close()
        st2 = self._new()
        self.assertEqual(st2.txid, 1)
        self.assertEqual([e["id"] for e in st2.list()], ["a"])
        self.assertTrue(st2.verify()["ok"])
        st2.put({"id": "c", "content": "C"})
        self.assertEqual(st2.txid, 2)

    def test_scenario_08_engine_dir_deleted(self):
        engine = self.tmp / "engine"
        engine.mkdir()
        (engine / "engine.js").write_text("v1", encoding="utf-8")
        st = self._new()
        st.put({"id": "m1", "content": "keep"})
        st.close()
        shutil.rmtree(engine)
        st2 = self._new()
        self.assertEqual(st2.get("m1")["content"], "keep")
        self.assertTrue(st2.verify()["ok"], st2.verify()["problems"])
        st2.put({"id": "m2", "content": "still writable"})
        self.assertEqual(st2.txid, 2)
        st2.close()

    def test_scenario_09_model_json_changed(self):
        model = self.tmp / "model.json"
        model.write_text('{"provider":"p1","model":"m1"}', encoding="utf-8")
        st = self._new()
        st.put({"id": "m1", "content": "记忆内容"})
        before = st.get("m1")["sha256"]
        st.close()
        model.write_text('{"provider":"p2","model":"m2"}', encoding="utf-8")
        st2 = self._new()
        after_entry = st2.get("m1")
        self.assertEqual(after_entry["sha256"], before)
        self.assertEqual(after_entry["sha256"], sha256("记忆内容"))
        self.assertTrue(st2.verify()["ok"])

    def test_scenario_11_copy_root_new_path(self):
        st = self._new()
        st.put({"id": "m1", "content": "一"})
        st.put({"id": "m2", "content": "二"})
        expected = {e["id"]: e["sha256"] for e in st.list()}
        st.close()
        root2 = self.tmp / "copied" / "mem"
        shutil.copytree(self.root, root2)
        st2 = self._new(root2)
        got = {e["id"]: e["sha256"] for e in st2.list()}
        self.assertEqual(got, expected)
        self.assertTrue(st2.verify()["ok"], st2.verify()["problems"])
        st2.put({"id": "m3", "content": "三"})
        self.assertEqual(st2.txid, 3)

    def test_scenario_12_export_outside_root_import_new_root(self):
        st = self._new()
        st.put({"id": "a", "content": "甲"})
        st.put({"id": "b", "content": "乙"})
        out = self.tmp / "backup" / "mem.jsonl"
        res = st.export_jsonl(out)
        self.assertEqual(res["count"], 2)
        self.assertEqual(res["txid"], 2)
        first_line = out.read_bytes().split(b"\n", 1)[0].decode("utf-8")
        self.assertEqual(first_line, f"{HEADER_PREFIX}{res['sha256']}")
        self.assertTrue(out.is_file())
        st.close()
        new_root = self.tmp / "fresh" / "mem"
        imp = MemoryStore.import_jsonl(new_root, out, mode="merge")
        self.assertEqual(imp["imported"], 2)
        self.assertEqual(imp["skipped"], 0)
        self.assertEqual(imp["conflicts"], [])
        st2 = self._new(new_root)
        got = {e["id"]: e["sha256"] for e in st2.list()}
        self.assertEqual(got, {"a": sha256("甲"), "b": sha256("乙")})
        self.assertTrue(st2.verify()["ok"], st2.verify()["problems"])

    def test_scenario_13_export_import_roundtrip_and_header_validation(self):
        root1 = self.tmp / "r1"
        root2 = self.tmp / "r2"
        s1 = self._new(root1)
        s1.put({"id": "a", "content": "共享", "ts": 100, "rev": 1})
        s1.put({"id": "b", "content": "β", "ts": 200, "rev": 1})
        out1 = self.tmp / "exp1.jsonl"
        r1 = s1.export_jsonl(out1)
        s1.close()
        imp = MemoryStore.import_jsonl(root2, out1, mode="merge")
        self.assertEqual(imp["imported"], 2)
        s2 = self._new(root2)
        out2 = self.tmp / "exp2.jsonl"
        r2 = s2.export_jsonl(out2)
        s2.close()
        self.assertEqual(out1.read_bytes(), out2.read_bytes())
        self.assertEqual(r1["sha256"], r2["sha256"])
        self.assertEqual(r1["count"], r2["count"])

        # merge again: identical entries are skipped
        imp2 = MemoryStore.import_jsonl(root2, out1, mode="merge")
        self.assertEqual(imp2["imported"], 0)
        self.assertEqual(imp2["skipped"], 2)
        self.assertEqual(imp2["conflicts"], [])

        # merge conflict: newer ts/rev wins and is listed
        newer = self.tmp / "newer.jsonl"
        newer_entries = [
            normalize_entry({"id": "a", "content": "新的", "ts": 300, "rev": 2}),
            normalize_entry({"id": "b", "content": "β", "ts": 200, "rev": 1}),
        ]
        write_export(newer, newer_entries, txid=9)
        imp3 = MemoryStore.import_jsonl(root2, newer, mode="merge")
        self.assertEqual(imp3["imported"], 1)
        self.assertEqual(imp3["skipped"], 1)
        self.assertEqual(len(imp3["conflicts"]), 1)
        self.assertEqual(imp3["conflicts"][0]["id"], "a")
        self.assertEqual(imp3["conflicts"][0]["winner"], "incoming")
        s3 = self._new(root2)
        self.assertEqual(s3.get("a")["content"], "新的")
        self.assertTrue(s3.verify()["ok"])
        s3.close()

        # tampered body (header checksum mismatch) is rejected before touching state
        before_state = (root2 / "state.json").read_bytes()
        raw = out1.read_bytes()
        nl = raw.index(b"\n")
        body = raw[nl + 1:]
        flipped = (b"X" if body[:1] != b"X" else b"Y") + body[1:]
        bad_body = self.tmp / "bad_body.jsonl"
        bad_body.write_bytes(raw[: nl + 1] + flipped)
        with self.assertRaises(ExportFormatError):
            MemoryStore.import_jsonl(root2, bad_body, mode="merge")
        self.assertEqual((root2 / "state.json").read_bytes(), before_state)

        # tampered header is rejected
        bad_header = self.tmp / "bad_header.jsonl"
        bad_header.write_bytes(
            b"# memcore-export v1 sha256=" + b"0" * 64 + b"\n" + body
        )
        with self.assertRaises(ExportFormatError):
            MemoryStore.import_jsonl(root2, bad_header, mode="merge")
        self.assertEqual((root2 / "state.json").read_bytes(), before_state)

        # replace mode snapshots first, clears, then imports
        imp4 = MemoryStore.import_jsonl(root2, out1, mode="replace")
        self.assertEqual(imp4["imported"], 2)
        snaps = [
            p
            for p in (root2 / "snapshots").glob("snap-*.json")
            if not p.name.endswith(".manifest.json")
        ]
        self.assertTrue(snaps)
        s4 = self._new(root2)
        got = {e["id"]: e["sha256"] for e in s4.list()}
        self.assertEqual(got, {"a": sha256("共享"), "b": sha256("β")})
        self.assertTrue(s4.verify()["ok"], s4.verify()["problems"])

    def test_scenario_14_capacity_archives_oldest(self):
        st = self._new(max_entries=5)
        for i in range(1, 9):
            st.put({"id": f"e{i}", "type": "memory", "content": f"content-{i}", "ts": 1000 + i})
        entries = {e["id"]: e for e in st.list(include_deleted=True)}
        self.assertEqual(len(entries), 8)
        for i in (1, 2, 3):
            e = entries[f"e{i}"]
            self.assertEqual(e["type"], "archive")
            self.assertTrue(e.get("archived"))
            self.assertEqual(e["content"], f"content-{i}")
            self.assertFalse(e["deleted"])
            self.assertEqual(e["sha256"], sha256(f"content-{i}"))
        for i in (4, 5, 6, 7, 8):
            e = entries[f"e{i}"]
            self.assertEqual(e["type"], "memory")
            self.assertFalse(e.get("archived", False))
        self.assertEqual(len(st.list()), 8)
        active = [e for e in st.list() if e["type"] != "archive"]
        self.assertEqual(len(active), 5)
        wal_text = (self.root / "wal.log").read_text(encoding="utf-8")
        self.assertEqual(wal_text.count('"op":"archive"'), 3)
        self.assertTrue(st.verify()["ok"], st.verify()["problems"])
        st.close()
        st2 = self._new(max_entries=5)
        entries2 = {e["id"]: e for e in st2.list(include_deleted=True)}
        for i in (1, 2, 3):
            self.assertEqual(entries2[f"e{i}"]["type"], "archive")
        self.assertTrue(st2.verify()["ok"])

    def test_capacity_never_archives_core(self):
        st = self._new(max_entries=3)
        st.put({"id": "c1", "type": "core", "content": "core1"})
        st.put({"id": "c2", "type": "core", "content": "core2"})
        st.put({"id": "m1", "type": "memory", "content": "m1"})
        st.put({"id": "m2", "type": "memory", "content": "m2"})
        self.assertEqual(st.get("c1")["type"], "core")
        self.assertEqual(st.get("c2")["type"], "core")
        self.assertFalse(st.get("c1").get("archived", False))
        self.assertEqual(st.get("m1")["type"], "archive")
        self.assertEqual(st.get("m2")["type"], "memory")
        st.put({"id": "m3", "type": "memory", "content": "m3"})
        self.assertEqual(st.get("m2")["type"], "archive")
        self.assertEqual(st.get("c1")["type"], "core")
        self.assertEqual(st.get("c2")["type"], "core")

        other = self._new(self.tmp / "core-only", max_entries=1)
        other.put({"id": "c1", "type": "core", "content": "a"})
        other.put({"id": "c2", "type": "core", "content": "b"})
        self.assertEqual(other.get("c1")["type"], "core")
        self.assertEqual(other.get("c2")["type"], "core")
        self.assertTrue(other.verify()["ok"])

    def test_scenario_15_clock_rollback_order_by_txid(self):
        st = self._new()
        st.put({"id": "a", "content": "first", "ts": 1000})
        st.put({"id": "b", "content": "second", "ts": 900})
        st.put({"id": "c", "content": "third", "ts": 1100})
        self.assertEqual([e["id"] for e in st.list()], ["a", "b", "c"])
        self.assertEqual([e["ts"] for e in st.list()], [1000, 900, 1100])
        self.assertEqual(st.txid, 3)
        self.assertTrue(st.verify()["ok"])
        st.close()
        st2 = self._new()
        self.assertEqual([e["id"] for e in st2.list()], ["a", "b", "c"])
        self.assertEqual(st2.txid, 3)
        self.assertTrue(st2.verify()["ok"])

    def test_cli_smoke(self):
        def run_cli(*args):
            return subprocess.run(
                [sys.executable, "-m", "memcore.cli", *args],
                cwd=str(REPO_ROOT),
                capture_output=True,
                text=True,
                timeout=30,
            )

        cli_root = str(self.tmp / "cli-mem")
        p = run_cli(
            "put", "--root", cli_root, "--id", "smoke1", "--type", "memory",
            "--content", "冒烟测试",
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        receipt = json.loads(p.stdout)
        self.assertEqual(receipt["txid"], 1)
        self.assertEqual(receipt["sha256"], sha256("冒烟测试"))

        p = run_cli("get", "--root", cli_root, "--id", "smoke1")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["content"], "冒烟测试")

        p = run_cli("list", "--root", cli_root)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(json.loads(p.stdout)), 1)

        p = run_cli("snapshot", "--root", cli_root)
        self.assertEqual(p.returncode, 0, p.stderr)

        p = run_cli("verify", "--root", cli_root)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(json.loads(p.stdout)["ok"])

        out = self.tmp / "cli-export.jsonl"
        p = run_cli("export", "--root", cli_root, "--out", str(out))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["count"], 1)
        self.assertTrue(out.read_bytes().startswith(HEADER_PREFIX.encode()))

        cli_root2 = str(self.tmp / "cli-mem2")
        p = run_cli("import", "--root", cli_root2, "--in", str(out))
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["imported"], 1)

        p = run_cli("delete", "--root", cli_root, "--id", "smoke1")
        self.assertEqual(p.returncode, 0, p.stderr)
        p = run_cli("verify", "--root", cli_root)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(json.loads(p.stdout)["ok"])


class SnapshotTest(TempDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.root = self.tmp / "mem"

    def _new(self, root=None, **kw):
        st = MemoryStore(root or self.root, **kw)
        self.addCleanup(st.close)
        return st

    def test_snapshot_manifest_and_replica_rotation(self):
        st = self._new()
        st.put({"id": "a", "content": "A"})
        info = st.snapshot()
        snap = self.root / "snapshots" / "snap-000001.json"
        man = self.root / "snapshots" / "snap-000001.manifest.json"
        self.assertTrue(snap.is_file())
        self.assertTrue(man.is_file())
        self.assertEqual(info["txid"], 1)
        sdata = snap.read_bytes()
        manifest = json.loads(man.read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(manifest["txid"], 1)
        self.assertEqual(manifest["entries"], 1)
        self.assertEqual(manifest["state_sha256"], sha256(sdata))
        self.assertIsInstance(manifest["created_at"], int)
        self.assertEqual(json.loads(sdata)["entries"]["a"]["content"], "A")
        r0 = self.root / "replicas" / "r0"
        self.assertEqual((r0 / "state.json").read_bytes(), sdata)
        self.assertEqual((r0 / "manifest.json").read_bytes(), man.read_bytes())

        st.put({"id": "b", "content": "B"})
        st.snapshot()
        st.put({"id": "c", "content": "C"})
        st.snapshot()
        st.put({"id": "d", "content": "D"})
        st.snapshot()

        def replica_txid(i):
            return json.loads(
                (self.root / "replicas" / f"r{i}" / "state.json").read_text("utf-8")
            )["txid"]

        self.assertEqual(replica_txid(0), 4)
        self.assertEqual(replica_txid(1), 2)
        self.assertEqual(replica_txid(2), 3)
        for i in range(3):
            s = (self.root / "replicas" / f"r{i}" / "state.json").read_bytes()
            m = json.loads(
                (self.root / "replicas" / f"r{i}" / "manifest.json").read_text("utf-8")
            )
            self.assertEqual(m["state_sha256"], sha256(s))
            self.assertEqual(m["entries"], len(json.loads(s)["entries"]))
            probs, _, _ = check_pair(
                self.root / "replicas" / f"r{i}" / "state.json",
                self.root / "replicas" / f"r{i}" / "manifest.json",
            )
            self.assertEqual(probs, [])
        result = verify(self.root)
        self.assertTrue(result["ok"], result["problems"])
        self.assertEqual(result["counts"]["snapshots"], 4)
        self.assertEqual(result["counts"]["replicas"], 3)

    def test_replica_install_leaves_no_candidate_files(self):
        st = self._new()
        st.put({"id": "a", "content": "A"})
        st.snapshot()
        st.put({"id": "b", "content": "B"})
        st.snapshot()
        for i in (0, 1):
            files = sorted(
                p.name for p in (self.root / "replicas" / f"r{i}").iterdir()
            )
            self.assertEqual(files, ["manifest.json", "state.json"])
        self.assertEqual(list((self.root / "replicas" / "r2").iterdir()), [])

    def test_mirror_copy_and_unavailable_mirror_warning(self):
        mirror = self.tmp / "mirror"
        mirror.mkdir()
        st = self._new(mirror_dir=mirror)
        st.put({"id": "a", "content": "A"})
        info = st.snapshot()
        self.assertEqual(info["mirror"], str(mirror))
        m_state = (mirror / "state.json").read_bytes()
        m_man = json.loads((mirror / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(m_man["state_sha256"], sha256(m_state))
        self.assertEqual(m_man["txid"], 1)
        self.assertTrue(st.verify()["ok"], st.verify()["problems"])

        missing = self.tmp / "missing-mirror"
        st2 = self._new(self.tmp / "root2", mirror_dir=missing)
        self.assertEqual(st2.put({"id": "x", "content": "X"})["txid"], 1)
        info2 = st2.snapshot()
        self.assertIsNone(info2["mirror"])
        self.assertTrue(any("mirror" in w for w in st2.warnings), st2.warnings)
        self.assertFalse(missing.exists())
        self.assertTrue(st2.verify()["ok"], st2.verify()["problems"])

        not_a_dir = self.tmp / "not-a-dir"
        not_a_dir.write_text("file", encoding="utf-8")
        st3 = self._new(self.tmp / "root3", mirror_dir=not_a_dir)
        st3.put({"id": "y", "content": "Y"})
        info3 = st3.snapshot()
        self.assertIsNone(info3["mirror"])
        self.assertTrue(any("mirror" in w for w in st3.warnings))
        self.assertTrue(st3.verify()["ok"])

    def test_auto_snapshot_every(self):
        st = self._new(snapshot_every=3)
        st.put({"id": "a", "content": "A"})
        st.put({"id": "b", "content": "B"})
        snaps = [
            p.name
            for p in (self.root / "snapshots").glob("snap-*.json")
            if not p.name.endswith(".manifest.json")
        ]
        self.assertEqual(snaps, [])
        st.put({"id": "c", "content": "C"})
        snaps = sorted(
            p.name
            for p in (self.root / "snapshots").glob("snap-*.json")
            if not p.name.endswith(".manifest.json")
        )
        self.assertEqual(snaps, ["snap-000003.json"])
        st.put({"id": "d", "content": "D"})
        st.put({"id": "e", "content": "E"})
        st.put({"id": "f", "content": "F"})
        snaps = sorted(
            p.name
            for p in (self.root / "snapshots").glob("snap-*.json")
            if not p.name.endswith(".manifest.json")
        )
        self.assertEqual(snaps, ["snap-000003.json", "snap-000006.json"])
        r0 = json.loads((self.root / "replicas/r0/state.json").read_text("utf-8"))
        r1 = json.loads((self.root / "replicas/r1/state.json").read_text("utf-8"))
        self.assertEqual(r0["txid"], 3)
        self.assertEqual(r1["txid"], 6)
        self.assertTrue(st.verify()["ok"], st.verify()["problems"])


class HealthTest(TempDirMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.root = self.tmp / "mem"

    def _new(self, root=None, **kw):
        st = MemoryStore(root or self.root, **kw)
        self.addCleanup(st.close)
        return st

    def test_verify_clean_counts(self):
        st = self._new()
        st.put({"id": "a", "content": "A"})
        st.put({"id": "b", "content": "B"})
        st.snapshot()
        res = verify(self.root)
        self.assertTrue(res["ok"], res["problems"])
        self.assertEqual(res["problems"], [])
        self.assertEqual(
            res["counts"], {"state": 2, "wal": 2, "snapshots": 1, "replicas": 1}
        )

    def test_scenario_05_state_bitflip_repair_from_replica(self):
        st = self._new()
        st.put({"id": "a", "content": "hello"})
        st.put({"id": "b", "content": "world"})
        st.snapshot()
        st.close()
        state_path = self.root / "state.json"
        raw = state_path.read_bytes()
        idx = raw.index(b'"sha256":"') + len(b'"sha256":"')
        orig = raw[idx:idx + 1]
        repl = b"0" if orig != b"0" else b"1"
        state_path.write_bytes(raw[:idx] + repl + raw[idx + 1:])

        v = verify(self.root)
        self.assertFalse(v["ok"])
        self.assertTrue(any("sha256" in p or "state.json" in p for p in v["problems"]))
        res = repair(self.root)
        self.assertTrue(res["repaired"])
        self.assertTrue(str(res["from"]).startswith("replica"), res)
        self.assertEqual(res["lost"], [])
        v2 = verify(self.root)
        self.assertTrue(v2["ok"], v2["problems"])
        st2 = self._new()
        self.assertEqual(st2.get("a")["content"], "hello")
        self.assertEqual(st2.get("b")["content"], "world")
        self.assertTrue(st2.verify()["ok"])

    def test_scenario_06_corrupt_manifest_repair_previous_snapshot(self):
        st = self._new()
        st.put({"id": "a", "content": "A"})
        st.snapshot()
        st.put({"id": "b", "content": "B"})
        st.snapshot()
        st.close()
        man2 = self.root / "snapshots" / "snap-000002.manifest.json"
        obj = json.loads(man2.read_text("utf-8"))
        obj["state_sha256"] = (
            "0" * 64 if obj["state_sha256"] != "0" * 64 else "1" * 64
        )
        man2.write_text(canonical_json(obj), encoding="utf-8")
        # remove state and replicas to force the snapshot fallback path
        (self.root / "state.json").unlink()
        for i in range(3):
            for f in (self.root / f"replicas/r{i}").iterdir():
                f.unlink()
        v = verify(self.root)
        self.assertFalse(v["ok"])
        self.assertTrue(
            any("state_sha256" in p or "manifest" in p for p in v["problems"]),
            v["problems"],
        )
        res = repair(self.root)
        self.assertTrue(res["repaired"])
        self.assertEqual(res["from"], "snapshot:snap-000001.json")
        self.assertEqual(res["lost"], [])
        v2 = verify(self.root)
        self.assertTrue(v2["ok"], v2["problems"])
        st2 = self._new()
        self.assertEqual([e["id"] for e in st2.list()], ["a", "b"])
        self.assertTrue(st2.verify()["ok"])
        q = list((self.root / "quarantine").glob("snap-000002*"))
        self.assertTrue(q, list((self.root / "quarantine").iterdir()))

    def test_scenario_07_two_bad_replicas_repair_from_r2(self):
        st = self._new()
        st.put({"id": "a", "content": "A"})
        st.snapshot()
        st.put({"id": "b", "content": "B"})
        st.snapshot()
        st.put({"id": "c", "content": "C"})
        st.snapshot()
        st.close()
        self.assertEqual(
            json.loads((self.root / "replicas/r2/state.json").read_text("utf-8"))["txid"],
            3,
        )
        (self.root / "state.json").write_bytes(b"{broken")
        (self.root / "replicas/r0/state.json").write_bytes(b"{broken")
        (self.root / "replicas/r1/state.json").write_bytes(b"{broken")
        v = verify(self.root)
        self.assertFalse(v["ok"])
        res = repair(self.root)
        self.assertTrue(res["repaired"])
        self.assertEqual(res["from"], "replica:r2")
        self.assertEqual(res["lost"], [])
        v2 = verify(self.root)
        self.assertTrue(v2["ok"], v2["problems"])
        self.assertEqual(v2["counts"]["replicas"], 3)
        st2 = self._new()
        self.assertEqual(
            {e["id"]: e["content"] for e in st2.list()},
            {"a": "A", "b": "B", "c": "C"},
        )
        self.assertTrue(st2.verify()["ok"])

    def test_verify_wal_tamper_and_repair_truncates(self):
        st = self._new()
        st.put({"id": "a", "content": "A"})
        st.put({"id": "b", "content": "B"})
        st.snapshot()
        st.close()
        wal = self.root / "wal.log"
        raw = wal.read_bytes()
        wal.write_bytes(raw + b'{"garbage":')
        v = verify(self.root)
        self.assertFalse(v["ok"])
        self.assertTrue(any("wal" in p for p in v["problems"]), v["problems"])
        res = repair(self.root)
        self.assertTrue(res["repaired"])
        self.assertTrue(verify(self.root)["ok"])
        self.assertEqual(wal.read_bytes(), raw)
        st2 = self._new()
        self.assertEqual([e["id"] for e in st2.list()], ["a", "b"])
        self.assertTrue(st2.verify()["ok"])

    def test_repair_replays_wal_when_state_stale(self):
        st = self._new()
        st.put({"id": "a", "content": "A"})
        state1 = (self.root / "state.json").read_bytes()
        st.put({"id": "b", "content": "B"})
        st.close()
        (self.root / "state.json").write_bytes(state1)
        v = verify(self.root)
        self.assertFalse(v["ok"])
        self.assertTrue(any("stale" in p for p in v["problems"]), v["problems"])
        res = repair(self.root)
        self.assertTrue(res["repaired"])
        self.assertEqual(res["from"], "state")
        self.assertEqual(res["lost"], [])
        v2 = verify(self.root)
        self.assertTrue(v2["ok"], v2["problems"])
        st2 = self._new()
        self.assertEqual(st2.get("b")["content"], "B")
        self.assertEqual(st2.txid, 2)
        self.assertTrue(st2.verify()["ok"])

    def test_salvage_writes_quarantine_files(self):
        st = self._new()
        st.put({"id": "a", "content": "alpha"})
        st.put({"id": "b", "content": "beta"})
        st.snapshot()
        st.close()
        (self.root / "state.json").write_text("{broken json", encoding="utf-8")
        with open(self.root / "wal.log", "ab") as fh:
            fh.write(b"{garbage-wal-line\n")
        entries = salvage(self.root)
        by_id = {e["id"]: e for e in entries}
        self.assertIn("a", by_id)
        self.assertIn("b", by_id)
        self.assertEqual(by_id["a"]["content"], "alpha")
        self.assertEqual(by_id["a"]["sha256"], sha256("alpha"))
        self.assertEqual(by_id["b"]["content"], "beta")
        q = self.root / "quarantine"
        salv_files = list(q.glob("salvaged-*.jsonl"))
        self.assertEqual(len(salv_files), 1)
        lines = [
            json.loads(line)
            for line in salv_files[0].read_text("utf-8").splitlines()
            if line.strip()
        ]
        self.assertEqual({line["id"] for line in lines}, {"a", "b"})
        unparsed = list(q.glob("unparsed-*.log"))
        self.assertTrue(unparsed)
        self.assertIn(b"{garbage-wal-line", unparsed[0].read_bytes())
        self.assertIn(b"{broken json", unparsed[0].read_bytes())

    def test_repair_all_broken_uses_salvage(self):
        root = self.tmp / "broken"
        (root / "snapshots").mkdir(parents=True)
        (root / "replicas" / "r0").mkdir(parents=True)
        (root / "state.json").write_bytes(b"{not json")
        (root / "wal.log").write_bytes(b"garbage line\n")
        (root / "snapshots" / "snap-000001.json").write_bytes(b"not json")
        (root / "replicas" / "r0" / "state.json").write_bytes(b"bad")
        res = repair(root)
        self.assertTrue(res["repaired"])
        self.assertEqual(res["from"], "salvage")
        v = verify(root)
        self.assertTrue(v["ok"], v["problems"])
        qfiles = list((root / "quarantine").glob("unparsed-*.log"))
        self.assertTrue(qfiles)

    def test_quarantine_helper(self):
        self.root.mkdir(parents=True)
        bad = self.root / "bad.txt"
        bad.write_text("evidence", encoding="utf-8")
        dest = quarantine(self.root, bad)
        self.assertFalse(bad.exists())
        self.assertTrue(Path(dest).is_file())
        self.assertEqual(Path(dest).parent.name, "quarantine")
        self.assertEqual(Path(dest).read_text("utf-8"), "evidence")


class ConcurrencyTest(TempDirMixin, unittest.TestCase):
    def test_scenario_01_kill9_mid_write(self):
        root = self.tmp / "kill-mem"
        script = self.tmp / "child_writer.py"
        script.write_text(
            textwrap.dedent(
                f"""
                import json, os, signal, sys
                sys.path.insert(0, {str(REPO_ROOT)!r})
                from memcore.store import MemoryStore
                from memcore.journal import Journal
                from memcore.common import canonical_json

                root = sys.argv[1]
                store = MemoryStore(root)
                original_append = Journal.append
                count = {{"n": 0}}

                def killing_append(self, record):
                    count["n"] += 1
                    if count["n"] == 31:
                        line = (canonical_json(record) + "\\n").encode("utf-8")
                        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
                        os.write(fd, line[: len(line) // 2])
                        os.fsync(fd)
                        os.close(fd)
                        os.kill(os.getpid(), signal.SIGKILL)
                    return original_append(self, record)

                Journal.append = killing_append
                for i in range(1, 51):
                    r = store.put({{"id": f"k{{i}}", "type": "memory", "content": f"entry-{{i}}"}})
                    print("RECEIPT " + json.dumps(r), flush=True)
                """
            ),
            encoding="utf-8",
        )
        proc = subprocess.run(
            [sys.executable, str(script), str(root)],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=30,
        )
        self.assertNotEqual(proc.returncode, 0, proc.stdout)
        receipts = [
            json.loads(line.split(" ", 1)[1])
            for line in proc.stdout.splitlines()
            if line.startswith("RECEIPT ")
        ]
        self.assertEqual(len(receipts), 30, proc.stderr)
        wal_raw = (root / "wal.log").read_bytes()
        self.assertFalse(wal_raw.endswith(b"\n"))

        st = MemoryStore(root)
        self.addCleanup(st.close)
        self.assertEqual(st.txid, 30)
        self.assertTrue(
            any("wal truncated at txid=31" in note for note in st.notes), st.notes
        )
        for receipt in receipts:
            entry = st.get(receipt["id"])
            self.assertIsNotNone(entry)
            self.assertEqual(entry["sha256"], receipt["sha256"])
        self.assertEqual(len(st.list()), 30)
        self.assertIsNone(st.get("k31"))
        self.assertIsNone(st.get("k50"))
        v = st.verify()
        self.assertTrue(v["ok"], v["problems"])
        st.put({"id": "after", "content": "ok"})
        self.assertEqual(st.txid, 31)

    def test_scenario_10_second_writer_readonly_and_release(self):
        root = self.tmp / "conc"
        s1 = MemoryStore(root)
        self.addCleanup(s1.close)
        s1.put({"id": "m1", "content": "one"})
        s2 = MemoryStore(root)
        self.addCleanup(s2.close)
        self.assertTrue(s2.readonly)
        self.assertEqual(s2.get("m1")["content"], "one")
        self.assertEqual(len(s2.list()), 1)
        self.assertTrue(s2.verify()["ok"])
        with self.assertRaises(StoreLockedError):
            s2.put({"id": "m2", "content": "two"})
        with self.assertRaises(StoreLockedError):
            s2.delete("m1")
        with self.assertRaises(StoreLockedError):
            s2.snapshot()
        self.assertEqual(s1.txid, 1)

        s1.close()
        s3 = MemoryStore(root)
        self.addCleanup(s3.close)
        self.assertFalse(s3.readonly)
        r = s3.put({"id": "m3", "content": "three"})
        self.assertEqual(r["txid"], 2)
        s3.close()
        # the existing second instance stays read-only until reopened
        with self.assertRaises(StoreLockedError):
            s2.put({"id": "m4", "content": "four"})
        s4 = MemoryStore(root)
        self.addCleanup(s4.close)
        self.assertFalse(s4.readonly)
        self.assertEqual([e["id"] for e in s4.list()], ["m1", "m3"])
        self.assertTrue(s4.verify()["ok"])


if __name__ == "__main__":
    unittest.main()
