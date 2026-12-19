"""S8 compactcore tests: A38 (15 compaction scenarios) and A39 (15 fidelity scenarios)."""
import copy
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from compactcore.archive import ArchiveCorruptError, FoldArchive, canonical, sha256_text
from compactcore.compactor import compact, estimate_tokens
from compactcore.meter import BudgetMeter
from compactcore.recall import RecallIndex
from compactcore.restore import restore
from compactcore.selfcheck import check

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def ev(seq, role="assistant", kind="message", content="", ts=None):
    return {"seq": seq, "role": role, "kind": kind, "content": content,
            "ts": seq if ts is None else ts}


def simple_context():
    return [
        ev(1, "user", "message", "用户目标：完整保留上下文 ALPHA"),
        ev(2, "assistant", "message", "助手回答 " + ("内容" * 80) + " KEYWORD_A"),
        ev(3, "tool", "tool_result", "工具输出 " + ("数据" * 100) + " TOOLMARK"),
        ev(4, "assistant", "message", "Assistant code\n```python\nprint('CODE_BLOCK')\n```"),
        ev(5, "assistant", "message", "普通回答 " + ("填充" * 70) + " ASSISTMARK"),
        ev(6, "tool", "tool_result", "工具结果2 " + ("结果" * 90)),
        ev(7, "user", "message", "第二句用户消息 BETA"),
        ev(8, "assistant", "message", "最后回答 " + ("尾巴" * 50) + " TAILMARK"),
    ]


def foldable_context():
    return [
        ev(1, "user", "message", "保留我 KEEPME"),
        ev(2, "assistant", "message", "回答一 " + ("甲" * 200) + " AAAKEY"),
        ev(3, "tool", "tool_result", "工具一 " + ("乙" * 220) + " TOOLKEY1"),
        ev(4, "assistant", "message", "回答二 " + ("丙" * 200) + " BBBKEY"),
        ev(5, "tool", "tool_result", "工具二 " + ("丁" * 220) + " TOOLKEY2"),
        ev(6, "assistant", "message", "回答三 " + ("戊" * 200) + " CCCKEY"),
    ]


class CompactTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.arch = FoldArchive(os.path.join(self.root, "archive"))

    # ---- A38 ----------------------------------------------------------
    def test_01_threshold_70(self):
        m = BudgetMeter(1000)
        m.set(699)
        self.assertEqual(m.threshold(), 0)
        m.add(1)
        self.assertAlmostEqual(m.usage(), 70.0)
        self.assertEqual(m.threshold(), 70)
        self.assertFalse(m.exceeded())

    def test_02_threshold_85(self):
        m = BudgetMeter(200)
        m.set(169)
        self.assertEqual(m.threshold(), 70)
        m.set(170)
        self.assertEqual(m.threshold(), 85)
        self.assertEqual(m.usage(), 85.0)

    def test_03_threshold_95(self):
        m = BudgetMeter(100)
        m.set(94)
        self.assertEqual(m.threshold(), 85)
        m.set(95)
        self.assertEqual(m.threshold(), 95)
        m.set(140)
        self.assertEqual(m.threshold(), 95)
        self.assertTrue(m.exceeded())

    def test_04_over_window_compacts(self):
        events = foldable_context()
        before_tokens = sum(estimate_tokens(e["content"]) + 2 for e in events)
        budget = before_tokens // 3
        new, man = compact(events, budget, [], archive=self.arch)
        self.assertEqual(man["level"], 2)
        self.assertLessEqual(man["after_tokens"], budget)
        self.assertFalse(man["degraded"], man)
        self.assertLess(sum(1 for e in new if e.get("kind") != "fold"), len(events))
        self.assertGreater(sum(1 for e in new if e.get("kind") == "fold"), 0)
        self.assertTrue(check(events, new, man)["ok"])
        self.assertEqual(events, foldable_context(), "compact mutated its input")

    def test_05_pin_protection(self):
        events = foldable_context()
        pin_seq = 4
        events[3]["content"] += " PINNED_TAIL"
        budget = 60
        new, man = compact(events, budget, [pin_seq], archive=self.arch)
        kept = [e for e in new if e.get("seq") == pin_seq]
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["content"], events[3]["content"])
        self.assertIn(pin_seq, man["pins"])
        self.assertIn(pin_seq, man["protected_kept"])
        self.assertTrue(check(events, new, man)["ok"])
        if man["after_tokens"] > budget:
            self.assertTrue(man["degraded"])
            self.assertEqual(man["reason"], "over_budget_protected_content")

    def test_06_compression_failure_degrades(self):
        class BrokenArchive:
            def store(self, folded):
                raise RuntimeError("simulated archive failure")

            def read(self, ref):
                raise ArchiveCorruptError(ref, "missing")

        events = foldable_context()
        new, man = compact(events, 50, [], archive=BrokenArchive())
        self.assertEqual(new, events)
        self.assertTrue(man["degraded"])
        self.assertTrue(man["reason"].startswith("error:RuntimeError"))
        self.assertEqual(man["level"], 0)
        self.assertEqual(man["folds"], [])
        self.assertTrue(check(events, new)["ok"])

    def test_07_continue_after_compaction(self):
        events = foldable_context()
        new, man = compact(events, 120, [], archive=self.arch)
        self.assertTrue(check(events, new)["ok"])
        seq = max(e["seq"] for e in events)
        for i in range(3):
            seq += 1
            new.append(ev(seq, "assistant", "message", "新增回答%d %s" % (i, "续" * 80)))
        new_still, man2 = compact(new, 120, [], archive=self.arch)
        self.assertTrue(any(e.get("seq") == 1 and e["content"] == events[0]["content"] for e in new_still))
        self.assertTrue(check(new, new_still, man2)["ok"])

    def test_08_multiple_compactions(self):
        events = foldable_context()
        cur, m1 = compact(events, 180, [], archive=self.arch)
        self.assertGreater(m1["level"], 0)
        seq = 6
        for rnd in range(2):
            nxt = []
            for i in range(3):
                seq += 1
                nxt.append(ev(seq, "assistant", "message", "轮%d 长文 %s" % (rnd, "文" * 160)))
                seq += 1
                nxt.append(ev(seq, "tool", "tool_result", "轮%d 工具 %s" % (rnd, "具" * 160)))
            inp = cur + nxt
            cur2, man = compact(inp, 180, [], archive=self.arch)
            old_refs = {e.get("fold_ref") for e in cur if e.get("kind") == "fold"}
            new_refs = {e.get("fold_ref") for e in cur2 if e.get("kind") == "fold"}
            self.assertTrue(old_refs <= new_refs, "old fold summaries must survive")
            self.assertTrue(man["folds"])
            self.assertTrue(check(inp, cur2, man)["ok"])
            cur = cur2
        self.assertTrue(any(e.get("role") == "user" and "KEEPME" in e["content"] for e in cur))

    def test_09_concurrent_append_during_compaction(self):
        events = foldable_context()
        n0 = len(events)
        stop = threading.Event()
        appended = []

        def writer():
            i = 7
            while not stop.is_set() and len(appended) < 40:
                e = ev(i, "assistant", "message", "并发消息 %d %s" % (i, "并" * 60))
                appended.append(e)
                events.append(e)
                i += 1
                time.sleep(0.0005)

        t = threading.Thread(target=writer)
        t.start()
        try:
            new, man = compact(events, 150, [], archive=self.arch)
        finally:
            stop.set()
            t.join()
        represented = set()
        for e in new:
            represented.add(e["seq"])
            represented.update(e.get("folded_seqs") or [])
        k = max(represented)
        self.assertGreaterEqual(k, n0)
        self.assertEqual(represented, set(range(1, k + 1)))
        self.assertEqual(events[:k], foldable_context() + appended[: k - n0])
        self.assertTrue(check(events[:k], new, man)["ok"])
        self.assertGreaterEqual(len(appended), 0)

    def test_10_crash_during_compaction(self):
        events = []
        seq = 0
        for _ in range(20):
            for e in foldable_context():
                seq += 1
                e["seq"] = seq
                events.append(e)
        ev_path = os.path.join(self.root, "events.json")
        with open(ev_path, "w", encoding="utf-8") as fh:
            json.dump(events, fh, ensure_ascii=False)
        before_bytes = open(ev_path, "rb").read()
        ready = os.path.join(self.root, "ready")
        arch_dir = os.path.join(self.root, "arch-crash")
        code = (
            "import json, sys, os\n"
            "sys.path.insert(0, %r)\n"
            "from compactcore.compactor import compact\n"
            "from compactcore.archive import FoldArchive\n"
            "events = json.load(open(%r, encoding='utf-8'))\n"
            "arch = FoldArchive(%r)\n"
            "open(%r, 'w').write('ready')\n"
            "while True:\n"
            "    compact(events, 200, [], archive=arch)\n"
        ) % (ROOT, ev_path, arch_dir, ready)
        proc = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT)
        try:
            deadline = time.time() + 15
            while not os.path.exists(ready) and time.time() < deadline:
                time.sleep(0.005)
            self.assertTrue(os.path.exists(ready))
            time.sleep(0.05)
            proc.kill()
            proc.wait(timeout=10)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)
        self.assertEqual(open(ev_path, "rb").read(), before_bytes)
        crashed_arch = FoldArchive(arch_dir)
        for ref in crashed_arch.list():
            self.assertTrue(crashed_arch.verify(ref), "partial/corrupt fold ref " + ref)
        # A fresh compaction over the intact input succeeds and passes self-check.
        fresh_arch = FoldArchive(os.path.join(self.root, "arch-fresh"))
        new, man = compact(events, 4000, [], archive=fresh_arch)
        self.assertTrue(check(events, new, man)["ok"])
        self.assertFalse(man["degraded"])

    def test_11_empty_context(self):
        new, man = compact([], 100, [], archive=self.arch)
        self.assertEqual(new, [])
        self.assertEqual(man["before_tokens"], 0)
        self.assertEqual(man["after_tokens"], 0)
        self.assertEqual(man["level"], 0)
        self.assertFalse(man["degraded"])
        self.assertTrue(check([], new, man)["ok"])

    def test_12_all_pinned(self):
        events = foldable_context()
        pins = [e["seq"] for e in events]
        new, man = compact(events, 10, pins, archive=self.arch)
        self.assertEqual(new, events)
        self.assertTrue(man["degraded"])
        self.assertEqual(man["reason"], "over_budget_protected_content")
        self.assertEqual(man["folds"], [])
        self.assertTrue(check(events, new, man)["ok"])

    def test_13_zero_budget(self):
        m = BudgetMeter(0)
        self.assertEqual(m.usage(), 0.0)
        m.add(5)
        self.assertEqual(m.usage(), 100.0)
        self.assertEqual(m.threshold(), 95)
        events = foldable_context()
        new, man = compact(events, 0, [], archive=self.arch)
        self.assertEqual(new, events)
        self.assertTrue(man["degraded"])
        self.assertEqual(man["reason"], "budget_zero")
        self.assertTrue(check(events, new, man)["ok"])

    def test_14_compaction_then_model_switch(self):
        events = simple_context()
        # model A window
        new_a, man_a = compact(events, 200, [], archive=self.arch)
        self.assertTrue(check(events, new_a, man_a)["ok"])
        # switch to a tighter window: same protected content must survive verbatim
        new_b, man_b = compact(new_a, 90, [], archive=self.arch)
        self.assertTrue(check(new_a, new_b, man_b)["ok"])
        for seq in (1, 4, 7):
            orig = [e for e in events if e["seq"] == seq][0]
            kept = [e for e in new_b if e.get("seq") == seq and e.get("kind") != "fold"]
            self.assertEqual(len(kept), 1)
            self.assertEqual(kept[0]["content"], orig["content"])
        self.assertIn(4, man_b["protected_kept"])

    def test_15_export_after_compaction(self):
        events = simple_context()
        new, man = compact(events, 150, [], archive=self.arch)
        self.assertTrue(man["folds"])
        blob = json.dumps({"events": new, "manifest": man}, ensure_ascii=False)
        restored = json.loads(blob)
        self.assertTrue(check(events, restored["events"], restored["manifest"])["ok"])
        for f in man["folds"]:
            body = self.arch.read(f["ref"])
            self.assertEqual(sha256_text(canonical(body)), f["sha256"])
            self.assertEqual(len(body["events"]), f["count"])
            seqs = {e["seq"] for e in body["events"]}
            self.assertEqual(seqs, set(f["seqs"]))
            self.assertIn(f["ref"], [e.get("fold_ref") for e in restored["events"]])


class FidelityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = self.tmp.name
        self.arch = FoldArchive(os.path.join(self.root, "archive"))
        self.events = foldable_context()
        self.new, self.man = compact(self.events, 180, [], archive=self.arch)
        self.recall = RecallIndex(os.path.join(self.root, "recall"))
        for f in self.man["folds"]:
            self.recall.add_folded(self.arch.read(f["ref"]), f["ref"])

    def _all_folded_docs(self):
        return self.recall.search("KEY", limit=100)

    # ---- A39 ----------------------------------------------------------
    def test_01_folded_is_searchable(self):
        r = self.recall.search("AAAKEY")
        self.assertGreater(r["total"], 0)
        self.assertTrue(any(i["type"] == "fold_archive" for i in r["items"]))
        self.assertTrue(any("AAAKEY" in i["snippet"] for i in r["items"]))

    def test_02_folded_never_loses_user_messages(self):
        users_before = [e for e in self.events if e["role"] == "user"]
        users_after = [e for e in self.new if e["role"] == "user"]
        self.assertEqual(users_after, users_before)
        for f in self.man["folds"]:
            for u in users_before:
                self.assertNotIn(u["seq"], f["seqs"])
        self.assertTrue(check(self.events, self.new, self.man)["ok"])

    def test_03_pins_retained(self):
        events = foldable_context()
        events[1]["content"] += " PIN_XYZ"
        new, man = compact(events, 120, [2], archive=self.arch)
        kept = [e for e in new if e.get("seq") == 2 and e.get("kind") != "fold"]
        self.assertEqual(len(kept), 1)
        self.assertIn("PIN_XYZ", kept[0]["content"])
        self.assertIn(2, man["protected_kept"])
        self.assertTrue(check(events, new, man)["ok"])

    def test_04_summary_hash_consistent(self):
        for f in self.man["folds"]:
            self.assertEqual(f["ref"], "fold-" + f["sha256"][:16])
            body = self.arch.read(f["ref"])
            self.assertEqual(sha256_text(canonical(body)), f["sha256"])
        fold_events = [e for e in self.new if e.get("kind") == "fold"]
        self.assertEqual(len(fold_events), len(self.man["folds"]))
        by_ref = {e["fold_ref"]: e for e in fold_events}
        self.assertEqual(set(by_ref), {f["ref"] for f in self.man["folds"]})
        for f in self.man["folds"]:
            e = by_ref[f["ref"]]
            self.assertEqual(e["fold_sha256"], f["sha256"])
            self.assertIn(f["sha256"][:16], e["content"])

    def test_05_layered_restore(self):
        f = self.man["folds"][0]
        l1 = restore(f["ref"], 1, archive=self.arch)
        self.assertEqual(l1["level"], 1)
        self.assertEqual(l1["count"], f["count"])
        self.assertIn("summary", l1)
        l2 = restore(f["ref"], 2, archive=self.arch)
        self.assertEqual(l2["level"], 2)
        self.assertEqual([e["seq"] for e in l2["events"]], f["seqs"])
        l3 = restore(f["ref"], 3, archive=self.arch)
        self.assertEqual(l3["sha256"], f["sha256"])
        self.assertEqual(l3["folded"], self.arch.read(f["ref"]))
        with self.assertRaises(ValueError):
            restore(f["ref"], 9, archive=self.arch)

    def test_06_corrupt_archive_detected(self):
        f = self.man["folds"][0]
        path = os.path.join(self.arch.dir, f["ref"] + ".json")
        with open(path, "r", encoding="utf-8") as fh:
            doc = json.load(fh)
        doc["folded"]["events"][0]["content"] += " TAMPER"
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False)
        self.assertFalse(self.arch.verify(f["ref"]))
        with self.assertRaises(ArchiveCorruptError):
            self.arch.read(f["ref"])
        with self.assertRaises(ArchiveCorruptError):
            restore(f["ref"], 2, archive=self.arch)

    def test_07_recall_index_rebuilds(self):
        before = self.recall.search("BBBKEY")["total"]
        self.assertGreater(before, 0)
        con = sqlite3.connect(self.recall.index_path)
        con.execute("DROP TABLE docs_fts")
        con.commit()
        con.close()
        after = self.recall.search("BBBKEY")
        self.assertTrue(after.get("rebuilt"))
        self.assertEqual(after["total"], before)

    def test_08_cross_fold_search(self):
        events2 = [
            ev(1, "user", "message", "第二轮用户"),
            ev(2, "assistant", "message", "跨折叠共享词 CROSSWORD 第一次 " + "长" * 120),
            ev(3, "assistant", "message", "跨折叠共享词 CROSSWORD 第二次 " + "长" * 120),
        ]
        new2, man2 = compact(events2, 60, [], archive=self.arch)
        self.assertTrue(man2["folds"])
        for f in man2["folds"]:
            self.recall.add_folded(self.arch.read(f["ref"]), f["ref"], ts=50)
        hits = self.recall.search("CROSSWORD", limit=100)
        refs = {i["source"] for i in hits["items"]}
        self.assertGreaterEqual(len(refs), 1)
        # older fold docs and new fold docs are all in the same recall index
        self.assertGreaterEqual(hits["total"], 2)
        self.assertGreater(self.recall.search("AAAKEY")["total"], 0)

    def test_09_artifact_readable(self):
        artifact = {"name": "big_artifact.txt", "size": 12345,
                    "content": "工件内容 ARTIFACT-MARK " + "Z" * 500}
        ref = self.arch.store({"events": [{"seq": 999, "role": "tool", "kind": "artifact",
                                            "content": artifact["content"]}]})
        self.assertEqual(self.arch.read(ref)["events"][0]["content"], artifact["content"])
        r = restore(ref, 3, archive=self.arch)
        self.assertEqual(r["folded"]["events"][0]["content"], artifact["content"])

    def test_10_manifest_is_explicit(self):
        for key in ("folds", "protected_kept", "before_tokens", "after_tokens",
                    "budget", "degraded", "level", "pins"):
            self.assertIn(key, self.man)
        self.assertTrue(self.man["folds"])
        for f in self.man["folds"]:
            for key in ("ref", "sha256", "count", "seqs", "kind"):
                self.assertIn(key, f)
            self.assertEqual(len(f["seqs"]), f["count"])
        explicit = set()
        for e in self.new:
            if e.get("kind") == "fold":
                explicit.update(e["folded_seqs"])
        folded_in_manifest = {s for f in self.man["folds"] for s in f["seqs"]}
        self.assertEqual(explicit, folded_in_manifest)

    def test_11_empty_recall_explicit(self):
        r = self.recall.search("zzqqxxvv_no_such_token")
        self.assertEqual(r["total"], 0)
        self.assertEqual(r["items"], [])
        self.assertEqual(r.get("message"), "无此内容")

    def test_12_recall_corrupt_file_rebuilds(self):
        before = self.recall.search("CCCKEY")["total"]
        self.assertEqual(before, 1)
        with open(self.recall.index_path, "wb") as fh:
            fh.write(b"not a sqlite database")
        for suffix in ("-wal", "-shm"):
            p = self.recall.index_path + suffix
            if os.path.exists(p):
                os.unlink(p)
        after = self.recall.search("CCCKEY")
        self.assertTrue(after.get("rebuilt"))
        self.assertEqual(after["total"], before)

    def test_13_continue_after_compaction(self):
        events = list(self.new)
        seq = max(e["seq"] for e in self.events)
        for i in range(2):
            seq += 1
            events.append(ev(seq, "assistant", "message", "继续写 " + "续" * 160 + " CONT%d" % i))
        new2, man2 = compact(events, 200, [], archive=self.arch)
        self.assertTrue(check(events, new2, man2)["ok"])
        self.assertIn(self.events[0]["content"], [e["content"] for e in new2 if e["role"] == "user"])
        old_refs = {e["fold_ref"] for e in self.new if e.get("kind") == "fold"}
        new_refs = {e["fold_ref"] for e in new2 if e.get("kind") == "fold"}
        self.assertTrue(old_refs <= new_refs)

    def test_14_restore_across_model_switch(self):
        # Rehydrate every fold and rebuild the chronological event list; a model
        # switch must recover verbatim content for every original event.
        restored = list(self.new)
        from compactcore.archive import FoldArchive as FA
        rehydrated = []
        for e in restored:
            if e.get("kind") == "fold":
                body = self.arch.read(e["fold_ref"])
                rehydrated.extend(body["events"])
            else:
                rehydrated.append(e)
        by_seq = {e["seq"]: e for e in rehydrated}
        self.assertEqual(sorted(by_seq), [e["seq"] for e in self.events])
        for orig in self.events:
            self.assertEqual(by_seq[orig["seq"]]["content"], orig["content"])
        # Now treat rehydrated as a new model's context and compact again at a larger budget
        new_b, man_b = compact(sorted(rehydrated, key=lambda x: x["seq"]), 400, [],
                               archive=FA(os.path.join(self.root, "arch-restored")))
        self.assertEqual([e for e in new_b if e["seq"] == 1][0]["content"],
                         self.events[0]["content"])

    def test_15_export_import_after_compaction(self):
        export_dir = os.path.join(self.root, "export")
        os.makedirs(export_dir)
        with open(os.path.join(export_dir, "events.json"), "w", encoding="utf-8") as fh:
            json.dump({"events": self.new, "manifest": self.man}, fh, ensure_ascii=False)
        with open(os.path.join(export_dir, "docs.jsonl"), "w", encoding="utf-8") as fh:
            for f in self.man["folds"]:
                fh.write(json.dumps({"ref": f["ref"], "sha256": f["sha256"],
                                     "folded": self.arch.read(f["ref"])}, ensure_ascii=False) + "\n")
        # import into a fresh root
        new_root = os.path.join(self.root, "imported")
        arch2 = FoldArchive(os.path.join(new_root, "archive"))
        for line in open(os.path.join(export_dir, "docs.jsonl"), "r", encoding="utf-8"):
            doc = json.loads(line)
            ref = arch2.store(doc["folded"])
            self.assertEqual(ref, doc["ref"])
            self.assertEqual(arch2.read(ref), doc["folded"])
        doc = json.load(open(os.path.join(export_dir, "events.json"), "r", encoding="utf-8"))
        self.assertTrue(check(self.events, doc["events"], doc["manifest"])["ok"])
        recall2 = RecallIndex(os.path.join(new_root, "recall"))
        for f in doc["manifest"]["folds"]:
            recall2.add_folded(arch2.read(f["ref"]), f["ref"])
        self.assertGreater(recall2.search("BBBKEY")["total"], 0)


if __name__ == "__main__":
    unittest.main()
