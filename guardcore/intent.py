"""Intent alignment against the requirement ledger (A34).

``classify(text, ledger)`` returns exactly one of
``continue | refine | pivot | new | chat``.
"""

import re
import time

from . import drift, requirements

CHAT_STRONG = [
    "顺便问一下", "顺便问下", "顺便说一下", "顺便问", "题外话", "闲聊",
    "聊点别的", "换个话题", "聊聊", "聊一聊", "讲个笑话", "今天天气",
    "晚饭吃什么", "电影", "音乐", "游戏好玩", "哈哈", "你觉得呢",
    "我们聊", "说点别的",
]

PULLBACK = [
    "你跑题了", "跑题了", "别跑题", "拉回来", "回到刚才", "回到旧话题",
    "回到之前", "回到原话题", "说回", "继续刚才", "继续修复", "继续执行",
    "继续做", "接着做", "接着", "下一步", "继续",
]

PIVOT = [
    "换个目标", "换目标", "改为", "改成", "不做了", "不搞了", "别做了",
    "停止当前", "转向", "换一个任务", "改做", "转去做", "先别看",
    "先放下", "先停一下", "先处理别的",
]

NEW = [
    "新任务", "新建任务", "新建一个任务", "另一个任务", "另一个需求",
    "从头开始", "重新开始", "新建一个", "换个新",
]

REFINE = [
    "补充约束", "修改约束", "补充要求", "补充", "加上", "加一个要求",
    "不要使用", "不能使用", "不能改动", "别用", "验收标准", "排除",
    "范围改为", "范围是", "改一下要求", "细化为", "调整一下", "调整约束",
]

URGENT = ["紧急", "先别看", "先放下", "立刻", "马上"]

_LEAD_MARKERS = [
    "换个目标", "换目标", "换个新任务", "新建一个任务", "新建一个",
    "换一个任务", "另一个任务", "另一个需求", "新任务", "新建任务",
    "从头开始", "重新开始", "改为", "改成", "改做", "转去做", "转向",
    "先别看这个", "先别看", "先放下", "先停一下", "先处理别的",
    "停止当前", "不做了", "不搞了", "别做了",
]


def _strip_lead(text):
    s = (text or "").strip()
    s = re.sub(r"^(?:紧急|急|快|立刻|马上)[！!，,。:：\s]*", "", s)
    for m in sorted(_LEAD_MARKERS, key=len, reverse=True):
        if s.startswith(m):
            s = s[len(m):].lstrip("，,：: ！!。")
            break
    s = re.sub(r"^(?:帮我|请帮我|麻烦你|麻烦|请)\s*", "", s)
    s = s.strip("，,：: ！!。 ")
    return s


def _is_smalltalk(t):
    if len(t) <= 3:
        return True
    return bool(re.fullmatch(r"(你好|您好|谢谢|多谢|在吗|早上好|晚上好|嗨|hi|hello|thanks)[!！。.\s]*",
                             t, flags=re.I))


def _relevant(text, ledger):
    if not ledger or not str(ledger.get("goal", "")).strip():
        return False
    return drift.score(text, ledger) <= drift.threshold


def classify(text, ledger):
    t = (text or "").strip()
    if not t:
        return "chat"
    has_goal = bool(ledger and str(ledger.get("goal", "")).strip())

    # Explicit chitchat / digression comes first, so "别管任务了聊聊电影"
    # cannot masquerade as a legal pivot.
    if any(m in t for m in CHAT_STRONG):
        return "chat"
    if any(m in t for m in PULLBACK):
        return "continue" if has_goal else "chat"
    if any(m in t for m in PIVOT):
        return "pivot"
    if any(m in t for m in NEW):
        return "new"
    if any(m in t for m in URGENT):
        return "pivot"
    if any(m in t for m in REFINE):
        return "refine"
    if _relevant(t, ledger):
        return "continue"
    if not has_goal:
        if len(t) >= 4 and not _is_smalltalk(t):
            return "new"
        return "chat"
    if _is_smalltalk(t):
        return "chat"
    return "chat"


