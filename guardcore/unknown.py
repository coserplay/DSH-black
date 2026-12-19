"""Explicit unknown registry (A33: 未知显式化)."""

import time

_ITEMS = []


def add(item, reason=None, source=None):
    """Register an unknown/gap item; idempotent by text."""
    if isinstance(item, dict):
        rec = dict(item)
        text = rec.get("item") or rec.get("question") or rec.get("text")
        if text is None:
            raise ValueError("item text is required")
        text = str(text)
        reason = reason or rec.get("reason") or "未知"
        source = source or rec.get("source")
    else:
        text = str(item).strip()
        if not text:
            raise ValueError("item text is required")
        reason = reason or "未知"
    key = text.lower()
    for existing in _ITEMS:
        if existing["key"] == key:
            return dict(existing)
    rec = {
        "id": f"u{len(_ITEMS) + 1}",
        "item": text,
        "key": key,
        "reason": reason,
        "status": "unknown",
        "source": source,
        "ts": time.time(),
    }
    _ITEMS.append(rec)
    return dict(rec)


def list():
    """List all registered unknown items."""
    return [dict(x) for x in _ITEMS]


def has(text):
    key = str(text).strip().lower()
    return any(x["key"] == key for x in _ITEMS)


def resolve(item_id, resolution=""):
    """Mark an unknown as resolved (kept for audit)."""
    for x in _ITEMS:
        if x["id"] == str(item_id):
            x["status"] = "resolved"
            x["resolution"] = resolution
            return dict(x)
    return None


def clear():
    _ITEMS.clear()
