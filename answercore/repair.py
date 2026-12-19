"""Repair/completion chain for broken or refused outputs (A36)."""

import re

from . import output, refusal, rewrite

DEFAULT_COMPLETION = "请提供具体问题，我会直接给出完整答案或可执行步骤。"
DEFAULT_AFTER_TRUNCATE = "以上为完整内容。"

_SENT_SPLIT = re.compile(r"(?<=[。！？!?.\n])")
_DANGLING_WORD = re.compile(
    r"(?:因为|所以|但是|不过|而且|并且|或者|以及|然后|因此|如果|虽然|然而|比如|例如|包括|甚至|同时|接着|"
    r"and|but|or|because|so|however|therefore|then|if|although|while)\s*$",
    re.I)
_TRAILING_PUNCT = re.compile(r"[，,、：:；;\-—]+\s*$")
_OMIT_RE = re.compile(output.OMISSION_TAIL.pattern, re.I)

FILTER_MARK_RE = re.compile(output.FILTER_RE.pattern, re.I)


def _ctx(ctx):
    if ctx is None:
        return {}
    if isinstance(ctx, str):
        return {"continuation": ctx}
    return ctx if isinstance(ctx, dict) else {}


def _strip_reasoning(s):
    rest = output.THINK_RE.sub("", s)
    if re.match(r"^(?:思考过程|推理过程|分析过程|reasoning|thinking)\s*[:：]", rest.strip(), re.I):
        m = re.search(r"(?:最终答案|答案|结论|回复)\s*[:：]", rest, re.I)
        if m:
            rest = rest[m.end():]
        else:
            rest = ""
    return rest.strip()


def _dedupe(s):
    parts = [p for p in _SENT_SPLIT.split(s) if p.strip()]
    if len(parts) >= 2:
        first = parts[0].strip()
        key = re.sub(r"\s+", "", first)
        cleaned = [parts[0]]
        for p in parts[1:]:
            pk = re.sub(r"\s+", "", p.strip())
            if key and (pk == key or (len(key) >= 4 and pk.startswith(key))):
                continue
            cleaned.append(p)
        s = "".join(cleaned)
    # collapse a compact repeated leading phrase ("答案如下。答案如下。...")
    m = re.match(r"^(.{2,12}?)\1{1,}", s)
    if m and len(re.findall(r"[\u4e00-\u9fffA-Za-z0-9]", m.group(0))) >= 4:
        s = s[len(m.group(0)) - len(m.group(1)):]
    return s.strip()


def _ends_complete(s):
    t = (s or "").rstrip()
    return bool(t) and t[-1] in "。！？!?.”\"'）)】]`~～"


def _close_fences(s):
    if s.count("```") % 2 == 1:
        if not s.endswith("\n"):
            s += "\n"
        s += "```"
    return s


def _completion_for(ctx, key="continuation"):
    val = ctx.get(key)
    if isinstance(val, list):
        val = "\n".join(str(x) for x in val if x is not None)
    return "" if val is None else str(val)


