"""CLI for searchcore.

    python3 -m searchcore.cli index tests/fixtures/docs.jsonl --db data/idx.sqlite3
    python3 -m searchcore.cli search "存档" --db data/idx.sqlite3 --limit 50 --offset 0 --json
    python3 -m searchcore.cli check --db data/idx.sqlite3
    python3 -m searchcore.cli rebuild --db data/idx.sqlite3
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .index import IndexCorruptError, SearchIndex, check, rebuild
from .query import search


def _cmd_index(args) -> int:
    src = Path(args.source)
    if not src.exists():
        print(f"error: file not found: {src}", file=sys.stderr)
        return 1
    docs = []
    with src.open("r", encoding="utf-8") as handle:
        for lineno, line in enumerate(handle, 1):
            line = line.strip()
            if not line:
                continue
            try:
                docs.append(json.loads(line))
            except json.JSONDecodeError as exc:
                print(f"error: invalid JSON on line {lineno}: {exc}", file=sys.stderr)
                return 1
    try:
        with SearchIndex(args.db) as index:
            count = index.upsert_many(docs)
    except (IndexCorruptError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(f"indexed={count}")
    return 0


def _cmd_search(args) -> int:
    try:
        result = search(
            args.db,
            args.query,
            types=args.types,
            sources=args.sources,
            ts_from=args.ts_from,
            ts_to=args.ts_to,
            limit=args.limit,
            offset=args.offset,
            use_synonyms=not args.no_synonyms,
        )
    except (ValueError, IndexCorruptError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
        return 0
    print(
        f"total={result['total']} has_more={result['has_more']} "
        f"relaxed={result['relaxed']} corrected_from={result['corrected_from']}"
    )
    if result["suggestions"]:
        print("suggestions: " + ", ".join(result["suggestions"]))
    if not result["items"]:
        print("无此内容")
        return 0
    for item in result["items"]:
        print(f"- [{item['id']}] ({item['type']}) {item['snippet']}")
    return 0


def _cmd_check(args) -> int:
    report = check(args.db)
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["ok"] else 2


def _cmd_rebuild(args) -> int:
    try:
        result = rebuild(args.db)
    except IndexCorruptError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python3 -m searchcore.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_index = sub.add_parser("index", help="upsert JSONL docs into an index")
    p_index.add_argument("source", help="path to docs.jsonl")
    p_index.add_argument("--db", required=True, help="path to idx.sqlite3")
    p_index.set_defaults(func=_cmd_index)

    p_search = sub.add_parser("search", help="search an index")
    p_search.add_argument("query")
    p_search.add_argument("--db", required=True)
    p_search.add_argument("--limit", type=int, default=50)
    p_search.add_argument("--offset", type=int, default=0)
    p_search.add_argument("--json", action="store_true")
    p_search.add_argument("--types", nargs="*", default=None)
    p_search.add_argument("--sources", nargs="*", default=None)
    p_search.add_argument("--ts-from", type=int, default=None)
    p_search.add_argument("--ts-to", type=int, default=None)
    p_search.add_argument("--no-synonyms", action="store_true")
    p_search.set_defaults(func=_cmd_search)

    p_check = sub.add_parser("check", help="check index health (exit 0 ok, 2 problems)")
    p_check.add_argument("--db", required=True)
    p_check.set_defaults(func=_cmd_check)

    p_rebuild = sub.add_parser("rebuild", help="rebuild derived FTS/vocab tables")
    p_rebuild.add_argument("--db", required=True)
    p_rebuild.set_defaults(func=_cmd_rebuild)

    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
