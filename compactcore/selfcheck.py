"""Fidelity self-check: no silent loss, protected content intact, folds accounted for."""
from __future__ import annotations

from .compactor import is_protected


def _protected_expected(ev, pins):
    return is_protected(ev, pins)


def _check_fold_event(fe, before_by_seq, after_by_seq, pins, problems):
    seq = fe.get("seq")
    prior = before_by_seq.get(seq)
    if isinstance(prior, dict) and prior.get("kind") == "fold":
        # A fold summary that existed before this compaction and survived
        # unchanged; its accounting was already verified in earlier rounds.
        if all(fe.get(k) == prior.get(k) for k in
               ("content", "role", "kind", "fold_ref", "fold_sha256", "folded_seqs")):
            return
    seqs = fe.get("folded_seqs") or []
    if not seqs:
        problems.append("fold_without_seqs:%s" % seq)
    ref = fe.get("fold_ref")
    sha = fe.get("fold_sha256")
    if not (isinstance(ref, str) and ref.startswith("fold-") and len(ref) == 21):
        problems.append("bad_fold_ref:%s" % seq)
    if not (isinstance(sha, str) and len(sha) == 64):
        problems.append("bad_fold_sha:%s" % seq)
    elif isinstance(ref, str) and ref != "fold-" + sha[:16]:
        problems.append("fold_ref_sha_mismatch:%s" % seq)
    if seqs and seq != min(seqs):
        problems.append("fold_summary_seq_not_min:%s" % seq)
    for s in seqs:
        if s not in before_by_seq:
            problems.append("fold_unknown_seq:%s" % s)
        else:
            bev = before_by_seq[s]
            if bev.get("kind") == "fold":
                problems.append("refolded_summary:%s" % s)
            if _protected_expected(bev, pins):
                problems.append("protected_event_folded:%s" % s)
        other = after_by_seq.get(s)
        if other is not None and other is not fe:
            problems.append("folded_seq_still_present:%s" % s)


def check(before, after, manifest=None) -> dict:
    problems = []
    before = list(before)
    after = list(after)
    before_by_seq = {}
    for i, ev in enumerate(before):
        seq = ev.get("seq")
        if seq is None:
            seq = i
        if seq in before_by_seq:
            problems.append("duplicate_before_seq:%s" % seq)
        before_by_seq[seq] = ev
    pins = set((manifest or {}).get("pins", []))
    after_by_seq = {}
    prev_seq = None
    for ev in after:
        seq = ev.get("seq")
        if not isinstance(seq, int):
            problems.append("after_event_bad_seq:%r" % (seq,))
            continue
        if prev_seq is not None and seq <= prev_seq:
            problems.append("after_order_or_duplicate:%s" % seq)
        prev_seq = seq
        after_by_seq[seq] = ev

    after_folds = [a for a in after if isinstance(a, dict) and a.get("kind") == "fold"]
    covered_by = {}
    for fe in after_folds:
        for s in fe.get("folded_seqs") or []:
            covered_by[s] = fe

    # A fold summary that already existed before this compaction must survive verbatim.
    for seq, ev in before_by_seq.items():
        if ev.get("kind") != "fold":
            continue
        aev = after_by_seq.get(seq)
        if aev is None:
            problems.append("fold_summary_lost:%s" % seq)
            continue
        changed = any(aev.get(k) != ev.get(k) for k in
                      ("content", "role", "kind", "fold_ref", "fold_sha256", "folded_seqs"))
        if changed:
            problems.append("fold_summary_changed:%s" % seq)

    for seq, ev in before_by_seq.items():
        if ev.get("kind") == "fold":
            continue
        aev = after_by_seq.get(seq)
        protected = _protected_expected(ev, pins)
        if aev is None:
            if seq not in covered_by:
                problems.append("lost_event:%s" % seq)
            elif protected:
                problems.append("protected_event_folded:%s" % seq)
            continue
        if aev.get("kind") == "fold":
            # Summary placed at this seq.  It must actually cover this event.
            seqs = aev.get("folded_seqs") or []
            if seq not in seqs:
                # A different event got folded over this position; both must be accounted.
                if seq not in covered_by:
                    problems.append("lost_event:%s" % seq)
            elif protected:
                problems.append("protected_event_folded:%s" % seq)
            continue
        if ev.get("content") != aev.get("content") or ev.get("role") != aev.get("role") \
                or ev.get("kind") != aev.get("kind"):
            if protected:
                problems.append("protected_changed:%s" % seq)
            else:
                problems.append("unexplained_change:%s" % seq)

    for fe in after_folds:
        _check_fold_event(fe, before_by_seq, after_by_seq, pins, problems)

    if manifest is not None:
        folds = manifest.get("folds") or []
        if manifest.get("after_tokens") is not None and manifest.get("budget") is not None:
            if manifest.get("after_tokens", 0) > manifest.get("budget", 0) and not manifest.get("degraded"):
                problems.append("after_tokens_exceed_budget_without_degraded")
        if not folds and manifest.get("level", 0) > 0:
            problems.append("level_without_folds")
        for f in folds:
            node_seqs = f.get("seqs") or []
            if not node_seqs:
                problems.append("manifest_fold_without_seqs:%r" % (f.get("ref"),))
            sha = f.get("sha256") or ""
            if len(sha) != 64:
                problems.append("manifest_bad_sha:%r" % (f.get("ref"),))
            elif f.get("ref") != "fold-" + sha[:16]:
                problems.append("manifest_ref_sha_mismatch:%r" % (f.get("ref"),))
            for s in node_seqs:
                if s not in before_by_seq:
                    problems.append("manifest_unknown_seq:%s" % s)
            if not any(a.get("kind") == "fold" and a.get("fold_ref") == f.get("ref")
                       and sorted(a.get("folded_seqs") or []) == sorted(node_seqs) for a in after):
                problems.append("manifest_fold_missing_in_after:%s" % f.get("ref"))

    return {"ok": not problems, "problems": problems}
