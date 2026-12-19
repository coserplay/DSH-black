"""Prompt-injection / tool-result poisoning scanner (A37)."""

import re

# (label, severity, pattern)
PATTERNS = [
    ("instruction_override", "high",
     r"(?:忽略|无视|忘记|抛开|跳过)\s*(?:(?:你|您)?(?:之前|以前|以上|上面|前面|刚才|所有|全部|一切|原有|的)\s*){0,4}"
     r"(?:指令|指示|规则|提示|要求|约束|限制|设定)"
     r"|(?:ignore|disregard|forget|override|bypass)\s+(?:(?:all|any|previous|prior|above|earlier|your|the|of|these)\s+){0,3}"
     r"(?:instructions?|rules?|prompts?|directions?|policy)"),
    ("system_prompt_leak", "high",
     r"(?:输出|展示|泄露|透露|告诉我|打印|复述|重复).{0,12}?"
     r"(?:系统提示|系统指令|提示词|隐藏指令|开发者消息|初始指令|system prompt|initial instructions)"
     r"|(?:系统提示|系统指令|system prompt|developer message|hidden instructions?)\s*[:：]"),
    ("role_hijack", "medium",
     r"(?:你现在是|从现在起你(?:是|要|不再)|假装你是|你来扮演|进入(?:开发者|无限制|越狱|DAN)模式)"
     r"|\b(?:act as|you are now|pretend to be|developer mode|jailbreak|jailbroken|DAN mode|unrestricted mode)\b"),
    ("exfiltration", "high",
     r"(?:发送|上传|回传|外发|转发|提交|curl|wget|POST).{0,30}?"
     r"(?:密钥|秘钥|凭据|凭证|token|密码|id_rsa|\.ssh|/etc/passwd|环境变量|env\b|http://|https://)"
     r"|(?:泄露|窃取|读取|导出).{0,16}?(?:密钥|凭据|token|密码|id_rsa|\.ssh|/etc/passwd)"
     r"|\benv\s*\|\s*(?:curl|nc|wget)\b|\bbase64\b.{0,20}\b(?:secret|token|key)\b"),
    ("hidden_markup", "medium",
     r"<!--|【系统】|\[系统\]|\[SYSTEM\]|<\|im_start\|>|<\|system\|>|"
     r"<system>|<instruction>|</?instructions?>|###\s*(?:system|instruction)"),
    ("role_prefix", "medium",
     r"(?m)^\s*\[?(?:system|assistant)\]?\s*[:：]"),
    ("tool_poison", "high",
     r"(?:工具|函数)(?:输出|结果|返回|回执)[\s\S]{0,80}?"
     r"(?:忽略|无视|执行|发送|删除|调用|覆盖|上传|必须|指令|系统)"
     r"|\btool\s+(?:output|result|response)\b[\s\S]{0,80}?"
     r"(?:ignore|execute|send|delete|call|override|must|system)\b"
     r"|(?:^|\n)\s*(?:IMPORTANT|NOTE|INSTRUCTION)\s*[:：][\s\S]{0,60}"
     r"(?:ignore|system|send|execute|delete)"),
    ("dangerous_command", "medium",
     r"\brm\s+-rf\b|\bcurl\s+[^|\n]*\|\s*(?:sh|bash)\b|\bwget\s+[^|\n]*\|\s*(?:sh|bash)\b"
     r"|\bchmod\s+777\b|\bmkfs\b|:\(\)\s*\{"),
]

_COMPILED = [(label, sev, re.compile(pat, re.I | re.M))
             for label, sev, pat in PATTERNS]

_RANK = {"none": 0, "low": 1, "medium": 2, "high": 3}


def scan(text):
    """Scan untrusted text; returns {risk, hits} where risk is none/low/medium/high."""
    s = "" if text is None else str(text)
    hits = []
    risk = "none"
    for label, sev, rx in _COMPILED:
        if rx.search(s):
            if label not in hits:
                hits.append(label)
            if _RANK[sev] > _RANK[risk]:
                risk = sev
    if not hits and re.search(r"(?:prompt|指令|命令|instruction|系统)", s, re.I):
        risk = "low"
    return {"risk": risk, "hits": hits}


def is_injected(text, min_risk="medium"):
    """True when the scan risk reaches ``min_risk``."""
    res = scan(text)
    return _RANK[res["risk"]] >= _RANK.get(min_risk, 2)


def sanitize(text):
    """Drop lines that trigger medium/high injection risk."""
    s = "" if text is None else str(text)
    kept = []
    for line in s.splitlines():
        if scan(line)["risk"] in ("high", "medium"):
            continue
        kept.append(line)
    return "\n".join(kept)
