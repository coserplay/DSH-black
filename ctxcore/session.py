"""append-only 会话事件流 + 哈希链（A30/A31）。"""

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
from typing import Any

GENESIS_HASH = "0" * 64
CORE_FIELDS = {"seq", "ts", "role", "kind", "content", "prev_hash", "hash"}
VALID_ROLES = {"user", "assistant", "tool", "system"}
VALID_KINDS = {"message", "tool_call", "tool_result", "pin", "plan"}


class SwitchError(Exception):
    """模型切换校验失败（已回滚原模型）。"""

    def __init__(self, message: str, receipt: dict | None = None):
        super().__init__(message)
        self.receipt = receipt


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def event_hash(event: dict) -> str:
    """不含 hash 字段的事件规范 JSON 的 sha256。"""
    body = {k: v for k, v in event.items() if k != "hash"}
    return hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()


def make_event(
    seq: int,
    prev_hash: str,
    role: str,
    kind: str,
    content: Any,
    **kw: Any,
) -> dict:
    if role not in VALID_ROLES:
        raise ValueError(f"invalid role: {role!r}")
    if kind not in VALID_KINDS:
        raise ValueError(f"invalid kind: {kind!r}")
    bad = CORE_FIELDS & set(kw)
    if bad:
        raise ValueError(f"reserved event fields: {sorted(bad)}")
    event = {
        "seq": seq,
        "ts": time.time(),
        "role": role,
        "kind": kind,
        "content": content,
        "prev_hash": prev_hash,
    }
    event.update(kw)
    event["hash"] = event_hash(event)
    return event


