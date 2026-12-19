"""JSONL export/import with header checksum and merge/replace modes."""
from __future__ import annotations

import json
from pathlib import Path

from .common import (
    ExportFormatError,
    atomic_write,
    canonical_json,
    normalize_entry,
    sha256,
)

HEADER_PREFIX = "# memcore-export v1 sha256="


def build_export(entries: list[dict], txid: int | None = None) -> tuple[bytes, str, int]:
    ordered = sorted(entries, key=lambda e: e["id"])
    body = "".join(canonical_json(e) + "\n" for e in ordered).encode("utf-8")
    digest = sha256(body)
    header = f"{HEADER_PREFIX}{digest}\n".encode("utf-8")
    return header + body, digest, len(ordered)


def write_export(path, entries: list[dict], txid: int | None = None) -> dict:
    data, digest, count = build_export(entries, txid)
    atomic_write(path, data)
    return {"count": count, "sha256": digest, "txid": txid}


def read_export(path) -> tuple[list[dict], str]:
    raw = Path(path).read_bytes()
    nl = raw.find(b"\n")
    if nl == -1:
        raise ExportFormatError("missing export header line")
    header = raw[:nl].decode("utf-8", errors="replace")
    if not header.startswith(HEADER_PREFIX):
        raise ExportFormatError("invalid export header prefix")
    digest = header[len(HEADER_PREFIX):].strip()
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ExportFormatError("invalid sha256 in export header")
    body = raw[nl + 1:]
    actual = sha256(body)
    if actual != digest:
        raise ExportFormatError(
            f"export sha256 mismatch: header={digest} actual={actual}"
        )
    entries: list[dict] = []
    for lineno, line in enumerate(body.split(b"\n"), start=1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise ExportFormatError(f"line {lineno}: invalid json: {exc}") from exc
        if not isinstance(obj, dict):
            raise ExportFormatError(f"line {lineno}: entry is not an object")
        if not isinstance(obj.get("id"), str) or not obj["id"]:
            raise ExportFormatError(f"line {lineno}: entry id invalid")
        if not isinstance(obj.get("content"), str):
            raise ExportFormatError(f"line {lineno}: entry content invalid")
        try:
            norm = normalize_entry(obj, prev=None, now=obj.get("ts", 0))
        except ValueError as exc:
            raise ExportFormatError(f"line {lineno}: {exc}") from exc
        entries.append(norm)
    return entries, digest


def export_jsonl(source, path) -> dict:
    """Export live (non-deleted) entries. Accepts a MemoryStore or a root path."""
    from .store import MemoryStore

    if isinstance(source, MemoryStore):
        return write_export(path, source.list(), source.txid)
    store = MemoryStore(source)
    try:
        return write_export(path, store.list(), store.txid)
    finally:
        store.close()


def import_jsonl(
    root,
    path,
    mode: str = "merge",
    mirror_dir=None,
    snapshot_every: int = 10,
    max_entries: int = 10000,
) -> dict:
    """Import a JSONL export into root. Header/content validated first."""
    if mode not in ("merge", "replace"):
        raise ValueError("mode must be 'merge' or 'replace'")
    entries, _digest = read_export(path)
    from .store import MemoryStore

    store = MemoryStore(
        root,
        mirror_dir=mirror_dir,
        snapshot_every=snapshot_every,
        max_entries=max_entries,
    )
    try:
        store._ensure_writable("import")
        imported = 0
        skipped = 0
        conflicts: list[dict] = []
        if mode == "replace":
            store.snapshot()
            for existing in store.list(include_deleted=False):
                store.delete(existing["id"])
            for entry in entries:
                store.put(entry)
                imported += 1
            return {"imported": imported, "skipped": skipped, "conflicts": conflicts}

        for entry in entries:
            eid = entry["id"]
            cur = store._entries.get(eid)
            if cur is None:
                store.put(entry)
                imported += 1
                continue
            cur_active = not cur.get("deleted")
            if cur_active and cur.get("sha256") == entry["sha256"]:
                skipped += 1
                continue
            cur_key = (cur.get("ts", 0), cur.get("rev", 0))
            new_key = (entry.get("ts", 0), entry.get("rev", 0))
            conflict = {
                "id": eid,
                "existing": {
                    "ts": cur.get("ts", 0),
                    "rev": cur.get("rev", 0),
                    "sha256": cur.get("sha256", ""),
                },
                "incoming": {
                    "ts": entry.get("ts", 0),
                    "rev": entry.get("rev", 0),
                    "sha256": entry.get("sha256", ""),
                },
            }
            if new_key > cur_key:
                store.put(entry)
                imported += 1
                conflict["winner"] = "incoming"
            else:
                skipped += 1
                conflict["winner"] = "existing"
            conflicts.append(conflict)
        return {"imported": imported, "skipped": skipped, "conflicts": conflicts}
    finally:
        store.close()


__all__ = [
    "HEADER_PREFIX",
    "build_export",
    "export_jsonl",
    "import_jsonl",
    "read_export",
    "write_export",
]
