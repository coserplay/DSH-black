"""偏离检测：动作是否仍在计划内。"""

from __future__ import annotations

import json
import re


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower()


class DriftDetector:
    def __init__(self, plan: dict):
        self.plan = plan or {}
        self.task_ids = {str(t["id"]) for t in self.plan.get("tasks", [])}
        self.task_titles = [_norm(t.get("title", "")) for t in self.plan.get("tasks", [])]
        self.task_acceptance = [_norm(t.get("acceptance", "")) if isinstance(t.get("acceptance"), str) else "" for t in self.plan.get("tasks", [])]
        self.allowed_actions = {str(a) for a in self.plan.get("allowed_actions", []) or []}

    def check(self, action) -> str:
        """返回 'ok' 或 'drift'。"""
        if action is None:
            return "drift"
        text_parts: list[str] = []
        if isinstance(action, str):
            text_parts.append(action)
            if _norm(action) in self.allowed_actions:
                return "ok"
        elif isinstance(action, dict):
            if action.get("in_plan") is True:
                return "ok"
            sid = action.get("step_id") or action.get("task_id")
            if sid is not None and str(sid) in self.task_ids:
                return "ok"
            atype = str(action.get("type", ""))
            if atype in self.allowed_actions:
                return "ok"
            if atype in ("step", "complete", "ledger", "plan_read") and sid is None and not any(
                k in action for k in ("text", "title", "description", "instruction")
            ):
                return "ok"
            if atype in ("read", "read_file", "artifact_read", "tool_read", "search"):
                # 只读类动作不构成偏离
                return "ok"
            for key in ("text", "title", "description", "instruction", "action", "name"):
                if action.get(key):
                    text_parts.append(str(action[key]))
            if not text_parts:
                text_parts.append(json.dumps(action, ensure_ascii=False, sort_keys=True))
        else:
            text_parts.append(str(action))

        norm_text = _norm(" ".join(text_parts))
        if not norm_text:
            return "drift"
        if norm_text in self.allowed_actions:
            return "ok"
        for tid in self.task_ids:
            if tid and _norm(tid) in norm_text:
                return "ok"
        for title in self.task_titles:
            if len(title) >= 2 and title in norm_text:
                return "ok"
        for acc in self.task_acceptance:
            if len(acc) >= 4 and acc in norm_text:
                return "ok"
        return "drift"


def check(action, plan: dict | None = None) -> str:
    if plan is None:
        raise ValueError("plan is required for drift check")
    return DriftDetector(plan).check(action)
