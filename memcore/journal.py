"""Append-only WAL journal with hash chain and replay helpers."""
from __future__ import annotations

import json
import os

from .common import (
    GENESIS_PREV,
    JournalError,
    canonical_json,
    fsync_dir,
    sha256,
)


def _is_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def record_hash(txid: int, ts: int, prev: str, ops: list) -> str:
    return sha256(canonical_json({"txid": txid, "ts": ts, "prev": prev, "ops": ops}))


def make_record(txid: int, ts: int, prev: str, ops: list) -> dict:
    return {
        "txid": txid,
        "ts": ts,
        "prev": prev,
        "ops": ops,
        "hash": record_hash(txid, ts, prev, ops),
    }


def _ops_problem(ops) -> str | None:
    if not isinstance(ops, list) or not ops:
        return "ops invalid"
    for op in ops:
        if not isinstance(op, dict):
            return "op is not an object"
        if op.get("op") not in ("put", "del", "archive"):
            return f"unknown op {op.get('op')!r}"
        entry = op.get("entry")
        if not isinstance(entry, dict):
            return "op entry missing"
        if not isinstance(entry.get("id"), str) or not entry["id"]:
            return "op entry id invalid"
        if not isinstance(entry.get("content"), str):
            return "op entry content invalid"
    return None


def validate_record(record, expected_prev: str, last_txid: int) -> str | None:
    """Return None when valid, otherwise a short reason string."""
    if not isinstance(record, dict):
        return "record is not an object"
    for key in ("txid", "ts", "prev", "ops", "hash"):
        if key not in record:
            return f"missing {key}"
    if not _is_int(record["txid"]) or record["txid"] <= last_txid:
        return "txid not strictly increasing"
    if not _is_int(record["ts"]):
        return "bad ts"
    if not isinstance(record["prev"], str) or record["prev"] != expected_prev:
        return "prev mismatch (chain broken)"
    problem = _ops_problem(record["ops"])
    if problem:
        return problem
    expected_hash = record_hash(
        record["txid"], record["ts"], record["prev"], record["ops"]
    )
    if record.get("hash") != expected_hash:
        return "hash mismatch"
    return None


def scan_wal(path) -> dict:
    """Read wal.log and validate the hash chain.

    Validates lines from the beginning; stops at the first bad record and
    reports it. Returns records (valid prefix), bad info, notes and the byte
    offset just past the valid prefix.
    """
    path = str(path)
    result = {
        "exists": os.path.exists(path),
        "records": [],
        "bad": None,
        "notes": [],
        "valid_end": 0,
        "size": 0,
    }
    if not result["exists"]:
        return result
    with open(path, "rb") as fh:
        data = fh.read()
    result["size"] = len(data)
    pos = 0
    line_no = 0
    prev = GENESIS_PREV
    last_txid = 0
    while pos < len(data):
        nl = data.find(b"\n", pos)
        if nl == -1:
            raw = data[pos:]
            line_no += 1
            result["bad"] = {
                "line": line_no,
                "offset": pos,
                "reason": "truncated line (no newline)",
                "raw": raw,
                "txid": last_txid + 1,
            }
            break
        raw = data[pos:nl]
        line_no += 1
        next_pos = nl + 1
        rec = None
        try:
            text = raw.decode("utf-8")
            rec = json.loads(text)
            reason = validate_record(rec, prev, last_txid)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            reason = f"invalid json: {exc}"
        if reason:
            hint = last_txid + 1
            if isinstance(rec, dict) and _is_int(rec.get("txid")):
                hint = rec["txid"]
            result["bad"] = {
                "line": line_no,
                "offset": pos,
                "reason": reason,
                "raw": raw,
                "txid": hint,
            }
            break
        result["records"].append(rec)
        result["valid_end"] = next_pos
        prev = rec["hash"]
        last_txid = rec["txid"]
        pos = next_pos
    if result["bad"] is not None:
        result["notes"].append(f"wal truncated at txid={result['bad']['txid']}")
    return result


class Journal:
    """Append-only WAL file wrapper."""

    def __init__(self, path, load: bool = True):
        self.path = str(path)
        self.records: list[dict] = []
        self.notes: list[str] = []
        self.bad: dict | None = None
        self.valid_end = 0
        self.size = 0
        if load:
            self.load()

    def load(self):
        res = scan_wal(self.path)
        self.records = res["records"]
        self.notes = res["notes"]
        self.bad = res["bad"]
        self.valid_end = res["valid_end"]
        self.size = res["size"]
        return self

    @property
    def last_txid(self) -> int:
        return self.records[-1]["txid"] if self.records else 0

    @property
    def last_hash(self) -> str:
        return self.records[-1]["hash"] if self.records else GENESIS_PREV

    def append(self, record: dict) -> int:
        """Append one committed record, flush and fsync. Returns bytes written."""
        line = (canonical_json(record) + "\n").encode("utf-8")
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            view = memoryview(line)
            while view:
                n = os.write(fd, view)
                if n <= 0:
                    raise OSError("short write to wal")
                view = view[n:]
            os.fsync(fd)
        finally:
            os.close(fd)
        self.records.append(record)
        self.valid_end += len(line)
        if self.size < self.valid_end:
            self.size = self.valid_end
        return len(line)

    def truncate_tail(self, offset: int | None = None) -> bool:
        """Drop everything after the valid prefix (or the given offset)."""
        target = self.valid_end if offset is None else int(offset)
        if self.bad is None and target >= self.size:
            return False
        fd = os.open(self.path, os.O_RDWR)
        try:
            os.ftruncate(fd, target)
            os.fsync(fd)
        finally:
            os.close(fd)
        fsync_dir(os.path.dirname(os.path.abspath(self.path)))
        self.bad = None
        self.size = target
        self.valid_end = target
        return True


def truncate_file(path, size: int):
    """Best-effort durable truncation of a file to size bytes."""
    fd = os.open(str(path), os.O_RDWR)
    try:
        os.ftruncate(fd, int(size))
        os.fsync(fd)
    finally:
        os.close(fd)
    fsync_dir(os.path.dirname(os.path.abspath(str(path))))


__all__ = [
    "Journal",
    "JournalError",
    "make_record",
    "record_hash",
    "scan_wal",
    "truncate_file",
    "validate_record",
]
