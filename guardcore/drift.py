"""Drift scoring against the requirement ledger (A34)."""

import re

#: drift score above this value counts as drifting off the requirement
threshold = 0.6

_STOP_FRAGMENTS = [
    "继续修复", "继续处理", "继续执行", "继续做", "继续刚才", "接着做",
    "下一步做什么", "下一步", "然后呢", "然后", "回到刚才", "回到旧话题",
    "回到之前", "说回", "帮我", "请你", "请", "一下", "现在", "先处理",
    "处理", "执行", "步骤", "当前", "我们", "你", "我", "这个", "那个",
    "是否", "可以", "需要", "应该", "怎么", "如何", "什么", "的", "了",
    "是", "在", "和", "与", "把", "将", "不", "也", "都", "很", "先",
    "再", "又", "吧", "呢", "吗", "啊", "问题", "任务", "需求",
]


def _strip(text):
    s = (text or "").lower()
    for frag in sorted(_STOP_FRAGMENTS, key=len, reverse=True):
        s = s.replace(frag, " ")
    return s


def _tokens(text):
    s = _strip(text)
    tokens = set(re.findall(r"[a-z0-9_]{2,}", s))
    for run in re.findall(r"[\u4e00-\u9fff]+", s):
        if len(run) == 1:
            tokens.add(run)
        else:
            for i in range(len(run) - 1):
                tokens.add(run[i:i + 2])
    return tokens


def _ledger_text(ledger):
    if not ledger:
        return ""
    parts = [str(ledger.get("goal", "")), str(ledger.get("scope", ""))]
    for f in ("constraints", "acceptance", "exclusions"):
        for item in ledger.get(f) or []:
            parts.append(str(item))
    return " ".join(parts)


def score(text, ledger):
    """Drift score in [0, 1]; higher means further from the ledger."""
    if not ledger or not str(ledger.get("goal", "")).strip():
        return 0.0
    text_tokens = _tokens(text)
    if not text_tokens:
        return 1.0
    ledger_tokens = _tokens(_ledger_text(ledger))
    if not ledger_tokens:
        return 1.0
    overlap = len(text_tokens & ledger_tokens)
    coverage = overlap / max(1, len(text_tokens))
    return round(max(0.0, min(1.0, 1.0 - coverage)), 4)


def check(text, ledger):
    """Return ``"ok"`` or ``"drift"``."""
    if not ledger or not str(ledger.get("goal", "")).strip():
        return "ok"
    return "drift" if score(text, ledger) > threshold else "ok"


def filter_subagent(report, ledger):
    """Drop out-of-scope subagent output (子代理越界丢弃)."""
    s = score(report, ledger)
    keep = (not ledger or not str(ledger.get("goal", "")).strip()) or s <= threshold
    return {
        "kept": keep,
        "action": "keep" if keep else "drop",
        "score": s,
        "reason": "" if keep else "subagent_out_of_scope",
    }


def check_acceptance(action, ledger):
    """Check whether a plan step still serves the ledger acceptance criteria."""
    if not ledger or not str(ledger.get("goal", "")).strip():
        return "ok"
    items = [str(x) for x in (ledger.get("acceptance") or []) if str(x).strip()]
    if not items:
        return check(action, ledger)
    action_tokens = _tokens(action)
    if not action_tokens:
        return "drift"
    acc_text = " ".join(items)
    acc_tokens = _tokens(acc_text + " " + str(ledger.get("goal", "")))
    if not acc_tokens:
        return "ok"
    overlap = len(action_tokens & acc_tokens)
    coverage = overlap / max(1, len(action_tokens))
    if overlap >= 2 or coverage >= 0.5:
        return "ok"
    return "drift"
