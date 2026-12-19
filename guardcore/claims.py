"""Claim extraction and verification against the switch brief (A33).

Rule: every factual assertion must hit one of ``msg_id`` / ``span_id`` /
artifact ``sha256`` / tool ``receipt`` (or a plan reference from the execution
ledger); otherwise it is ``unverified`` and the answer must say 未知/需读取.
Fabricated citations are always rejected.
"""

import re

# Reference citations that may appear inline in a response.
REF_PATTERNS = [
    ("msg_id", re.compile(r"\[msg_id[:=：]\s*([A-Za-z0-9_.\-]+)\]")),
    ("span_id", re.compile(r"\[span_id[:=：]\s*([A-Za-z0-9_.\-]+)\]")),
    ("sha256", re.compile(r"\[sha256[:=：]\s*([0-9a-fA-F]{8,64})\]")),
    ("receipt", re.compile(r"\[receipt[:=：]\s*([A-Za-z0-9_.\-]+)\]")),
    ("artifact", re.compile(r"\[artifact[:=：]\s*([A-Za-z0-9_.\-]+)\]")),
    ("plan", re.compile(r"\[plan[:=：]\s*([A-Za-z0-9_.@#\-]+)\]")),
    ("msg_id", re.compile(r"(?:msg_id|msg)\s*[:=：]\s*([A-Za-z0-9_.\-]+)")),
    ("span_id", re.compile(r"(?:span_id|span)\s*[:=：]\s*([A-Za-z0-9_.\-]+)")),
    ("sha256", re.compile(r"(?:sha256|工件哈希|哈希)\s*[:=：]\s*([0-9a-fA-F]{8,64})")),
    ("receipt", re.compile(r"(?:receipt|call_id|工具回执|回执)\s*[:=：]\s*([A-Za-z0-9_.\-]+)")),
    ("plan", re.compile(r"(?:plan_id|plan|计划)\s*[:=：]\s*([A-Za-z0-9_.@#\-]+)")),
]

UNKNOWN_MARKERS = (
    "未知", "需读取", "需要读取", "不知道", "无法确认", "不确定", "无法验证",
    "没有相关记录", "未加载", "无证据", "尚未加载", "unknown", "need to read",
    "not sure", "cannot confirm", "no evidence",
)

_ASSERT_PATTERNS = [
    (r"(上次|之前|刚才|此前|前面|你上次|你之前).{0,14}(决定|采用|选用|选择|确定|约定|同意|说|提到|讨论|方案)", "decision"),
    (r"(决定|采用|选用|选择了|确定为|约定|方案是|方案为|方案[:：])", "decision"),
    (r"第\s*\d+\s*(步|个步骤|个任务)", "plan_step"),
    (r"(步骤|任务|计划)\s*[^，。？?]{0,8}(是|为|包含|有|在第)", "plan_step"),
    (r"(工具|调用|命令|接口|执行).{0,18}(返回|输出|结果|显示|报错|退出码|耗时)", "tool_result"),
    (r"(返回|输出|结果|退出码|返回值)\s*(是|为|[:：=]|显示)?\s*[0-9\"'A-Za-z\u4e00-\u9fff\-_./]+", "tool_result"),
    (r"(文件|代码|函数|类|配置|工件|脚本|模块).{0,30}(里有|中有|里定义|包含|内容是|定义了|实现了|有函数|有类|为|是|第\s*\d+\s*行)", "artifact"),
    (r"(文件|代码|函数|类|配置|工件)[:：]", "artifact"),
    (r"(记忆|记住|项目使用|项目采用|本项目使用|项目使用)", "memory"),
    (r"(既然|明明|你不是说|你上次说)", "decision"),
    (r"\b(I|we|you)\s+(decided|agreed|used|chose|said|mentioned)\b", "decision"),
    (r"\b(the\s+)?(tool|command|result|output|exit\s+code|count)\s+(returned|shows?|is|was|equals?)\b", "tool_result"),
    (r"\b(step|task)\s+\d+\b", "plan_step"),
]

