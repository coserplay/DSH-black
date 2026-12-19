"""Snapshots, manifests, three-replica rotation and optional external mirror."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

from .common import (
    SCHEMA_VERSION,
    atomic_write,
    canonical_json,
    fsync_dir,
    sha256,
    validate_state_obj,
)


def state_to_bytes(state: dict) -> bytes:
    return (canonical_json(state) + "\n").encode("utf-8")


def manifest_for(state_data: bytes, state: dict, created_at: int) -> dict:
    return {
        "schema_version": SCHEMA_VERSION,
        "txid": state["txid"],
        "entries": len(state["entries"]),
        "state_sha256": sha256(state_data),
        "created_at": int(created_at),
    }


def manifest_to_bytes(manifest: dict) -> bytes:
    return (canonical_json(manifest) + "\n").encode("utf-8")


def check_pair(state_path, manifest_path) -> tuple[list[str], dict | None, dict | None]:
    """Validate a state file + manifest pair without modifying anything."""
    problems: list[str] = []
    state_obj = None
    manifest = None
    sp = Path(state_path)
    mp = Path(manifest_path)
    raw = None
    if not sp.exists():
        problems.append(f"missing state file: {sp.name}")
    if not mp.exists():
        problems.append(f"missing manifest file: {mp.name}")
    if not sp.exists() or not mp.exists():
        return problems, None, None

    try:
        raw = sp.read_bytes()
        state_obj = json.loads(raw.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - report every corruption
        problems.append(f"{sp.name}: unreadable state: {exc}")
        state_obj = None
    if state_obj is not None:
        for p in validate_state_obj(state_obj):
            problems.append(f"{sp.name}: {p}")

    try:
        manifest = json.loads(mp.read_bytes().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        problems.append(f"{mp.name}: unreadable manifest: {exc}")
        manifest = None

    if manifest is not None:
        if not isinstance(manifest, dict):
            problems.append(f"{mp.name}: manifest is not an object")
            manifest = None
        else:
            if manifest.get("schema_version") != SCHEMA_VERSION:
                problems.append(f"{mp.name}: bad schema_version")
            if type(manifest.get("txid")) is not int or manifest["txid"] < 0:
                problems.append(f"{mp.name}: bad txid")
            if type(manifest.get("entries")) is not int or manifest["entries"] < 0:
                problems.append(f"{mp.name}: bad entries count")
            if type(manifest.get("created_at")) is not int:
                problems.append(f"{mp.name}: bad created_at")
            if not isinstance(manifest.get("state_sha256"), str):
                problems.append(f"{mp.name}: bad state_sha256")
            if raw is not None:
                if manifest.get("state_sha256") != sha256(raw):
                    problems.append(f"{mp.name}: state_sha256 mismatch")
            if isinstance(state_obj, dict):
                if manifest.get("txid") != state_obj.get("txid"):
                    problems.append(f"{mp.name}: txid mismatch with state")
                ents = state_obj.get("entries")
                if isinstance(ents, dict) and manifest.get("entries") != len(ents):
                    problems.append(f"{mp.name}: entries count mismatch with state")
    return problems, state_obj, manifest


def _write_synced(path, data: bytes):
    with open(path, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())


def install_pair(target_dir, state_data: bytes, manifest_data: bytes):
    """Install a validated state+manifest pair into target_dir atomically.

    Candidates are written and fsynced first, validated in memory, then moved
    into place. There is no in-place rewrite of an existing file.
    """
    target = Path(target_dir)
    target.mkdir(parents=True, exist_ok=True)
    token = f"{os.getpid()}-{time.time_ns()}"
    cand_state = target / f".state.json.cand-{token}"
    cand_manifest = target / f".manifest.json.cand-{token}"
    try:
        _write_synced(cand_state, state_data)
        _write_synced(cand_manifest, manifest_data)
        problems, _, _ = check_pair(cand_state, cand_manifest)
        if problems:
            raise ValueError(
                "candidate state/manifest failed validation: " + "; ".join(problems)
            )
        os.replace(cand_state, target / "state.json")
        os.replace(cand_manifest, target / "manifest.json")
        fsync_dir(target)
    finally:
        for cand in (cand_state, cand_manifest):
            try:
                os.unlink(cand)
            except OSError:
                pass


def write_snapshot(
    root,
    state_data: bytes,
    state: dict,
    created_at: int | None = None,
    mirror_dir=None,
    warnings: list | None = None,
) -> dict:
    """Write a snapshot + manifest, rotate replicas, and copy to mirror."""
    if warnings is None:
        warnings = []
    root = Path(root)
    for sub in ("snapshots", "replicas/r0", "replicas/r1", "replicas/r2", "quarantine"):
        (root / sub).mkdir(parents=True, exist_ok=True)

    problems = validate_state_obj(state)
    if problems:
        raise ValueError("refusing to snapshot invalid state: " + "; ".join(problems[:5]))
    if created_at is None:
        created_at = int(time.time())
    txid = state["txid"]
    manifest = manifest_for(state_data, state, created_at)
    manifest_data = manifest_to_bytes(manifest)

    snapdir = root / "snapshots"
    snap_name = f"snap-{txid:06d}.json"
    man_name = f"snap-{txid:06d}.manifest.json"
    snap_path = snapdir / snap_name
    man_path = snapdir / man_name

    existing = sorted(
        p.name
        for p in snapdir.glob("snap-*.json")
        if not p.name.endswith(".manifest.json")
    )
    seq = len([name for name in existing if name != snap_name])

    wrote_state = False
    try:
        atomic_write(snap_path, state_data)
        wrote_state = True
        atomic_write(man_path, manifest_data)
        probs, _, _ = check_pair(snap_path, man_path)
        if probs:
            raise ValueError("snapshot failed validation: " + "; ".join(probs))
    except BaseException:
        # Do not leave an unmatched snapshot file behind on a failed write.
        if wrote_state:
            try:
                os.unlink(snap_path)
            except OSError:
                pass
        raise

    replica_dir = root / "replicas" / f"r{seq % 3}"
    install_pair(replica_dir, state_data, manifest_data)

    mirror_status = None
    if mirror_dir is not None:
        md = Path(mirror_dir)
        if not md.is_dir():
            warnings.append(f"mirror unavailable (not a directory): {md}")
        else:
            try:
                install_pair(md, state_data, manifest_data)
                mirror_status = str(md)
            except Exception as exc:  # noqa: BLE001 - mirror must not block commits
                warnings.append(f"mirror write failed: {md}: {exc}")

    return {
        "txid": txid,
        "snapshot": str(snap_path),
        "manifest": str(man_path),
        "state_sha256": manifest["state_sha256"],
        "entries": manifest["entries"],
        "created_at": manifest["created_at"],
        "replica": str(replica_dir),
        "mirror": mirror_status,
        "warnings": list(warnings),
    }


__all__ = [
    "check_pair",
    "install_pair",
    "manifest_for",
    "manifest_to_bytes",
    "state_to_bytes",
    "write_snapshot",
]
