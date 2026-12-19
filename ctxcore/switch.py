"""模型切换编排（规则 1–7）。"""

from __future__ import annotations

import copy
import time
import uuid

from .artifacts import ArtifactStore
from .budget import fits
from .codec import encode
from .compactor import compact
from .models import REQUIRED_DEFAULTS
from .session import SwitchError
from .spans import extract_spans
from .verify import verify_switch

__all__ = ["SwitchOrchestrator", "SwitchError"]


class SwitchOrchestrator:
    def __init__(
        self,
        session,
        registry,
        artifact_store: ArtifactStore | None = None,
        verifier=None,
        tool_wait_timeout: float = 0.0,
        hook=None,
    ):
        self.session = session
        self.registry = registry
        self.artifact_store = artifact_store or ArtifactStore(session.root / "artifacts")
        self.verifier = verifier or verify_switch
        self.tool_wait_timeout = float(tool_wait_timeout)
        self.hook = hook

    # ---------- helpers ----------
    def _call_hook(self, stage: str) -> None:
        if self.hook is not None:
            self.hook(stage)

    def _resolve_model(self, to_model):
        if isinstance(to_model, str):
            return self.registry.get(to_model)
        if isinstance(to_model, dict):
            model = copy.deepcopy(REQUIRED_DEFAULTS)
            model.update(copy.deepcopy(to_model))
            if not model.get("name"):
                raise ValueError("model requires name")
            return model
        raise TypeError("to_model must be str or dict")

    def _wait_or_mark_tools(self, txid: str) -> dict:
        """规则 2：在途工具调用等到终态；超时标 unknown，禁止重复执行副作用。"""
        pending = self.session.pending_tool_calls()
        waited = False
        if pending and self.tool_wait_timeout > 0:
            waited = True
            deadline = time.monotonic() + self.tool_wait_timeout
            while pending and time.monotonic() < deadline:
                time.sleep(min(0.01, max(0.0, deadline - time.monotonic())))
                pending = self.session.pending_tool_calls()
        marked: list[str] = []
        for cid in pending:
            self.session.append(
                "tool",
                "tool_result",
                "[unknown] in-flight tool call marked unknown during model switch; "
                "side effect not re-executed",
                call_id=cid,
                status="unknown",
                switch_txid=txid,
            )
            marked.append(cid)
        return {"waited": waited, "pending": pending, "marked_unknown": marked}

    def _snapshot(self, txid: str, before: list[dict], from_model, target: dict) -> dict:
        """规则 3：快照 pins / 计划 / 需求台账。"""
        pins = self.session.pins()
        pin_events = [e for e in before if e.get("kind") == "pin"]
        plan_events = [e for e in before if e.get("kind") == "plan"]
        snapshot = {
            "txid": txid,
            "from": from_model,
            "to": target["name"],
            "event_count": len(before),
            "last_seq": before[-1]["seq"] if before else None,
            "last_hash": before[-1]["hash"] if before else None,
            "pins": pins,
            "pin_event_seqs": [e["seq"] for e in pin_events],
            "plan_seqs": [e["seq"] for e in plan_events],
            "plan_hashes": {str(e["seq"]): e.get("hash") for e in plan_events},
            "user_seqs": [e["seq"] for e in before if e.get("role") == "user"],
            "ts": time.time(),
        }
        self.session.atomic_write_json(self.session.switches_dir / f"{txid}.snapshot.json", snapshot)
        return snapshot

    def _rollback(self, txid: str, from_model, target: dict, problems: list[str], manifest: dict | None) -> SwitchError:
        self.session.set_meta(model=from_model, switching=None)
        receipt = {
            "from": from_model,
            "to": target["name"],
            "txid": txid,
            "spans_kept": [],
            "spans_externalized": [],
            "compacted_ranges": (manifest or {}).get("folded_ranges", []),
            "verified": False,
            "rolled_back": True,
            "problems": list(problems),
        }
        try:
            self.session.atomic_write_json(
                self.session.switches_dir / f"{txid}.failed.json", receipt
            )
        except OSError:
            pass
        return SwitchError(f"model switch verification failed: {problems}", receipt=receipt)

    # ---------- main ----------
    def switch(self, to_model) -> dict:
        target = self._resolve_model(to_model)
        txid = uuid.uuid4().hex
        meta = self.session.get_meta()
        from_model = meta.get("model")
        self.session.set_meta(switching=txid)
        self._call_hook("start")

        # 规则 1：冻结输入输出（流式中先 abort 并标记）
        stream_aborted = False
        if self.session.is_streaming():
            self.session.append(
                "system",
                "message",
                f"[switch] streaming output aborted and marked (txid={txid})",
                stream_aborted=True,
                switch_txid=txid,
            )
            self.session.set_streaming(False)
            stream_aborted = True
        self._call_hook("after_freeze")

        # 规则 2：在途工具调用
        tool_info = self._wait_or_mark_tools(txid)
        self._call_hook("after_tool_mark")

        # 规则 3：快照
        before = self.session.events()
        snapshot = self._snapshot(txid, before, from_model, target)
        self._call_hook("after_snapshot")

        # 规则 4/5：重编码 + 超窗压缩/外置
        manifest = None
        try:
            messages = encode(before, target)
            if fits(messages, target):
                after = before
                manifest = {
                    "level": "L0",
                    "model": target["name"],
                    "folded_ranges": [],
                    "folded": [],
                    "protected_span_ids": [s["span_id"] for s in extract_spans(before)],
                    "spans_kept": [s["span_id"] for s in extract_spans(before)],
                    "spans_externalized": [],
                    "artifacts": [],
                    "tokens_after": None,
                    "budget": int(target["context_window"]) - int(target["max_output"]),
                }
            else:
                budget = int(target["context_window"]) - int(target["max_output"])
                after, manifest = compact(
                    before, budget, target, artifact_store=self.artifact_store
                )
            self._call_hook("after_compact")

            # 规则 6：校验
            try:
                result = self.verifier(
                    before,
                    after,
                    manifest=manifest,
                    artifact_store=self.artifact_store,
                )
            except Exception as exc:  # noqa: BLE001
                result = {"ok": False, "problems": [f"verifier error: {exc}"]}
            if not isinstance(result, dict):
                result = {"ok": bool(result), "problems": [] if result else ["verifier rejected"]}
            if not result.get("ok"):
                problems = result.get("problems") or ["verification failed"]
                self._call_hook("verify_failed")
                raise self._rollback(txid, from_model, target, problems, manifest)
        except SwitchError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._rollback(txid, from_model, target, [f"switch error: {exc}"], manifest) from exc

        # 规则 7：成功回执与提交
        original_spans = extract_spans(before)
        ext = manifest.get("spans_externalized") or []
        ext_ids = [x["span_id"] for x in ext]
        ext_set = set(ext_ids)
        spans_kept = [s["span_id"] for s in original_spans if s["span_id"] not in ext_set]
        compacted_ranges = manifest.get("folded_ranges", [])
        receipt = {
            "from": from_model,
            "to": target["name"],
            "txid": txid,
            "spans_kept": spans_kept,
            "spans_externalized": ext_ids,
            "compacted_ranges": compacted_ranges,
            "verified": True,
            "level": manifest.get("level", "L0"),
            "stream_aborted": stream_aborted,
            "tools_marked_unknown": tool_info["marked_unknown"],
            "compaction": {
                "level": manifest.get("level"),
                "folded_ranges": compacted_ranges,
                "tokens_before": manifest.get("tokens_before"),
                "tokens_after": manifest.get("tokens_after"),
                "budget": manifest.get("budget"),
            },
            "manifest": manifest,
            "snapshot": snapshot,
        }
        self._call_hook("before_commit")
        self.session.atomic_write_json(self.session.switches_dir / f"{txid}.json", receipt)
        self.session.set_meta(model=target["name"], switching=None)
        self._call_hook("after_commit")
        return receipt