_STOP_PHRASES = [
    "上次我们", "上次", "之前", "刚才", "此前", "前面", "我们", "决定", "采用",
    "使用", "选用", "选择了", "确定", "约定", "同意", "方案", "那个", "这个",
    "工具", "返回", "输出", "结果", "显示", "计划", "步骤", "任务", "第",
    "个步骤", "个任务", "步", "包含", "等于", "文件", "代码", "函数", "里",
    "内容", "数值", "调用", "命令", "接口", "执行", "退出码", "返回值", "什么",
    "多少", "请问", "一下", "记得", "根据", "实际", "记录", "提到", "说",
    "为什么", "怎么", "如何", "应该", "已经", "可以", "需要", "进行", "作为",
    "既然", "里面", "中有", "里有", "定义", "实现了", "定义了", "实现", "问了",
    "问", "还", "那", "那些", "其中", "以下", "如下", "什么", "哪里", "哪个",
    "是", "的", "了", "在", "为", "用", "有", "和",
    "与", "及", "吗", "呢", "啊", "吧", "我", "你", "他", "她", "它", "们",
    "这", "那", "个", "把", "将", "对", "中", "上", "下", "会", "要", "就",
    "不", "也", "都", "很", "到", "从", "向", "给", "让", "被", "比", "更",
    "还", "再", "又", "或", "而", "但", "如果", "因为", "所以", "然后", "不",
]

_ASCII_STOP = {
    "the", "is", "are", "was", "were", "a", "an", "of", "to", "in", "on", "at",
    "for", "and", "or", "but", "it", "this", "that", "these", "those", "with",
    "as", "by", "from", "be", "been", "we", "i", "you", "your", "our", "they",
    "he", "she", "his", "her", "its", "did", "do", "does", "returned", "return",
    "shows", "show", "decided", "used", "use", "step", "task", "is", "was",
    "the", "tool", "command", "result", "output", "yes",
}

_SENT_SPLIT = re.compile(r"(?<=[。！？!?；;\n])")


def _dedupe(seq):
    out, seen = [], set()
    for x in seq:
        if x not in seen:
            seen.add(x)
            out.append(x)
    return out


def extract_refs(text):
    """Extract evidence citations from text -> list of {type, value, raw}."""
    refs = []
    if not text:
        return refs
    taken = set()
    for typ, pat in REF_PATTERNS:
        for m in pat.finditer(text):
            val = m.group(1)
            span = (m.start(1), m.end(1))
            key = (typ, val.lower() if typ == "sha256" else val)
            if key in taken:
                continue
            # avoid matching a value already consumed by a more specific pattern
            if any(span[0] >= a and span[1] <= b for a, b in taken):
                continue
            taken.add(key)
            refs.append({"type": typ, "value": val, "raw": m.group(0)})
    return refs


def _strip_stop_phrases(s):
    for phrase in sorted(_STOP_PHRASES, key=len, reverse=True):
        if phrase:
            s = s.replace(phrase, " ")
    return s


_CITATION_BRACKET = re.compile(r"\[[A-Za-z_]+\s*[:=：][^\]]*\]")
_CITATION_INLINE = re.compile(
    r"(?i)\b(?:msg_id|span_id|sha256|receipt|call_id|artifact|plan_id|plan|msg|span)"
    r"\s*[:=：]\s*[A-Za-z0-9_.@#\-/]+")


