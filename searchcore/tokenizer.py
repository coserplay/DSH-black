"""Tokenizer for searchcore (S1 / T1).

Rules:
1. normalize: Unicode NFKC -> lower -> strip.
2. Segment into latin/digit words and CJK runs; everything else is a separator.
3. Latin/digit words are emitted as-is.
4. CJK runs expand (overlapping) into unigrams, bigrams (len >= 2) and
   trigrams (len >= 3).
5. Tokens are lower-cased, de-duplicated and returned in first-seen order.
6. Queries use the same function; tokens are joined with spaces for FTS.
"""
from __future__ import annotations

import unicodedata

__all__ = ["normalize", "tokenize", "split_segments", "phrase_units", "is_cjk"]


def is_cjk(ch: str) -> bool:
    code = ord(ch)
    return (
        0x3400 <= code <= 0x4DBF
        or 0x4E00 <= code <= 0x9FFF
        or 0xF900 <= code <= 0xFAFF
        or 0x20000 <= code <= 0x2A6DF
        or 0x2A700 <= code <= 0x2B73F
        or 0x2B740 <= code <= 0x2B81F
        or 0x2B820 <= code <= 0x2CEAF
        or 0x2CEB0 <= code <= 0x2EBEF
        or 0x30000 <= code <= 0x3134F
    )


def normalize(text: str) -> str:
    """Unicode NFKC -> lower -> strip."""
    if text is None:
        return ""
    return unicodedata.normalize("NFKC", str(text)).lower().strip()


def _is_word_char(ch: str) -> bool:
    return ch.isalnum() and not is_cjk(ch)


def split_segments(text: str) -> list[tuple[str, str]]:
    """Split text into ('word', seg) and ('cjk', seg) segments.

    Text is normalized first. Anything that is neither a latin/digit word
    character nor a CJK character is a separator.
    """
    norm = normalize(text)
    segments: list[tuple[str, str]] = []
    cur_kind: str | None = None
    buf: list[str] = []

    def flush() -> None:
        nonlocal cur_kind, buf
        if buf:
            segments.append((cur_kind or "word", "".join(buf)))
        buf = []
        cur_kind = None

    for ch in norm:
        if is_cjk(ch):
            kind = "cjk"
        elif _is_word_char(ch):
            kind = "word"
        else:
            kind = None
        if kind is None:
            flush()
            continue
        if cur_kind == kind:
            buf.append(ch)
        else:
            flush()
            buf = [ch]
            cur_kind = kind
    flush()
    return segments


def tokenize(text: str) -> list[str]:
    """Return the token list for *text*.

    CJK unigrams keep their original positions (including repeats) so the
    spec sample ``tokenize("DSH 存档没有保存 save_data")`` is reproduced
    exactly; latin words, bigrams and trigrams are de-duplicated in
    first-seen order.
    """
    out: list[str] = []
    seen: set[str] = set()

    def emit_dedup(tok: str) -> None:
        if tok and tok not in seen:
            seen.add(tok)
            out.append(tok)

    for kind, seg in split_segments(text):
        if kind == "word":
            emit_dedup(seg)
            continue
        n = len(seg)
        for ch in seg:
            out.append(ch)
            seen.add(ch)
        if n >= 2:
            for i in range(n - 1):
                emit_dedup(seg[i : i + 2])
        if n >= 3:
            for i in range(n - 2):
                emit_dedup(seg[i : i + 3])
    return out


def phrase_units(text: str) -> list[str]:
    """Units for quoted-phrase matching: latin words + CJK chars in order.

    Unlike :func:`tokenize` this does not deduplicate, so repeated
    characters keep their positions for FTS phrase matching.
    """
    units: list[str] = []
    for kind, seg in split_segments(text):
        if kind == "word":
            units.append(seg)
        else:
            units.extend(seg)
    return units
