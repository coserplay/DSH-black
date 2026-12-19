"""Post-switch observation window (A33).

During the observation window the guard enforces strict claim checking and a
low temperature.  A failed turn ends the window and rolls back to the original
(fallback) model.  After ``n`` successful turns the window closes normally.
"""

import time

_STATE = {}


def _snapshot():
    return dict(_STATE)


def enter(n=10, model=None, fallback_model=None):
    """Enter the observation window for the next ``n`` turns."""
    n = int(n)
    _STATE.clear()
    _STATE.update({
        "active": n > 0,
        "window": max(0, n),
        "turns": 0,
        "remaining": max(0, n),
        "failures": 0,
        "strict": True,
        "guard_claims": True,
        "temperature": 0.1,
        "rollback": False,
        "exit_reason": None,
        "current_model": model,
        "fallback_model": fallback_model,
        "started_at": time.time(),
    })
    if n <= 0:
        _STATE["strict"] = False
        _STATE["exit_reason"] = "window_complete"
    return _snapshot()


def record_turn(ok, model=None, error=None):
    """Record one observed turn.  ``ok=False`` triggers model rollback."""
    if not _STATE:
        return _snapshot()
    if not _STATE["active"]:
        return _snapshot()
    _STATE["turns"] += 1
    _STATE["remaining"] = max(0, _STATE["window"] - _STATE["turns"])
    if model is not None:
        _STATE["current_model"] = model
    if error is not None:
        _STATE["last_error"] = str(error)
    if not ok:
        _STATE["failures"] += 1
        _STATE["rollback"] = True
        _STATE["active"] = False
        _STATE["strict"] = False
        _STATE["exit_reason"] = "failed_rollback"
        if _STATE.get("fallback_model") is not None:
            _STATE["current_model"] = _STATE["fallback_model"]
    elif _STATE["remaining"] <= 0:
        _STATE["active"] = False
        _STATE["strict"] = False
        _STATE["exit_reason"] = "window_complete"
    return _snapshot()


def active():
    """Whether the observation window is still open."""
    return bool(_STATE.get("active"))


def state():
    return _snapshot()


def reset():
    _STATE.clear()