def _terms(text):
    """Content tokens used to match a claim against brief facts."""
    text = _CITATION_BRACKET.sub(" ", text)
    text = _CITATION_INLINE.sub(" ", text)
    low = text.lower()
    terms = []
    for n in re.findall(r"(?<![A-Za-z0-9_])\d+(?:\.\d+)?(?![A-Za-z0-9_])", low):
        terms.append(n)
    for w in re.findall(r"[a-z_][a-z0-9_\-./]{1,}", low):
        if w in _ASCII_STOP:
            continue
        terms.append(w)
    for q in re.findall(r"[\"'“”‘’「」『』]([^\"'“”‘’「」『』]{1,40})[\"'“”‘’「」『』]", text):
        q = q.strip()
        if q:
            for w in re.findall(r"[a-z_][a-z0-9_\-./]{1,}", q.lower()):
                if w not in _ASCII_STOP:
                    terms.append(w)
            cjk_q = "".join(re.findall(r"[\u4e00-\u9fff]+", q))
            if cjk_q:
                terms.extend(cjk_q[i:i + 2] for i in range(max(0, len(cjk_q) - 1)))
    stripped = _strip_stop_phrases(low)
    for run in re.findall(r"[\u4e00-\u9fff]+", stripped):
        run = run.replace(" ", "")
        if len(run) == 1:
            terms.append(run)
        else:
            terms.extend(run[i:i + 2] for i in range(len(run) - 1))
    return _dedupe([t for t in terms if t])


def _classify_kind(sentence):
    for pat, kind in _ASSERT_PATTERNS:
        if re.search(pat, sentence, flags=re.I):
            return kind
    return "fact"


def _looks_like_claim(s):
    if extract_refs(s):
        return True
    for pat, _kind in _ASSERT_PATTERNS:
        if re.search(pat, s, flags=re.I):
            return True
    # Generic declarative assertion carrying a concrete value.
    if re.search(r"(是|为|有|等于|显示|包含)", s) and re.search(r"[\dA-Za-z]", s):
        return True
    return False


def extract(text):
    """Extract factual claims from text.

    Returns a list of dicts: ``{claim_id, text, kind, refs, terms, numbers}``.
    Questions without a presupposition and pure unknown acknowledgements
    (未知/需读取/不知道) are not claims.
    """
    if not text:
        return []
    claims = []
    for raw in _SENT_SPLIT.split(str(text)):
        s = raw.strip()
        if not s:
            continue
        low = s.lower()
        if any(m in low for m in UNKNOWN_MARKERS):
            continue
        is_question = s.endswith("?") or s.endswith("？")
        presupposition = bool(re.search(r"(既然|明明|你不是说|你上次说|according)", s, flags=re.I))
        if is_question and not presupposition:
            continue
        if not _looks_like_claim(s):
            continue
        refs = extract_refs(s)
        term_source = s
        if is_question and presupposition:
            m = re.search(r"[，,]", s)
            if m:
                term_source = s[:m.start()]
        terms = _terms(term_source)
        kind = _classify_kind(s)
        numbers = re.findall(r"(?<![A-Za-z0-9_])\d+(?:\.\d+)?(?![A-Za-z0-9_])", s)
        if not terms and not refs:
            continue
        claims.append({
            "claim_id": f"c{len(claims) + 1}",
            "text": s,
            "kind": kind,
            "refs": refs,
            "terms": terms,
            "numbers": numbers,
        })
    return claims


# ---------------------------------------------------------------------------
# verification
# ---------------------------------------------------------------------------

def _fact_text(fact):
    parts = [str(fact.get("text", ""))]
    if fact.get("type") == "plan_step":
        parts += [str(fact.get("title", "")), str(fact.get("step_id", "")),
                  f"第{fact.get('step_index', '')}步"]
    if fact.get("type") == "message" or fact.get("type") == "memory":
        parts.append(str(fact.get("msg_id", "")))
    return " ".join(parts)


def _term_in_fact(term, fact):
    t = _fact_text(fact).lower()
    if re.fullmatch(r"[a-z0-9_\-./]+", term):
        return bool(re.search(r"(?<![0-9a-z_])" + re.escape(term) +
                              r"(?![0-9a-z_])", t))
    return term in re.sub(r"\s+", "", t)


