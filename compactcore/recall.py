"""Recall index over folded events, backed by S1's searchcore with corruption rebuild."""
from __future__ import annotations

import json
import os
import sqlite3
import threading

from .archive import canonical, sha256_text, normalize_folded
from searchcore.index import IndexCorruptError, SearchIndex, ensure_healthy
from searchcore.query import search as sc_search

_INDEX_FILES = ("recall.sqlite3", "recall.sqlite3-wal", "recall.sqlite3-shm")


class RecallIndex:
    def __init__(self, root: str):
        self.root = os.path.abspath(root)
        os.makedirs(self.root, exist_ok=True)
        self.index_path = os.path.join(self.root, "recall.sqlite3")
        self.docs_path = os.path.join(self.root, "recall_docs.jsonl")
        self._lock = threading.RLock()

    # ---- persistence helpers -------------------------------------------
    def _load_docs(self) -> list[dict]:
        docs = []
        if not os.path.exists(self.docs_path):
            return docs
        seen = set()
        with open(self.docs_path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if d.get("id") in seen:
                    continue
                seen.add(d["id"])
                docs.append(d)
        return docs

    def _write_docs(self, docs: list[dict]) -> None:
        tmp = self.docs_path + ".tmp.%d" % os.getpid()
        with open(tmp, "w", encoding="utf-8") as fh:
            for d in docs:
                fh.write(canonical(d) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.docs_path)

    def _prepare(self, doc: dict) -> dict:
        if not isinstance(doc, dict) or not doc.get("id"):
            raise ValueError("doc with id is required")
        content = doc.get("content", "")
        if not isinstance(content, str):
            content = str(content)
        prepared = {
            "id": str(doc["id"]),
            "type": doc.get("type", "fold_archive"),
            "source": doc.get("source", ""),
            "content": content,
            "hash": doc.get("hash") or sha256_text(content),
            "ts": int(doc.get("ts", 0) or 0),
            "meta": doc.get("meta", {}),
        }
        return prepared

    def _upsert_index(self, docs: list[dict]) -> None:
        with SearchIndex(self.index_path) as idx:
            idx.upsert_many(docs)

    def add(self, doc: dict) -> dict:
        with self._lock:
            prepared = self._prepare(doc)
            docs = self._load_docs()
            docs = [d for d in docs if d["id"] != prepared["id"]] + [prepared]
            self._write_docs(docs)
            self._upsert_index([prepared])
            return prepared

    def add_folded(self, folded, ref: str, ts: int = 0) -> int:
        """Index every event of a folded payload under a fold reference."""
        body = normalize_folded(folded)
        count = 0
        for ev in body.get("events", []):
            seq = ev.get("seq")
            doc = {
                "id": "%s:%s" % (ref, seq),
                "type": "fold_archive",
                "source": ref,
                "content": ev.get("content") or "",
                "hash": sha256_text(ev.get("content") or ""),
                "ts": ev.get("ts", ts) or ts,
                "meta": {"seq": seq, "role": ev.get("role"), "kind": ev.get("kind"),
                         "fold_ref": ref},
            }
            self.add(doc)
            count += 1
        if count == 0:
            self.add({"id": ref, "type": "fold_archive", "source": ref,
                      "content": "folded payload ref=%s" % ref, "ts": ts})
            count = 1
        return count

    # ---- index maintenance ------------------------------------------------
    def rebuild(self) -> dict:
        """Rebuild the recall index from the durable docs log."""
        with self._lock:
            docs = self._load_docs()
            for name in _INDEX_FILES:
                p = os.path.join(self.root, name)
                if os.path.exists(p):
                    try:
                        os.unlink(p)
                    except OSError:
                        pass
            if docs:
                self._upsert_index(docs)
            return {"rebuilt": True, "docs": len(docs)}

    def health(self) -> dict:
        with self._lock:
            return ensure_healthy(self.index_path)

    def search(self, q: str, **kwargs) -> dict:
        with self._lock:
            if not os.path.exists(self.index_path):
                docs = self._load_docs()
                if docs:
                    self._upsert_index(docs)
            rebuilt = False
            try:
                result = sc_search(self.index_path, q, **kwargs)
            except (IndexCorruptError, sqlite3.DatabaseError):
                self.rebuild()
                rebuilt = True
                result = sc_search(self.index_path, q, **kwargs)
            if rebuilt:
                result["rebuilt"] = True
            if result.get("total", 0) == 0:
                result["message"] = "无此内容"
            return result
