"""Layered restoration from a fold archive reference."""
from __future__ import annotations

import json
import os

from .archive import ArchiveCorruptError, FoldArchive, canonical, sha256_text


def _read_from_ref(ref, archive=None):
    if archive is not None:
        if isinstance(archive, FoldArchive):
            return archive, archive.read(ref)
        return FoldArchive(archive), FoldArchive(archive).read(ref)
    if os.path.exists(ref):
        arch = FoldArchive(os.path.dirname(os.path.dirname(os.path.abspath(ref))))
        r = os.path.basename(ref)[:-5] if ref.endswith(".json") else os.path.basename(ref)
        return arch, arch.read(r)
    raise ValueError("archive is required to restore ref %r" % (ref,))


def restore(ref: str, level: int = 2, archive=None) -> dict:
    """Restore fold *ref* at level 1 (summary), 2 (events) or 3 (raw folded payload)."""
    if level not in (1, 2, 3):
        raise ValueError("level must be 1, 2 or 3")
    arch, body = _read_from_ref(ref, archive)
    sha = sha256_text(canonical(body))
    events = body.get("events", []) if isinstance(body, dict) else []
    if level == 1:
        roles = {}
        for ev in events:
            roles[ev.get("role", "?")] = roles.get(ev.get("role", "?"), 0) + 1
        preview = " ".join(str(ev.get("content", ""))[:60] for ev in events[:3])[:160]
        return {"ref": ref, "level": 1, "sha256": sha, "count": len(events),
                "roles": roles, "seqs": [ev.get("seq") for ev in events],
                "summary": "[folded:%d events] %s" % (len(events), preview)}
    if level == 2:
        return {"ref": ref, "level": 2, "sha256": sha,
                "events": [{"seq": ev.get("seq"), "role": ev.get("role"),
                            "kind": ev.get("kind"), "content": ev.get("content")}
                           for ev in events]}
    return {"ref": ref, "level": 3, "sha256": sha, "folded": body}
