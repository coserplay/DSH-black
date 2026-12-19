"""分级压缩 L0–L3（受保护跨度零折叠；超窗后在 L3 外置到 ArtifactStore）。"""

from __future__ import annotations

import copy
import hashlib
import json
from collections import Counter

from .artifacts import ArtifactStore, artifact_pointer
from .codec import total_event_tokens
from .spans import extract_spans

EXTERNALIZABLE_KINDS = {"code", "config", "diff"}


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _fold_summary_event(events: list[dict], start_idx: int, end_idx: int, level: int, group: list[dict]) -> dict:
    first = events[start_idx]
    last = events[end_idx]
    roles = Counter(e.get("role", "?") for e in group)
    aggregate = _sha256_text("|".join(str(e.get("hash", "")) for e in group))
    content = (
        f"[compacted L{level}] {len(group)} events folded "
        f"(seq {first['seq']}..{last['seq']}); roles={dict(sorted(roles.items()))}; "
        f"sha256={aggregate}; protected spans kept outside; see compaction manifest for range"
    )
    ev = {
        "seq": first["seq"],
        "prev_hash": "folded",
        "role": "system",
        "kind": "message",
        "content": content,
        "folded": True,
        "folded_level": f"L{level}",
        "folded_from": first["seq"],
        "folded_to": last["seq"],
        "folded_count": len(group),
        "folded_sha256": aggregate,
    }
    body = json.dumps(ev, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    ev["hash"] = hashlib.sha256(body.encode("utf-8")).hexdigest()
    return ev


def _foldable_seqs(events: list[dict], protected_seqs: set[int]) -> set[int]:
    out = set()
    for ev in events:
        seq = int(ev["seq"])
        if seq in protected_seqs:
            continue
        if ev.get("folded"):
            continue
        if ev.get("role") == "user":
            continue
        if ev.get("kind") in ("pin", "plan"):
            continue
        if ev.get("role") == "system" and ev.get("kind") == "message":
            continue
        out.add(seq)
    return out


def _apply_fold(events: list[dict], fold_idx: set[int], level: int) -> tuple[list[dict], list[tuple[int, int, dict]]]:
    out: list[dict] = []
    ranges: list[tuple[int, int, dict]] = []
    i = 0
    n = len(events)
    while i < n:
        if i in fold_idx:
            j = i
            while j + 1 < n and (j + 1) in fold_idx:
                j += 1
            group = events[i : j + 1]
            summary = _fold_summary_event(events, i, j, level, group)
            out.append(summary)
            ranges.append((events[i]["seq"], events[j]["seq"], summary))
            i = j + 1
        else:
            out.append(copy.deepcopy(events[i]))
            i += 1
    return out, ranges


def _make_manifest(
    level: str,
    tokens_before: int,
    tokens_after: int,
    budget: int,
    folded_ranges: list[list[int]],
    folded_detail: list[dict],
    original_spans: list[dict],
    externalized: list[dict],
    artifacts: list[dict],
    model: dict,
) -> dict:
    ext_ids = {x["span_id"] for x in externalized}
    kept_ids = [s["span_id"] for s in original_spans if s["span_id"] not in ext_ids]
    return {
        "level": level,
        "model": model.get("name"),
        "budget": budget,
        "tokens_before": tokens_before,
        "tokens_after": tokens_after,
        "fits": tokens_after <= budget,
        "folded_ranges": folded_ranges,
        "folded": folded_detail,
        "protected_span_ids": [s["span_id"] for s in original_spans],
        "spans_kept": kept_ids,
        "spans_externalized": externalized,
        "artifacts": artifacts,
    }


def _folded_detail(ranges: list[tuple[int, int, dict]]) -> list[dict]:
    out = []
    for a, b, summary in ranges:
        out.append(
            {
                "range": [a, b],
                "events": summary.get("folded_count", 0),
                "roles": summary.get("content", ""),
                "summary_seq": summary["seq"],
                "summary_sha256": summary.get("folded_sha256"),
            }
        )
    return out


def compact(
    events: list[dict],
    budget: int | None,
    model: dict,
    artifact_store: ArtifactStore | None = None,
) -> tuple[list[dict], dict]:
    """按 L0→L3 逐级尝试压缩；返回 (压缩后事件, manifest)。

    L0: 不折叠（若已满足预算）
    L1: 折叠前半段可折叠事件（非受保护）
    L2: 折叠除最近 2 条前的全部可折叠事件
    L3: 折叠全部可折叠事件；仍超窗则把代码/配置/diff 受保护跨度外置为工件，
        事件内保留工件清单+读取指路，manifest 列明外置跨度与哈希。
    """
    events = [copy.deepcopy(e) for e in events]
    if budget is None:
        budget = int(model["context_window"]) - int(model["max_output"])
    budget = int(budget)
    tokens_before = total_event_tokens(events, model)
    original_spans = extract_spans(events)
    protected_seqs = {int(s["event_seq"]) for s in original_spans}
    foldable = _foldable_seqs(events, protected_seqs)
    n = len(events)

    if tokens_before <= budget:
        manifest = _make_manifest(
            "L0", tokens_before, tokens_before, budget, [], [], original_spans, [], [], model
        )
        return events, manifest

    # 推导各层折叠索引
    seq_to_idx = {int(ev["seq"]): idx for idx, ev in enumerate(events)}
    foldable_idx = {seq_to_idx[s] for s in foldable if s in seq_to_idx}

    level_idx: dict[int, set[int]] = {
        1: {i for i in foldable_idx if i < int(n * 0.6) and i < n - 4},
        2: {i for i in foldable_idx if i < n - 2},
        3: set(foldable_idx),
    }

    for level in (1, 2, 3):
        idxs = level_idx[level]
        folded_events, ranges = _apply_fold(events, idxs, level)
        tokens_after = total_event_tokens(folded_events, model)
        folded_ranges = [[a, b] for a, b, _ in ranges]
        if tokens_after <= budget or level < 3:
            if tokens_after <= budget:
                manifest = _make_manifest(
                    f"L{level}",
                    tokens_before,
                    tokens_after,
                    budget,
                    folded_ranges,
                    _folded_detail(ranges),
                    original_spans,
                    [],
                    [],
                    model,
                )
                return folded_events, manifest

    # L3 折叠后仍超窗：外置受保护代码/配置/diff 跨度
    store = artifact_store or ArtifactStore("data/artifacts")
    externalized: list[dict] = []
    artifacts: list[dict] = []
    ext_ids: set[str] = set()
    current = folded_events
    tokens_after = total_event_tokens(current, model)
    while tokens_after > budget:
        spans = extract_spans(current)
        by_event: dict[int, list[dict]] = {}
        for s in spans:
            if s["kind"] not in EXTERNALIZABLE_KINDS:
                continue
            if s["span_id"] in ext_ids:
                continue
            ev = next((e for e in current if int(e["seq"]) == int(s["event_seq"])), None)
            if ev is None or not isinstance(ev.get("content"), str):
                continue
            by_event.setdefault(int(s["event_seq"]), []).append(s)
        if not by_event:
            break
        # 选总长度最大的事件一次性外置其全部代码跨度（避免偏移串位）
        target_seq = max(
            by_event,
            key=lambda q: sum(len(s["text"]) for s in by_event[q]),
        )
        target_spans = sorted(by_event[target_seq], key=lambda s: s["start"], reverse=True)
        ev_idx = next(i for i, e in enumerate(current) if int(e["seq"]) == target_seq)
        ev = copy.deepcopy(current[ev_idx])
        text = ev.get("content", "")
        if not isinstance(text, str):
            continue
        for s in target_spans:
            art = store.put(s["text"])
            pointer = (
                artifact_pointer(art)
                + f" [externalized span {s['span_id']} sha256={s['sha256']}]"
            )
            text = text[: s["start"]] + pointer + text[s["end"] :]
            record = {
                "span_id": s["span_id"],
                "event_seq": s["event_seq"],
                "start": s["start"],
                "end": s["end"],
                "sha256": s["sha256"],
                "kind": s["kind"],
                "artifact_id": art["artifact_id"],
                "path": art["path"],
            }
            externalized.append(record)
            artifacts.append({**art, "span_id": s["span_id"], "event_seq": s["event_seq"]})
            ext_ids.add(s["span_id"])
        old_hash = ev.get("hash")
        ev["content"] = text
        ev.setdefault("externalized_spans", []).extend(s["span_id"] for s in target_spans)
        if old_hash:
            ev["original_hash"] = old_hash
        ev.pop("hash", None)
        body = json.dumps(ev, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        ev["hash"] = hashlib.sha256(body.encode("utf-8")).hexdigest()
        current[ev_idx] = ev
        tokens_after = total_event_tokens(current, model)

    manifest = _make_manifest(
        "L3",
        tokens_before,
        tokens_after,
        budget,
        folded_ranges,
        _folded_detail(ranges),
        original_spans,
        externalized,
        artifacts,
        model,
    )
    return current, manifest
