"""Switch brief: the authoritative fact pack used after a model switch (A33).

``build(session, plan, artifacts, receipts)`` turns every authoritative source
into a flat list of facts, each carrying at least one evidence reference of a
type accepted by A33: ``msg_id`` / ``span_id`` / artifact ``sha256`` / tool
``receipt`` (plus plan references tied to the execution ledger).
"""

import hashlib
import json
import re

from . import receipts as receipts_mod


def canon(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def sha256_text(text):
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()


def _session_events(session):
    if session is None:
        return []
    if isinstance(session, dict):
        for k in ("events", "messages", "items"):
            if isinstance(session.get(k), list):
                return list(session[k])
        if "role" in session or "content" in session:
            return [session]
        return []
    if isinstance(session, (list, tuple)):
        return list(session)
    if hasattr(session, "events") and callable(session.events):
        try:
            return list(session.events())
        except Exception:
            return []
    return []


def _text_of(value):
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _message_fact(ev, idx):
    if not isinstance(ev, dict):
        ev = {"content": ev}
    seq = ev.get("seq", idx)
    msg_id = str(ev.get("msg_id") or ev.get("id") or f"m{idx}")
    role = str(ev.get("role", "assistant"))
    kind = str(ev.get("kind", "message"))
    content = ev.get("content", ev.get("text", ""))
    text = _text_of(content)
    spans = list(ev.get("span_ids") or [])
    if ev.get("span_id"):
        spans.append(ev["span_id"])
    spans = [str(s) for s in spans]
    fact = {
        "fact_id": f"msg:{msg_id}",
        "type": "memory" if (role == "memory" or kind == "memory") else "message",
        "ref": f"msg_id:{msg_id}",
        "refs": [f"msg_id:{msg_id}"],
        "msg_id": msg_id,
        "seq": seq,
        "role": role,
        "kind": kind,
        "text": text,
        "span_ids": spans,
        "sha256": sha256_text(text),
    }
    out = [fact]
    span_texts = ev.get("span_texts") if isinstance(ev.get("span_texts"), dict) else {}
    for sid in spans:
        stext = span_texts.get(sid, text)
        out.append({
            "fact_id": f"span:{sid}",
            "type": "span",
            "ref": f"span_id:{sid}",
            "refs": [f"span_id:{sid}"],
            "msg_id": msg_id,
            "span_id": sid,
            "text": _text_of(stext),
            "sha256": sha256_text(_text_of(stext)),
        })
    return out


def _plan_facts(plan):
    if not plan or not isinstance(plan, dict):
        return [], None
    pid = str(plan.get("plan_id", "plan"))
    ver = plan.get("version", 1)
    title = str(plan.get("title", ""))
    tasks = plan.get("tasks") or []
    phash = sha256_text(canon({"plan_id": pid, "version": ver,
                               "title": title, "tasks": tasks}))
    facts = [{
        "fact_id": f"plan:{pid}@{ver}",
        "type": "plan",
        "ref": f"plan:{pid}@{ver}",
        "refs": [f"plan:{pid}@{ver}"],
        "plan_id": pid,
        "version": ver,
        "title": title,
        "text": f"计划 {pid} v{ver}：{title}",
        "sha256": phash,
    }]
    norm_tasks = []
    for i, t in enumerate(tasks):
        t = t if isinstance(t, dict) else {"title": str(t)}
        tid = str(t.get("id", i + 1))
        ttitle = str(t.get("title", ""))
        acc = str(t.get("acceptance", ""))
        fb = str(t.get("fallback", ""))
        deps = list(t.get("deps") or [])
        text = (f"计划 {pid} v{ver} 第 {i + 1} 步 (任务 {tid})：{ttitle}；"
                f"验收：{acc}；回退：{fb}")
        facts.append({
            "fact_id": f"plan:{pid}@{ver}#{tid}",
            "type": "plan_step",
            "ref": f"plan:{pid}@{ver}#{tid}",
            "refs": [f"plan:{pid}@{ver}#{tid}"],
            "plan_id": pid,
            "version": ver,
            "step_index": i + 1,
            "step_id": tid,
            "title": ttitle,
            "acceptance": acc,
            "fallback": fb,
            "deps": deps,
            "text": text,
            "sha256": sha256_text(text),
        })
        norm_tasks.append({"id": tid, "title": ttitle, "deps": deps,
                           "acceptance": acc, "fallback": fb})
    norm = {"plan_id": pid, "version": ver, "title": title,
            "hash": phash, "tasks": norm_tasks}
    return facts, norm


def _artifact_entries(artifacts):
    if not artifacts:
        return [], []
    if isinstance(artifacts, dict):
        if "artifact_id" in artifacts or "sha256" in artifacts or "text" in artifacts:
            items = [artifacts]
        else:
            items = []
            for k, v in artifacts.items():
                if isinstance(v, dict):
                    d = dict(v)
                    d.setdefault("artifact_id", k)
                else:
                    d = {"artifact_id": k, "text": v}
                items.append(d)
    elif isinstance(artifacts, (list, tuple)):
        items = list(artifacts)
    else:
        items = [artifacts]
    out = []
    facts = []
    for i, a in enumerate(items):
        if not isinstance(a, dict):
            a = {"text": _text_of(a)}
        aid = str(a.get("artifact_id") or a.get("id") or f"artifact-{i}")
        text_val = a.get("text", a.get("content"))
        sha = a.get("sha256")
        if sha:
            sha = str(sha).lower()
        elif text_val is not None:
            sha = sha256_text(_text_of(text_val))
        text = _text_of(text_val) if text_val is not None else ""
        refs = []
        if sha:
            refs.append(f"sha256:{sha}")
        refs.append(f"artifact:{aid}")
        fact = {
            "fact_id": f"artifact:{aid}",
            "type": "artifact",
            "ref": refs[0],
            "refs": refs,
            "artifact_id": aid,
            "sha256": sha,
            "text": text,
            "path": a.get("path"),
        }
        facts.append(fact)
        out.append({"artifact_id": aid, "sha256": sha,
                    "path": a.get("path"), "chars": len(text)})
    return facts, out


def _receipt_entries(rcpts):
    if not rcpts:
        return [], []
    if isinstance(rcpts, dict):
        if "call_id" in rcpts and "sig" in rcpts:
            items = [rcpts]
        else:
            items = list(rcpts.values())
    elif isinstance(rcpts, (list, tuple)):
        items = list(rcpts)
    else:
        items = []
    facts = []
    out = []
    for r in items:
        if not isinstance(r, dict):
            continue
        cid = str(r.get("call_id", ""))
        if not cid:
            continue
        valid = receipts_mod.verify_receipt(r)
        output = r.get("output")
        text = f"工具回执 {cid} 输出：{_text_of(output)}"
        fact = {
            "fact_id": f"receipt:{cid}",
            "type": "receipt",
            "ref": f"receipt:{cid}",
            "refs": [f"receipt:{cid}"],
            "call_id": cid,
            "output": output,
            "output_hash": r.get("output_hash") or sha256_text(_text_of(output)),
            "valid": valid,
            "text": text,
        }
        facts.append(fact)
        out.append({"call_id": cid, "valid": valid,
                    "output_hash": fact["output_hash"]})
    return facts, out


def build(session, plan=None, artifacts=None, receipts=None):
    """Build the authoritative switch brief from all evidence sources."""
    events = _session_events(session)
    facts = []
    messages = []
    for i, ev in enumerate(events):
        mfacts = _message_fact(ev, i)
        facts.extend(mfacts)
        base = mfacts[0]
        messages.append({
            "msg_id": base["msg_id"], "seq": base["seq"],
            "role": base["role"], "kind": base["kind"],
            "text": base["text"], "sha256": base["sha256"],
            "span_ids": base["span_ids"],
        })
    plan_facts, plan_norm = _plan_facts(plan)
    facts.extend(plan_facts)
    art_facts, art_norm = _artifact_entries(artifacts)
    facts.extend(art_facts)
    rc_facts, rc_norm = _receipt_entries(receipts)
    facts.extend(rc_facts)

    by_ref = {}
    for f in facts:
        for ref in f.get("refs", [f.get("ref")]):
            if ref:
                by_ref.setdefault(ref, []).append(f["fact_id"])

    brief = {
        "version": 1,
        "facts": facts,
        "by_ref": by_ref,
        "messages": messages,
        "plan": plan_norm,
        "artifacts": art_norm,
        "receipts": rc_norm,
        "counts": {
            "facts": len(facts),
            "messages": len(messages),
            "plan_steps": sum(1 for f in facts if f["type"] == "plan_step"),
            "artifacts": len(art_norm),
            "receipts": len(rc_norm),
        },
    }
    brief["hash"] = sha256_text(canon({
        "facts": facts,
        "plan": plan_norm,
        "artifacts": art_norm,
        "receipts": rc_norm,
    }))
    return brief


def facts_of(brief, type_=None):
    """Return brief facts, optionally filtered by type."""
    if not brief:
        return []
    fs = brief.get("facts", [])
    if type_ is None:
        return list(fs)
    return [f for f in fs if f.get("type") == type_]


def find_msg(brief, msg_id):
    for f in facts_of(brief, "message") + facts_of(brief, "memory"):
        if str(f.get("msg_id")) == str(msg_id):
            return f
    return None


def find_receipt(brief, call_id):
    for f in facts_of(brief, "receipt"):
        if str(f.get("call_id")) == str(call_id):
            return f
    return None
