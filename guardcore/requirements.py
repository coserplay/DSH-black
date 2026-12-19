"""Requirement ledger: goal / scope / hard constraints / acceptance / exclusions."""

import copy
import json
import time

FIELDS = ("goal", "scope", "constraints", "acceptance", "exclusions")
_LIST_FIELDS = ("constraints", "acceptance", "exclusions")


def new():
    return {
        "goal": "",
        "scope": "",
        "constraints": [],
        "acceptance": [],
        "exclusions": [],
        "version": 0,
        "history": [],
        "checkpoints": [],
    }


_DEFAULT = new()


def _resolve(ledger):
    return _DEFAULT if ledger is None else ledger


def _norm_list(value):
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    return [str(x) for x in value if str(x).strip()]


def _normalize(ledger):
    for f in _LIST_FIELDS:
        ledger[f] = _norm_list(ledger.get(f))
    ledger.setdefault("goal", "")
    ledger.setdefault("scope", "")
    ledger.setdefault("version", 0)
    ledger.setdefault("history", [])
    ledger.setdefault("checkpoints", [])
    return ledger


def _record(ledger, field, old, new_value):
    _normalize(ledger)
    ledger["version"] = int(ledger.get("version", 0)) + 1
    ledger["history"].append({
        "version": ledger["version"],
        "field": field,
        "old": copy.deepcopy(old),
        "new": copy.deepcopy(new_value),
        "ts": time.time(),
    })


def set_goal(value, ledger=None):
    led = _normalize(_resolve(ledger))
    value = "" if value is None else str(value)
    _record(led, "goal", led.get("goal", ""), value)
    led["goal"] = value
    return led


def set_scope(value, ledger=None):
    led = _normalize(_resolve(ledger))
    value = "" if value is None else str(value)
    _record(led, "scope", led.get("scope", ""), value)
    led["scope"] = value
    return led


def _set_list(field):
    def setter(value, ledger=None):
        led = _normalize(_resolve(ledger))
        new_value = _norm_list(value)
        _record(led, field, led.get(field, []), new_value)
        led[field] = new_value
        return led
    setter.__name__ = f"set_{field}"
    return setter


set_constraints = _set_list("constraints")
set_acceptance = _set_list("acceptance")
set_exclusions = _set_list("exclusions")


def active(ledger=None):
    """Return the active ledger snapshot (fields + version + history len)."""
    led = _normalize(_resolve(ledger))
    return {
        "goal": led["goal"],
        "scope": led["scope"],
        "constraints": list(led["constraints"]),
        "acceptance": list(led["acceptance"]),
        "exclusions": list(led["exclusions"]),
        "version": led.get("version", 0),
        "history_len": len(led.get("history", [])),
    }


def has_goal(ledger=None):
    led = _normalize(_resolve(ledger))
    return bool(str(led.get("goal", "")).strip())


def checkpoint(ledger, tag="checkpoint"):
    """Remember the current ledger state so it can be restored later."""
    led = _normalize(ledger)
    snap = {f: copy.deepcopy(led[f]) for f in FIELDS}
    led["checkpoints"].append({"tag": tag, "state": snap, "ts": time.time(),
                               "version": led.get("version", 0)})
    return snap


def restore(ledger, tag=None):
    """Restore the most recent (or tagged) checkpoint into the ledger."""
    led = _normalize(ledger)
    cps = led.get("checkpoints") or []
    if not cps:
        return None
    chosen = None
    for cp in reversed(cps):
        if tag is None or cp.get("tag") == tag:
            chosen = cp
            break
    if chosen is None:
        return None
    for f in FIELDS:
        old = copy.deepcopy(led[f])
        new_value = copy.deepcopy(chosen["state"][f])
        if old != new_value:
            _record(led, f, old, new_value)
            led[f] = new_value
    return {f: copy.deepcopy(led[f]) for f in FIELDS}


def clear(ledger=None):
    led = _normalize(_resolve(ledger))
    for f in FIELDS:
        old = led[f]
        new_value = "" if f in ("goal", "scope") else []
        if old != new_value:
            _record(led, f, old, new_value)
            led[f] = new_value
    return led


def reset():
    global _DEFAULT
    _DEFAULT = new()


def serialize(ledger=None):
    led = _normalize(_resolve(ledger))
    return json.dumps({
        "goal": led["goal"], "scope": led["scope"],
        "constraints": led["constraints"], "acceptance": led["acceptance"],
        "exclusions": led["exclusions"], "version": led["version"],
        "history": led["history"], "checkpoints": led["checkpoints"],
    }, ensure_ascii=False, sort_keys=True)


def load(text):
    data = json.loads(text)
    led = new()
    led.update(data)
    return _normalize(led)


def summary(ledger=None):
    led = active(ledger)
    lines = [f"目标：{led['goal']}"]
    if led["scope"]:
        lines.append(f"范围：{led['scope']}")
    for key, label in (("constraints", "硬约束"), ("acceptance", "验收"),
                       ("exclusions", "排除项")):
        if led[key]:
            lines.append(f"{label}：" + "；".join(led[key]))
    return "\n".join(lines)
