"""Unit tests for searchcore (slice S1, acceptance A40).

Covers all 18 scenarios from REQUIREMENTS.md §6.1 (test names carry the
scenario number) plus tokenizer/index/CLI contract checks.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from searchcore.index import (
    IndexCorruptError,
    SearchIndex,
    check,
    ensure_healthy,
    rebuild,
    sha256_text,
)
from searchcore.query import search
from searchcore.tokenizer import normalize, tokenize

REPO = Path(__file__).resolve().parent.parent
FIXTURE = REPO / "tests" / "fixtures" / "docs.jsonl"


def load_fixture() -> list[dict]:
    docs = []
    with FIXTURE.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                docs.append(json.loads(line))
    return docs


def run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "searchcore.cli", *args],
        cwd=str(REPO),
        capture_output=True,
        text=True,
        timeout=60,
    )


class _FixtureCase(unittest.TestCase):
    """Base case: a temporary index loaded with the fixture docs."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "idx.sqlite3")
        self.index = SearchIndex(self.db)
        self.addCleanup(self.index.close)
        self.docs = load_fixture()
        self.index.upsert_many(self.docs)
        self.by_id = {d["id"]: d for d in self.docs}

    def ids_of(self, result: dict) -> set[str]:
        return {item["id"] for item in result["items"]}


# ---------------------------------------------------------------------------
# T1 tokenizer
# ---------------------------------------------------------------------------
class TokenizerTest(unittest.TestCase):
    def test_normalize_nfkc_lower_strip(self):
        self.assertEqual(normalize("  ＤＳＨ　Ｓａｖｅ  "), "dsh save")
        self.assertEqual(normalize("ABC"), "abc")
        self.assertEqual(normalize(""), "")

    def test_spec_sample_exact(self):
        expected = [
            "dsh", "存", "档", "没", "有", "保", "存", "存档", "档没", "没有",
            "有保", "保存", "存档没", "档没有", "没有保", "有保存", "save", "data",
        ]
        self.assertEqual(tokenize("DSH 存档没有保存 save_data"), expected)

    def test_cjk_ngram_rules(self):
        self.assertEqual(tokenize("存档"), ["存", "档", "存档"])
        self.assertEqual(tokenize("存档没"), ["存", "档", "没", "存档", "档没", "存档没"])
        self.assertEqual(tokenize("存"), ["存"])

    def test_latin_words_and_separators(self):
        self.assertEqual(
            tokenize("save_data-v2 hello.world"), ["save", "data", "v2", "hello", "world"]
        )

    def test_dedupe_words_and_ngrams(self):
        self.assertEqual(tokenize("save save SAVE"), ["save"])
        # Words/bigrams/trigrams are deduplicated; CJK unigram positions stay.
        self.assertEqual(tokenize("存档 存档"), ["存", "档", "存档", "存", "档"])

    def test_empty_and_punctuation(self):
        self.assertEqual(tokenize(""), [])
        self.assertEqual(tokenize("!!! --- ???"), [])
        tokens = tokenize("DSH Save 存档")
        self.assertTrue(all(t == t.lower() for t in tokens))
        self.assertIn("dsh", tokens)
        self.assertIn("save", tokens)
        self.assertIn("存档", tokens)