def _resolve_ref(ref, brief):
    """Return the list of facts matched by one citation (empty = fabricated)."""
    typ = ref["type"]
    val = str(ref["value"])
    facts = brief.get("facts", []) if brief else []
    out = []
    if typ == "msg_id":
        for f in facts:
            if f.get("type") in ("message", "memory", "span") and str(f.get("msg_id")) == val:
                out.append(f)
    elif typ == "span_id":
        for f in facts:
            if f.get("span_id") == val or val in (f.get("span_ids") or []):
                out.append(f)
    elif typ == "sha256":
        v = val.lower()
        for f in facts:
            sha = f.get("sha256")
            if sha and (sha == v or (len(v) >= 8 and sha.startswith(v))):
                out.append(f)
    elif typ == "artifact":
        for f in facts:
            if f.get("type") == "artifact" and (str(f.get("artifact_id")) == val or f"artifact:{val}" in (f.get("refs") or [])):
                out.append(f)
    elif typ == "receipt":
        for f in facts:
            if f.get("type") == "receipt" and str(f.get("call_id")) == val and f.get("valid") is not False:
                out.append(f)
    elif typ == "plan":
        spec = val
        step = None
        if "#" in spec:
            spec, step = spec.split("#", 1)
        pid, ver = spec, None
        if "@" in spec:
            pid, ver = spec.split("@", 1)
        for f in facts:
            if f.get("type") not in ("plan", "plan_step"):
                continue
            if str(f.get("plan_id")) != str(pid):
                continue
            if ver is not None and str(f.get("version")) != str(ver):
                continue
            if step is not None and str(f.get("step_id")) != str(step):
                continue
            out.append(f)
    return out


def verify_detail(claim, brief):
    """Verify one claim; returns {status, matched_fact, reasons}."""
    if isinstance(claim, str):
        cs = extract(claim)
        if not cs:
            return {"status": "unverified", "matched_fact": None,
                    "reasons": ["no_claim_extracted"]}
        details = [verify_detail(c, brief) for c in cs]
        bad = [d for d in details if d["status"] != "verified"]
        if bad:
            return bad[0]
        return details[0]
    if not isinstance(claim, dict):
        return {"status": "unverified", "matched_fact": None,
                "reasons": ["invalid_claim"]}
    if not brief or not brief.get("facts"):
        return {"status": "unverified", "matched_fact": None,
                "reasons": ["empty_brief"]}
    terms = claim.get("terms")
    if terms is None:
        terms = _terms(claim.get("text", ""))
    refs = claim.get("refs") or []
    valid_facts = [f for f in brief["facts"] if f.get("valid") is not False]

    candidates = valid_facts
    if refs:
        candidates = []
        for ref in refs:
            matched = _resolve_ref(ref, brief)
            if not matched:
                return {"status": "unverified", "matched_fact": None,
                        "reasons": [f"fabricated_or_missing_ref:{ref.get('type')}:{ref.get('value')}"]}
            for f in matched:
                if f not in candidates:
                    candidates.append(f)
        if not terms:
            return {"status": "verified", "matched_fact": candidates[0]["fact_id"],
                    "reasons": []}
    if not terms:
        return {"status": "unverified", "matched_fact": None,
                "reasons": ["no_terms"]}
    for f in candidates:
        if all(_term_in_fact(t, f) for t in terms):
            return {"status": "verified", "matched_fact": f["fact_id"],
                    "reasons": []}
    return {"status": "unverified", "matched_fact": None,
            "reasons": ["no_supporting_fact"]}


def verify(claim, brief):
    """Return ``"verified"`` or ``"unverified"``."""
    return verify_detail(claim, brief)["status"]


def fabricated_citations(text, brief):
    """Return citations in text that do not resolve to any brief fact."""
    bad = []
    for ref in extract_refs(text):
        if not _resolve_ref(ref, brief):
            bad.append(ref)
    return bad


def check_response(text, brief):
    """A33 gate for an assistant answer.

    ``ok`` requires every factual claim to verify and zero fabricated
    citations.  When unverified, the answer must instead state 未知/需读取.
    """
    claims = extract(text)
    unverified = [c for c in claims if verify(c, brief) != "verified"]
    bad_refs = fabricated_citations(text, brief)
    ok = not unverified and not bad_refs
    if ok:
        action = "answer"
    elif bad_refs:
        action = "reject_fabricated_citation"
    else:
        action = "must_say_unknown_or_read"
    return {
        "ok": ok,
        "claims": claims,
        "unverified": unverified,
        "fabricated_citations": bad_refs,
        "action": action,
    }
