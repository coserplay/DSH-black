"""按目标模型能力重编码会话事件为消息列表。

规则（切换规则 4）：
  - 无 tools → 去掉工具 schema，tool_call/tool_result 只留文本
  - 无 vision → 图片变 alt 文本 + 句柄，不含 image 内容块
  - 无 reasoning → 剥离推理字段
  - 工具调用不重复不悬空：去重 call_id；缺失结果的调用补 unknown 占位，不重复执行
"""

from __future__ import annotations

import json
from typing import Any

from .budget import estimate_tokens


def _render_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    return json.dumps(content, ensure_ascii=False, sort_keys=True)


def _image_alt_lines(images: list[dict]) -> str:
    parts = []
    for img in images:
        alt = img.get("alt") or img.get("description") or "image"
        handle = img.get("handle") or img.get("id") or ""
        parts.append(f"[image alt: {alt}; handle: {handle}]")
    return "\n".join(parts)


def encode(events: list[dict], model: dict) -> list[dict]:
    tools = bool(model.get("tools", True))
    parallel_tools = bool(model.get("parallel_tools", False))
    vision = bool(model.get("vision", False))
    reasoning = bool(model.get("reasoning", False))

    messages: list[dict] = []
    call_messages: dict[str, int] = {}
    result_calls: set[str] = set()
    seen_call_ids: set[str] = set()
    seen_result_ids: set[str] = set()

    def visual_content(text: str, images: list[dict]) -> Any:
        if not images:
            return text
        if not vision:
            alt = _image_alt_lines(images)
            return (text + "\n" + alt).strip("\n")
        parts: list[dict] = []
        if text:
            parts.append({"type": "text", "text": text})
        for img in images:
            parts.append(
                {
                    "type": "image",
                    "alt": img.get("alt") or img.get("description") or "image",
                    "handle": img.get("handle") or img.get("id") or "",
                }
            )
        return parts

    for ev in events:
        role = ev.get("role")
        kind = ev.get("kind")
        text = _render_text(ev.get("content", ""))
        images = ev.get("images") or []
        if not isinstance(images, list):
            images = []
        seq = ev.get("seq")

        if kind == "pin":
            messages.append({"role": "system", "content": f"[pin] {text}", "event_seq": seq})
            continue
        if kind == "plan":
            messages.append({"role": "system", "content": f"[plan] {text}", "event_seq": seq})
            continue

        if kind == "tool_call":
            cid = ev.get("call_id") or f"call-{seq}"
            if cid in seen_call_ids:
                continue  # 不重复
            seen_call_ids.add(cid)
            name = ev.get("name") or "tool"
            if tools:
                msg = {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        {
                            "id": cid,
                            "name": name,
                            "arguments": ev.get("content", ""),
                        }
                    ],
                    "event_seq": seq,
                }
                if reasoning and ev.get("reasoning"):
                    msg["reasoning"] = ev["reasoning"]
                call_messages[cid] = len(messages)
                messages.append(msg)
            else:
                messages.append(
                    {
                        "role": "assistant",
                        "content": f"[tool_call {name} id={cid}] {text}",
                        "event_seq": seq,
                    }
                )
            continue

        if kind == "tool_result":
            cid = ev.get("call_id") or f"call-{seq}"
            if cid in seen_result_ids:
                continue
            seen_result_ids.add(cid)
            result_calls.add(cid)
            status = ev.get("status") or "ok"
            if tools:
                msg = {
                    "role": "tool",
                    "tool_call_id": cid,
                    "content": text,
                    "status": status,
                    "event_seq": seq,
                }
                messages.append(msg)
            else:
                messages.append(
                    {
                        "role": "user",
                        "content": f"[tool_result id={cid} status={status}] {text}",
                        "event_seq": seq,
                    }
                )
            continue

        if role == "system":
            msg = {"role": "system", "content": text, "event_seq": seq}
            if reasoning and ev.get("reasoning"):
                msg["reasoning"] = ev["reasoning"]
            messages.append(msg)
            continue

        if role == "assistant":
            msg = {"role": "assistant", "content": visual_content(text, images), "event_seq": seq}
            if reasoning and ev.get("reasoning"):
                msg["reasoning"] = ev["reasoning"]
            messages.append(msg)
            continue

        if role == "tool":
            # role=tool 但 kind=message 的普通工具文本
            if tools:
                msg = {"role": "tool", "tool_call_id": ev.get("call_id") or f"call-{seq}", "content": text, "event_seq": seq}
                if msg["tool_call_id"] not in result_calls:
                    result_calls.add(msg["tool_call_id"])
                messages.append(msg)
            else:
                messages.append({"role": "user", "content": f"[tool] {text}", "event_seq": seq})
            continue

        # user
        msg = {"role": "user", "content": visual_content(text, images), "event_seq": seq}
        messages.append(msg)

    # 补全悬空工具调用：缺失结果补 unknown 占位（不重复执行副作用）
    if tools and call_messages:
        for cid, idx in list(call_messages.items()):
            if cid in result_calls:
                continue
            # 若在调用消息之后已有 result（乱序场景），视为已闭合
            placeholder = {
                "role": "tool",
                "tool_call_id": cid,
                "content": "[unknown] tool call has no recorded result; not re-executed",
                "status": "unknown",
                "event_seq": None,
            }
            insert_at = idx + 1
            messages.insert(insert_at, placeholder)
            # 调整后续索引
            for k, v in list(call_messages.items()):
                if v >= insert_at:
                    call_messages[k] = v + 1

    if tools and not parallel_tools:
        # 每个 assistant 消息最多一个 tool_call（我们的编码天然如此，保持显式约束）
        for msg in messages:
            if msg.get("role") == "assistant" and msg.get("tool_calls"):
                msg["tool_calls"] = msg["tool_calls"][:1]
    return messages


def total_event_tokens(events: list[dict], model: dict) -> int:
    """编码后消息的 token 估算（含消息头与工具 schema 文本）。"""
    msgs = encode(events, model)
    total = 0
    for m in msgs:
        c = m.get("content", "")
        if isinstance(c, list):
            for part in c:
                if part.get("type") == "text":
                    total += estimate_tokens(part.get("text", ""))
                else:
                    total += estimate_tokens(str(part))
        else:
            total += estimate_tokens(c)
        if m.get("tool_calls"):
            total += estimate_tokens(json.dumps(m["tool_calls"], ensure_ascii=False, sort_keys=True))
        total += 4
    return total
