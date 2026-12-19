"""Cold-start recovery summary."""
from __future__ import annotations

from .durability import CommitLog


def summary(target) -> dict:
    """Return {to_txid, from, notes} for a CommitLog or a root directory path."""
    log = target if isinstance(target, CommitLog) else CommitLog(target)
    rec = log.recover()
    notes = list(rec["notes"])
    notes.append("replayed=%d" % rec["replayed"])
    if rec["from"]:
        notes.append("resumed_from_checkpoint=%d" % rec["from"])
    return {"to_txid": rec["to_txid"], "from": rec["from"], "notes": notes}