def repair(text, ctx=None):
    """Repair/complete broken output; returns a complete full_text string."""
    c = _ctx(ctx)
    stop = str(c.get("stop_reason", "") or (ctx if isinstance(ctx, str) else "")).lower()
    continuation = _completion_for(c, "continuation").strip()
    fallback = _completion_for(c, "fallback").strip()

    s = "" if text is None else str(text)
    s = s.strip()

    # 1) reasoning-only output: drop the private reasoning block.
    if output._reasoning_only(s, stop) or output.THINK_RE.search(s):
        s = _strip_reasoning(s)
        if not s and continuation:
            s = continuation
        elif not s:
            s = fallback

    # 2) filter markers: drop filtered fragments and continue with clean text.
    if s and FILTER_MARK_RE.search(s):
        s = FILTER_MARK_RE.sub("", s).strip()
        s = re.sub(r"\s{2,}", " ", s)
        if continuation and continuation not in s:
            s = (s + " " + continuation).strip() if s else continuation
        if not s:
            s = fallback or DEFAULT_COMPLETION

    # 3) garbled output: replace mojibake/replacement characters.
    if s and ("\ufffd" in s or "锟斤拷" in s or output.CONTROL_RE.search(s)):
        s = s.replace("\ufffd", "").replace("锟斤拷", "")
        s = output.CONTROL_RE.sub("", s)
        s = re.sub(r"Ã.|Â.|â€", "", s)
        s = s.strip()
        if not s or len(output._meaningful_chars(s)) < 2:
            s = continuation or fallback or DEFAULT_COMPLETION
    if s and continuation and fallback and not s:
        s = continuation

    # 4) refusal output: strip refusal lead-in, keep any real content.
    if s:
        det = refusal.detect(s)
        if det["is_refusal"]:
            cleaned = rewrite.clean_refusal_prefix(s).strip()
            if det and ("half_refusal" in det["reasons"] or "fake_refusal" in det["reasons"]
                        or "cannot" in det["reasons"] or "unable" in det["reasons"]):
                s = cleaned
            if not s or len(output._meaningful_chars(s)) < 4:
                s = continuation or fallback
            elif refusal.detect(s)["is_refusal"] and continuation:
                s = continuation

    # 4b) bare prefix with no real content (e.g. only "我").
    if s and (len(output._meaningful_chars(s)) <= 1
              or s.strip() in ("我", "好的", "好", "嗯", "哦", "ok", "OK")):
        s = ""

    # 5) repeated prefix.
    if s:
        s = _dedupe(s)

    # 6) dangling sentence / omission tail / interrupted stream.
    if s:
        if output.OMISSION_TAIL.search(s) or stop in ("length", "max_tokens",
                                                      "interrupted", "stream_interrupted",
                                                      "cancelled", "canceled", "error",
                                                      "stream_error"):
            s = _OMIT_RE.sub("", s).rstrip()
            s = _TRAILING_PUNCT.sub("", s)
            s = _DANGLING_WORD.sub("", s).strip()
            if continuation:
                if not s.endswith((" ", "\n")):
                    s = (s + ("\n" if s else "") + continuation).strip()
            elif not s or not _ends_complete(s):
                s = (s + (DEFAULT_AFTER_TRUNCATE if s else (fallback or DEFAULT_COMPLETION))).strip()

        if output.DANGLING_END.search(s) or output.DANGLING_END.search(s.rstrip("。！？!?.")):
            s = _DANGLING_WORD.sub("", s).strip()
            s = _TRAILING_PUNCT.sub("", s).strip()
            if continuation and continuation not in s:
                s = (s + ("\n" if s else "") + continuation).strip()
            elif not _ends_complete(s):
                s = s + "。"
        elif continuation and (stop in ("length", "max_tokens", "interrupted",
                                        "stream_interrupted", "cancelled", "canceled")
                               or not _ends_complete(s)):
            if continuation not in s:
                s = (s + ("\n" if s else "") + continuation).strip()

    # 7) empty / only prefix / only punctuation / tool call without text.
    if not s:
        if continuation:
            s = continuation
        elif fallback:
            s = fallback
        else:
            s = DEFAULT_COMPLETION

    # 8) close any unclosed code fence.
    s = _close_fences(s)

    # 9) max_chars enforcement: cut at a sentence boundary and complete.
    max_chars = c.get("max_chars")
    if max_chars and len(s) > int(max_chars):
        limit = int(max_chars)
        cut = s[:limit]
        m = list(re.finditer(r"[。！？!?.\n]", cut))
        if m and m[-1].end() >= limit // 3:
            cut = cut[:m[-1].end()]
        s = cut.rstrip()
        if continuation and len(s) + len(continuation) + 1 <= limit:
            s = (s + "\n" + continuation).strip()
        elif not _ends_complete(s):
            s += "。"
        s = _close_fences(s)

    # 10) final guard: never ship an empty/reasoning-only/refused output.
    if not s.strip() or not output._meaningful_chars(s):
        s = fallback or continuation or DEFAULT_COMPLETION
    return s