def _parse_refine(text):
    t = (text or "").strip()
    value = t
    for sep in ("：", ":"):
        if sep in t:
            value = t.split(sep, 1)[1].strip() or t
            break
    if "范围" in t:
        value = re.sub(r"^.*?范围(?:改为|是)?\s*[:：]?\s*", "", t).strip() or value
        return {"scope": {"op": "set", "value": value}}
    if "验收" in t:
        value = re.sub(r"^.*?验收(?:标准)?\s*[:：]?\s*", "", t).strip() or value
        return {"acceptance": {"op": "add", "value": value}}
    if "排除" in t or t.startswith("不做") or "不要做" in t:
        value = re.sub(r"^.*?排除(?:项)?\s*[:：]?\s*", "", t).strip() or value
        return {"exclusions": {"op": "add", "value": value}}
    if any(k in t for k in ("约束", "不要使用", "不能使用", "不能改动", "别用")):
        value = re.sub(r"^.*?约束\s*[:：]?\s*", "", t).strip() or value
        return {"constraints": {"op": "add", "value": value}}
    return {"constraints": {"op": "add", "value": value}}


def propose(text, ledger):
    """Turn raw text into an alignment decision that needs at most 1 clarify."""
    intent = classify(text, ledger)
    led = ledger or {}
    goal = str(led.get("goal", ""))
    proposal = {
        "intent": intent,
        "text": text,
        "need_confirm": False,
        "clarify": None,
        "clarify_count": 0,
        "new_goal": None,
        "update": {},
    }
    if intent == "pivot":
        new_goal = _strip_lead(text) or (text or "").strip()
        proposal.update({
            "need_confirm": True,
            "new_goal": new_goal,
            "clarify": f"确认要转向「{new_goal}」吗？",
            "clarify_count": 1,
        })
    elif intent == "new":
        new_goal = _strip_lead(text) or (text or "").strip()
        proposal.update({
            "need_confirm": True,
            "new_goal": new_goal,
            "clarify": f"确认新建目标「{new_goal}」吗？",
            "clarify_count": 1,
        })
    elif intent == "refine":
        proposal["update"] = _parse_refine(text)
    elif intent == "chat" and goal:
        proposal.update({
            "clarify": f"这偏离了当前目标「{goal}」，已保持当前目标不变。",
            "clarify_count": 1,
            "action": "pull_back",
        })
    return proposal


def apply_proposal(ledger, proposal, confirmed=False):
    """Apply a proposal to the ledger.

    Legal pivots and new tasks require exactly one confirmation first;
    non-legal digressions never modify the ledger.
    """
    if ledger is None:
        ledger = requirements.new()
    intent = (proposal or {}).get("intent")
    if intent in ("pivot", "new"):
        if not confirmed:
            return {"applied": False, "reason": "needs_confirmation",
                    "intent": intent, "ledger": ledger}
        new_goal = proposal.get("new_goal") or proposal.get("text") or ""
        requirements.set_goal(new_goal, ledger)
        if intent == "new":
            requirements.set_scope("", ledger)
            requirements.set_constraints([], ledger)
            requirements.set_acceptance([], ledger)
            requirements.set_exclusions([], ledger)
        return {"applied": True, "intent": intent,
                "goal": ledger.get("goal"), "ledger": ledger}
    if intent == "refine":
        update = proposal.get("update") or {}
        for field, spec in update.items():
            if not isinstance(spec, dict):
                spec = {"op": "set", "value": str(spec)}
            value = spec.get("value", "")
            if field == "scope":
                requirements.set_scope(value, ledger)
            elif field in ("constraints", "acceptance", "exclusions"):
                existing = list(ledger.get(field) or [])
                if value and value not in existing:
                    existing.append(value)
                getattr(requirements, "set_" + field)(existing, ledger)
        return {"applied": True, "intent": intent, "ledger": ledger}
    return {"applied": False, "reason": "no_ledger_change",
            "intent": intent, "ledger": ledger}
