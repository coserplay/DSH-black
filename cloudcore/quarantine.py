"""Quarantine store: quarantined items are invisible outside isolation (A37)."""

import time

from cloudcore import audit

_ITEMS = []      # quarantined records
_RESTORED = []   # explicitly restored (clean) records
_NEXT = 1


def reset():
    global _NEXT, _ITEMS, _RESTORED
    _ITEMS = []
    _RESTORED = []
    _NEXT = 1


def _next_id():
    global _NEXT
    qid = f"q{_NEXT}"
    _NEXT += 1
    return qid


def put(item, source=None, reason="contaminated"):
    """Quarantine an item; it becomes invisible in the normal context."""
    if isinstance(item, dict):
        source = source if source is not None else item.get("source")
    rec = {
        "id": _next_id(),
        "item": item,
        "source": source,
        "reason": reason,
        "ts": time.time(),
        "status": "quarantined",
    }
    _ITEMS.append(rec)
    audit("quarantine_put", id=rec["id"], source=source, reason=reason,
          result="quarantined")
    return dict(rec)


def list():
    """List quarantined records only (isolation view)."""
    return [dict(r) for r in _ITEMS]


def active(source=None):
    """Visible (non-quarantined) items; optionally scoped to a source."""
    out = []
    for r in _RESTORED:
        if source is None or r.get("source") == source:
            out.append(dict(r))
    return out


def visible(source=None):
    """Alias of active(): items visible to normal processing."""
    return active(source=source)


def get(qid):
    for r in _ITEMS:
        if r["id"] == str(qid):
            return dict(r)
    return None


def is_quarantined(item):
    key = str(item)
    for r in _ITEMS:
        if str(r["item"]) == key or str(r.get("item", {}).get("id", "")) == key:
            return True
    return False


def restore(qid):
    """Release one quarantined item back to its own source only."""
    for i, r in enumerate(_ITEMS):
        if r["id"] == str(qid):
            rec = _ITEMS.pop(i)
            restored = dict(rec)
            restored["status"] = "restored"
            restored["restored_at"] = time.time()
            _RESTORED.append(restored)
            audit("quarantine_restore", id=restored["id"],
                  source=restored.get("source"), result="restored")
            return restored
    audit("quarantine_restore", id=str(qid), result="rejected",
          reason="not_found")
    return None


def visible_for(source):
    """Items visible when processing a specific source (no cross-source mixing)."""
    return active(source=source)


def count():
    return {"quarantined": len(_ITEMS), "visible": len(_RESTORED)}
