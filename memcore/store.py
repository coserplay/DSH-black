"""MemoryStore: WAL-backed durable memory with locking and capacity archiving."""
from __future__ import annotations

import copy
import fcntl
import json
import os
import time
from pathlib import Path

from .common import (
    GENESIS_PREV,
    SCHEMA_VERSION,
    StoreCorruptError,
    StoreLockedError,
    apply_ops,
    atomic_write,
    canonical_json,
    fsync_dir,
    normalize_entry,
    sha256,
    validate_state_obj,
)
from .journal import Journal, make_record, truncate_file


class MemoryStore:
    """Durable memory store rooted at <root>."""

    def __init__(
        self,
        root,
        mirror_dir=None,
        snapshot_every: int = 10,
        max_entries: int = 10000,
    ):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        for sub in ("snapshots", "replicas/r0", "replicas/r1", "replicas/r2", "quarantine"):
            (self.root / sub).mkdir(parents=True, exist_ok=True)
        self.mirror_dir = Path(mirror_dir) if mirror_dir is not None else None
        self.snapshot_every = int(snapshot_every) if snapshot_every else 0
        self.max_entries = int(max_entries) if max_entries is not None else 10000
        self.notes: list[str] = []
        self.warnings: list[str] = []
        self._entries: dict[str, dict] = {}
        self._order: dict[str, int] = {}
        self._txid = 0
        self._last_hash = GENESIS_PREV
        self._readonly = False
        self._lock_fd = None
        self._closed = False
        self._submissions = 0
        self._last_receipt = None
        self._journal = Journal(self.root / "wal.log", load=False)
        self._acquire_lock()
        self._load()

    # ------------------------------------------------------------------ setup
    def _acquire_lock(self):
        lock_path = self.root / "lock"
        fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            self._readonly = True
        else:
            self._lock_fd = fd

    def _load(self):
        state_path = self.root / "state.json"
        self._journal.load()
        for note in self._journal.notes:
            if note not in self.notes:
                self.notes.append(note)
        for rec in self._journal.records:
            for op in rec["ops"]:
                self._order[op["entry"]["id"]] = rec["txid"]

        state_exists = state_path.exists()
        if state_exists:
            try:
                raw = state_path.read_bytes()
                state = json.loads(raw.decode("utf-8"))
            except Exception as exc:  # noqa: BLE001
                raise StoreCorruptError(f"state.json unreadable: {exc}") from exc
            problems = validate_state_obj(state)
            if problems:
                raise StoreCorruptError(
                    "state.json invalid: " + "; ".join(problems[:5])
                )
            entries = copy.deepcopy(state["entries"])
            txid = state["txid"]
        else:
            entries = {}
            txid = 0

        replayed = 0
        for rec in self._journal.records:
            if rec["txid"] > txid:
                apply_ops(entries, rec["ops"])
                txid = rec["txid"]
                replayed += 1
        self._entries = entries
        self._txid = txid
        self._last_hash = self._journal.last_hash

        if not self._readonly:
            if self._journal.bad is not None:
                self._journal.truncate_tail()
                self._last_hash = self._journal.last_hash
            if (not state_exists) or replayed > 0:
                self._write_state()

    # -------------------------------------------------------------- properties
    @property
    def readonly(self) -> bool:
        return self._readonly

    @property
    def txid(self) -> int:
        return self._txid

    def _ensure_writable(self, action: str):
        if self._readonly:
            raise StoreLockedError(
                f"{action} denied: store {self.root} is locked by another writer"
            )
        if self._closed:
            raise StoreLockedError(f"{action} denied: store is closed")

    # ------------------------------------------------------------------ state
    def _state_dict(self) -> dict:
        return {
            "schema_version": SCHEMA_VERSION,
            "txid": self._txid,
            "entries": copy.deepcopy(self._entries),
        }

    def _write_state(self, state: dict | None = None):
        if state is None:
            state = self._state_dict()
        problems = validate_state_obj(state)
        if problems:
            raise StoreCorruptError("refusing to write invalid state: " + "; ".join(problems[:5]))
        data = (canonical_json(state) + "\n").encode("utf-8")
        atomic_write(self.root / "state.json", data)

    # ----------------------------------------------------------------- commit
    def _commit(self, ops: list[dict], receipt_id: str, receipt_sha: str, kind: str) -> dict:
        self._ensure_writable(kind)
        wal_path = self.root / "wal.log"
        txid = self._txid + 1
        ts = int(time.time())
        rec = make_record(txid, ts, self._last_hash, ops)
        before = wal_path.stat().st_size if wal_path.exists() else 0
        try:
            self._journal.append(rec)
        except BaseException:
            # Nothing is committed before fsync; remove any partial tail.
            try:
                if wal_path.exists():
                    truncate_file(wal_path, before)
                self._journal.valid_end = before
                self._journal.size = before
                self._journal.bad = None
            except OSError:
                pass
            raise

        # WAL record is fsynced: the transaction is committed from here on.
        new_entries = copy.deepcopy(self._entries)
        apply_ops(new_entries, ops)
        self._entries = new_entries
        self._txid = txid
        self._last_hash = rec["hash"]
        for op in ops:
            self._order[op["entry"]["id"]] = txid
        self._write_state()
        self._submissions += 1
        receipt = {
            "txid": txid,
            "hash": rec["hash"],
            "id": receipt_id,
            "sha256": receipt_sha,
        }
        self._last_receipt = receipt
        if self.snapshot_every and self._submissions % self.snapshot_every == 0:
            try:
                self.snapshot()
            except Exception as exc:  # noqa: BLE001 - snapshot must not lose a commit
                self.warnings.append(f"auto snapshot failed: {exc}")
        return receipt

    # ------------------------------------------------------------- public API
    def put(self, entry: dict) -> dict:
        self._ensure_writable("put")
        eid = entry.get("id") if isinstance(entry, dict) else None
        prev = self._entries.get(eid) if isinstance(eid, str) else None
        norm = normalize_entry(entry, prev=prev, now=int(time.time()))
        receipt = self._commit(
            [{"op": "put", "entry": norm}], norm["id"], norm["sha256"], "put"
        )
        self._enforce_capacity()
        return receipt

    def delete(self, entry_id: str) -> dict:
        self._ensure_writable("delete")
        if entry_id not in self._entries:
            raise KeyError(entry_id)
        cur = self._entries[entry_id]
        tomb = copy.deepcopy(cur)
        tomb["rev"] = cur.get("rev", 1) + 1
        tomb["deleted"] = True
        sha = tomb.get("sha256") or sha256(tomb.get("content", ""))
        return self._commit([{"op": "del", "entry": tomb}], entry_id, sha, "delete")

    def get(self, entry_id: str):
        entry = self._entries.get(entry_id)
        if entry is None or entry.get("deleted"):
            return None
        return copy.deepcopy(entry)

    def list(self, include_deleted: bool = False, type: str | None = None):
        out = []
        for entry in self._entries.values():
            if not include_deleted and entry.get("deleted"):
                continue
            if type is not None and entry.get("type") != type:
                continue
            out.append(copy.deepcopy(entry))
        out.sort(
            key=lambda e: (self._order.get(e["id"], 0), e.get("ts", 0), e["id"])
        )
        return out

    def receipt(self, txid: int | None = None):
        if txid is None:
            return copy.deepcopy(self._last_receipt)
        for rec in self._journal.records:
            if rec["txid"] == txid:
                for op in reversed(rec["ops"]):
                    entry = op["entry"]
                    return {
                        "txid": rec["txid"],
                        "hash": rec["hash"],
                        "id": entry["id"],
                        "sha256": entry.get("sha256", ""),
                    }
        return None

    def verify(self) -> dict:
        from .health import verify

        return verify(self.root)

    def snapshot(self) -> dict:
        self._ensure_writable("snapshot")
        from . import snapshot as snapshot_mod

        state = self._state_dict()
        data = (canonical_json(state) + "\n").encode("utf-8")
        return snapshot_mod.write_snapshot(
            self.root,
            data,
            state,
            created_at=int(time.time()),
            mirror_dir=self.mirror_dir,
            warnings=self.warnings,
        )

    def export_jsonl(self, path) -> dict:
        from .export import write_export

        return write_export(path, self.list(), self._txid)

    @staticmethod
    def import_jsonl(
        root,
        path,
        mode: str = "merge",
        mirror_dir=None,
        snapshot_every: int = 10,
        max_entries: int = 10000,
    ) -> dict:
        from .export import import_jsonl as _import_jsonl

        return _import_jsonl(
            root,
            path,
            mode=mode,
            mirror_dir=mirror_dir,
            snapshot_every=snapshot_every,
            max_entries=max_entries,
        )

    # -------------------------------------------------------------- capacity
    def _order_key(self, entry: dict):
        return (
            self._order.get(entry["id"], 0),
            entry.get("ts", 0),
            entry["id"],
        )

    def _enforce_capacity(self) -> list[str]:
        archived_ids: list[str] = []
        if self._readonly or self.max_entries <= 0:
            return archived_ids
        while True:
            active = [
                e
                for e in self._entries.values()
                if not e.get("deleted")
                and e.get("type") != "archive"
                and not e.get("archived")
            ]
            if len(active) <= self.max_entries:
                break
            candidates = [e for e in active if e.get("type") != "core"]
            if not candidates:
                break
            candidates.sort(key=self._order_key)
            victim = copy.deepcopy(candidates[0])
            victim["type"] = "archive"
            victim["archived"] = True
            victim["rev"] = victim.get("rev", 1) + 1
            self._commit(
                [{"op": "archive", "entry": victim}],
                victim["id"],
                victim["sha256"],
                "archive",
            )
            archived_ids.append(victim["id"])
        return archived_ids

    # ------------------------------------------------------------------ close
    def close(self):
        if self._lock_fd is not None:
            try:
                fcntl.flock(self._lock_fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(self._lock_fd)
            except OSError:
                pass
            self._lock_fd = None
        self._closed = True

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()


__all__ = ["MemoryStore"]
