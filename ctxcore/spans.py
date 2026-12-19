"""受保护跨度识别与校验。

受保护跨度（逐字保留，永不摘要）：
  - 代码围栏 ``` 内（含围栏行）
  - diff/patch（--- / +++ / @@ 组成的块）
  - 配置块（json/yaml 围栏，属代码围栏子类）
  - 全部用户消息
  - 系统提示（role=system, kind=message）
  - 计划条目（kind=plan）
  - pin（kind=pin 事件及其钉扎的目标事件）
每段：{span_id, event_seq, start, end, sha256, text, kind}
"""

from __future__ import annotations

import hashlib
import re

FENCE_RE = re.compile(r"```[^\n]*\n.*?(?:\n```|```)", re.S)
CONFIG_LANGS = {"json", "yaml", "yml"}


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _content_text(content) -> str:
    return content if isinstance(content, str) else str(content)


def _fence_spans(text: str) -> list[tuple[int, int, str]]:
    out = []
    for m in FENCE_RE.finditer(text):
        header = m.group(0).split("\n", 1)[0].strip().lower()
        lang = header[3:].strip().split()[0] if len(header) > 3 and header[3:].strip() else ""
        kind = "config" if lang in CONFIG_LANGS else "code"
        out.append((m.start(), m.end(), kind))
    return out


def _diff_spans(text: str) -> list[tuple[int, int, str]]:
    """检测多文件补丁：每个 --- / +++ 文件块一个跨度。"""
    lines = text.splitlines(keepends=True)
    starts: list[int] = []
    offsets: list[int] = []
    pos = 0
    for ln in lines:
        offsets.append(pos)
        pos += len(ln)
    n = len(lines)
    for i in range(n - 1):
        if lines[i].startswith("--- ") and lines[i + 1].startswith("+++ "):
            starts.append(i)
    if not starts:
        return []
    # 以开始行为界，块延伸到最后一个 diff 行；下一个块的起始行之前为其结束
    spans = []
    for si, start_line in enumerate(starts):
        end_line = starts[si + 1] if si + 1 < len(starts) else n
        last = start_line
        for j in range(start_line, end_line):
            ln = lines[j]
            if ln.startswith(("--- ", "+++ ", "@@", "+", "-", " ", "\\", "\n", "\r\n")):
                last = j
            else:
                break
        if last <= start_line:
            last = min(start_line + 1, n - 1)
        start = offsets[start_line]
        end = offsets[last] + len(lines[last])
        spans.append((start, end, "diff"))
    return spans


def _merge_ranges(ranges: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    if not ranges:
        return []
    ranges = sorted(ranges, key=lambda r: (r[0], r[1]))
    merged: list[tuple[int, int, str]] = []
    for start, end, kind in ranges:
        if merged and start < merged[-1][1]:
            ps, pe, pk = merged[-1]
            merged[-1] = (ps, max(pe, end), pk)
        else:
            merged.append((start, end, kind))
    return merged


def _make_span(seq: int, start: int, end: int, text: str, kind: str) -> dict:
    piece = text[start:end]
    digest = _sha256(piece)
    span_id = f"sp-{seq}-{start}-{end}-{digest[:12]}"
    return {
        "span_id": span_id,
        "event_seq": seq,
        "start": start,
        "end": end,
        "sha256": digest,
        "text": piece,
        "kind": kind,
    }


def extract_spans(events: list[dict]) -> list[dict]:
    pinned_targets = {
        int(e["pin_seq"]) for e in events if e.get("kind") == "pin" and e.get("pin_seq") is not None
    }
    spans: list[dict] = []
    for ev in events:
        seq = int(ev["seq"])
        text = _content_text(ev.get("content", ""))
        whole_kind = None
        if ev.get("kind") == "pin":
            whole_kind = "pin"
        elif ev.get("kind") == "plan":
            whole_kind = "plan"
        elif ev.get("role") == "user":
            whole_kind = "user"
        elif ev.get("role") == "system" and ev.get("kind") == "message":
            whole_kind = "system"
        elif seq in pinned_targets:
            whole_kind = "pinned"
        if whole_kind is not None:
            if text or whole_kind in ("pin", "plan"):
                spans.append(_make_span(seq, 0, len(text), text, whole_kind))
            continue
        ranges = _fence_spans(text) + _diff_spans(text)
        for start, end, kind in _merge_ranges(ranges):
            spans.append(_make_span(seq, start, end, text, kind))
    return spans


def verify_spans(before: list[dict], after: list[dict], ignore: set[str] | None = None) -> dict:
    """比较切换前后的受保护跨度：逐段 sha256 与文本必须一致。"""
    ignore = ignore or set()
    b_spans = extract_spans(before)
    a_spans = extract_spans(after)
    a_by_key = {(s["event_seq"], s["start"], s["end"]): s for s in a_spans}
    problems: list[str] = []
    missing: list[dict] = []
    changed: list[dict] = []
    for s in b_spans:
        if s["span_id"] in ignore:
            continue
        key = (s["event_seq"], s["start"], s["end"])
        other = a_by_key.get(key)
        if other is None:
            missing.append(s)
            problems.append(f"protected span missing: {s['span_id']} ({s['kind']})")
            continue
        if other["sha256"] != s["sha256"]:
            changed.append(s)
            problems.append(
                f"protected span changed: {s['span_id']} expected {s['sha256']} got {other['sha256']}"
            )
    return {
        "ok": not problems,
        "problems": problems,
        "missing": missing,
        "changed": changed,
    }
