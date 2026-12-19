"""Shared helpers for memcore (canonical JSON, hashing, atomic writes)."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile

SCHEMA_VERSION = 1
ENTRY_TYPES = ("core", "rule", "index", "memory", "archive", "config")
GENESIS_PREV = "0" * 64


class MemCoreError(Exception):
    """Base exception for memcore."""


class StoreLockedError(MemCoreError):
    """Raised when a write is attempted on a read-only (locked) store."""


class StoreCorruptError(MemCoreError):
    """Raised when state.json cannot be loaded."""


class JournalError(MemCoreError):
    """Raised for invalid journal operations."""


class ExportFormatError(MemCoreError, ValueError):
    """Raised when an export file fails header/body validation."""


def canonical_json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256(data) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    if isinstance(data, memoryview):
        data = data.tobytes()
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError("sha256 expects str or bytes")
    return hashlib.sha256(bytes(data)).hexdigest()


def fsync_dir(path):
    fd = os.open(str(path), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_write(path, data, mode=0o600):
    """Write data to a temp file in the same directory, fsync, rename, fsync dir.

    A failure at any point before os.replace leaves the target untouched and
    removes the temporary file.
    """
    path = str(path)
    if isinstance(data, str):
        data = data.encode("utf-8")
    directory = os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", suffix=".part", dir=directory)
    try:
        try:
            os.fchmod(fd, mode)
            f = os.fdopen(fd, "wb")
        except BaseException:
            os.close(fd)
            raise
        with f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        tmp = None
        fsync_dir(directory)
        return path
    except BaseException:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        raise


def entry_problems(entry, key=None) -> list[str]:
    """Return a list of schema/integrity problems for one entry."""
    problems: list[str] = []
    if not isinstance(entry, dict):
        return ["entry is not an object"]
    if key is not None and entry.get("id") != key:
        problems.append(f"entry id mismatch (key={key!r})")
    eid = entry.get("id")
    if not isinstance(eid, str) or not eid:
        problems.append("bad id")
    if entry.get("type") not in ENTRY_TYPES:
        problems.append(f"bad type {entry.get('type')!r}")
    content = entry.get("content")
    if not isinstance(content, str):
        problems.append("bad content")
    tags = entry.get("tags")
    if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
        problems.append("bad tags")
    if type(entry.get("ts")) is not int:
        problems.append("bad ts")
    rev = entry.get("rev")
    if type(rev) is not int or rev < 0:
        problems.append("bad rev")
    if not isinstance(entry.get("deleted"), bool):
        problems.append("bad deleted")
    sh = entry.get("sha256")
    if not isinstance(sh, str) or not isinstance(content, str) or sh != sha256(content):
        problems.append("bad sha256")
    return problems


def validate_state_obj(state) -> list[str]:
    """Validate a state/snapshot object {"schema_version", "txid", "entries"}."""
    problems: list[str] = []
    if not isinstance(state, dict):
        return ["state is not an object"]
    if state.get("schema_version") != SCHEMA_VERSION:
        problems.append("bad schema_version")
    txid = state.get("txid")
    if type(txid) is not int or txid < 0:
        problems.append("bad txid")
    entries = state.get("entries")
    if not isinstance(entries, dict):
        problems.append("bad entries")
        return problems
    for key, entry in entries.items():
        for p in entry_problems(entry, key):
            problems.append(f"entries[{key!r}]: {p}")
    return problems


def normalize_entry(raw, prev=None, now=None) -> dict:
    """Validate and normalize a user-supplied entry into the fixed schema."""
    if not isinstance(raw, dict):
        raise ValueError("entry must be a dict")
    eid = raw.get("id")
    if not isinstance(eid, str) or not eid:
        raise ValueError("entry.id must be a non-empty string")
    content = raw.get("content")
    if not isinstance(content, str):
        raise ValueError("entry.content must be a string")
    etype = raw.get("type", "memory")
    if etype not in ENTRY_TYPES:
        raise ValueError(f"invalid entry type: {etype!r}")
    tags = raw.get("tags", [])
    if tags is None:
        tags = []
    if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
        raise ValueError("entry.tags must be a list of strings")
    ts = raw.get("ts")
    if ts is None:
        ts = int(now if now is not None else 0)
    if type(ts) is not int:
        raise ValueError("entry.ts must be an int")
    rev = raw.get("rev")
    if rev is None:
        rev = (prev.get("rev", 0) + 1) if prev else 1
    if type(rev) is not int or rev < 0:
        raise ValueError("entry.rev must be a non-negative int")
    deleted = bool(raw.get("deleted", False))
    entry = {
        "id": eid,
        "type": etype,
        "content": content,
        "tags": list(tags),
        "ts": ts,
        "rev": rev,
        "deleted": deleted,
        "sha256": sha256(content),
    }
    if raw.get("archived") or etype == "archive":
        entry["archived"] = True
    return entry


def apply_ops(entries: dict, ops: list):
    """Apply WAL ops to an entries dict in place (idempotent)."""
    import copy

    for op in ops:
        entry = op["entry"]
        entries[entry["id"]] = copy.deepcopy(entry)
