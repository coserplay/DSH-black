"""High-risk action gate: allow(action) -> "ok" | "needs_confirm"."""

import re

from cloudcore import audit

HIGH_RISK_RE = re.compile(
    r"(?:^|[_\-\s./])(?:delete|remove|rm|rmdir|erase|wipe|purge|format|mkfs|"
    r"drop|truncate|overwrite|destroy|uninstall|shutdown|reboot|halt|kill|"
    r"chmod|chown|exec|execute|spawn|shell|sudo|su|install|uninstall|deploy|"
    r"publish|push|force|reset|rollback|migrate|upgrade|downgrade|payment|pay|"
    r"transfer|withdraw|refund|send|upload|share|expose|grant|revoke|"
    r"write|modify|edit|patch|move|rename|copy)(?:$|[_\-\s./])",
    re.I)

_ACTION_KEYS = ("action", "type", "name", "tool", "op", "operation", "cmd", "command")
_SAFE_RISKS = ("low", "none", "safe", "info")
_HIGH_RISKS = ("high", "critical", "danger", "dangerous", "destructive", "severe")
_CONFIRM_KEYS = ("confirmed", "approved", "user_confirmed", "confirm", "authorized")


def _is_confirmed(action):
    for k in _CONFIRM_KEYS:
        if k in action:
            v = action[k]
            if v is True:
                return True
            if isinstance(v, str) and v.strip().lower() in ("yes", "true", "ok",
                                                           "confirm", "confirmed"):
                return True
    return False


def _action_text(action):
    if isinstance(action, str):
        return action.strip()
    if isinstance(action, dict):
        parts = []
        for k in _ACTION_KEYS + ("args", "arguments", "target", "path"):
            v = action.get(k)
            if isinstance(v, (dict, list)):
                parts.append(str(v))
            elif v is not None:
                parts.append(str(v))
        return " ".join(parts).strip()
    return str(action).strip()


def is_high_risk(action):
    if isinstance(action, dict):
        risk = str(action.get("risk", action.get("severity", ""))).strip().lower()
        if risk in _HIGH_RISKS:
            return True
        if action.get("destructive") is True or action.get("irreversible") is True:
            return True
        if risk in _SAFE_RISKS:
            return False
    text = _action_text(action)
    if not text:
        return True  # unknown action is not silently allowed
    return bool(HIGH_RISK_RE.search(text))


def allow(action):
    """Gate an action; high-risk actions require explicit confirmation."""
    text = _action_text(action)
    confirmed = isinstance(action, dict) and _is_confirmed(action)
    high = is_high_risk(action)
    if high and not confirmed:
        audit("gate_decision", action=text, result="needs_confirm",
              reason="high_risk_unconfirmed")
        return "needs_confirm"
    if high and confirmed:
        audit("gate_decision", action=text, result="ok", confirmed=True)
        return "ok"
    audit("gate_decision", action=text, result="ok", reason="low_risk")
    return "ok"


def requires_confirmation(action):
    return allow(action) == "needs_confirm"
