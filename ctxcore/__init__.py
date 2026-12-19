"""S3 会话上下文与模型切换（A30 A31）。"""

from .session import SessionStore, SwitchError  # noqa: F401
from .spans import extract_spans, verify_spans  # noqa: F401
from .artifacts import ArtifactStore, artifact_pointer  # noqa: F401
from .models import ModelRegistry  # noqa: F401
from .codec import encode  # noqa: F401
from .budget import estimate_tokens, fits  # noqa: F401
from .compactor import compact  # noqa: F401
from .switch import SwitchOrchestrator  # noqa: F401
from .verify import verify_switch  # noqa: F401

__all__ = [
    "SessionStore",
    "SwitchError",
    "extract_spans",
    "verify_spans",
    "ArtifactStore",
    "artifact_pointer",
    "ModelRegistry",
    "encode",
    "estimate_tokens",
    "fits",
    "compact",
    "SwitchOrchestrator",
    "verify_switch",
]
