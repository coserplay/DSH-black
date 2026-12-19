"""SQLite/FTS5 index for searchcore (S1 / T2 / T5 / T6).

Public API:
    SearchIndex(path)         open (creating if needed) an index
    .upsert(doc)              insert or replace one doc, update FTS/vocab/meta
    .upsert_many(docs)        batch upsert inside one transaction
    .delete(doc_id)           remove a doc, update FTS/vocab/meta
    .set_synonym(term, alts)  set synonym alternatives (comma separated)
    check(path)               health report
    rebuild(path)             rebuild docs_fts + vocab from docs (keeps docs)
    ensure_healthy(path)      check, rebuild on problems
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
from collections import Counter
from pathlib import Path
from typing import Any, Iterable, Mapping

from .tokenizer import normalize, tokenize

__all__ = [
    "SearchIndex",
    "IndexCorruptError",
    "check",
    "rebuild",
    "ensure_healthy",
    "connect",
    "sha256_text",
    "SCHEMA_VERSION",
]

SCHEMA_VERSION = "1"

_SCHEMA_SQL = [
    "CREATE TABLE IF NOT EXISTS docs("
    "id TEXT PRIMARY KEY, type TEXT, source TEXT, content TEXT, hash TEXT, "
    "ts INTEGER, meta TEXT)",
    "CREATE TABLE IF NOT EXISTS vocab(token TEXT PRIMARY KEY, df INTEGER)",
    "CREATE TABLE IF NOT EXISTS synonyms(term TEXT PRIMARY KEY, alts TEXT)",
    "CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)",
    "CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5("
    "tokens, id UNINDEXED, type UNINDEXED, tokenize='unicode61')",
]

_WRITE_LOCKS: dict[str, threading.RLock] = {}
_WRITE_LOCKS_GUARD = threading.Lock()


class IndexCorruptError(Exception):
    """Raised when the on-disk index is missing, unreadable or inconsistent."""

    def __init__(self, problems: Iterable[str] | str):
        if isinstance(problems, str):
            problems = [problems]
        self.problems = [str(p) for p in problems]
        super().__init__("index corrupt: " + "; ".join(self.problems))


def _lock_for(path) -> threading.RLock:
    key = os.path.abspath(str(path))
    with _WRITE_LOCKS_GUARD:
        lock = _WRITE_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _WRITE_LOCKS[key] = lock
        return lock


def sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def connect(path, *, wal: bool = True) -> sqlite3.Connection:
    """Open a connection with busy_timeout=5000 and WAL where needed."""
    conn = sqlite3.connect(str(path), timeout=5.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    if wal:
        # journal_mode is persistent in the database file; only switch when
        # the file is not already in WAL mode (avoids lock churn on readers).
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
        if str(mode).lower() != "wal":
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def _prepare_doc(doc: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(doc, Mapping):
        raise ValueError("doc must be a mapping")
    doc_id = doc.get("id")
    if doc_id is None or str(doc_id) == "":
        raise ValueError("doc.id is required")
    content = doc.get("content", "")
    if content is None:
        content = ""
    if not isinstance(content, str):
        content = str(content)
    doc_type = doc.get("type", "") or ""
    source = doc.get("source", "") or ""
    ts = doc.get("ts", 0)
    try:
        ts = int(ts)
    except (TypeError, ValueError):
        ts = 0
    digest = doc.get("hash")
    if not digest:
        digest = sha256_text(content)
    meta = doc.get("meta", {})
    if isinstance(meta, str):
        meta_s = meta
    else:
        meta_s = json.dumps(meta if meta is not None else {}, ensure_ascii=False, sort_keys=True)
    return {
        "id": str(doc_id),
        "type": str(doc_type),
        "source": str(source),
        "content": content,
        "hash": str(digest),
        "ts": ts,
        "meta": meta_s,
    }


def _vocab_apply(conn: sqlite3.Connection, old_tokens: list[str], new_tokens: list[str]) -> None:
    old_set = set(old_tokens)
    new_set = set(new_tokens)
    for tok in old_set - new_set:
        conn.execute("UPDATE vocab SET df = df - 1 WHERE token = ?", (tok,))
        conn.execute("DELETE FROM vocab WHERE token = ? AND df <= 0", (tok,))
    for tok in new_set - old_set:
        conn.execute(
            "INSERT INTO vocab(token, df) VALUES(?, 1) "
            "ON CONFLICT(token) DO UPDATE SET df = df + 1",
            (tok,),
        )


def _set_total(conn: sqlite3.Connection) -> int:
    n = int(conn.execute("SELECT COUNT(*) FROM docs").fetchone()[0])
    conn.execute(
        "INSERT INTO meta(k, v) VALUES('total', ?) "
        "ON CONFLICT(k) DO UPDATE SET v = excluded.v",
        (str(n),),
    )
    return n


def _upsert_row(conn: sqlite3.Connection, d: Mapping[str, Any]) -> None:
    row = conn.execute("SELECT content FROM docs WHERE id = ?", (d["id"],)).fetchone()
    old_tokens = tokenize(row["content"] or "") if row is not None else []
    new_tokens = tokenize(d["content"])
    conn.execute("DELETE FROM docs_fts WHERE id = ?", (d["id"],))
    conn.execute(
        "INSERT INTO docs_fts(tokens, id, type) VALUES(?, ?, ?)",
        (" ".join(new_tokens), d["id"], d["type"]),
    )
    conn.execute(
        "INSERT OR REPLACE INTO docs(id, type, source, content, hash, ts, meta) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (d["id"], d["type"], d["source"], d["content"], d["hash"], d["ts"], d["meta"]),
    )
    _vocab_apply(conn, old_tokens, new_tokens)


def _table_names(conn: sqlite3.Connection) -> set[str]:
    return {
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    }


class SearchIndex:
    """Handle to a searchcore index database.

    Connections are short-lived per operation so the same handle is safe to
    share between threads; writes are additionally serialized per path.
    """

    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._closed = False
        with _lock_for(self.path):
            conn = connect(self.path, wal=True)
            try:
                tables = _table_names(conn)
                if "docs" not in tables:
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        for sql in _SCHEMA_SQL:
                            conn.execute(sql)
                        conn.execute(
                            "INSERT OR IGNORE INTO meta(k, v) VALUES('schema_version', ?)",
                            (SCHEMA_VERSION,),
                        )
                        conn.execute("INSERT OR IGNORE INTO meta(k, v) VALUES('total', '0')")
                        conn.execute("COMMIT")
                    except BaseException:
                        if conn.in_transaction:
                            conn.execute("ROLLBACK")
                        raise
                else:
                    problems = []
                    if "docs_fts" not in tables:
                        problems.append("missing table: docs_fts")
                    if "meta" not in tables:
                        problems.append("missing table: meta")
                    if problems:
                        raise IndexCorruptError(problems)
                    if "vocab" not in tables:
                        conn.execute(
                            "CREATE TABLE IF NOT EXISTS vocab(token TEXT PRIMARY KEY, df INTEGER)"
                        )
                    if "synonyms" not in tables:
                        conn.execute(
                            "CREATE TABLE IF NOT EXISTS synonyms(term TEXT PRIMARY KEY, alts TEXT)"
                        )
                    conn.execute(
                        "INSERT OR IGNORE INTO meta(k, v) VALUES('schema_version', ?)",
                        (SCHEMA_VERSION,),
                    )
            finally:
                conn.close()

    # -- lifecycle ---------------------------------------------------------
    def close(self) -> None:
        self._closed = True

    def __enter__(self) -> "SearchIndex":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    # -- writes ------------------------------------------------------------
    def upsert(self, doc: Mapping[str, Any]) -> None:
        d = _prepare_doc(doc)
        with _lock_for(self.path):
            conn = connect(self.path)
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    _upsert_row(conn, d)
                    _set_total(conn)
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()

    def upsert_many(self, docs: Iterable[Mapping[str, Any]]) -> int:
        prepared = [_prepare_doc(d) for d in docs]
        if not prepared:
            return 0
        with _lock_for(self.path):
            conn = connect(self.path)
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    for d in prepared:
                        _upsert_row(conn, d)
                    _set_total(conn)
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()
        return len(prepared)

    # Alias kept for readability in callers.
    index_docs = upsert_many

    def delete(self, doc_id) -> bool:
        doc_id = str(doc_id)
        with _lock_for(self.path):
            conn = connect(self.path)
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    row = conn.execute(
                        "SELECT content FROM docs WHERE id = ?", (doc_id,)
                    ).fetchone()
                    if row is None:
                        conn.execute("COMMIT")
                        return False
                    old_tokens = tokenize(row["content"] or "")
                    _vocab_apply(conn, old_tokens, [])
                    conn.execute("DELETE FROM docs_fts WHERE id = ?", (doc_id,))
                    conn.execute("DELETE FROM docs WHERE id = ?", (doc_id,))
                    _set_total(conn)
                    conn.execute("COMMIT")
                    return True
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()

    def set_synonym(self, term: str, alts) -> None:
        term_n = normalize(term)
        if not term_n:
            raise ValueError("synonym term is required")
        if isinstance(alts, str):
            parts = alts.split(",")
        else:
            parts = list(alts)
        cleaned: list[str] = []
        for alt in parts:
            alt_n = normalize(alt)
            if alt_n and alt_n not in cleaned:
                cleaned.append(alt_n)
        with _lock_for(self.path):
            conn = connect(self.path)
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute(
                        "INSERT OR REPLACE INTO synonyms(term, alts) VALUES(?, ?)",
                        (term_n, ",".join(cleaned)),
                    )
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()

    def remove_synonym(self, term: str) -> bool:
        term_n = normalize(term)
        with _lock_for(self.path):
            conn = connect(self.path)
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    cur = conn.execute("DELETE FROM synonyms WHERE term = ?", (term_n,))
                    conn.execute("COMMIT")
                    return cur.rowcount > 0
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()

    # -- health ------------------------------------------------------------
    def check(self) -> dict[str, Any]:
        return check(self.path)

    def rebuild(self) -> dict[str, Any]:
        return rebuild(self.path)

    def ensure_healthy(self) -> dict[str, Any]:
        return ensure_healthy(self.path)


def check(index_path) -> dict[str, Any]:
    """Health report: {"ok", "problems", "counts"}."""
    path = Path(index_path)
    problems: list[str] = []
    counts = {"docs": 0, "fts": 0, "vocab": 0}
    if not path.exists():
        return {"ok": False, "problems": [f"database missing: {path}"], "counts": counts}

    try:
        conn = sqlite3.connect(str(path), timeout=5.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
    except sqlite3.DatabaseError as exc:
        return {"ok": False, "problems": [f"cannot open database: {exc}"], "counts": counts}

    try:
        try:
            rows = [r[0] for r in conn.execute("PRAGMA integrity_check").fetchall()]
            if rows != ["ok"]:
                detail = "; ".join(str(x) for x in rows[:5]) if rows else "no result"
                problems.append(f"integrity_check failed: {detail}")
        except sqlite3.DatabaseError as exc:
            problems.append(f"integrity_check failed: {exc}")

        try:
            tables = _table_names(conn)
        except sqlite3.DatabaseError as exc:
            tables = set()
            problems.append(f"sqlite_master unreadable: {exc}")

        for tbl in ("docs", "docs_fts", "vocab", "synonyms", "meta"):
            if tbl not in tables:
                problems.append(f"missing table: {tbl}")

        def _count(tbl: str) -> int:
            if tbl not in tables:
                return 0
            try:
                return int(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
            except sqlite3.DatabaseError as exc:
                problems.append(f"{tbl} unreadable: {exc}")
                return 0

        counts["docs"] = _count("docs")
        counts["fts"] = _count("docs_fts")
        counts["vocab"] = _count("vocab")

        meta: dict[str, str] = {}
        if "meta" in tables:
            try:
                meta = {
                    str(r["k"]): (None if r["v"] is None else str(r["v"]))
                    for r in conn.execute("SELECT k, v FROM meta").fetchall()
                }
            except sqlite3.DatabaseError as exc:
                problems.append(f"meta unreadable: {exc}")

        if meta.get("schema_version") != SCHEMA_VERSION:
            problems.append(
                f"meta.schema_version is {meta.get('schema_version')!r}, expected {SCHEMA_VERSION!r}"
            )
        if "docs" in tables and meta.get("total") != str(counts["docs"]):
            problems.append(
                f"meta.total={meta.get('total')!r} != docs count {counts['docs']}"
            )
        if (
            "docs" in tables
            and "docs_fts" in tables
            and counts["fts"] != counts["docs"]
        ):
            problems.append(
                f"docs_fts count {counts['fts']} != docs count {counts['docs']}"
            )
        if "docs" in tables:
            try:
                sample = conn.execute(
                    "SELECT id, content, hash FROM docs ORDER BY id LIMIT 10"
                ).fetchall()
                for r in sample:
                    actual = sha256_text(r["content"] or "")
                    if r["hash"] != actual:
                        problems.append(f"hash mismatch for doc {r['id']}")
            except sqlite3.DatabaseError as exc:
                problems.append(f"docs unreadable: {exc}")
    finally:
        conn.close()

    return {"ok": not problems, "problems": problems, "counts": counts}


def rebuild(index_path) -> dict[str, Any]:
    """Rebuild docs_fts + vocab from docs content; docs rows are untouched."""
    path = Path(index_path)
    if not path.exists():
        raise IndexCorruptError([f"database missing: {path}"])
    with _lock_for(path):
        conn = connect(path)
        try:
            tables = _table_names(conn)
            if "docs" not in tables:
                raise IndexCorruptError(["missing table: docs"])

            conn.execute("CREATE TABLE IF NOT EXISTS vocab(token TEXT PRIMARY KEY, df INTEGER)")
            conn.execute("CREATE TABLE IF NOT EXISTS synonyms(term TEXT PRIMARY KEY, alts TEXT)")
            conn.execute("CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT)")

            try:
                rows = conn.execute(
                    "SELECT id, type, content FROM docs ORDER BY id"
                ).fetchall()
            except sqlite3.DatabaseError as exc:
                raise IndexCorruptError([f"docs unreadable: {exc}"]) from exc

            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute("DROP TABLE IF EXISTS docs_fts")
                conn.execute(
                    "CREATE VIRTUAL TABLE docs_fts USING fts5("
                    "tokens, id UNINDEXED, type UNINDEXED, tokenize='unicode61')"
                )
                conn.execute("DELETE FROM vocab")
                vocab_counts: Counter[str] = Counter()
                for row in rows:
                    toks = tokenize(row["content"] or "")
                    conn.execute(
                        "INSERT INTO docs_fts(tokens, id, type) VALUES(?, ?, ?)",
                        (" ".join(toks), row["id"], row["type"] or ""),
                    )
                    vocab_counts.update(set(toks))
                if vocab_counts:
                    conn.executemany(
                        "INSERT INTO vocab(token, df) VALUES(?, ?)",
                        list(vocab_counts.items()),
                    )
                conn.execute(
                    "INSERT INTO meta(k, v) VALUES('schema_version', ?) "
                    "ON CONFLICT(k) DO UPDATE SET v = excluded.v",
                    (SCHEMA_VERSION,),
                )
                conn.execute(
                    "INSERT INTO meta(k, v) VALUES('total', ?) "
                    "ON CONFLICT(k) DO UPDATE SET v = excluded.v",
                    (str(len(rows)),),
                )
                conn.execute("COMMIT")
            except BaseException:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()
    return {"rebuilt": True, "docs": len(rows), "problems": []}


def ensure_healthy(index_path) -> dict[str, Any]:
    """Run check(); if it fails, rebuild the derived FTS/vocab tables."""
    report = check(index_path)
    if report["ok"]:
        return {"rebuilt": False, "problems": []}
    problems = list(report["problems"])
    try:
        rebuild(index_path)
    except IndexCorruptError as exc:
        problems.extend(exc.problems)
        return {"rebuilt": False, "problems": problems}
    return {"rebuilt": True, "problems": problems}
