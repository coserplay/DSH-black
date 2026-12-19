"""计划执行器：步骤台账、幂等键、暂停/恢复/取消、偏离决策、冷启续跑。"""

from __future__ import annotations

import copy
import json
import os
import time
import uuid
from pathlib import Path

from .drift import DriftDetector
from .ledger import Ledger
from .planstore import canonical_plan_hash

DRIFT_OPTIONS = [
    {"id": "merge", "label": "并入"},
    {"id": "branch", "label": "新分支"},
    {"id": "discard", "label": "放弃"},
]
CHOICE_ALIASES = {
    "merge": "merge",
    "并入": "merge",
    "branch": "branch",
    "new_branch": "branch",
    "fork": "branch",
    "新分支": "branch",
    "discard": "discard",
    "abandon": "discard",
    "放弃": "discard",
}


class PlanExecutor:
    def __init__(self, root: str | os.PathLike = "data/exec", store=None):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.state_path = self.root / "execution.json"
        self.store = store
        self.ledger = Ledger(self.root)
        self.state_data: dict | None = None
        if self.state_path.exists():
            with open(self.state_path, "r", encoding="utf-8") as fh:
                self.state_data = json.load(fh)

    # ---------- persistence ----------
    def _save(self) -> None:
        if self.state_data is None:
            return
        self.state_data["updated_ts"] = time.time()
        tmp = self.state_path.with_suffix(f".tmp.{os.getpid()}.{uuid.uuid4().hex[:6]}")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(self.state_data, fh, ensure_ascii=False, sort_keys=True, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.state_path)

    def _require_state(self) -> dict:
        if self.state_data is None:
            raise RuntimeError("no execution started")
        return self.state_data

    def _task(self, task_id: str) -> dict:
        st = self._require_state()
        for t in st["plan"]["tasks"]:
            if str(t["id"]) == str(task_id):
                return t
        raise KeyError(f"unknown task: {task_id}")

    # ---------- start ----------
    def start(self, plan, version: int) -> dict:
        """启动执行；同一已批准计划版本重复启动幂等，不重复征求批准。"""
        version = int(version)
        if isinstance(plan, str):
            if self.store is None:
                raise ValueError("plan_id lookup requires store=PlanStore")
            candidates = [
                p
                for p in [self.store.get(plan, v) for v in ([version] if version else [])]
                if p is not None
            ]
            if not candidates:
                lp = self.store.get(plan)
                candidates = [lp] if lp is not None else []
            if not candidates:
                raise KeyError(f"plan not found: {plan}")
            plan_obj = candidates[0]
        elif isinstance(plan, dict):
            plan_obj = copy.deepcopy(plan)
        else:
            raise TypeError("plan must be dict or plan_id")
        if plan_obj.get("status") not in (None, "approved"):
            raise ValueError(f"plan is not approved (status={plan_obj.get('status')})")
        if plan_obj.get("version") is not None and int(plan_obj["version"]) != version:
            raise ValueError(f"plan version mismatch: doc={plan_obj['version']} requested={version}")
        plan_obj.setdefault("version", version)
        plan_hash = plan_obj.get("hash") or canonical_plan_hash(plan_obj)
        plan_obj["hash"] = plan_hash
        plan_obj.setdefault("allowed_actions", [])
        plan_obj.setdefault("plan_id", f"plan-{plan_hash[:8]}")

        if self.state_data is not None:
            st = self.state_data
            same = (
                st.get("plan_id") == plan_obj["plan_id"]
                and int(st.get("version", 0)) == version
                and st.get("plan_hash") == plan_hash
            )
            if same and st.get("status") in ("running", "paused"):
                return self.summary()
            if st.get("status") in ("running", "paused"):
                raise RuntimeError(
                    f"another plan execution is active: {st.get('plan_id')} v{st.get('version')}"
                )

        exec_id = uuid.uuid4().hex[:12]
        steps = {}
        order = []
        for t in plan_obj["tasks"]:
            tid = str(t["id"])
            order.append(tid)
            steps[tid] = {
                "state": "pending",
                "idempotency_key": f"{exec_id}:{tid}",
                "attempts": 0,
                "evidence": None,
                "started_ts": None,
                "completed_ts": None,
            }
        now = time.time()
        self.state_data = {
            "exec_id": exec_id,
            "plan_id": plan_obj["plan_id"],
            "version": version,
            "plan_hash": plan_hash,
            "plan": plan_obj,
            "status": "running",
            "order": order,
            "steps": steps,
            "blocked": [],
            "pending_decision": None,
            "drift_history": [],
            "branches": [],
            "merged_actions": [],
            "discarded_actions": [],
            "instructions": [],
            "last_fallback": None,
            "created_ts": now,
            "updated_ts": now,
        }
        # 启动时校验计划 hash 与内容一致（防批准后被改）
        if canonical_plan_hash(plan_obj) != plan_hash:
            raise ValueError("plan content does not match its approved hash")
        self._save()
        return self.summary()

    # ---------- inspection ----------
    def summary(self) -> dict:
        st = self._require_state()
        return {
            "exec_id": st["exec_id"],
            "plan_id": st["plan_id"],
            "version": st["version"],
            "plan_hash": st["plan_hash"],
            "status": st["status"],
            "steps": [
                {
                    "id": tid,
                    "state": st["steps"][tid]["state"],
                    "idempotency_key": st["steps"][tid]["idempotency_key"],
                    "attempts": st["steps"][tid]["attempts"],
                }
                for tid in st["order"]
            ],
            "blocked": copy.deepcopy(st["blocked"]),
            "pending_decision": copy.deepcopy(st["pending_decision"]),
            "branches": copy.deepcopy(st["branches"]),
            "merged_actions": copy.deepcopy(st["merged_actions"]),
            "discarded_actions": copy.deepcopy(st["discarded_actions"]),
        }

    def state(self) -> dict:
        st = self._require_state()
        out = copy.deepcopy(st)
        out["ledger"] = self.ledger.state()
        return out

    def approval_required(self) -> bool:
        return False

    # ---------- execution ----------
    def next_step(self) -> dict | None:
        st = self._require_state()
        if st["status"] == "paused":
            return None
        if st["status"] != "running" or st.get("pending_decision") is not None:
            return None
        # 已有 running 步骤：幂等返回该步骤，不启动别的步骤
        for tid in st["order"]:
            if st["steps"][tid]["state"] == "running":
                task = copy.deepcopy(self._task(tid))
                task.update(
                    {
                        "state": "running",
                        "idempotency_key": st["steps"][tid]["idempotency_key"],
                        "exec_id": st["exec_id"],
                    }
                )
                return task

        # 多轮扫描：依赖全部 done 的步骤可运行；依赖坏终态的步骤标 blocked
        while True:
            progressed = False
            for tid in st["order"]:
                s = st["steps"][tid]
                if s["state"] != "pending":
                    continue
                task = self._task(tid)
                deps = [str(d) for d in task.get("deps", [])]
                bad = [d for d in deps if d in st["steps"] and st["steps"][d]["state"] in ("failed", "blocked", "skipped")]
                if bad:
                    s["state"] = "blocked"
                    entry = {
                        "step_id": tid,
                        "blocking": bad,
                        "fallback": task.get("fallback") or "无 fallback，需人工处理",
                        "ts": time.time(),
                    }
                    st["blocked"] = [b for b in st["blocked"] if b["step_id"] != tid]
                    st["blocked"].append(entry)
                    progressed = True
                    continue
                if all(st["steps"].get(d, {"state": "done"})["state"] == "done" for d in deps):
                    s["state"] = "running"
                    s["started_ts"] = time.time()
                    s["attempts"] += 1
                    self._save()
                    out = copy.deepcopy(task)
                    out.update(
                        {
                            "state": "running",
                            "idempotency_key": s["idempotency_key"],
                            "exec_id": st["exec_id"],
                        }
                    )
                    return out
            if not progressed:
                break

        if all(st["steps"][tid]["state"] == "done" for tid in st["order"]):
            st["status"] = "completed"
            self._save()
        return None

    def complete(self, step_id: str, evidence) -> dict:
        st = self._require_state()
        step_id = str(step_id)
        if step_id not in st["steps"]:
            raise KeyError(f"unknown step: {step_id}")
        s = st["steps"][step_id]
        task = self._task(step_id)
        if s["state"] == "done":
            return {
                "ok": True,
                "status": "done",
                "step_id": step_id,
                "idempotent": True,
                "fallback": None,
                "blocked": [],
            }
        if st["status"] == "cancelled":
            raise RuntimeError("execution is cancelled")
        if s["state"] not in ("running", "pending"):
            raise RuntimeError(f"step {step_id} cannot complete from state {s['state']}")

        ev = copy.deepcopy(evidence) if isinstance(evidence, dict) else {"summary": str(evidence)}
        failed = (
            ev.get("ok") is False
            or ev.get("acceptance_ok") is False
            or ev.get("passed") is False
            or ev.get("acceptance") is False
        )
        status = "failed" if failed else "done"
        ev["status"] = status
        ev["idempotency_key"] = s["idempotency_key"]
        ev["exec_id"] = st["exec_id"]
        ev.setdefault("ts", time.time())
        entry = self.ledger.record(step_id, ev)
        s["evidence"] = ev
        s["completed_ts"] = time.time()
        if failed:
            s["state"] = "failed"
            fallback = task.get("fallback") or "无 fallback，需人工处理"
            st["last_fallback"] = {
                "step_id": step_id,
                "fallback": fallback,
                "message": f"步骤 {step_id} 未通过验收/失败；fallback: {fallback}",
                "ts": time.time(),
            }
            self._save()
            return {
                "ok": False,
                "status": "failed",
                "step_id": step_id,
                "fallback": fallback,
                "fallback_required": True,
                "message": st["last_fallback"]["message"],
                "ledger_seq": entry["seq"],
            }
        s["state"] = "done"
        if all(st["steps"][tid]["state"] == "done" for tid in st["order"]):
            st["status"] = "completed"
        self._save()
        return {
            "ok": True,
            "status": "done",
            "step_id": step_id,
            "idempotent": False,
            "fallback": None,
            "ledger_seq": entry["seq"],
        }

    # ---------- control ----------
    def pause(self) -> dict:
        st = self._require_state()
        if st["status"] in ("completed", "cancelled"):
            raise RuntimeError(f"cannot pause execution in status {st['status']}")
        if st["status"] == "running":
            st["status"] = "paused"
            st["paused_ts"] = time.time()
            self._save()
        return self.summary()

    def resume(self) -> dict:
        st = self._require_state()
        if st["status"] == "cancelled":
            raise RuntimeError("cancelled execution cannot resume")
        if st["status"] == "paused":
            st["status"] = "running"
            st["resumed_ts"] = time.time()
        # 冷启/崩溃恢复：上次中断时仍在 running 的步骤重置为 pending（保留幂等键重试）
        for tid in st["order"]:
            s = st["steps"][tid]
            if s["state"] == "running":
                s["state"] = "pending"
                s["resumed_ts"] = time.time()
        st["pending_decision"] = st.get("pending_decision")
        self._save()
        return self.summary()

    def cancel(self) -> dict:
        st = self._require_state()
        if st["status"] == "cancelled":
            return self.summary()
        if st["status"] == "completed":
            raise RuntimeError("completed execution cannot be cancelled")
        st["status"] = "cancelled"
        st["pending_decision"] = None
        st["cancelled_ts"] = time.time()
        self._save()
        return self.summary()

    # ---------- drift / new instructions ----------
    def check_action(self, action) -> dict:
        st = self._require_state()
        if st["status"] != "running":
            return {"status": "inactive", "execution_status": st["status"]}
        verdict = DriftDetector(st["plan"]).check(action)
        if verdict == "ok":
            return {"status": "ok", "verdict": "ok", "action": copy.deepcopy(action)}
        st["status"] = "paused"
        st["pending_decision"] = {
            "type": "drift",
            "action": copy.deepcopy(action),
            "options": copy.deepcopy(DRIFT_OPTIONS),
            "ts": time.time(),
            "question": "动作偏离已批准计划，已暂停；请选择处理方式（只问一次）",
        }
        self._save()
        return {
            "status": "drift",
            "verdict": "drift",
            "paused": True,
            "options": copy.deepcopy(DRIFT_OPTIONS),
            "message": "动作偏离已批准计划，已暂停。请选择：并入 / 新分支 / 放弃",
        }

    def submit_instruction(self, text: str) -> dict:
        st = self._require_state()
        res = self.check_action({"type": "instruction", "text": text})
        if res["status"] == "ok" and st["status"] == "running":
            st["instructions"].append({"text": text, "ts": time.time()})
            self._save()
        return res

    def resolve_drift(self, choice: str, note: str | None = None) -> dict:
        st = self._require_state()
        pending = st.get("pending_decision")
        if not pending or pending.get("type") != "drift":
            raise RuntimeError("no pending drift decision")
        norm = CHOICE_ALIASES.get(str(choice).strip().lower())
        if norm is None:
            norm = CHOICE_ALIASES.get(str(choice).strip())
        if norm is None:
            raise ValueError(f"invalid choice: {choice!r}")
        action = copy.deepcopy(pending.get("action"))
        if norm == "merge":
            st["merged_actions"].append({"action": action, "note": note, "ts": time.time()})
        elif norm == "branch":
            st["branches"].append(
                {
                    "name": f"branch-{len(st['branches']) + 1}",
                    "action": action,
                    "note": note,
                    "ts": time.time(),
                }
            )
        else:  # discard：放弃偏离，回到原计划
            st["discarded_actions"].append({"action": action, "note": note, "ts": time.time()})
        st["drift_history"].append(
            {"action": action, "choice": norm, "note": note, "ts": time.time()}
        )
        st["pending_decision"] = None
        if st["status"] == "paused":
            st["status"] = "running"
        self._save()
        return {
            "status": st["status"],
            "choice": norm,
            "pending": False,
            "execution": self.summary(),
        }
