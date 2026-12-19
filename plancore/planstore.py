"""版本化计划存储：草稿 → 批准（不可变 hash）→ 归档。"""

from __future__ import annotations

import copy
import fcntl
import hashlib
import json
import os
import threading
import time
import uuid
from pathlib import Path


def canonical_plan_hash(plan: dict) -> str:
    body = {
        "plan_id": plan.get("plan_id"),
        "version": int(plan.get("version", 1)),
        "title": plan.get("title", ""),
        "tasks": plan.get("tasks", []),
    }
    text = json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class PlanStore:
    def __init__(self, root: str | os.PathLike = "data/plans"):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "plans.json"
        self.lock_path = self.root / ".lock"
        self._thread_lock = threading.RLock()
        if not self.path.exists():
            self._write({"plans": [], "seq": 0, "approval_seq": 0, "archived": []})

    # ---------- io ----------
    def _lock(self):
        fh = open(self.lock_path, "a+")
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        return fh

    @staticmethod
    def _unlock(fh):
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()

    def _read(self) -> dict:
        if not self.path.exists():
            return {"plans": [], "seq": 0, "approval_seq": 0, "archived": []}
        with open(self.path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        data.setdefault("plans", [])
        data.setdefault("seq", 0)
        data.setdefault("approval_seq", 0)
        data.setdefault("archived", [])
        return data

    def _write(self, data: dict) -> None:
        tmp = self.path.with_suffix(f".tmp.{os.getpid()}.{uuid.uuid4().hex[:6]}")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, sort_keys=True, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)

    @staticmethod
    def _normalize_tasks(tasks) -> list[dict]:
        if not isinstance(tasks, list) or not tasks:
            raise ValueError("plan requires non-empty tasks")
        out = []
        seen = set()
        for t in tasks:
            if not isinstance(t, dict):
                raise ValueError("task must be dict")
            tid = str(t.get("id", "")).strip()
            if not tid or tid in seen:
                raise ValueError(f"invalid or duplicate task id: {tid!r}")
            seen.add(tid)
            out.append(
                {
                    "id": tid,
                    "title": str(t.get("title", "")),
                    "deps": list(t.get("deps", []) or []),
                    "acceptance": t.get("acceptance", ""),
                    "fallback": t.get("fallback", ""),
                }
            )
        ids = {t["id"] for t in out}
        for t in out:
            for d in t["deps"]:
                if d not in ids:
                    raise ValueError(f"task {t['id']} depends on missing task {d}")
        return out

    # ---------- api ----------
    def create(self, doc: dict) -> dict:
        if not isinstance(doc, dict):
            raise ValueError("plan doc must be dict")
        with self._thread_lock:
            fh = self._lock()
            try:
                data = self._read()
                plan_id = doc.get("plan_id") or f"plan-{data['seq'] + 1}"
                plan_id = str(plan_id)
                existing = [p for p in data["plans"] if p["plan_id"] == plan_id]
                if doc.get("version") is not None:
                    version = int(doc["version"])
                    if any(int(p["version"]) == version for p in existing):
                        raise ValueError(f"plan {plan_id} v{version} already exists")
                else:
                    version = max((int(p["version"]) for p in existing), default=0) + 1
                tasks = self._normalize_tasks(doc.get("tasks"))
                data["seq"] += 1
                plan = {
                    "plan_id": plan_id,
                    "version": version,
                    "hash": None,
                    "title": str(doc.get("title", "")),
                    "tasks": tasks,
                    "status": "draft",
                    "seq": data["seq"],
                    "created_at": time.time(),
                    "approved_at": None,
                    "approval_seq": None,
                    "approval_count": 0,
                    "allowed_actions": list(doc.get("allowed_actions", []) or []),
                }
                data["plans"].append(plan)
                self._write(data)
                return copy.deepcopy(plan)
            finally:
                self._unlock(fh)

    def approve(self, plan_id: str, version: int) -> str:
        """批准指定版本并返回不可变 hash（重复批准幂等，不重复征求批准）。"""
        version = int(version)
        with self._thread_lock:
            fh = self._lock()
            try:
                data = self._read()
                plan = self._find(data, plan_id, version)
                if plan is None:
                    raise KeyError(f"plan not found: {plan_id} v{version}")
                if plan.get("status") == "archived":
                    raise ValueError(f"plan {plan_id} v{version} is archived")
                if plan.get("status") == "approved" and plan.get("hash"):
                    return plan["hash"]
                data["approval_seq"] += 1
                plan["hash"] = canonical_plan_hash(plan)
                plan["status"] = "approved"
                plan["approved_at"] = time.time()
                plan["approval_seq"] = data["approval_seq"]
                plan["approval_count"] = int(plan.get("approval_count", 0)) + 1
                self._write(data)
                return plan["hash"]
            finally:
                self._unlock(fh)

    def get(self, plan_id: str, version: int | None = None) -> dict | None:
        with self._thread_lock:
            fh = self._lock()
            try:
                data = self._read()
                matches = [p for p in data["plans"] if p["plan_id"] == plan_id]
                if not matches:
                    return None
                if version is None:
                    plan = max(matches, key=lambda p: int(p["version"]))
                else:
                    plan = next((p for p in matches if int(p["version"]) == int(version)), None)
                return copy.deepcopy(plan) if plan is not None else None
            finally:
                self._unlock(fh)

    def list(self) -> list[dict]:
        with self._thread_lock:
            fh = self._lock()
            try:
                data = self._read()
                plans = sorted(data["plans"], key=lambda p: (p["plan_id"], int(p["version"])))
                return [copy.deepcopy(p) for p in plans]
            finally:
                self._unlock(fh)

    def archive(self, plan_id: str | None = None, version: int | None = None) -> int:
        """归档（已废弃）：指定 plan_id/version，或列全部计划。"""
        with self._thread_lock:
            fh = self._lock()
            try:
                data = self._read()
                count = 0
                for plan in data["plans"]:
                    if plan_id is not None and plan["plan_id"] != plan_id:
                        continue
                    if version is not None and int(plan["version"]) != int(version):
                        continue
                    if plan.get("status") != "archived":
                        plan["status"] = "archived"
                        plan["archived_at"] = time.time()
                        count += 1
                        entry = f"{plan['plan_id']}@{plan['version']}"
                        if entry not in data["archived"]:
                            data["archived"].append(entry)
                self._write(data)
                return count
            finally:
                self._unlock(fh)

    @staticmethod
    def _find(data: dict, plan_id: str, version: int) -> dict | None:
        for p in data["plans"]:
            if p["plan_id"] == plan_id and int(p["version"]) == int(version):
                return p
        return None
