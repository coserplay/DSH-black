"""切换前后校验（规则 6）：用户消息 seq 集合一致、pin 在、受保护跨度哈希一致、折叠明示。"""

from __future__ import annotations

import hashlib

from .spans import extract_spans


def _content_text(ev: dict) -> str:
    c = ev.get("content", "")
    return c if isinstance(c, str) else str(c)


def verify_switch(
    before: list[dict],
    after: list[dict],
    manifest: dict | None = None,
    artifact_store=None,
) -> dict:
    problems: list[str] = []
    manifest = manifest or {}
    folded_ranges = [list(r) for r in manifest.get("folded_ranges", [])]
    ext_entries = list(manifest.get("spans_externalized", []))
    ext_by_sha: dict[tuple[int, str], dict] = {}
    for x in ext_entries:
        ext_by_sha[(int(x["event_seq"]), str(x["sha256"]))] = x

    b_by_seq = {int(e["seq"]): e for e in before}
    a_by_seq = {int(e["seq"]): e for e in after}

    # seq 唯一且递增
    b_seqs = [int(e["seq"]) for e in before]
    a_seqs = [int(e["seq"]) for e in after]
    if len(set(a_seqs)) != len(a_seqs):
        problems.append("duplicate seq in after events")
    if a_seqs != sorted(a_seqs):
        problems.append("after events seq order broken")

    # 1. 用户消息 seq 集合一致且内容哈希一致
    b_users = {int(e["seq"]): e for e in before if e.get("role") == "user"}
    a_users = {int(e["seq"]): e for e in after if e.get("role") == "user"}
    if set(b_users) != set(a_users):
        problems.append(
            f"user seq set mismatch: before={sorted(b_users)} after={sorted(a_users)}"
        )
    for seq in sorted(set(b_users) & set(a_users)):
        if _content_text(b_users[seq]) != _content_text(a_users[seq]):
            problems.append(f"user message content changed at seq {seq}")

    # 2. pin 校验
    b_pins = {int(e["pin_seq"]) for e in before if e.get("kind") == "pin" and "pin_seq" in e}
    a_pins = {int(e["pin_seq"]) for e in after if e.get("kind") == "pin" and "pin_seq" in e}
    if not b_pins.issubset(a_pins):
        problems.append(f"pins missing after switch: before={sorted(b_pins)} after={sorted(a_pins)}")
    for ev in before:
        if ev.get("kind") == "pin":
            other = a_by_seq.get(int(ev["seq"]))
            if other is None or other.get("hash") != ev.get("hash"):
                problems.append(f"pin event missing or changed at seq {ev['seq']}")
    for pseq in sorted(b_pins):
        target = a_by_seq.get(pseq)
        if target is None:
            problems.append(f"pinned target seq {pseq} missing after switch")
        elif b_by_seq.get(pseq) and target.get("hash") != b_by_seq[pseq].get("hash"):
            problems.append(f"pinned target seq {pseq} changed after switch")

    # 3. 受保护跨度校验（允许 manifest 明示的外置跨度）
    b_spans = extract_spans(before)
    a_spans = extract_spans(after)
    a_span_by_key = {(int(s["event_seq"]), int(s["start"]), int(s["end"])): s for s in a_spans}
    after_texts = [_content_text(e) for e in after]
    for s in b_spans:
        seq = int(s["event_seq"])
        key = (seq, int(s["start"]), int(s["end"]))
        other = a_span_by_key.get(key)
        if other is not None and other["sha256"] == s["sha256"]:
            continue
        ext = ext_by_sha.get((seq, s["sha256"]))
        if ext is not None:
            # 必须能通过工件哈希读回；提示词中留有工件清单+读取指路
            aid = ext.get("artifact_id", "")
            if not aid:
                problems.append(f"externalized span {s['span_id']} missing artifact_id")
                continue
            if not any(aid in t and s["sha256"] in t for t in after_texts):
                problems.append(f"externalized span {s['span_id']} has no artifact pointer in after")
            if artifact_store is not None:
                try:
                    data = artifact_store.read(aid)
                    if hashlib.sha256(data.encode("utf-8")).hexdigest() != s["sha256"]:
                        problems.append(f"externalized artifact hash mismatch for {aid}")
                except Exception as exc:  # noqa: BLE001
                    problems.append(f"externalized artifact unreadable {aid}: {exc}")
            else:
                art = next((a for a in manifest.get("artifacts", []) if a.get("artifact_id") == aid), None)
                if art is not None and art.get("sha256") != s["sha256"]:
                    problems.append(f"externalized artifact sha mismatch for {aid}")
            continue
        if other is None:
            problems.append(f"protected span missing: {s['span_id']} ({s['kind']})")
        else:
            problems.append(
                f"protected span changed: {s['span_id']} expected {s['sha256']} got {other['sha256']}"
            )

    # 4. 折叠范围校验：不得覆盖受保护/用户/pin/plan/系统提示/pinned 目标
    protected_seqs = {int(s["event_seq"]) for s in b_spans}
    pinned_targets = {
        int(e["pin_seq"]) for e in before if e.get("kind") == "pin" and "pin_seq" in e
    }
    covered: set[int] = set()
    for rng in folded_ranges:
        if len(rng) != 2 or rng[0] > rng[1]:
            problems.append(f"invalid folded range: {rng}")
            continue
        a, b = int(rng[0]), int(rng[1])
        for seq in range(a, b + 1):
            if seq in covered:
                problems.append(f"overlapping folded ranges at seq {seq}")
            covered.add(seq)
            ev = b_by_seq.get(seq)
            if ev is None:
                problems.append(f"folded range references missing seq {seq}")
                continue
            if seq in protected_seqs:
                problems.append(f"protected seq {seq} folded (protected spans may never be folded)")
            if seq in pinned_targets:
                problems.append(f"pinned seq {seq} folded")
            if ev.get("role") == "user":
                problems.append(f"user message seq {seq} folded")
            if ev.get("kind") in ("pin", "plan"):
                problems.append(f"{ev.get('kind')} seq {seq} folded")
        summaries = [
            e
            for e in after
            if e.get("folded") and e.get("folded_from") == a and e.get("folded_to") == b
        ]
        if not summaries:
            problems.append(f"folded range [{a},{b}] not declared in after manifest/summary event")

    # 5. 消息条数/顺序/哈希一致（压缩范围外逐条一致；外置事件按 manifest 允许）
    ext_events = {int(x["event_seq"]) for x in ext_entries}
    for ev in before:
        seq = int(ev["seq"])
        other = a_by_seq.get(seq)
        if other is None:
            if seq not in covered:
                problems.append(f"event seq {seq} dropped without being declared folded")
            continue
        if other.get("hash") != ev.get("hash"):
            if seq in ext_events and other.get("externalized_spans"):
                continue  # 外置重写了事件内容，manifest 已列明
            if other.get("folded"):
                continue
            problems.append(f"event seq {seq} hash changed without declaration")
    for ev in after:
        seq = int(ev["seq"])
        if ev.get("folded"):
            if not (ev.get("folded_from", -1) <= seq <= ev.get("folded_to", -1)):
                problems.append(f"folded summary at seq {seq} outside its range")
            continue
        if seq not in b_by_seq:
            problems.append(f"unexpected new event seq {seq} in after")

    return {"ok": not problems, "problems": problems}