# ---------------------------------------------------------------------------
# T2 index
# ---------------------------------------------------------------------------
class IndexTest(_FixtureCase):
    def test_tables_and_meta(self):
        conn = sqlite3.connect(self.db)
        try:
            tables = {
                r[0]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
            }
            for name in ("docs", "docs_fts", "vocab", "synonyms", "meta"):
                self.assertIn(name, tables)
            meta = dict(conn.execute("SELECT k, v FROM meta").fetchall())
            self.assertEqual(meta.get("schema_version"), "1")
            self.assertEqual(meta.get("total"), str(len(self.docs)))
            cols = [r[1] for r in conn.execute("PRAGMA table_info(docs)")]
            self.assertEqual(
                cols, ["id", "type", "source", "content", "hash", "ts", "meta"]
            )
        finally:
            conn.close()

    def test_index_counts_and_health(self):
        report = check(self.db)
        self.assertTrue(report["ok"], report["problems"])
        self.assertEqual(report["problems"], [])
        self.assertEqual(report["counts"]["docs"], len(self.docs))
        self.assertEqual(report["counts"]["fts"], len(self.docs))
        self.assertGreater(report["counts"]["vocab"], 0)

    def test_fixture_hashes_and_coverage(self):
        self.assertGreaterEqual(len(self.docs), 12)
        types = {d["type"] for d in self.docs}
        self.assertTrue(
            {
                "session_event", "memory", "fold_archive", "artifact", "plan",
                "tool_receipt", "log", "game", "binary",
            }
            <= types
        )
        self.assertGreaterEqual(len({d["source"] for d in self.docs}), 4)
        self.assertGreaterEqual(len({d["ts"] for d in self.docs}), 10)
        for d in self.docs:
            self.assertEqual(d["hash"], sha256_text(d["content"]), d["id"])
        self.assertTrue(any("存档" in d["content"] for d in self.docs))
        self.assertTrue(any("save" in tokenize(d["content"]) for d in self.docs))
        self.assertTrue(
            any(
                "save" in tokenize(d["content"]) and "存档" not in d["content"]
                for d in self.docs
            )
        )

    def test_hash_autofill(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = os.path.join(tmp.name, "auto.sqlite3")
        idx = SearchIndex(db)
        idx.upsert(
            {"id": "a1", "type": "artifact", "source": "s", "content": "hello 世界", "ts": 5}
        )
        idx.close()
        conn = sqlite3.connect(db)
        try:
            digest = conn.execute("SELECT hash FROM docs WHERE id='a1'").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(digest, sha256_text("hello 世界"))
        self.assertTrue(check(db)["ok"])

    def test_vocab_df_updates(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = os.path.join(tmp.name, "vocab.sqlite3")
        idx = SearchIndex(db)

        def df_map():
            conn = sqlite3.connect(db)
            try:
                return dict(conn.execute("SELECT token, df FROM vocab").fetchall())
            finally:
                conn.close()

        idx.upsert({"id": "v1", "type": "note", "source": "s", "content": "alpha beta", "ts": 1})
        self.assertEqual(df_map().get("alpha"), 1)
        self.assertEqual(df_map().get("beta"), 1)
        idx.upsert({"id": "v1", "type": "note", "source": "s", "content": "alpha gamma", "ts": 2})
        self.assertEqual(df_map().get("alpha"), 1)
        self.assertNotIn("beta", df_map())
        self.assertEqual(df_map().get("gamma"), 1)
        idx.upsert({"id": "v2", "type": "note", "source": "s", "content": "alpha", "ts": 3})
        self.assertEqual(df_map().get("alpha"), 2)
        self.assertTrue(idx.delete("v1"))
        self.assertEqual(df_map().get("alpha"), 1)
        self.assertTrue(idx.delete("v2"))
        self.assertNotIn("alpha", df_map())
        self.assertFalse(idx.delete("v2"))
        idx.close()

    def test_upsert_and_delete_update_meta(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = os.path.join(tmp.name, "meta.sqlite3")
        idx = SearchIndex(db)

        def total():
            conn = sqlite3.connect(db)
            try:
                return conn.execute("SELECT v FROM meta WHERE k='total'").fetchone()[0]
            finally:
                conn.close()

        idx.upsert_many(
            [
                {"id": "a", "type": "log", "source": "s", "content": "one", "ts": 1},
                {"id": "b", "type": "log", "source": "s", "content": "two", "ts": 2},
            ]
        )
        self.assertEqual(total(), "2")
        idx.upsert({"id": "a", "type": "log", "source": "s", "content": "one updated", "ts": 3})
        self.assertEqual(total(), "2")
        self.assertEqual(check(db)["counts"]["docs"], 2)
        idx.delete("a")
        self.assertEqual(total(), "1")
        self.assertEqual(check(db)["counts"]["docs"], 1)
        self.assertEqual(check(db)["counts"]["fts"], 1)
        idx.close()

    def test_14_incremental_visibility(self):
        doc = {
            "id": "inc-1",
            "type": "log",
            "source": "incremental",
            "content": "增量可见性 zqxunique 文档",
            "ts": 1797709000,
        }
        self.index.upsert(doc)
        hit = search(self.db, "zqxunique")
        self.assertEqual(hit["total"], 1)
        self.assertEqual(self.ids_of(hit), {"inc-1"})
        self.assertEqual(hit["items"][0]["hash"], sha256_text(doc["content"]))
        self.assertTrue(self.index.delete("inc-1"))
        miss = search(self.db, "zqxunique")
        self.assertEqual(miss["total"], 0)
        self.assertEqual(miss["items"], [])
        self.assertTrue(check(self.db)["ok"])

    def test_18_cold_start(self):
        before = search(self.db, "存档", limit=100)
        before_save = search(self.db, "save", limit=100)
        self.assertGreater(before["total"], 0)
        self.index.close()

        reopened = SearchIndex(self.db)
        self.addCleanup(reopened.close)
        self.assertTrue(reopened.check()["ok"])
        after = search(self.db, "存档", limit=100)
        after_save = search(self.db, "save", limit=100)
        self.assertEqual(after["total"], before["total"])
        self.assertEqual(
            [i["id"] for i in after["items"]], [i["id"] for i in before["items"]]
        )
        self.assertEqual(
            [i["hash"] for i in after["items"]], [i["hash"] for i in before["items"]]
        )
        self.assertEqual(after_save["total"], before_save["total"])
        self.assertEqual(
            [i["id"] for i in after_save["items"]],
            [i["id"] for i in before_save["items"]],
        )

    def test_cli_end_to_end(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = os.path.join(tmp.name, "cli.sqlite3")

        proc = run_cli("index", str(FIXTURE), "--db", db)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn(f"indexed={len(self.docs)}", proc.stdout)

        proc = run_cli("search", "存档", "--db", db, "--limit", "50", "--offset", "0", "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["query"], "存档")
        self.assertGreater(payload["total"], 0)
        self.assertEqual(payload["total"], len(payload["items"]))
        for key in ("effective_query", "corrected_from", "relaxed", "suggestions", "has_more"):
            self.assertIn(key, payload)

        proc = run_cli("check", "--db", db)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(json.loads(proc.stdout)["ok"])

        proc = run_cli("search", "zzzzqqqq", "--db", db)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("无此内容", proc.stdout)

        # Corrupt the FTS table: check must exit 2, rebuild must fix it.
        conn = sqlite3.connect(db)
        conn.execute("DROP TABLE docs_fts")
        conn.commit()
        conn.close()
        proc = run_cli("check", "--db", db)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertFalse(json.loads(proc.stdout)["ok"])
        proc = run_cli("rebuild", "--db", db)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        proc = run_cli("check", "--db", db)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        proc = run_cli("search", "存档", "--db", db, "--json")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertGreater(json.loads(proc.stdout)["total"], 0)


# ---------------------------------------------------------------------------
# T3 query basics
# ---------------------------------------------------------------------------
class QueryTest(_FixtureCase):
    def test_01_cjk_single_char(self):
        res = search(self.db, "存")
        self.assertGreater(res["total"], 0)
        self.assertIn("m12", self.ids_of(res))
        self.assertEqual(res["relaxed"], False)
        for item in res["items"]:
            self.assertIn("存", self.by_id[item["id"]]["content"])
        m12 = next(i for i in res["items"] if i["id"] == "m12")
        self.assertIn("[[存", m12["snippet"])
        self.assertIn("]]", m12["snippet"])

    def test_02_cjk_word(self):
        res = search(self.db, "存档", limit=100)
        expected = {d["id"] for d in self.docs if "存档" in d["content"]}
        self.assertEqual(self.ids_of(res), expected)
        self.assertEqual(res["total"], len(expected))
        self.assertEqual(res["relaxed"], False)
        m12 = next(i for i in res["items"] if i["id"] == "m12")
        self.assertIn("[[存档]]", m12["snippet"])
        self.assertLessEqual(len(m12["snippet"]), 120)

    def test_03_english_word(self):
        res = search(self.db, "save", limit=100)
        expected = {d["id"] for d in self.docs if "save" in tokenize(d["content"])}
        self.assertEqual(self.ids_of(res), expected)
        self.assertEqual(res["total"], len(expected))
        self.assertIn("m12", expected)
        for item in res["items"]:
            doc = self.by_id[item["id"]]
            self.assertEqual(item["hash"], doc["hash"])
            self.assertEqual(item["ts"], doc["ts"])
            self.assertEqual(item["type"], doc["type"])
            self.assertEqual(item["source"], doc["source"])
            self.assertIn("[[", item["snippet"])
            self.assertLess(item["score"], 0)

    def test_04_mixed_query_only_hits_docs_with_both(self):
        res = search(self.db, "DSH 存档", limit=100)
        expected = {
            d["id"]
            for d in self.docs
            if "dsh" in tokenize(d["content"]) and "存档" in tokenize(d["content"])
        }
        self.assertEqual(self.ids_of(res), expected)
        self.assertEqual(self.ids_of(res), {"m12"})
        self.assertNotIn("m14", self.ids_of(res))  # DSH only
        self.assertNotIn("m15", self.ids_of(res))  # 存档 only
        self.assertEqual(res["relaxed"], False)

    def test_07_long_session_1000_docs_paginates_no_dup_no_gap(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = os.path.join(tmp.name, "long.sqlite3")
        idx = SearchIndex(db)
        docs = [
            {
                "id": f"ev-{i:04d}",
                "type": "log",
                "source": "conv-long",
                "content": f"第{i}条 会话 日志 记录 事件 编号{i}",
                "ts": 1797700000 + i,
            }
            for i in range(1000)
        ]
        self.assertEqual(idx.upsert_many(docs), 1000)
        idx.close()

        first = search(db, "日志", limit=50)
        self.assertEqual(first["total"], 1000)
        self.assertEqual(len(first["items"]), 50)
        self.assertTrue(first["has_more"])

        seen: list[str] = []
        for page in range(20):
            res = search(db, "日志", limit=50, offset=page * 50)
            self.assertEqual(res["total"], 1000)
            self.assertEqual(len(res["items"]), 50)
            self.assertEqual(res["has_more"], (page + 1) * 50 < 1000)
            seen.extend(item["id"] for item in res["items"])
        self.assertEqual(len(seen), 1000)
        self.assertEqual(len(set(seen)), 1000)
        self.assertEqual(set(seen), {d["id"] for d in docs})
        last = search(db, "日志", limit=50, offset=1000)
        self.assertEqual(last["items"], [])
        self.assertFalse(last["has_more"])
        self.assertEqual(last["total"], 1000)

    def test_08_fold_archive_searchable(self):
        res = search(self.db, "折叠归档", limit=100)
        self.assertEqual(self.ids_of(res), {"fold-7"})
        self.assertEqual(res["items"][0]["type"], "fold_archive")
        res2 = search(self.db, "归档", types=["fold_archive"], limit=100)
        self.assertIn("fold-7", self.ids_of(res2))
        self.assertTrue(all(i["type"] == "fold_archive" for i in res2["items"]))

    def test_09_memory_searchable(self):
        res = search(self.db, "长期记忆", limit=100)
        self.assertEqual(self.ids_of(res), {"mem-1"})
        self.assertEqual(res["items"][0]["type"], "memory")
        res2 = search(self.db, "记忆条目", limit=100)
        self.assertIn("mem-2", self.ids_of(res2))
        self.assertTrue(all(i["type"] == "memory" for i in res2["items"]))

    def test_10_binary_metadata_searchable(self):
        res = search(self.db, "screenshot", limit=100)
        self.assertEqual(self.ids_of(res), {"bin-1"})
        item = res["items"][0]
        self.assertEqual(item["type"], "binary")
        self.assertIn("screenshot-2026-12-20.png", self.by_id["bin-1"]["content"])
        self.assertIn("[[screenshot]]", item["snippet"])
        res2 = search(self.db, "png", types=["binary"])
        self.assertIn("bin-1", self.ids_of(res2))

    def test_11_type_and_time_filters_apply_to_count_and_items(self):
        unfiltered = search(self.db, "日志", limit=100)
        res = search(
            self.db,
            "日志",
            types=["log"],
            ts_from=1797700000,
            ts_to=1797710000,
            limit=100,
        )
        expected = [
            d
            for d in self.docs
            if d["type"] == "log"
            and 1797700000 <= d["ts"] <= 1797710000
            and "日志" in tokenize(d["content"])
        ]
        self.assertEqual(len(expected), 2)
        self.assertEqual(res["total"], 2)
        self.assertEqual(res["total"], len(res["items"]))
        self.assertEqual(self.ids_of(res), {"log-1", "log-2"})
        for item in res["items"]:
            self.assertEqual(item["type"], "log")
            self.assertGreaterEqual(item["ts"], 1797700000)
            self.assertLessEqual(item["ts"], 1797710000)
        self.assertLess(res["total"], unfiltered["total"])

        by_source = search(
            self.db, "日志", types=["log"], sources=["log-alt"], limit=100
        )
        self.assertEqual(self.ids_of(by_source), {"log-4"})
        self.assertEqual(by_source["total"], 1)

        all_logs = search(self.db, "日志", types=["log"], limit=1, offset=1)
        self.assertEqual(all_logs["total"], 4)
        self.assertEqual(len(all_logs["items"]), 1)
        self.assertTrue(all_logs["has_more"])
        self.assertEqual(all_logs["items"][0]["type"], "log")

    def test_12_empty_result(self):
        res = search(self.db, "zzzzqqqq")
        self.assertEqual(res["total"], 0)
        self.assertEqual(res["items"], [])
        self.assertFalse(res["has_more"])
        self.assertEqual(res["relaxed"], False)
        self.assertEqual(res["suggestions"], [])

        filtered = search(self.db, "存档", types=["no-such-type"])
        self.assertEqual(filtered["total"], 0)
        self.assertEqual(filtered["items"], [])
        self.assertFalse(filtered["has_more"])

        zero_limit = search(self.db, "zzzzqqqq", limit=0)
        self.assertEqual(zero_limit["total"], 0)
        self.assertEqual(zero_limit["items"], [])

    def test_17_over_limit_pagination(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = os.path.join(tmp.name, "pages.sqlite3")
        idx = SearchIndex(db)
        idx.upsert_many(
            [
                {
                    "id": f"pg-{i:03d}",
                    "type": "artifact",
                    "source": "pages",
                    "content": f"分页测试 命中 第{i}条",
                    "ts": 1797700000 + i,
                }
                for i in range(120)
            ]
        )
        idx.close()

        page1 = search(db, "分页", limit=50)
        self.assertEqual(page1["total"], 120)
        self.assertEqual(len(page1["items"]), 50)
        self.assertTrue(page1["has_more"])
        page2 = search(db, "分页", limit=50, offset=50)
        self.assertEqual(len(page2["items"]), 50)
        self.assertTrue(page2["has_more"])
        page3 = search(db, "分页", limit=50, offset=100)
        self.assertEqual(page3["total"], 120)
        self.assertEqual(len(page3["items"]), 20)
        self.assertFalse(page3["has_more"])
        ids = {i["id"] for i in page1["items"] + page2["items"] + page3["items"]}
        self.assertEqual(len(ids), 120)
        beyond = search(db, "分页", limit=50, offset=120)
        self.assertEqual(beyond["items"], [])
        self.assertFalse(beyond["has_more"])
        self.assertEqual(beyond["total"], 120)

    def test_snippet_window_rules(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = os.path.join(tmp.name, "snip.sqlite3")
        idx = SearchIndex(db)
        content = "开头内容" * 40 + "目标词" + "结尾内容" * 40
        idx.upsert(
            {"id": "long-1", "type": "artifact", "source": "s", "content": content, "ts": 1}
        )
        idx.close()
        res = search(db, "目标词")
        self.assertEqual(self.ids_of(res), {"long-1"})
        snippet = res["items"][0]["snippet"]
        self.assertLessEqual(len(snippet), 120)
        self.assertIn("[[目标词]]", snippet)
        self.assertEqual(snippet.index("[["), 20)

    def test_empty_query_and_bad_limits_raise_value_error(self):
        for bad in ("", "   ", "\t\n"):
            with self.assertRaises(ValueError):
                search(self.db, bad)
        with self.assertRaises(ValueError):
            search(self.db, "存档", limit=-1)
        with self.assertRaises(ValueError):
            search(self.db, "存档", offset=-1)


# ---------------------------------------------------------------------------
# T4 matching: spelling, synonyms, special chars, phrases
# ---------------------------------------------------------------------------
class MatchTest(_FixtureCase):
    def test_05_spelling_suggestions_and_correction(self):
        res = search(self.db, "sav", limit=100)
        self.assertIn("save", res["suggestions"])
        self.assertGreater(res["total"], 0)
        self.assertIsNone(res["corrected_from"])
        expected = {d["id"] for d in self.docs if "save" in tokenize(d["content"])}
        self.assertEqual(self.ids_of(res), expected)

        fixed = search(self.db, "savve", limit=100)
        self.assertEqual(fixed["corrected_from"], "savve")
        self.assertEqual(fixed["effective_query"], "save")
        self.assertGreater(fixed["total"], 0)
        self.assertIn("save", fixed["suggestions"])
        self.assertIn("m12", self.ids_of(fixed))
        self.assertEqual(self.ids_of(fixed), expected)

    def test_05b_cjk_whole_word_delete_suggestion(self):
        res = search(self.db, "存档档", limit=100)
        self.assertIn("存档", res["suggestions"])
        self.assertNotEqual(res["suggestions"][0], "存档档")

    def test_06_synonyms_expand_tokens(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = os.path.join(tmp.name, "syn.sqlite3")
        idx = SearchIndex(db)
        idx.upsert_many(
            [
                {"id": "s1", "type": "artifact", "source": "t", "content": "auto save completed", "ts": 1},
                {"id": "s2", "type": "artifact", "source": "t", "content": "document checksum verified", "ts": 2},
            ]
        )
        self.assertEqual(search(db, "存档")["total"], 0)

        idx.set_synonym("存档", "save")
        res = search(db, "存档")
        self.assertEqual(res["total"], 1)
        self.assertEqual(self.ids_of(res), {"s1"})
        self.assertIn("[[save]]", res["items"][0]["snippet"])
        # use_synonyms=False disables the expansion
        self.assertEqual(search(db, "存档", use_synonyms=False)["total"], 0)

        # English synonym keys/alts are case-insensitive.
        idx.set_synonym("File", "Document")
        res_en = search(db, "FILE")
        self.assertEqual(self.ids_of(res_en), {"s2"})
        self.assertEqual(res_en["total"], 1)

        # Multiple comma separated alternatives.
        idx.set_synonym("备份", "backup, save")
        self.assertEqual(self.ids_of(search(db, "备份")), {"s1"})
        idx.close()

    def test_16_special_characters_are_plain_text(self):
        total_docs = len(self.docs)
        query = '"()*: -+^ OR NEAR --'
        res = search(self.db, query, limit=100)
        self.assertEqual(res["total"], 0)
        self.assertEqual(res["items"], [])
        self.assertLess(res["total"], total_docs)

        injection_queries = [
            '存档" OR "1"=="1',
            "存档*",
            "存*",
            "NEAR(存档 日志)",
            "-存档",
            "+存档",
            "^存档",
            "存档 AND 日志",
            "(存档 OR 日志)",
            "存档:日志",
        ]
        for q in injection_queries:
            r = search(self.db, q, limit=100)
            self.assertLess(r["total"], total_docs, q)
            self.assertEqual(r["total"], len(r["items"]), q)

        star = search(self.db, "*", limit=100)
        self.assertEqual(star["total"], 0)
        self.assertEqual(star["items"], [])

    def test_quoted_phrase_vs_and(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = os.path.join(tmp.name, "phrase.sqlite3")
        idx = SearchIndex(db)
        idx.upsert_many(
            [
                {"id": "p1", "type": "artifact", "source": "t", "content": "save_data file", "ts": 1},
                {"id": "p2", "type": "artifact", "source": "t", "content": "please save the data now", "ts": 2},
                {"id": "p3", "type": "artifact", "source": "t", "content": "data save", "ts": 3},
                {"id": "p4", "type": "artifact", "source": "t", "content": "存档没有保存", "ts": 4},
                {"id": "p5", "type": "artifact", "source": "t", "content": "存 中间 档", "ts": 5},
            ]
        )
        idx.close()

        phrase = search(db, '"save data"')
        self.assertEqual(self.ids_of(phrase), {"p1"})
        self.assertEqual(phrase["relaxed"], False)

        plain = search(db, "save data")
        self.assertEqual(self.ids_of(plain), {"p1", "p2", "p3"})

        cjk = search(db, '"存档"')
        self.assertEqual(self.ids_of(cjk), {"p4"})
        self.assertNotIn("p5", self.ids_of(cjk))


# ---------------------------------------------------------------------------
# T5 health / corruption recovery
# ---------------------------------------------------------------------------
class HealthTest(_FixtureCase):
    def test_check_reports_ok(self):
        report = check(self.db)
        self.assertTrue(report["ok"])
        self.assertEqual(report["problems"], [])
        self.assertEqual(report["counts"]["docs"], report["counts"]["fts"])

    def test_13_corrupt_index_is_rebuilt(self):
        before = search(self.db, "存档", limit=100)
        conn = sqlite3.connect(self.db)
        conn.execute("DROP TABLE docs_fts")
        conn.commit()
        conn.close()

        with self.assertRaises(IndexCorruptError) as ctx:
            search(self.db, "存档")
        self.assertTrue(ctx.exception.problems)
        self.assertTrue(any("docs_fts" in p for p in ctx.exception.problems))

        report = check(self.db)
        self.assertFalse(report["ok"])
        self.assertTrue(report["problems"])
        self.assertEqual(report["counts"]["docs"], len(self.docs))
        self.assertEqual(report["counts"]["fts"], 0)

        outcome = ensure_healthy(self.db)
        self.assertTrue(outcome["rebuilt"])
        self.assertTrue(outcome["problems"])
        self.assertTrue(check(self.db)["ok"])

        after = search(self.db, "存档", limit=100)
        self.assertEqual(after["total"], before["total"])
        self.assertEqual(
            [i["id"] for i in after["items"]], [i["id"] for i in before["items"]]
        )
        self.assertEqual(
            [i["hash"] for i in after["items"]], [i["hash"] for i in before["items"]]
        )
        self.assertEqual(check(self.db)["counts"]["docs"], len(self.docs))

    def test_check_detects_meta_total_mismatch_then_heals(self):
        before = search(self.db, "存档", limit=100)
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE meta SET v='999' WHERE k='total'")
        conn.commit()
        conn.close()
        report = check(self.db)
        self.assertFalse(report["ok"])
        self.assertTrue(any("meta.total" in p for p in report["problems"]))
        outcome = ensure_healthy(self.db)
        self.assertTrue(outcome["rebuilt"])
        self.assertTrue(check(self.db)["ok"])
        self.assertEqual(search(self.db, "存档", limit=100)["total"], before["total"])

    def test_check_detects_fts_count_mismatch_then_heals(self):
        before = search(self.db, "存档", limit=100)
        conn = sqlite3.connect(self.db)
        conn.execute("DELETE FROM docs_fts WHERE id='m12'")
        conn.commit()
        conn.close()
        report = check(self.db)
        self.assertFalse(report["ok"])
        self.assertTrue(
            any("docs_fts count" in p for p in report["problems"]), report["problems"]
        )
        self.assertEqual(report["counts"]["fts"], len(self.docs) - 1)
        outcome = ensure_healthy(self.db)
        self.assertTrue(outcome["rebuilt"])
        self.assertTrue(check(self.db)["ok"])
        after = search(self.db, "存档", limit=100)
        self.assertEqual(after["total"], before["total"])
        self.assertEqual(self.ids_of(after), self.ids_of(before))

    def test_check_detects_hash_mismatch(self):
        conn = sqlite3.connect(self.db)
        # check() samples the first 10 docs ordered by id; art-10 is in it.
        conn.execute("UPDATE docs SET content='被篡改的内容' WHERE id='art-10'")
        conn.commit()
        conn.close()
        report = check(self.db)
        self.assertFalse(report["ok"])
        self.assertTrue(
            any("hash mismatch" in p and "art-10" in p for p in report["problems"]),
            report["problems"],
        )

    def test_check_missing_database(self):
        missing = os.path.join(self.tmp.name, "no-such.sqlite3")
        report = check(missing)
        self.assertFalse(report["ok"])
        self.assertTrue(report["problems"])
        self.assertEqual(report["counts"], {"docs": 0, "fts": 0, "vocab": 0})
        self.assertFalse(os.path.exists(missing))

    def test_rebuild_restores_vocab_without_touching_docs(self):
        conn = sqlite3.connect(self.db)
        conn.execute("DELETE FROM vocab")
        rows_before = conn.execute(
            "SELECT id, content, hash FROM docs ORDER BY id"
        ).fetchall()
        conn.commit()
        conn.close()
        outcome = rebuild(self.db)
        self.assertTrue(outcome["rebuilt"])
        self.assertEqual(outcome["docs"], len(self.docs))
        self.assertTrue(check(self.db)["ok"])
        conn = sqlite3.connect(self.db)
        try:
            rows_after = conn.execute(
                "SELECT id, content, hash FROM docs ORDER BY id"
            ).fetchall()
            vocab_count = conn.execute("SELECT COUNT(*) FROM vocab").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(rows_before, rows_after)
        self.assertGreater(vocab_count, 0)
        self.assertGreater(search(self.db, "存档")["total"], 0)

    def test_search_raises_on_missing_vocab_then_recovers(self):
        conn = sqlite3.connect(self.db)
        conn.execute("DROP TABLE vocab")
        conn.commit()
        conn.close()
        with self.assertRaises(IndexCorruptError) as ctx:
            search(self.db, "存档")
        self.assertTrue(any("vocab" in p for p in ctx.exception.problems))
        outcome = ensure_healthy(self.db)
        self.assertTrue(outcome["rebuilt"])
        self.assertTrue(check(self.db)["ok"])
        self.assertGreater(search(self.db, "存档")["total"], 0)


# ---------------------------------------------------------------------------
# T6 concurrency
# ---------------------------------------------------------------------------
class ConcurrencyTest(unittest.TestCase):
    def test_15_two_writers_one_reader(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = os.path.join(tmp.name, "conc.sqlite3")
        idx = SearchIndex(db)
        idx.upsert(
            {
                "id": "seed-1",
                "type": "log",
                "source": "seed",
                "content": "种子 文档 基线 初始",
                "ts": 1,
            }
        )
        writers = [SearchIndex(db), SearchIndex(db)]
        errors: list[str] = []
        stop = threading.Event()
        reader_totals: list[int] = []
        per_writer = 30

        def writer(handle: SearchIndex, prefix: str) -> None:
            try:
                for i in range(per_writer):
                    handle.upsert(
                        {
                            "id": f"{prefix}-{i:03d}",
                            "type": "log",
                            "source": "conc",
                            "content": f"并发写入 测试 {prefix} 第{i}条 日志",
                            "ts": 1797700000 + i,
                        }
                    )
            except Exception as exc:  # pragma: no cover - failure reporting
                errors.append(f"writer {prefix}: {exc!r}")

        def reader() -> None:
            try:
                while not stop.is_set():
                    res = search(db, "并发写入", limit=10)
                    reader_totals.append(res["total"])
                    time.sleep(0.001)
            except Exception as exc:  # pragma: no cover - failure reporting
                errors.append(f"reader: {exc!r}")

        reader_thread = threading.Thread(target=reader, name="search-reader")
        writer_threads = [
            threading.Thread(target=writer, args=(writers[0], "w1"), name="writer-1"),
            threading.Thread(target=writer, args=(writers[1], "w2"), name="writer-2"),
        ]
        reader_thread.start()
        for t in writer_threads:
            t.start()
        for t in writer_threads:
            t.join(timeout=30)
        stop.set()
        reader_thread.join(timeout=30)

        self.assertFalse(any(t.is_alive() for t in writer_threads))
        self.assertFalse(reader_thread.is_alive())
        self.assertEqual(errors, [])
        self.assertGreater(len(reader_totals), 0)

        res = search(db, "并发写入", limit=200)
        self.assertEqual(res["total"], 2 * per_writer)
        self.assertEqual(len(res["items"]), 2 * per_writer)
        expected = {f"w{w}-{i:03d}" for w in (1, 2) for i in range(per_writer)}
        self.assertEqual({i["id"] for i in res["items"]}, expected)

        report = check(db)
        self.assertTrue(report["ok"], report["problems"])
        self.assertEqual(report["counts"]["docs"], 1 + 2 * per_writer)
        self.assertEqual(report["counts"]["fts"], 1 + 2 * per_writer)
        conn = sqlite3.connect(db)
        try:
            total = conn.execute("SELECT v FROM meta WHERE k='total'").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(total, str(1 + 2 * per_writer))
        for w in writers:
            w.close()
        idx.close()


if __name__ == "__main__":
    unittest.main()
