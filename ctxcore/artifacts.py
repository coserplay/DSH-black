"""外置工件存储：按 sha256 内容寻址，读回校验。"""

from __future__ import annotations

import hashlib
import os
import uuid
from pathlib import Path


def artifact_pointer(artifact: dict) -> str:
    """提示词里保留的「工件清单 + 读取指路」文本。"""
    return (
        f"[artifact {artifact['artifact_id']} sha256={artifact['sha256']} "
        f"bytes={artifact.get('bytes', '?')} path={artifact['path']} "
        f"read=ArtifactStore.read(\"{artifact['artifact_id']}\")]"
    )


class ArtifactStore:
    def __init__(self, root: str | os.PathLike):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _path_for(self, artifact_id: str) -> Path:
        if not artifact_id or "/" in artifact_id or "\\" in artifact_id or ".." in artifact_id:
            raise ValueError(f"invalid artifact id: {artifact_id!r}")
        return self.root / artifact_id[:2] / f"{artifact_id}.txt"

    def put(self, text: str) -> dict:
        if not isinstance(text, str):
            raise TypeError("artifact content must be str")
        data = text.encode("utf-8")
        artifact_id = hashlib.sha256(data).hexdigest()
        path = self._path_for(artifact_id)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(f".tmp.{os.getpid()}.{uuid.uuid4().hex[:6]}")
            with open(tmp, "wb") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, path)
        return {
            "artifact_id": artifact_id,
            "sha256": artifact_id,
            "path": str(path),
            "bytes": len(data),
        }

    def read(self, artifact_id: str) -> str:
        path = self._path_for(artifact_id)
        if not path.exists():
            raise FileNotFoundError(artifact_id)
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != artifact_id:
            raise ValueError(f"artifact hash mismatch for {artifact_id}")
        return data.decode("utf-8")

    def exists(self, artifact_id: str) -> bool:
        return self._path_for(artifact_id).exists()
