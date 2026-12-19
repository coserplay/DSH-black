"""Compaction with pin protection and staged degradation (A38 / A39)."""
from __future__ import annotations

import copy
import threading

from .archive import canonical, ref_for_sha, sha256_text
from .meter import BudgetMeter

_COMPACT_LOCK = threading.RLock()

PROTECTED_KINDS = {"pin", "plan", "tool_call", "fold"}


def estimate_tokens(text) -> int:
    if not text:
        return 0
    return max(1, (len(str(text)) + 1) // 2)


def _event_tokens(ev: dict) -> int:
    return estimate_tokens(ev.get("content") or "") + 2


def _total_tokens(events) -> int:
    return sum(_event_tokens(ev) for ev in events)


def is_protected(ev: dict, pins: set) -> bool:
    if ev.get("seq") in pins:
        return True
    role = ev.get("role")
    if role in ("user", "system"):
        return True
    if ev.get("kind") in PROTECTED_KINDS:
        return True
    content = ev.get("content") or ""
    if "```" in content:
        return True
    return False


def _fold_entry(evs, archive):
    payload = {"events": copy.deepcopy(evs)}
    raw = canonical(payload)
    sha = sha256_text(raw)
    ref = ref_for_sha(sha)
    if archive is not None:
        stored_ref = archive.store(payload)
        if stored_ref != ref:
            # archive's canonical form differs — keep manifest consistent with what is stored
            ref = stored_ref
            body = archive.read(ref)
            sha = sha256_text(canonical(body))
    return ref, sha


def _summary_event(evs, ref, sha) -> dict:
    first = min(ev.get("seq", 0) for ev in evs)
    seqs = sorted(ev.get("seq", 0) for ev in evs)
    return {
        "seq": first,
        "role": "system",
        "kind": "fold",
        "content": "[folded:%d events ref=%s sha256=%s]" % (len(evs), ref, sha[:16]),
        "fold_ref": ref,
        "fold_sha256": sha,
        "folded_seqs": seqs,
        "ts": max((ev.get("ts", 0) or 0) for ev in evs),
    }


def compact(events, budget, pins=(), *, archive=None):
    """Compact *events* to fit *budget*; returns (new_events, manifest).

    Never mutates the input.  User/system/pinned/plan/tool_call/code-fence events
    are protected.  On any internal error the original list is returned with
    degraded=True, so callers never lose data.
    """
    if isinstance(budget, BudgetMeter):
        limit = budget.limit
    else:
        if isinstance(budget, bool) or not isinstance(budget, (int, float)):
            raise TypeError("budget must be an int or BudgetMeter")
        limit = int(budget)
    if limit < 0:
        raise ValueError("budget must be >= 0")

    original = copy.deepcopy(list(events))
    pins_set = {int(p) for p in (pins or [])}
    before_tokens = _total_tokens(original)
    base = {
        "version": 1,
        "before_tokens": before_tokens,
        "after_tokens": before_tokens,
        "budget": limit,
        "pins": sorted(pins_set),
        "folds": [],
        "protected_kept": [ev.get("seq") for ev in original if is_protected(ev, pins_set)],
        "degraded": False,
        "reason": None,
        "level": 0,
    }

    if not original:
        base["after_tokens"] = 0
        return [], base

    if limit == 0:
        base["degraded"] = True
        base["reason"] = "budget_zero"
        return original, base

    if before_tokens <= limit:
        return original, base

    with _COMPACT_LOCK:
        try:
            work = copy.deepcopy(original)
            folds = []
            level = 0

            # Level 1: externalize tool results (never protected ones).
            replaced = []
            changed = False
            for ev in work:
                if ev.get("kind") == "tool_result" and not is_protected(ev, pins_set):
                    ref, sha = _fold_entry([ev], archive)
                    folds.append({"ref": ref, "sha256": sha, "count": 1,
                                  "seqs": [ev.get("seq")], "kind": "tool_result"})
                    replaced.append(_summary_event([ev], ref, sha))
                    changed = True
                else:
                    replaced.append(ev)
            work = replaced
            if changed:
                level = 1
            tokens = _total_tokens(work)

            # Level 2: fold contiguous runs of remaining unprotected events.
            if tokens > limit:
                new_work = []
                run = []

                def flush_run():
                    nonlocal run, tokens, level
                    if not run:
                        return
                    ref, sha = _fold_entry(run, archive)
                    folds.append({"ref": ref, "sha256": sha, "count": len(run),
                                  "seqs": sorted(e.get("seq") for e in run),
                                  "kind": "conversation"})
                    new_work.append(_summary_event(run, ref, sha))
                    run = []
                    level = max(level, 2)

                for ev in work:
                    if is_protected(ev, pins_set):
                        flush_run()
                        new_work.append(ev)
                    else:
                        run.append(ev)
                flush_run()
                work = new_work
                tokens = _total_tokens(work)

            manifest = dict(base)
            manifest.update({
                "after_tokens": tokens,
                "folds": folds,
                "level": level,
                "degraded": bool(tokens > limit),
                "reason": "over_budget_protected_content" if tokens > limit else None,
            })
            return work, manifest
        except Exception as exc:  # degrade safely, never lose context
            manifest = dict(base)
            manifest.update({
                "degraded": True,
                "reason": "error:%s:%s" % (type(exc).__name__, exc),
                "level": 0,
                "folds": [],
            })
            return original, manifest
