"""Query engine for searchcore (S1 / T3 / T4).

search(index_path, query, *, types=None, sources=None, ts_from=None,
       ts_to=None, limit=50, offset=0, use_synonyms=True) -> dict
"""
from __future__ import annotations

import re
import sqlite3
from typing import Any, Iterable, Mapping

from .index import IndexCorruptError, connect
from .tokenizer import normalize, phrase_units, split_segments, tokenize

__all__ = ["search"]

_QUOTE_RE = re.compile(r'"([^"]*)"')


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def _quote(tok: str) -> str:
    """Quote a token for FTS5; embedded double quotes are escaped."""
    return '"' + str(tok).replace('"', '""') + '"'


def _dedupe(items: Iterable[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _is_ascii_word(tok: str) -> bool:
    return bool(tok) and tok.isascii() and tok.isalnum() and any(c.isalpha() for c in tok)


def _is_cjk_only(text: str) -> bool:
    return bool(text) and all(
        ch.isalnum() and not ch.isascii() and not ch.isspace() for ch in text
    ) and any("\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff" for ch in text)


def _phrase_fragment(text: str) -> str | None:
    """Build an FTS5 fragment requiring the quoted text as a sequence.

    Two equivalent shapes are accepted (OR-ed together):
    * the phrase's character/word units as an adjacent phrase plus the
      CJK bigram/trigram tokens of that text (so an exact substring such as
      存档 inside a longer document matches, while scattered chars do not);
    * the exact tokenize() token sequence, so ``"香蕉 橙子"`` matches a
      document indexed as ``香蕉 橙子`` even though its token stream contains
      the bigram token 香蕉 between the unigram 蕉 and 橙.
    """
    toks = tokenize(text)
    if not toks:
        return None
    strict = _quote(" ".join(toks))

    units = phrase_units(text)
    if len(units) == 1:
        parts = [_quote(units[0])]
    else:
        phrase = " ".join(u.replace('"', '""') for u in units)
        parts = ['"' + phrase + '"']
    for tok in toks:
        if len(tok) > 1 and not tok.isascii():
            quoted = _quote(tok)
            if quoted not in parts:
                parts.append(quoted)
    robust = " AND ".join(parts) if len(parts) > 1 else parts[0]
    if robust == strict:
        return strict
    return "(" + robust + " OR " + strict + ")"


def _levenshtein(a: str, b: str, max_dist: int = 2) -> int:
    if a == b:
        return 0
    if abs(len(a) - len(b)) > max_dist:
        return max_dist + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        row_min = cur[0]
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            if cur[j] < row_min:
                row_min = cur[j]
        if row_min > max_dist:
            return max_dist + 1
        prev = cur
    return prev[-1]


def _edit_candidates(tok: str, vocab: Mapping[str, int]) -> list[str]:
    scored: list[tuple[int, int, str]] = []
    for cand, df in vocab.items():
        if not cand.isascii() or not cand.isalnum():
            continue
        if abs(len(cand) - len(tok)) > 2:
            continue
        dist = _levenshtein(tok, cand, max_dist=2)
        if dist <= 2:
            scored.append((dist, -int(df), cand))
    scored.sort()
    return [c for _, _, c in scored[:3]]


def _cjk_delete_suggestions(seg: str, vocab: Mapping[str, int], suggestions: list[str]) -> None:
    if len(seg) < 2:
        return
    added = 0
    for i in range(len(seg)):
        cand = seg[:i] + seg[i + 1 :]
        if cand and cand in vocab and cand not in suggestions:
            suggestions.append(cand)
            added += 1
            if added >= 3:
                break


def _cjk_segment_hits_vocab(seg: str, vocab: Mapping[str, int]) -> bool:
    """Whether a CJK run is represented in the vocabulary.

    Runs of up to 3 chars are stored as one token; longer runs are covered
    when all of their bigram/trigram tokens exist.
    """
    if not seg:
        return False
    if len(seg) <= 3:
        return seg in vocab
    return all(tok in vocab for tok in tokenize(seg))


# ---------------------------------------------------------------------------
# query parsing / planning
# ---------------------------------------------------------------------------
def _parse_query(query: str) -> dict[str, Any]:
    phrases: list[str] = []

    def _grab(match: re.Match) -> str:
        phrases.append(match.group(1))
        return " "

    residual = _QUOTE_RE.sub(_grab, query)
    return {
        "residual": residual,
        "phrases": phrases,
        "full_norm": normalize(query),
        "token_count": len(tokenize(query)),
    }


def _build_terms(
    parsed: Mapping[str, Any],
    synonyms: Mapping[str, list[str]],
    vocab: Mapping[str, int],
    use_synonyms: bool,
) -> tuple[list[dict[str, Any]], list[str]]:
    terms: list[dict[str, Any]] = []
    suggestions: list[str] = []

    # Quoted phrases first.
    for phrase in parsed["phrases"]:
        p_norm = normalize(phrase)
        fragment = _phrase_fragment(p_norm)
        if fragment is None:
            continue
        units = phrase_units(p_norm)
        extras = [t for t in tokenize(p_norm) if len(t) > 1 and not t.isascii()]
        terms.append(
            {
                "kind": "phrase",
                "token": p_norm,
                "orig_token": p_norm,
                "text": p_norm,
                "units": units,
                "extras": extras,
                "alts": [fragment],
                "syn": False,
                "ascii": False,
                "corrected": None,
                "display": _dedupe([p_norm, *units, *extras]),
            }
        )
        if _is_cjk_only(p_norm) and not _cjk_segment_hits_vocab(p_norm, vocab):
            _cjk_delete_suggestions(p_norm, vocab, suggestions)

    # Unquoted residual: split into words / CJK runs.
    for kind, seg in split_segments(parsed["residual"]):
        if use_synonyms and synonyms.get(seg):
            fragments: list[str] = []
            display: list[str] = [seg, *phrase_units(seg)]
            seg_frag = _phrase_fragment(seg)
            if seg_frag:
                fragments.append(seg_frag)
            for alt in synonyms[seg]:
                frag = _phrase_fragment(alt)
                if frag and frag not in fragments:
                    fragments.append(frag)
                display.append(alt)
                display.extend(phrase_units(alt))
            terms.append(
                {
                    "kind": "simple",
                    "token": seg,
                    "orig_token": seg,
                    "alts": fragments,
                    "syn": True,
                    "ascii": _is_ascii_word(seg),
                    "corrected": None,
                    "display": _dedupe(display),
                }
            )
            continue

        toks = [seg] if kind == "word" else tokenize(seg)
        for tok in toks:
            fragments = [_quote(tok)]
            display = [tok]
            syn = False
            if use_synonyms and synonyms.get(tok):
                syn = True
                for alt in synonyms[tok]:
                    frag = _phrase_fragment(alt)
                    if frag and frag not in fragments:
                        fragments.append(frag)
                    display.append(alt)
                    display.extend(phrase_units(alt))
            terms.append(
                {
                    "kind": "simple",
                    "token": tok,
                    "orig_token": tok,
                    "alts": fragments,
                    "syn": syn,
                    "ascii": _is_ascii_word(tok),
                    "corrected": None,
                    "display": _dedupe(display),
                }
            )
        if kind == "cjk" and not (use_synonyms and synonyms.get(seg)) and not _cjk_segment_hits_vocab(seg, vocab):
            _cjk_delete_suggestions(seg, vocab, suggestions)

    return terms, suggestions


def _apply_spelling(
    terms: list[dict[str, Any]],
    vocab: Mapping[str, int],
    suggestions: list[str],
) -> list[dict[str, Any]]:
    """Prefix match / spelling suggestions / unique-candidate correction."""
    corrected_terms: list[dict[str, Any]] = []
    for term in terms:
        if term["kind"] != "simple" or term.get("syn") or not term.get("ascii"):
            continue
        tok = term["token"]
        if tok in vocab:
            continue
        candidates = _edit_candidates(tok, vocab)
        for cand in candidates:
            if cand not in suggestions:
                suggestions.append(cand)
        prefix = sorted(
            (t for t in vocab if t.isascii() and t.startswith(tok) and t != tok),
            key=lambda t: (-int(vocab[t]), t),
        )[:10]
        if prefix:
            term["alts"] = [_quote(t) for t in prefix]
            for t in prefix:
                if t not in term["display"]:
                    term["display"].append(t)
        elif len(candidates) == 1:
            new = candidates[0]
            term["alts"] = [_quote(new)]
            term["corrected"] = (tok, new)
            if new not in term["display"]:
                term["display"].append(new)
            corrected_terms.append(term)
    return corrected_terms


def _and_expr(terms: list[dict[str, Any]]) -> str:
    parts = []
    for term in terms:
        alts = term["alts"]
        if len(alts) == 1:
            parts.append(alts[0])
        else:
            parts.append("(" + " OR ".join(alts) + ")")
    return " AND ".join(parts)


def _or_expr(terms: list[dict[str, Any]]) -> str:
    parts: list[str] = []
    for term in terms:
        parts.extend(term["alts"])
    parts = _dedupe(parts)
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    return " OR ".join(parts)


def _token_count_for_relax(parsed: Mapping[str, Any], terms: list[dict[str, Any]]) -> int:
    # "token 数 > 1" refers to the tokenized query; fall back to term count
    # for quoted-only queries (tokenize() also tokenizes phrase contents).
    return max(int(parsed["token_count"]), len(terms))


# ---------------------------------------------------------------------------
# SQLite execution
# ---------------------------------------------------------------------------
def _build_where(types, sources, ts_from, ts_to) -> tuple[str, list[Any]]:
    if isinstance(types, str):
        types = [types]
    if isinstance(sources, str):
        sources = [sources]
    clauses: list[str] = []
    params: list[Any] = []
    if types:
        values = [str(x) for x in types]
        clauses.append("docs.type IN (" + ",".join("?" for _ in values) + ")")
        params.extend(values)
    if sources:
        values = [str(x) for x in sources]
        clauses.append("docs.source IN (" + ",".join("?" for _ in values) + ")")
        params.extend(values)
    if ts_from is not None:
        clauses.append("docs.ts >= ?")
        params.append(int(ts_from))
    if ts_to is not None:
        clauses.append("docs.ts <= ?")
        params.append(int(ts_to))
    return " AND ".join(clauses), params


def _run_query(
    conn: sqlite3.Connection,
    match_expr: str,
    where_sql: str,
    where_params: list[Any],
    limit: int,
    offset: int,
) -> tuple[int, list[sqlite3.Row]]:
    base = "FROM docs_fts JOIN docs ON docs.id = docs_fts.id WHERE docs_fts MATCH ?"
    if where_sql:
        base += " AND " + where_sql
    params: list[Any] = [match_expr, *where_params]
    total = int(conn.execute("SELECT COUNT(*) " + base, params).fetchone()[0])
    sql = (
        "SELECT docs.id AS id, docs.type AS type, docs.source AS source, "
        "docs.content AS content, docs.hash AS hash, docs.ts AS ts, "
        "bm25(docs_fts) AS score " + base +
        " ORDER BY score ASC, docs.ts DESC, docs.id ASC LIMIT ? OFFSET ?"
    )
    rows = conn.execute(sql, [*params, int(limit), int(offset)]).fetchall()
    return total, rows


def _evaluate(
    conn: sqlite3.Connection,
    terms: list[dict[str, Any]],
    parsed: Mapping[str, Any],
    where_sql: str,
    where_params: list[Any],
    limit: int,
    offset: int,
) -> tuple[int, list[sqlite3.Row], bool]:
    """AND query first; if empty and the query has >1 token, retry with OR."""
    and_expr = _and_expr(terms)
    total, rows = _run_query(conn, and_expr, where_sql, where_params, limit, offset)
    relaxed = False
    if total == 0 and _token_count_for_relax(parsed, terms) > 1:
        or_expr = _or_expr(terms)
        if or_expr and or_expr != and_expr:
            total, rows = _run_query(conn, or_expr, where_sql, where_params, limit, offset)
            relaxed = True
    return total, rows, relaxed


# ---------------------------------------------------------------------------
# snippets
# ---------------------------------------------------------------------------
def _find_needle(content: str, needle: str) -> tuple[int, int]:
    if not needle:
        return -1, 0
    if needle.isascii():
        pattern = r"(?<![a-z0-9])" + re.escape(needle) + r"(?![a-z0-9])"
        match = re.search(pattern, content, flags=re.IGNORECASE)
        if match:
            return match.start(), match.end() - match.start()
        return -1, 0
    idx = content.lower().find(needle.lower())
    if idx >= 0:
        return idx, len(needle)
    return -1, 0


def _collect_needles(
    terms: list[dict[str, Any]], parsed: Mapping[str, Any]
) -> list[str]:
    needles: list[str] = []
    seen: set[str] = set()

    def add(text: str | None) -> None:
        if text and text not in seen:
            seen.add(text)
            needles.append(text)

    for phrase in parsed["phrases"]:
        add(normalize(phrase))
    for _kind, seg in split_segments(parsed["residual"]):
        add(seg)
    for term in terms:
        for item in term.get("display", []):
            add(item)
        add(term.get("token"))
    return needles


def _make_snippet(content: str, needles: list[str]) -> str:
    content = content or ""
    best_pos = -1
    best_len = 0
    for needle in needles:
        pos, length = _find_needle(content, needle)
        if pos < 0:
            continue
        if best_pos < 0 or pos < best_pos or (pos == best_pos and length > best_len):
            best_pos, best_len = pos, length
    if best_pos < 0:
        return content[:120]

    start = max(0, best_pos - 20)
    raw_budget = 116  # leaves room for the two "[[" / "]]" wrappers
    length = min(best_len, raw_budget - 4)
    end = min(len(content), start + raw_budget)
    if best_pos + length > end:
        end = min(len(content), best_pos + length)
    piece = content[start:end]
    rel = best_pos - start
    return piece[:rel] + "[[" + piece[rel : rel + length] + "]]" + piece[rel + length :]


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------
def search(
    index_path,
    query: str,
    *,
    types=None,
    sources=None,
    ts_from=None,
    ts_to=None,
    limit: int = 50,
    offset: int = 0,
    use_synonyms: bool = True,
) -> dict[str, Any]:
    """Search the index at *index_path* and return the result dictionary."""
    if not isinstance(query, str) or not query.strip():
        raise ValueError("query must be a non-empty string")
    if limit is None:
        limit = 50
    limit = int(limit)
    offset = int(offset)
    if limit < 0:
        raise ValueError("limit must be >= 0")
    if offset < 0:
        raise ValueError("offset must be >= 0")

    where_sql, where_params = _build_where(types, sources, ts_from, ts_to)
    parsed = _parse_query(query)

    conn = connect(index_path)
    try:
        try:
            tables = {
                r[0]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                ).fetchall()
            }
        except sqlite3.DatabaseError as exc:
            raise IndexCorruptError([f"cannot read sqlite_master: {exc}"]) from exc

        missing = [
            t
            for t in ("docs", "docs_fts", "vocab", "synonyms", "meta")
            if t not in tables
        ]
        if missing:
            raise IndexCorruptError([f"missing table: {t}" for t in missing])

        try:
            vocab: dict[str, int] = {
                str(r["token"]): int(r["df"]) for r in conn.execute("SELECT token, df FROM vocab")
            }
            synonyms: dict[str, list[str]] = {}
            for r in conn.execute("SELECT term, alts FROM synonyms"):
                term = normalize(r["term"] or "")
                alts = [
                    normalize(part)
                    for part in str(r["alts"] or "").split(",")
                    if normalize(part)
                ]
                if term and alts:
                    synonyms[term] = _dedupe(alts)
        except sqlite3.DatabaseError as exc:
            raise IndexCorruptError([f"aux table unreadable: {exc}"]) from exc

        terms, suggestions = _build_terms(parsed, synonyms, vocab, bool(use_synonyms))
        suggestions = _dedupe(suggestions)

        if not terms:
            return {
                "query": query,
                "effective_query": parsed["full_norm"],
                "corrected_from": None,
                "relaxed": False,
                "suggestions": suggestions[:3],
                "total": 0,
                "has_more": False,
                "items": [],
            }

        corrected_terms = _apply_spelling(terms, vocab, suggestions)
        suggestions = _dedupe(suggestions)[:3]

        total, rows, relaxed = _evaluate(
            conn, terms, parsed, where_sql, where_params, limit, offset
        )
        used_corrections: list[tuple[str, str]] = []
        if corrected_terms:
            if total == 0:
                # "若候选唯一且改后能搜到": the corrected query found nothing,
                # so restore the original tokens and search again.
                for term in corrected_terms:
                    if term.get("corrected"):
                        original, _new = term["corrected"]
                        term["alts"] = [_quote(original)]
                        term["corrected"] = None
                total, rows, relaxed = _evaluate(
                    conn, terms, parsed, where_sql, where_params, limit, offset
                )
            else:
                used_corrections = [
                    term["corrected"] for term in corrected_terms if term.get("corrected")
                ]

        effective_query = parsed["full_norm"]
        if used_corrections:
            effective_query = parsed["full_norm"]
            for original, new in used_corrections:
                effective_query = re.sub(
                    r"(?<![a-z0-9])" + re.escape(original) + r"(?![a-z0-9])",
                    new,
                    effective_query,
                )
        corrected_from = used_corrections[0][0] if used_corrections else None

        needles = _collect_needles(terms, parsed)
        items: list[dict[str, Any]] = []
        for row in rows:
            items.append(
                {
                    "id": row["id"],
                    "type": row["type"],
                    "source": row["source"],
                    "hash": row["hash"],
                    "ts": row["ts"],
                    "snippet": _make_snippet(row["content"] or "", needles),
                    "score": float(row["score"]),
                }
            )

        has_more = (offset + len(items)) < total
        return {
            "query": query,
            "effective_query": effective_query,
            "corrected_from": corrected_from,
            "relaxed": relaxed,
            "suggestions": suggestions,
            "total": total,
            "has_more": has_more,
            "items": items,
        }
    except IndexCorruptError:
        raise
    except sqlite3.DatabaseError as exc:
        raise IndexCorruptError([f"query failed: {exc}"]) from exc
    finally:
        conn.close()
