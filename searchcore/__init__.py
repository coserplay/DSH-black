"""searchcore: full-text search core for DSH (slice S1)."""
from __future__ import annotations

from .index import (
    SCHEMA_VERSION,
    IndexCorruptError,
    SearchIndex,
    check,
    ensure_healthy,
    rebuild,
    sha256_text,
)
from .query import search
from .tokenizer import normalize, tokenize

__all__ = [
    "SCHEMA_VERSION",
    "SearchIndex",
    "IndexCorruptError",
    "check",
    "rebuild",
    "ensure_healthy",
    "search",
    "normalize",
    "tokenize",
    "sha256_text",
]
__version__ = "1.0.0"
