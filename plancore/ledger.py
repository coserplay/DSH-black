"""每步证据台账（append-only JSONL）。"""

from __future__ import annotations

import copy
import fcntl
import json
import os
import threading
import time
from pathlib import Path


class Ledger:
    def __init__(self, root: str | os.PathLike = "data/ledger"):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.path = self.root / "ledger.jsonl"
        self.lock_path = self.root / ".lock"
        self._thread_lock = threading.RLock()
        if not self.path.exists():
            self.path.touch()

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

    def _entries_unlocked(self) -> list[dict]:
        entries = []
        with open(self.path, "r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    entries.append(json.loads(line))
        return entries

    def record(self, step_id: str, evidence) -> dict:
        with self._thread_lock:
            fh = self._lock()
            try:
                entries = self._entries_unlocked()
                seq = len(entries)
                ev = evidence if isinstance(evidence, dict) else {"summary": evidence}
                entry = {
                    "seq": seq,
                    "ts": time.time(),
                    "step_id": str(step_id),
                    "status": ev.get("status", "done"),
                    "evidence": copy.deepcopy(ev),
                }
                for key in ("idempotency_key", "exec_id"):
                    if key in ev:
                        entry[key] = ev[key]
                with open(self.path, "a", encoding="utf-8") as wf:
                    wf.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
                    wf.flush()
                    os.fsync(wf.fileno())
                return copy.deepcopy(entry)
            finally:
                self._unlock(fh)

    def state(self) -> dict:
        with self._thread_lock:
            fh = self._lock()
            try:
                entries = self._entries_unlocked()
                steps: dict[str, dict] = {}
                for e in entries:
                    sid = e["step_id"]
                    st = steps.setdefault(sid, {"status": None, "evidence": [], "entries": 0})
                    st["status"] = e.get("status")
                    st["evidence"].append(copy.deepcopy(e.get("evidence")))
                    st["entries"] += 1
                    st["last_seq"] = e.get("seq")
                return {
                    "count": len(entries),
                    "entries": copy.deepcopy(entries),
                    "steps": steps,
                }
            finally:
                self._unlock(fh)

    def entries_for(self, step_id: str) -> list[dict]:
        return [e for e in self.state()["entries"] if e["step_id"] == str(step_id)]
