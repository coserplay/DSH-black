"""指定计划解析：版本号 / plan_id / 名称 / 「这个计划」/ 最近已批准；歧义给候选，无匹配列可用。"""

from __future__ import annotations

import copy
import re

REFERENCE_PATTERNS = (
    "这个计划",
    "该计划",
    "此计划",
    "刚才的计划",
    "上一个计划",
    "上个计划",
    "刚才那个计划",
    "继续这个计划",
    "接着做",
    "继续",
)
VERSION_RE = re.compile(r"(?:v|ver\.?|version|版本|第)\s*(\d+)\s*版?", re.I)


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).lower()


def _candidate(plan: dict) -> dict:
    return {
        "plan_id": plan["plan_id"],
        "version": int(plan["version"]),
        "title": plan.get("title", ""),
        "hash": plan.get("hash"),
    }


def _latest_approved_for(plan_id: str, approved: list[dict]) -> dict | None:
    matches = [p for p in approved if p["plan_id"] == plan_id]
    if not matches:
        return None
    return max(matches, key=lambda p: (int(p["version"]), int(p.get("approval_seq") or 0)))


def _available(approved: list[dict]) -> list[dict]:
    latest: dict[str, dict] = {}
    for p in approved:
        cur = latest.get(p["plan_id"])
        if cur is None or int(p["version"]) > int(cur["version"]) or (
            int(p["version"]) == int(cur["version"])
            and int(p.get("approval_seq") or 0) > int(cur.get("approval_seq") or 0)
        ):
            latest[p["plan_id"]] = p
    return [_candidate(p) for p in sorted(latest.values(), key=lambda x: x["plan_id"])]


def resolve(text: str, plans: list[dict]) -> dict:
    """返回 {plan, version} 或 {candidates}（无匹配时另附 available）。"""
    plans = list(plans or [])
    approved = [p for p in plans if p.get("status") == "approved"]
    drafts = [p for p in plans if p.get("status") == "draft"]
    archived = [p for p in plans if p.get("status") == "archived"]
    raw = str(text or "")
    norm = _norm(raw)

    # 1. 版本号
    versions: list[int] = []
    for m in VERSION_RE.finditer(raw):
        v = int(m.group(1))
        if v not in versions:
            versions.append(v)

    # 2. 显式 plan_id
    id_hits = sorted({p["plan_id"] for p in approved if _norm(p["plan_id"]) and _norm(p["plan_id"]) in norm})
    # plan_id 本身可能出现在草稿/归档中
    draft_id_hits = sorted(
        {p["plan_id"] for p in drafts if _norm(p["plan_id"]) and _norm(p["plan_id"]) in norm}
    )
    archived_id_hits = sorted(
        {p["plan_id"] for p in archived if _norm(p["plan_id"]) and _norm(p["plan_id"]) in norm}
    )

    # 3. 名称/标题匹配（仅在已批准中）
    title_hits = []
    for p in approved:
        t = _norm(p.get("title", ""))
        if t and (t in norm or (len(norm) >= 2 and norm in t)):
            title_hits.append(p)
    draft_title_hits = [p for p in drafts if _norm(p.get("title", "")) and _norm(p.get("title", "")) in norm]
    archived_title_hits = [p for p in archived if _norm(p.get("title", "")) and _norm(p.get("title", "")) in norm]

    def match_result(p, matched_by):
        return {
            "plan": copy.deepcopy(p),
            "version": int(p["version"]),
            "hash": p.get("hash"),
            "matched_by": matched_by,
        }

    def no_match(extra_msg=""):
        msg = "没有匹配的可用计划"
        if extra_msg:
            msg += "：" + extra_msg
        avail = _available(approved)
        if avail:
            msg += "；可用计划：" + ", ".join(f"{a['plan_id']} v{a['version']} {a['title']}".strip() for a in avail)
        return {"candidates": [], "available": avail, "message": msg}

    # 文本明确提到已废弃/草稿且没有已批准命中 → 直接说明，不用别的计划版本顶替
    if (archived_id_hits or archived_title_hits) and not (id_hits or title_hits):
        return no_match("匹配到已废弃计划")
    if (draft_id_hits or draft_title_hits) and not (id_hits or title_hits):
        return no_match("匹配到草稿计划，尚未批准")

    # 指定版本号
    if versions:
        version = versions[0]
        pool = [p for p in approved if int(p["version"]) == version]
        if id_hits:
            pool = [p for p in pool if p["plan_id"] in id_hits]
        elif title_hits:
            title_ids = {p["plan_id"] for p in title_hits}
            pool = [p for p in pool if p["plan_id"] in title_ids]
        if len(pool) == 1:
            return match_result(pool[0], "version")
        if len(pool) > 1:
            return {
                "candidates": [_candidate(p) for p in sorted(pool, key=lambda x: x["plan_id"])],
                "question": f"有多个计划存在 v{version}，请选择要执行的计划",
            }
        draft_match = [p for p in drafts if int(p["version"]) == version]
        if draft_match:
            return no_match("该版本仍是草稿，尚未批准")
        archived_match = [p for p in archived if int(p["version"]) == version]
        if archived_match:
            return no_match("该版本已废弃/归档")
        return no_match(f"没有 v{version} 版本的已批准计划")

    # 显式 plan_id
    if id_hits:
        if len(id_hits) == 1:
            p = _latest_approved_for(id_hits[0], approved)
            if p is not None:
                return match_result(p, "plan_id")
        if len(id_hits) > 1:
            cands = []
            for pid in id_hits:
                p = _latest_approved_for(pid, approved)
                if p is not None:
                    cands.append(_candidate(p))
            if len(cands) == 1:
                p = _latest_approved_for(cands[0]["plan_id"], approved)
                return match_result(p, "plan_id")
            return {"candidates": cands, "question": "匹配到多个计划 id，请选择要执行的计划"}
    if draft_id_hits and not id_hits:
        return no_match("匹配到草稿计划，尚未批准")
    if archived_id_hits and not id_hits:
        return no_match("匹配到已废弃计划")

    # 名称匹配
    if title_hits:
        plan_ids = sorted({p["plan_id"] for p in title_hits})
        if len(plan_ids) == 1:
            p = _latest_approved_for(plan_ids[0], approved)
            return match_result(p, "title")
        cands = [_candidate(_latest_approved_for(pid, approved)) for pid in plan_ids]
        return {"candidates": cands, "question": "匹配到多个同名计划，请选择要执行的计划"}
    if draft_title_hits and not title_hits:
        return no_match("匹配到草稿计划，尚未批准")
    if archived_title_hits and not title_hits:
        return no_match("匹配到已废弃计划")

    # 指代 / 最近已批准
    if any(pat in raw for pat in REFERENCE_PATTERNS) or norm in ("继续", "next", "continue"):
        if not approved:
            return no_match("没有已批准计划可供指代")
        target = max(approved, key=lambda p: (int(p.get("approval_seq") or 0), float(p.get("approved_at") or 0)))
        return match_result(target, "reference")

    return no_match()
