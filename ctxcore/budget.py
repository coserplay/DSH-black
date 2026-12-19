"""token 估算与预算判断（确定性、无第三方依赖）。"""

from __future__ import annotations

import json
import math
from typing import Any


def estimate_tokens(text: Any) -> int:
    """粗略 token 估算：CJK/宽字符约 1 token，ASCII 约 4 字符 1 token。"""
    if text is None:
        return 0
    if not isinstance(text, str):
        text = json.dumps(text, ensure_ascii=False, sort_keys=True)
    if not text:
        return 0
    wide = 0
    ascii_count = 0
    for ch in text:
        if ord(ch) < 128:
            ascii_count += 1
        else:
            wide += 1
    return int(math.ceil(wide + ascii_count / 4.0))


def _content_tokens(content: Any) -> int:
    if isinstance(content, str):
        return estimate_tokens(content)
    if isinstance(content, list):
        total = 0
        for part in content:
            if isinstance(part, dict):
                if part.get("type") == "text":
                    total += estimate_tokens(part.get("text", ""))
                elif part.get("type") == "image":
                    total += 4 + estimate_tokens(str(part.get("alt", "")))
                else:
                    total += estimate_tokens(part)
            else:
                total += estimate_tokens(part)
        return total
    return estimate_tokens(content)


def message_tokens(messages: list[dict]) -> int:
    total = 0
    for msg in messages:
        total += 4  # 消息头开销
        total += _content_tokens(msg.get("content", ""))
        if msg.get("reasoning"):
            total += estimate_tokens(msg["reasoning"])
        for tc in msg.get("tool_calls", []) or []:
            total += estimate_tokens(json.dumps(tc, ensure_ascii=False, sort_keys=True))
    return total


def fits(messages: list[dict], model: dict) -> bool:
    """消息 token + 最大输出预留 <= 上下文窗口。"""
    limit = int(model["context_window"]) - int(model["max_output"])
    return message_tokens(messages) <= limit
