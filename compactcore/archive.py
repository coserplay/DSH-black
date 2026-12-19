"""Fold archive: content-addressed, atomic, verifiable storage for folded events."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time


class ArchiveCorruptError(Exception):
    def __init__(self, ref: str, reason: str):
        super().__init__("fold archive corrupt: %s (%s)" % (ref, reason))
        self.ref = ref
        self.reason = reason


def canonical(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def normalize_folded(folded) -> dict:
    if isinstance(folded, list):
        return {"events": folded}
    if isinstance(folded, dict):
        return folded
    raise TypeError("folded must be a list of events or a dict")


def ref_for_sha(sha: str) -> str:
    return "fold-" + sha[:16]


class FoldArchive:
    def __init__(self, root: str):
        self.root = os.path.abspath(root)
        self.dir = os.path.join(self.root, "folds")
        os.makedirs(self.dir, exist_ok=True)

    def _path(self, ref: str) -> str:
        if not isinstance(ref, str) or not ref.startswith("fold-") or len(ref) != 21:
            raise ArchiveCorruptError(str(ref), "invalid ref")
        safe = os.path.basename(ref)
        if safe != ref:
            raise ArchiveCorruptError(str(ref), "unsafe ref")
        return os.path.join(self.dir, ref + ".json")

    def store(self, folded) -> str:
        body = normalize_folded(folded)
        sha = sha256_text(canonical(body))
        ref = ref_for_sha(sha)
        doc = {"version": 1, "ref": ref, "sha256": sha, "folded": body}
        raw = canonical(doc).encode("utf-8")
        target = self._path(ref)
        # atomic write: a crash leaves only an ignored temp file, never a partial ref
        fd, tmp = tempfile.mkstemp(prefix=ref + ".", suffix=".tmp", dir=self.dir)
        try:
            os.write(fd, raw)
            os.fsync(fd)
            os.close(fd)
            os.replace(tmp, target)
            try:
                dfd = os.open(self.dir, os.O_RDONLY)
                try:
                    os.fsync(dfd)
                finally:
                    os.close(dfd)
            except OSError:
                pass
        except BaseException:
            try:
                os.close(fd)
            except OSError:
                pass
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return ref

    def read(self, ref: str) -> dict:
        path = self._path(ref)
        if not os.path.exists(path):
            raise ArchiveCorruptError(ref, "missing")
        try:
            with open(path, "r", encoding="utf-8") as fh:
                doc = json.load(fh)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ArchiveCorruptError(ref, "unreadable: %s" % exc)
        if not isinstance(doc, dict) or "folded" not in doc or "sha256" not in doc:
            raise ArchiveCorruptError(ref, "bad shape")
        actual = sha256_text(canonical(doc["folded"]))
        if actual != doc["sha256"]:
            raise ArchiveCorruptError(ref, "sha256 mismatch")
        if doc.get("ref") != ref or ref_for_sha(actual) != ref:
            raise ArchiveCorruptError(ref, "ref mismatch")
        return doc["folded"]

    def verify(self, ref: str) -> bool:
        try:
            self.read(ref)
            return True
        except ArchiveCorruptError:
            return False

    def list(self) -> list[str]:
        try:
            names = sorted(os.listdir(self.dir))
        except OSError:
            return []
        return [n[:-5] for n in names if n.endswith(".json")]
