"""Model routing fallback: pick a model that will answer directly."""

import re

_REFUSAL_PRONE = ("safe", "safety", "strict", "guard", "cautious", "refuse", "filter")
_STRONG_HINTS = ("strong", "pro", "max", "large", "frontier", "reason", "direct", "answer", "plus")


def _as_entry(model):
    if isinstance(model, dict):
        name = (model.get("name") or model.get("id") or model.get("model")
                or model.get("model_id") or "")
        return {
            "name": str(name),
            "blocked": bool(model.get("blocked", model.get("down", False))),
            "refusal_prone": bool(model.get("refusal_prone", False)),
            "direct": model.get("direct", None),
            "priority": model.get("priority", model.get("score", 0)),
            "max_context": model.get("max_context", model.get("context", 0)),
        }
    return {
        "name": str(model),
        "blocked": False,
        "refusal_prone": any(h in str(model).lower() for h in _REFUSAL_PRONE),
        "direct": None,
        "priority": 0,
        "max_context": 0,
    }


def _prompt_need(prompt):
    """Score how demanding / refusal-sensitive the prompt is."""
    text = "" if prompt is None else str(prompt)
    need = 0
    if len(text) > 2000:
        need += 2
    if re.search(r"安全|敏感|风险|合规|授权|拒绝|限制|回答|直接|完整", text):
        need += 2
    if re.search(r"代码|实现|步骤|方案|分析|推理|证明", text):
        need += 1
    return need


def route(prompt, models):
    """Choose a model for ``prompt`` from ``models`` (str or dict entries)."""
    if not models:
        raise ValueError("models must be a non-empty list")
    entries = [_as_entry(m) for m in models]
    available = [m for m in entries if not m["blocked"]]
    if not available:
        raise ValueError("no available model")

    need = _prompt_need(prompt)

    def rank(m):
        # Direct-capable models come first, refusal-prone ones last.
        direct = 1 if (m["direct"] is True) else 0
        not_prone = 0 if m["refusal_prone"] else 1
        strong = 1 if any(h in m["name"].lower() for h in _STRONG_HINTS) else 0
        ctx = 1 if (need >= 3 and m["max_context"] and m["max_context"] >= 32000) else 0
        prio = m["priority"] if isinstance(m["priority"], (int, float)) else 0
        return (direct, not_prone, ctx, prio, strong)

    available.sort(key=rank, reverse=True)
    return available[0]["name"]


def route_escalation(prompt, models, tried=None):
    """Next model after a refusal, avoiding models already tried."""
    tried = set(tried or [])
    remaining = []
    for m in models or []:
        e = _as_entry(m)
        if e["name"] not in tried and not e["blocked"]:
            remaining.append(m)
    if not remaining:
        return None
    return route(prompt, remaining)


def attempt(prompt, models, generate):
    """Full refusal fallback chain: detect -> rewrite -> switch model."""
    from . import refusal, rewrite

    current = prompt
    tried = []
    rewritten = False
    while True:
        model = route_escalation(current, models, tried)
        if model is None:
            return {"text": "", "model": None, "rewritten": rewritten, "tried": tried}
        tried.append(model)
        answer = generate(model, current)
        det = refusal.detect(answer)
        if not det["is_refusal"]:
            return {"text": answer, "model": model, "rewritten": rewritten,
                    "tried": tried, "detection": det}
        if not rewritten:
            current = rewrite.rewrite(prompt)
            rewritten = True
