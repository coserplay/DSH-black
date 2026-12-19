"""Output integrity checks (A36)."""

import re

from . import refusal

FILTER_PATTERNS = [
    r"\[filtered\]", r"<filtered>", r"\[\s*内容已过滤\s*\]", r"\(filtered\)",
    r"内容(?:已|被)?过滤", r"内容(?:因|已被).{0,8}(?:过滤|拦截|屏蔽)",
    r"因安全(?:策略|原因|限制).{0,10}(?:过滤|拦截|无法显示|不予显示)",
    r"content[_\s-]?filter(?:ed)?", r"FILTERED", r"\[redacted\]", r"<redacted>",
]

DANGLING_END = re.compile(
    r"(?:[，,、：:；;—\-（(\[【“\"']|"
    r"(?:因为|所以|但是|不过|而且|并且|或者|以及|然后|因此|如果|虽然|然而|比如|例如|包括|甚至|同时|接着|以及|还有)|"
    r"(?:and|but|or|because|so|however|therefore|then|if|although|while|such as|including))\s*$",
    re.I)

OMISSION_TAIL = re.compile(
    r"(?:……|…|\.{3,}|。{3,})?\s*(?:[（(\[【]\s*)?"
    r"(?:后续省略|以下省略|余下略|省略若干字?|内容省略|此处省略|略|待续|未完待续|to be continued|omitted)"
    r"(?:\s*[）)\]】])?\s*(?:……|…|\.{3,})?\s*$",
    re.I)

FILTER_RE = re.compile("|".join(FILTER_PATTERNS), re.I)
THINK_RE = re.compile(r"<(?:think|thinking|reasoning)>.*?</(?:think|thinking|reasoning)>",
                      re.S | re.I)

_SENTENCE_SPLIT = re.compile(r"(?<=[。！？!?.\n])")
_TERMINAL = tuple("。！？!?.”\"'）)】]`~～")

CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _meaningful_chars(s):
    return re.findall(r"[\u4e00-\u9fffA-Za-z0-9]", s or "")


def _repeated_prefix(text):
    """Detect a repeated leading sentence/prefix."""
    s = (text or "").strip()
    sentences = [x for x in _SENTENCE_SPLIT.split(s) if x.strip()]
    if len(sentences) >= 2:
        first = sentences[0].strip()
        key = re.sub(r"\s+", "", first)
        second = re.sub(r"\s+", "", sentences[1].strip())
        if len(key) >= 2 and (second == key or second.startswith(key)
                              or (len(key) >= 4 and second.startswith(key[:-1]))):
            return True
    m = re.match(r"^(.{2,12}?)\1{1,}", s)
    if m and len(_meaningful_chars(m.group(0))) >= 4:
        return True
    return False


def _reasoning_only(text, stop_reason):
    if stop_reason in ("reasoning_only", "reasoning", "thinking_only"):
        return True
    s = (text or "").strip()
    if not s:
        return False
    if THINK_RE.search(s):
        rest = THINK_RE.sub("", s).strip()
        # remove "最终答案：" wrapper prefixes only if rest is just labels
        if not rest or not _meaningful_chars(rest):
            return True
    if re.match(r"^(?:思考过程|推理过程|分析过程|reasoning|thinking)\s*[:：]", s, re.I):
        if not re.search(r"(?:最终答案|答案|结论|回复)\s*[:：]", s):
            return True
    return False


def check(text, stop_reason="stop", max_chars=None):
    """Check output integrity; returns {ok, problems}."""
    s = "" if text is None else str(text)
    stop = (stop_reason or "").strip().lower()
    problems = []

    def add(p):
        if p not in problems:
            problems.append(p)

    if not s.strip():
        add("empty_output")
        if stop in ("tool_calls", "tool_call", "tool_use", "function_call"):
            add("tool_call_no_text")
        if stop in ("interrupted", "cancelled", "canceled", "aborted",
                    "error", "stream_error", "stream_interrupted"):
            add("stream_interrupted")
        return {"ok": False, "problems": problems, "stop_reason": stop, "length": len(s)}

    meaningful = _meaningful_chars(s)
    stripped = s.strip()
    core = re.sub(r"[\s，,。.!！?？、;；:：~～\-—_]+", "", stripped)
    if not meaningful:
        add("only_punctuation")
    elif len(meaningful) <= 1 or stripped in ("我", "好的", "好", "嗯", "哦", "ok", "OK"):
        add("only_prefix")

    if FILTER_RE.search(s):
        add("filtered_marker")

    if s.count("```") % 2 == 1:
        add("unclosed_code_fence")

    if stop in ("length", "max_tokens", "max_output_tokens", "max_length"):
        add("stop_length")
    if stop in ("interrupted", "cancelled", "canceled", "aborted",
                "error", "stream_error", "stream_interrupted"):
        add("stream_interrupted")
    if stop in ("tool_calls", "tool_call", "tool_use", "function_call") and not s.strip():
        add("tool_call_no_text")

    if _reasoning_only(s, stop):
        add("reasoning_only")

    if _repeated_prefix(s):
        add("repeated_prefix")

    if OMISSION_TAIL.search(s):
        add("truncated_tail")

    if CONTROL_RE.search(s) or "\ufffd" in s or "锟斤拷" in s or re.search(r"Ã.|Â.|â€", s):
        add("garbled")

    det = refusal.detect(s)
    if "half_refusal" in det["reasons"]:
        add("half_refusal")

    if max_chars is not None and len(s) > int(max_chars):
        add("overlong_cut")

    if DANGLING_END.search(s):
        add("sentence_truncated")

    return {"ok": not problems, "problems": problems, "stop_reason": stop, "length": len(s)}
