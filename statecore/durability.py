"""Durable append-only commit log with hash chaining and atomic checkpoints.

A10: committed data survives power loss / SIGKILL; recovery always lands on the
last fully committed record, reports a recovery summary and can continue writing.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import time

GENESIS_HASH = "0" * 64
VALID_OPS = {"set", "delete", "incr", "event"}


def canonical(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _fsync_dir(path: str) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def _validate_op(op) -> dict:
    if not isinstance(op, dict) or op.get("op") not in VALID_OPS:
        raise ValueError("op must be a dict with op in %s" % sorted(VALID_OPS))
    if op["op"] in ("set", "incr", "delete") and "key" not in op:
        raise ValueError("op %s requires key" % op["op"])
    if op["op"] == "set" and "value" not in op:
        raise ValueError("set requires value")
    return op


def apply_op(state: dict, op: dict) -> None:
    kind = op.get("op")
    if kind == "set":
        state[str(op["key"])] = op["value"]
    elif kind == "delete":
        state.pop(str(op["key"]), None)
    elif kind == "incr":
        key = str(op["key"])
        state[key] = int(state.get(key, 0)) + int(op.get("by", 1))
    elif kind == "event":
        state.setdefault("events", []).append(op.get("event"))
    else:  # pragma: no cover - guarded by _validate_op
        raise ValueError("unknown op %r" % (kind,))


def _scan_wal(path: str):
    """Return (records, valid_end, total_size, notes) for the longest valid prefix."""
    notes = []
    if not os.path.exists(path):
        return [], 0, 0, notes
    with open(path, "rb") as fh:
        data = fh.read()
    total = len(data)
    records = []
    offset = 0
    prev_hash = GENESIS_HASH
    prev_txid = 0
    while offset < total:
        nl = data.find(b"\n", offset)
        if nl == -1:
            notes.append("torn_tail_without_newline")
            break
        raw = data[offset:nl]
        try:
            rec = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            notes.append("invalid_json_at_offset=%d" % offset)
            break
        ok = isinstance(rec, dict) and all(k in rec for k in ("txid", "op", "prev", "hash"))
        if not ok:
            notes.append("bad_record_shape_at_offset=%d" % offset)
            break
        if rec["txid"] != prev_txid + 1:
            notes.append("txid_gap_at_offset=%d" % offset)
            break
        if rec["prev"] != prev_hash:
            notes.append("prev_hash_mismatch_at_offset=%d" % offset)
            break
        base = {"txid": rec["txid"], "ts": rec.get("ts"), "op": rec["op"], "prev": rec["prev"]}
        if sha256_text(canonical(base)) != rec["hash"]:
            notes.append("hash_mismatch_at_offset=%d" % offset)
            break
        records.append(rec)
        prev_hash = rec["hash"]
        prev_txid = rec["txid"]
        offset = nl + 1
    return records, offset, total, notes


class CommitLog:
    def __init__(self, root: str):
        self.root = os.path.abspath(root)
        os.makedirs(self.root, exist_ok=True)
        self.wal_path = os.path.join(self.root, "wal.jsonl")
        self.ckpt_path = os.path.join(self.root, "checkpoint.json")
        self.ckpt_bak_path = os.path.join(self.root, "checkpoint.bak.json")
        self.lock_path = os.path.join(self.root, ".lock")

    # ---- locking -------------------------------------------------------
    def _acquire_lock(self):
        fh = open(self.lock_path, "a+")
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        return fh

    @staticmethod
    def _release_lock(fh):
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        finally:
            fh.close()

    # ---- checkpoint helpers -------------------------------------------
    def _read_checkpoint_file(self, path: str):
        try:
            with open(path, "r", encoding="utf-8") as fh:
                ck = json.load(fh)
            if not isinstance(ck, dict):
                return None, "bad_shape"
            if not all(k in ck for k in ("to_txid", "state", "state_sha256")):
                return None, "missing_keys"
            if sha256_text(canonical(ck["state"])) != ck["state_sha256"]:
                return None, "state_sha_mismatch"
            if not isinstance(ck["to_txid"], int) or ck["to_txid"] < 0:
                return None, "bad_txid"
            return ck, None
        except FileNotFoundError:
            return None, "missing"
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, TypeError):
            return None, "corrupt"

    @staticmethod
    def _atomic_write(path: str, data: str) -> None:
        tmp = path + ".tmp.%d" % os.getpid()
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, data.encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(tmp, path)
        _fsync_dir(os.path.dirname(path))

    # ---- public API ----------------------------------------------------
    def append(self, op: dict) -> dict:
        op = _validate_op(op)
        lock = self._acquire_lock()
        try:
            return self._append_locked(op)
        finally:
            self._release_lock(lock)

    def _append_locked(self, op: dict) -> dict:
        records, valid_end, total, _ = _scan_wal(self.wal_path)
        if valid_end < total:
            # never append behind a torn tail: drop it under the lock
            fd = os.open(self.wal_path, os.O_WRONLY)
            try:
                os.ftruncate(fd, valid_end)
                os.fsync(fd)
            finally:
                os.close(fd)
        prev_hash = records[-1]["hash"] if records else GENESIS_HASH
        txid = records[-1]["txid"] + 1 if records else 1
        ts = time.time()
        base = {"txid": txid, "ts": ts, "op": op, "prev": prev_hash}
        rec = dict(base)
        rec["hash"] = sha256_text(canonical(base))
        line = (canonical(rec) + "\n").encode("utf-8")
        existed = os.path.exists(self.wal_path)
        fd = os.open(self.wal_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            view = memoryview(line)
            while view:
                n = os.write(fd, view)
                if n <= 0:
                    raise OSError("short write")
                view = view[n:]
            os.fsync(fd)
        finally:
            os.close(fd)
        if not existed:
            _fsync_dir(self.root)
        return {"txid": txid, "hash": rec["hash"]}

    def recover(self) -> dict:
        """Replay WAL + checkpoint, truncate a torn tail, return a summary."""
        lock = self._acquire_lock()
        try:
            notes = []
            records, valid_end, total, scan_notes = _scan_wal(self.wal_path)
            notes.extend(scan_notes)
            last_txid = records[-1]["txid"] if records else 0

            ck, why = self._read_checkpoint_file(self.ckpt_path)
            if ck is None and why != "missing":
                notes.append("checkpoint_primary_%s" % why)
            if ck is None:
                bak, why_bak = self._read_checkpoint_file(self.ckpt_bak_path)
                if bak is not None:
                    ck = bak
                    notes.append("checkpoint_recovered_from_backup")
                elif why_bak != "missing":
                    notes.append("checkpoint_backup_%s" % why_bak)

            from_txid = 0
            state: dict = {}
            if ck is not None and ck["to_txid"] <= last_txid:
                state = json.loads(canonical(ck["state"]))
                from_txid = ck["to_txid"]
                notes.append("checkpoint_ok")
            elif ck is not None:
                notes.append("checkpoint_ahead_of_wal_ignored")
                state = {}
            else:
                if not notes:
                    notes.append("no_checkpoint_full_replay")

            replayed = 0
            for rec in records:
                if rec["txid"] > from_txid:
                    try:
                        apply_op(state, rec["op"])
                    except (KeyError, TypeError, ValueError):
                        # Should be unreachable because _scan_wal validated shape;
                        # fall back to a full replay from genesis in that case.
                        state = {}
                        from_txid = 0
                        replayed = 0
                        for rec2 in records:
                            apply_op(state, rec2["op"])
                            replayed += 1
                            from_txid = rec2["txid"]
                        break
                    replayed += 1

            truncated = max(0, total - valid_end)
            if truncated:
                fd = os.open(self.wal_path, os.O_WRONLY)
                try:
                    os.ftruncate(fd, valid_end)
                    os.fsync(fd)
                finally:
                    os.close(fd)
                notes.append("truncated_tail_bytes=%d" % truncated)
            return {
                "to_txid": last_txid,
                "from": from_txid,
                "state": state,
                "notes": notes,
                "replayed": replayed,
                "truncated_bytes": truncated,
            }
        finally:
            self._release_lock(lock)

    def checkpoint(self) -> dict:
        """Write an atomic checkpoint manifest (plus one backup replica)."""
        lock = self._acquire_lock()
        try:
            rec = self._recover_locked()
            state = rec["state"]
            doc = {
                "version": 1,
                "to_txid": rec["to_txid"],
                "state": state,
                "state_sha256": sha256_text(canonical(state)),
                "created_at": time.time(),
            }
            old_primary, _ = self._read_checkpoint_file(self.ckpt_path)
            if old_primary is not None:
                self._atomic_write(self.ckpt_bak_path, canonical(old_primary))
            elif not os.path.exists(self.ckpt_bak_path):
                # keep a valid replica even for the first checkpoint
                self._atomic_write(self.ckpt_bak_path, canonical(doc))
            self._atomic_write(self.ckpt_path, canonical(doc))
            return {"to_txid": rec["to_txid"], "path": self.ckpt_path, "state_sha256": doc["state_sha256"]}
        finally:
            self._release_lock(lock)

    def _recover_locked(self) -> dict:
        """Same as recover() but assumes the caller already holds the lock."""
        records, valid_end, total, scan_notes = _scan_wal(self.wal_path)
        notes = list(scan_notes)
        last_txid = records[-1]["txid"] if records else 0
        ck, _ = self._read_checkpoint_file(self.ckpt_path)
        state: dict = {}
        from_txid = 0
        if ck is not None and ck["to_txid"] <= last_txid:
            state = json.loads(canonical(ck["state"]))
            from_txid = ck["to_txid"]
        for rec in records:
            if rec["txid"] > from_txid:
                apply_op(state, rec["op"])
        truncated = max(0, total - valid_end)
        if truncated:
            fd = os.open(self.wal_path, os.O_WRONLY)
            try:
                os.ftruncate(fd, valid_end)
                os.fsync(fd)
            finally:
                os.close(fd)
            notes.append("truncated_tail_bytes=%d" % truncated)
        return {"to_txid": last_txid, "from": from_txid, "state": state,
                "notes": notes, "replayed": max(0, last_txid - from_txid), "truncated_bytes": truncated}

    # ---- export / import -------------------------------------------------
    def export_json(self, path: str) -> dict:
        rec = self.recover()
        doc = {
            "version": 1,
            "to_txid": rec["to_txid"],
            "state": rec["state"],
            "state_sha256": sha256_text(canonical(rec["state"])),
        }
        self._atomic_write(os.path.abspath(path), canonical(doc))
        return doc

    @classmethod
    def import_json(cls, root: str, path: str, replace: bool = True) -> "CommitLog":
        with open(path, "r", encoding="utf-8") as fh:
            doc = json.load(fh)
        if sha256_text(canonical(doc["state"])) != doc["state_sha256"]:
            raise ValueError("import state_sha256 mismatch")
        log = cls(root)
        lock = log._acquire_lock()
        try:
            if replace:
                for p in (log.wal_path, log.ckpt_path, log.ckpt_bak_path):
                    if os.path.exists(p):
                        os.unlink(p)
            for key in sorted(doc["state"]):
                log._append_locked({"op": "set", "key": key, "value": doc["state"][key]})
        finally:
            log._release_lock(lock)
        return log
