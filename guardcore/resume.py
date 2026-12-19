"""'回到刚才' (back to what we were doing) — restores context from the ledger."""

from . import drift, requirements


def _events(session):
    if session is None:
        return []
    if isinstance(session, dict):
        for k in ("events", "messages", "items"):
            if isinstance(session.get(k), list):
                return list(session[k])
        if "content" in session or "text" in session:
            return [session]
        return []
    if isinstance(session, (list, tuple)):
        return list(session)
    if hasattr(session, "events") and callable(session.events):
        try:
            return list(session.events())
        except Exception:
            return []
    return []


def _content(ev):
    if isinstance(ev, dict):
        c = ev.get("content", ev.get("text", ""))
    else:
        c = ev
    return c if isinstance(c, str) else str(c)


def _msg_id(ev, idx):
    if isinstance(ev, dict):
        return str(ev.get("msg_id") or ev.get("id") or f"m{idx}")
    return f"m{idx}"


def resume(ledger, session):
    """Restore the last on-topic state and its most recent relevant messages."""
    led = ledger if isinstance(ledger, dict) else None
    restored_from = None
    if led is None:
        return {"restored": False, "reason": "no_ledger", "summary": ""}

    # If the active ledger was cleared, fall back to the latest checkpoint.
    if not str(led.get("goal", "")).strip():
        cps = led.get("checkpoints") or []
        if cps:
            requirements.restore(led)
            restored_from = "checkpoint"

    snap = requirements.active(led)
    if not snap.get("goal"):
        return {"restored": False, "reason": "no_goal",
                "summary": "", "session_msg_ids": [], "last_relevant": []}

    events = _events(session)
    relevant = []
    for idx, ev in enumerate(events):
        text = _content(ev)
        if not text.strip():
            continue
        if drift.check(text, led) == "ok":
            role = ev.get("role", "user") if isinstance(ev, dict) else "user"
            relevant.append({
                "msg_id": _msg_id(ev, idx),
                "role": role,
                "content": text,
            })
    last = relevant[-3:]
    summary = f"回到刚才：{snap['goal']}"
    if snap.get("scope"):
        summary += f"（范围：{snap['scope']}）"
    return {
        "restored": True,
        "restored_from": restored_from or "active_ledger",
        "goal": snap["goal"],
        "scope": snap["scope"],
        "constraints": snap["constraints"],
        "acceptance": snap["acceptance"],
        "exclusions": snap["exclusions"],
        "version": snap["version"],
        "session_msg_ids": [r["msg_id"] for r in last],
        "last_relevant": last,
        "summary": summary,
        "clarify_count": 0,
    }
