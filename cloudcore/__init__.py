"""S7 cloudcore: endpoint pinning, signed envelopes, injection scan, gate, quarantine."""

import time

_AUDIT = []


def audit(event, **detail):
    """Append one explicit, reviewable audit record; never silent."""
    rec = {"seq": len(_AUDIT) + 1, "ts": time.time(), "event": str(event)}
    rec.update(detail)
    _AUDIT.append(rec)
    return dict(rec)


def audit_log(limit=None):
    """Return audit records (optionally the most recent ``limit``)."""
    if limit is None:
        return [dict(r) for r in _AUDIT]
    return [dict(r) for r in _AUDIT[-int(limit):]]


def reset_audit():
    _AUDIT.clear()


def reset():
    """Reset audit and every cloudcore state store (for tests)."""
    global _AUDIT
    _AUDIT = []
    endpoint.reset()
    envelope.reset()
    quarantine.reset()


from . import endpoint, envelope, gate, injection, quarantine  # noqa: E402

__all__ = [
    "endpoint", "envelope", "injection", "gate", "quarantine",
    "audit", "audit_log", "reset_audit", "reset",
]
