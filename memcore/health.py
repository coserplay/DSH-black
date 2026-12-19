"""Health checks, repair, salvage and quarantine for memcore roots."""
from __future__ import annotations

import copy
import fcntl
import json
import os
import shutil
import time
from pathlib import Path

from .common import (
    ENTRY_TYPES,
    SCHEMA_VERSION,
    StoreLockedError,
    apply_ops,
    atomic_write,
    canonical_json,
    fsync_dir,
    sha256,
    validate_state_obj,
)
from .journal import scan_wal
from .snapshot import (
    check_pair,
    install_pair,
    manifest_for,
    manifest_to_bytes,
    state_to_bytes,
    write_snapshot,
)

SUBDIRS = ("snapshots", "replicas/r0", "replicas/r1", "replicas/r2", "quarantine")


def _root_path(index_or_root) -> Path:
    if not isinstance(index_or_root, (str, os.PathLike)):
        root = getattr(index_or_root, "root", None)
        if root is not None:
            return Path(root)
    return Path(index_or_root)


def _try_lock(root: Path) -> int:
    root.mkdir(parents=True, exist_ok=True)
    for sub in SUBDIRS:
        (root / sub).mkdir(parents=True, exist_ok=True)
    fd = os.open(str(root / "lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise StoreLockedError(f"store {root} is locked by another writer")
    return fd


def _unlock(fd: int):
    try:
        fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass
    try:
        os.close(fd)
    except OSError:
        pass


def _read_json_file(path: Path):
    try:
        return json.loads(path.read_bytes().decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None


# ---------------------------------------------------------------------- verify
def verify(index_or_root) -> dict:
    root = _root_path(index_or_root)
    problems: list[str] = []
    counts = {"state": 0, "wal": 0, "snapshots": 0, "replicas": 0}

    state = None
    state_ok = False
    state_path = root / "state.json"
    if not state_path.exists():
        problems.append("state.json missing")
    else:
        try:
            state = json.loads(state_path.read_bytes().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            problems.append(f"state.json unreadable: {exc}")
            state = None
        if state is not None:
            sp = validate_state_obj(state)
            problems.extend(f"state.json: {p}" for p in sp)
            if isinstance(state, dict) and isinstance(state.get("entries"), dict):
                counts["state"] = len(state["entries"])
            state_ok = not sp

    wal = scan_wal(root / "wal.log")
    counts["wal"] = len(wal["records"])
    if wal["bad"] is not None:
        note = wal["notes"][0] if wal["notes"] else ""
        problems.append(
            f"wal: bad record at line {wal['bad']['line']}: {wal['bad']['reason']} ({note})"
        )
    if state_ok and isinstance(state, dict):
        wtx = wal["records"][-1]["txid"] if wal["records"] else 0
        if state["txid"] > 0 and not any(
            r["txid"] == state["txid"] for r in wal["records"]
        ):
            problems.append(
                f"wal: state txid {state['txid']} not present in wal chain"
            )
        if state["txid"] < wtx:
            problems.append(
                f"state.json stale: txid {state['txid']} < wal txid {wtx}"
            )

    snapdir = root / "snapshots"
    seen_state_names = set()
    if snapdir.is_dir():
        for p in sorted(snapdir.glob("snap-*.json")):
            if p.name.endswith(".manifest.json"):
                continue
            seen_state_names.add(p.name)
            mp = p.with_name(p.name[:-5] + ".manifest.json")
            probs, _, _ = check_pair(p, mp)
            if probs:
                problems.extend(f"snapshots: {x}" for x in probs)
            else:
                counts["snapshots"] += 1
        for mp in sorted(snapdir.glob("snap-*.manifest.json")):
            sp_name = mp.name[: -len(".manifest.json")] + ".json"
            if sp_name not in seen_state_names:
                problems.append(f"snapshots: orphan manifest {mp.name}")

    repdir = root / "replicas"
    if repdir.is_dir():
        for i in range(3):
            rd = repdir / f"r{i}"
            if not rd.is_dir():
                continue
            sp = rd / "state.json"
            mp = rd / "manifest.json"
            if not sp.exists() and not mp.exists():
                continue
            probs, _, _ = check_pair(sp, mp)
            if probs:
                problems.extend(f"replica r{i}: {x}" for x in probs)
            else:
                counts["replicas"] += 1

    return {"ok": not problems, "problems": problems, "counts": counts}


# ------------------------------------------------------------------ quarantine
def _unique_name(qdir: Path, stem: str, suffix: str = "") -> str:
    base = str(int(time.time() * 1000))
    stamp = base
    n = 1
    while (qdir / f"{stem}-{stamp}{suffix}").exists():
        stamp = f"{base}-{n}"
        n += 1
    return stamp


def quarantine(index_or_root, src_path) -> str:
    """Move a suspicious file into <root>/quarantine/ and return its new path."""
    root = _root_path(index_or_root)
    qdir = root / "quarantine"
    qdir.mkdir(parents=True, exist_ok=True)
    src = Path(src_path)
    if not src.exists():
        raise FileNotFoundError(str(src))
    stamp = _unique_name(qdir, src.name)
    dest = qdir / f"{src.name}.{stamp}"
    try:
        os.replace(src, dest)
    except OSError:
        shutil.move(str(src), str(dest))
    fsync_dir(qdir)
    return str(dest)


def _move_into(src: Path, qdir: Path, stamp: str):
    if not src.exists():
        return None
    dest = qdir / f"{src.name}.{stamp}"
    try:
        os.replace(src, dest)
    except OSError:
        shutil.move(str(src), str(dest))
    return dest


def _quarantine_bad_snapshots(root: Path):
    snapdir = root / "snapshots"
    qdir = root / "quarantine"
    qdir.mkdir(parents=True, exist_ok=True)
    if not snapdir.is_dir():
        return
    stamp = str(int(time.time() * 1000))
    state_files = sorted(
        p
        for p in snapdir.glob("snap-*.json")
        if not p.name.endswith(".manifest.json")
    )
    seen_manifests = set()
    for sp in state_files:
        mp = sp.with_name(sp.name[:-5] + ".manifest.json")
        if mp.exists():
            seen_manifests.add(mp.name)
        probs, _, _ = check_pair(sp, mp)
        if probs:
            _move_into(sp, qdir, stamp)
            _move_into(mp, qdir, stamp)
    for mp in sorted(snapdir.glob("snap-*.manifest.json")):
        if mp.name not in seen_manifests:
            _move_into(mp, qdir, stamp)
    fsync_dir(qdir)


# ---------------------------------------------------------------------- salvage
def _normalize_salvaged(raw: dict) -> dict:
    content = raw["content"]
    eid = raw["id"]
    etype = raw.get("type") if raw.get("type") in ENTRY_TYPES else "memory"
    tags = raw.get("tags")
    if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
        tags = []
    ts = raw.get("ts") if type(raw.get("ts")) is int else 0
    rev = raw.get("rev") if type(raw.get("rev")) is int and raw["rev"] > 0 else 1
    entry = {
        "id": eid,
        "type": etype,
        "content": content,
        "tags": list(tags),
        "ts": ts,
        "rev": rev,
        "deleted": bool(raw.get("deleted", False)),
        "sha256": sha256(content),
    }
    if raw.get("archived") or etype == "archive":
        entry["archived"] = True
    return entry


def _entry_score(raw: dict) -> tuple:
    valid_sha = 1 if raw.get("sha256") == sha256(raw["content"]) else 0
    rev = raw.get("rev") if type(raw.get("rev")) is int else 0
    ts = raw.get("ts") if type(raw.get("ts")) is int else 0
    return (valid_sha, rev, ts)


def _collect_from_obj(obj, collected: dict, order: list) -> bool:
    """Extract entry-like dicts from a parsed JSON object. Returns True if found."""
    found = False

    def add(raw):
        nonlocal found
        if (
            isinstance(raw, dict)
            and isinstance(raw.get("id"), str)
            and raw["id"]
            and isinstance(raw.get("content"), str)
        ):
            found = True
            eid = raw["id"]
            if eid not in collected:
                collected[eid] = raw
                order.append(eid)
            elif _entry_score(raw) >= _entry_score(collected[eid]):
                collected[eid] = raw

    if isinstance(obj, dict):
        if isinstance(obj.get("entries"), dict):
            for value in obj["entries"].values():
                add(value)
        if isinstance(obj.get("ops"), list):
            for op in obj["ops"]:
                if isinstance(op, dict):
                    add(op.get("entry"))
        if "id" in obj and "content" in obj and not isinstance(obj.get("entries"), dict):
            add(obj)
    return found


def salvage(index_or_root) -> list[dict]:
    """Scan WAL, snapshots, replicas and state for recoverable entries."""
    root = _root_path(index_or_root)
    qdir = root / "quarantine"
    qdir.mkdir(parents=True, exist_ok=True)
    collected: dict[str, dict] = {}
    order: list[str] = []
    unparsed: list[bytes] = []

    def scan_json_file(path: Path):
        if not path.is_file():
            return
        try:
            raw = path.read_bytes()
            if not raw.strip():
                return
            obj = json.loads(raw.decode("utf-8"))
        except Exception:  # noqa: BLE001
            unparsed.append(raw if raw.endswith(b"\n") else raw + b"\n")
            return
        if not _collect_from_obj(obj, collected, order):
            if raw.strip():
                unparsed.append(raw if raw.endswith(b"\n") else raw + b"\n")

    # WAL: line by line so one bad line does not hide the rest.
    wal_path = root / "wal.log"
    if wal_path.is_file():
        data = wal_path.read_bytes()
        for line in data.split(b"\n"):
            if not line.strip():
                continue
            try:
                obj = json.loads(line.decode("utf-8"))
            except Exception:  # noqa: BLE001
                unparsed.append(line + b"\n")
                continue
            if not _collect_from_obj(obj, collected, order):
                unparsed.append(line + b"\n")

    scan_json_file(root / "state.json")
    snapdir = root / "snapshots"
    if snapdir.is_dir():
        for p in sorted(snapdir.glob("snap-*.json")):
            if p.name.endswith(".manifest.json"):
                continue
            scan_json_file(p)
    repdir = root / "replicas"
    if repdir.is_dir():
        for rd in sorted(repdir.iterdir()):
            if rd.is_dir():
                scan_json_file(rd / "state.json")

    entries = [_normalize_salvaged(collected[eid]) for eid in order]
    stamp = _unique_name(qdir, "salvaged", ".jsonl")
    salv_path = qdir / f"salvaged-{stamp}.jsonl"
    body = "".join(canonical_json(e) + "\n" for e in entries).encode("utf-8")
    atomic_write(salv_path, body)
    if unparsed:
        unparsed_path = qdir / f"unparsed-{stamp}.log"
        atomic_write(unparsed_path, b"".join(unparsed))
    return entries


# ----------------------------------------------------------------------- repair
def _load_valid_state(path: Path):
    if not path.exists():
        return None
    try:
        obj = json.loads(path.read_bytes().decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None
    if isinstance(obj, dict) and not validate_state_obj(obj):
        return obj
    return None


def repair(index_or_root, mirror_dir=None) -> dict:
    root = _root_path(index_or_root)
    initial = verify(root)["problems"]
    lock_fd = _try_lock(root)
    actions: list[str] = []
    source = None
    lost: list[str] = []
    try:
        wal_path = root / "wal.log"
        wal = scan_wal(wal_path)
        valid_records = wal["records"]
        if wal["bad"] is not None:
            fd = os.open(str(wal_path), os.O_RDWR)
            try:
                os.ftruncate(fd, wal["valid_end"])
                os.fsync(fd)
            finally:
                os.close(fd)
            fsync_dir(root)
            actions.append("wal_truncated")

        state = _load_valid_state(root / "state.json")
        if state is not None:
            source = "state"
        else:
            # 1) replicas r0 -> r1 -> r2, choose newest valid
            best = None
            for i in range(3):
                rd = root / "replicas" / f"r{i}"
                probs, obj, _man = check_pair(rd / "state.json", rd / "manifest.json")
                if probs or obj is None:
                    continue
                if best is None or obj["txid"] > best[0]:
                    best = (obj["txid"], obj, f"replica:r{i}")
            if best is not None:
                state = best[1]
                source = best[2]
            else:
                # 2) newest intact snapshot
                snaps = []
                snapdir = root / "snapshots"
                if snapdir.is_dir():
                    for p in snapdir.glob("snap-*.json"):
                        if p.name.endswith(".manifest.json"):
                            continue
                        mp = p.with_name(p.name[:-5] + ".manifest.json")
                        probs, obj, _man = check_pair(p, mp)
                        if not probs and obj is not None:
                            snaps.append((obj["txid"], p.name, obj))
                if snaps:
                    snaps.sort(key=lambda x: (x[0], x[1]), reverse=True)
                    state = snaps[0][2]
                    source = f"snapshot:{snaps[0][1]}"
                else:
                    # 3) all broken: salvage
                    salv = salvage(root)
                    by_id = {e["id"]: e for e in salv}
                    last_wal = valid_records[-1]["txid"] if valid_records else 0
                    state = {
                        "schema_version": SCHEMA_VERSION,
                        "txid": last_wal,
                        "entries": by_id,
                    }
                    source = "salvage"
                    actions.append("salvaged")

        assert state is not None
        entries = copy.deepcopy(state["entries"])
        txid = state["txid"]
        replayed = 0
        for rec in valid_records:
            if rec["txid"] > txid:
                apply_ops(entries, rec["ops"])
                txid = rec["txid"]
                replayed += 1
        if replayed:
            actions.append(f"replayed:{replayed}")

        if source == "salvage":
            expected = set()
            for rec in valid_records:
                for op in rec["ops"]:
                    expected.add(op["entry"]["id"])
            lost = sorted(expected - set(entries.keys()))

        new_state = {
            "schema_version": SCHEMA_VERSION,
            "txid": txid,
            "entries": entries,
        }
        problems = validate_state_obj(new_state)
        if problems:
            # Last resort: drop invalid entries rather than write corrupt state.
            clean = {}
            for eid, entry in entries.items():
                single = {"schema_version": SCHEMA_VERSION, "txid": txid,
                          "entries": {eid: entry}}
                if not validate_state_obj(single):
                    clean[eid] = entry
                else:
                    lost.append(eid)
            new_state["entries"] = clean
            for eid in lost:
                entries.pop(eid, None)
            actions.append("dropped_invalid")
        data = state_to_bytes(new_state)
        atomic_write(root / "state.json", data)
        actions.append("state_written")

        _quarantine_bad_snapshots(root)

        created_at = int(time.time())
        write_snapshot(
            root,
            data,
            new_state,
            created_at=created_at,
            mirror_dir=mirror_dir,
            warnings=[],
        )
        actions.append("snapshot_written")

        manifest_data = manifest_to_bytes(manifest_for(data, new_state, created_at))
        for i in range(3):
            rd = root / "replicas" / f"r{i}"
            sp = rd / "state.json"
            mp = rd / "manifest.json"
            if not sp.exists() and not mp.exists():
                continue
            probs, _, _ = check_pair(sp, mp)
            if probs:
                install_pair(rd, data, manifest_data)
                actions.append(f"replica_healed:r{i}")

        repaired = bool(actions)
        from_value = source if (actions or initial) else None
        return {
            "repaired": repaired,
            "from": from_value,
            "lost": lost,
            "problems": initial,
        }
    finally:
        _unlock(lock_fd)


__all__ = ["quarantine", "repair", "salvage", "verify"]