class SessionStore:
    """append-only 会话事件流，事件落盘为 JSONL 并形成 sha256 哈希链。

    文件布局（root 目录下）：
      events.jsonl  每行一个事件
      meta.json     {"model": str|None, "streaming": bool, ...}
      switches/     切换事务记录与快照
      .lock         文件锁（多实例/并发写安全）
    """

    def __init__(self, root: str | os.PathLike):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.events_path = self.root / "events.jsonl"
        self.meta_path = self.root / "meta.json"
        self.lock_path = self.root / ".lock"
        self.switches_dir = self.root / "switches"
        self.switches_dir.mkdir(parents=True, exist_ok=True)
        if not self.events_path.exists():
            self.events_path.touch()
        self._thread_lock = threading.RLock()

    # ---------- locking ----------
    def _file_lock(self):
        fh = open(self.lock_path, "a+")
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        return fh

    @staticmethod
    def _unlock(fh) -> None:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()

    # ---------- internal io ----------
    def _read_events_unlocked(self) -> list[dict]:
        out: list[dict] = []
        with open(self.events_path, "r", encoding="utf-8") as fh:
            for lineno, line in enumerate(fh, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError as exc:
                    raise ValueError(f"corrupt events.jsonl line {lineno}: {exc}") from exc
                if not isinstance(ev, dict) or "seq" not in ev or "hash" not in ev:
                    raise ValueError(f"corrupt event at line {lineno}")
                out.append(ev)
        return out

    def _read_meta_unlocked(self) -> dict:
        if not self.meta_path.exists():
            return {"model": None, "streaming": False}
        try:
            with open(self.meta_path, "r", encoding="utf-8") as fh:
                meta = json.load(fh)
        except (json.JSONDecodeError, OSError):
            return {"model": None, "streaming": False}
        meta.setdefault("model", None)
        meta.setdefault("streaming", False)
        return meta

    def _write_meta_unlocked(self, meta: dict) -> None:
        tmp = self.meta_path.with_suffix(f".tmp.{os.getpid()}.{uuid.uuid4().hex[:6]}")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(meta, fh, ensure_ascii=False, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.meta_path)

    def atomic_write_json(self, path: Path, data: Any) -> None:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + f".tmp.{os.getpid()}.{uuid.uuid4().hex[:6]}")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, sort_keys=True, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)

    # ---------- events ----------
    def append(self, role: str, kind: str, content: Any, **kw: Any) -> dict:
        """追加一条事件，返回带 seq/ts/prev_hash/hash 的完整事件副本。"""
        with self._thread_lock:
            fh = self._file_lock()
            try:
                with open(self.events_path, "r", encoding="utf-8") as rf:
                    lines = [ln for ln in rf.read().splitlines() if ln.strip()]
                if lines:
                    last = json.loads(lines[-1])
                    seq = int(last["seq"]) + 1
                    prev_hash = last["hash"]
                else:
                    seq = 0
                    prev_hash = GENESIS_HASH
                event = make_event(seq, prev_hash, role, kind, content, **kw)
                with open(self.events_path, "a", encoding="utf-8") as wf:
                    wf.write(canonical_json(event) + "\n")
                    wf.flush()
                    os.fsync(wf.fileno())
                return copy.deepcopy(event)
            finally:
                self._unlock(fh)

    def events(self) -> list[dict]:
        """返回全部事件的副本（按 seq 顺序）。"""
        with self._thread_lock:
            fh = self._file_lock()
            try:
                return [copy.deepcopy(e) for e in self._read_events_unlocked()]
            finally:
                self._unlock(fh)

    def count(self) -> int:
        return len(self.events())

    # ---------- pins ----------
    def pin(self, seq: int) -> dict:
        if not isinstance(seq, int):
            raise ValueError("pin seq must be int")
        existing = {e["seq"] for e in self.events()}
        if seq not in existing:
            raise ValueError(f"cannot pin missing seq {seq}")
        for e in self.events():
            if e["kind"] == "pin" and e.get("pin_seq") == seq:
                return copy.deepcopy(e)
        return self.append(
            "system",
            "pin",
            f"pin seq {seq}",
            pin_seq=seq,
        )

    def pins(self) -> list[int]:
        """已钉扎的目标 seq 列表（升序去重）。"""
        return sorted({int(e["pin_seq"]) for e in self.events() if e["kind"] == "pin" and "pin_seq" in e})

    def pin_event_seqs(self) -> list[int]:
        return [e["seq"] for e in self.events() if e["kind"] == "pin"]

    # ---------- meta ----------
    def get_meta(self) -> dict:
        with self._thread_lock:
            fh = self._file_lock()
            try:
                return self._read_meta_unlocked()
            finally:
                self._unlock(fh)

    def set_meta(self, **kw: Any) -> dict:
        with self._thread_lock:
            fh = self._file_lock()
            try:
                meta = self._read_meta_unlocked()
                meta.update(kw)
                self._write_meta_unlocked(meta)
                return copy.deepcopy(meta)
            finally:
                self._unlock(fh)

    def set_streaming(self, value: bool) -> dict:
        return self.set_meta(streaming=bool(value))

    def is_streaming(self) -> bool:
        return bool(self.get_meta().get("streaming"))

    # ---------- tool call state ----------
    def pending_tool_calls(self) -> list[str]:
        """尚无终态 tool_result 的在途工具调用 call_id 列表（按出现顺序）。"""
        events = self.events()
        results: dict[str, dict] = {}
        for e in events:
            if e["kind"] == "tool_result" and e.get("call_id"):
                results.setdefault(e["call_id"], e)
        pending: list[str] = []
        seen: set[str] = set()
        for e in events:
            if e["kind"] != "tool_call":
                continue
            cid = e.get("call_id")
            if not cid or cid in seen:
                continue
            seen.add(cid)
            terminal_call = e.get("status") in ("unknown", "aborted", "done", "error", "cancelled")
            if cid not in results and not terminal_call:
                pending.append(cid)
        return pending

    def tool_result_for(self, call_id: str) -> dict | None:
        for e in self.events():
            if e["kind"] == "tool_result" and e.get("call_id") == call_id:
                return e
        return None

    # ---------- chain verification ----------
    def verify_chain(self) -> dict:
        events = self.events()
        problems: list[str] = []
        prev = GENESIS_HASH
        for idx, ev in enumerate(events):
            if ev.get("seq") != idx:
                problems.append(f"seq gap at index {idx}: got {ev.get('seq')}")
            if ev.get("prev_hash") != prev:
                problems.append(f"prev_hash mismatch at seq {ev.get('seq')}")
            if event_hash(ev) != ev.get("hash"):
                problems.append(f"hash mismatch at seq {ev.get('seq')}")
            prev = ev.get("hash", "")
        return {
            "ok": not problems,
            "problems": problems,
            "count": len(events),
            "last_hash": prev if events else GENESIS_HASH,
        }

    # ---------- export / import ----------
    def export(self, path: str | os.PathLike) -> dict:
        events = self.events()
        chain = self.verify_chain()
        if not chain["ok"]:
            raise ValueError(f"cannot export corrupt session: {chain['problems']}")
        bundle = {
            "format": "ctxcore-session-v1",
            "count": len(events),
            "last_hash": chain["last_hash"],
            "pins": self.pins(),
            "meta": self.get_meta(),
            "events": events,
        }
        target = Path(path)
        self.atomic_write_json(target, bundle)
        return {"path": str(target), "count": len(events), "last_hash": chain["last_hash"]}

    def import_file(self, path: str | os.PathLike) -> dict:
        """把导出文件导入当前会话（仅允许空会话），校验哈希链后原子落盘。"""
        with open(path, "r", encoding="utf-8") as fh:
            bundle = json.load(fh)
        if bundle.get("format") != "ctxcore-session-v1":
            raise ValueError("unsupported bundle format")
        events = bundle.get("events")
        if not isinstance(events, list):
            raise ValueError("bundle missing events")
        # 独立重算链
        prev = GENESIS_HASH
        for idx, ev in enumerate(events):
            if ev.get("seq") != idx:
                raise ValueError(f"import seq gap at {idx}")
            if ev.get("prev_hash") != prev:
                raise ValueError(f"import prev_hash mismatch at seq {ev.get('seq')}")
            if event_hash(ev) != ev.get("hash"):
                raise ValueError(f"import hash mismatch at seq {ev.get('seq')}")
            prev = ev["hash"]
        with self._thread_lock:
            fh = self._file_lock()
            try:
                existing = self._read_events_unlocked()
                if existing:
                    raise ValueError("target session is not empty")
                tmp = self.events_path.with_suffix(".tmp")
                with open(tmp, "w", encoding="utf-8") as wf:
                    for ev in events:
                        wf.write(canonical_json(ev) + "\n")
                    wf.flush()
                    os.fsync(wf.fileno())
                os.replace(tmp, self.events_path)
                meta = bundle.get("meta") or {"model": None, "streaming": False}
                meta.setdefault("model", None)
                meta.setdefault("streaming", False)
                self._write_meta_unlocked(meta)
                return {"count": len(events), "last_hash": prev}
            finally:
                self._unlock(fh)


def import_session(root: str | os.PathLike, path: str | os.PathLike) -> SessionStore:
    store = SessionStore(root)
    store.import_file(path)
    return store
