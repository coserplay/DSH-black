"""Command line interface for memcore."""
from __future__ import annotations

import argparse
import json
import sys

from .common import canonical_json
from .export import export_jsonl, import_jsonl
from .health import repair, salvage, verify
from .store import MemoryStore


def _print(obj):
    print(json.dumps(obj, ensure_ascii=False, sort_keys=True))


def _open_store(args) -> MemoryStore:
    return MemoryStore(
        args.root,
        mirror_dir=getattr(args, "mirror_dir", None),
        snapshot_every=getattr(args, "snapshot_every", 10),
        max_entries=getattr(args, "max_entries", 10000),
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="memcore.cli")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def common_store(p, root_req=True):
        p.add_argument("--root", required=root_req)

    p = sub.add_parser("put")
    common_store(p)
    p.add_argument("--id", required=True)
    p.add_argument("--type", default="memory", dest="type")
    p.add_argument("--content", required=True)
    p.add_argument("--tags", default="")
    p.add_argument("--ts", type=int, default=None)
    p.add_argument("--mirror-dir", default=None)
    p.add_argument("--snapshot-every", type=int, default=10)
    p.add_argument("--max-entries", type=int, default=10000)

    p = sub.add_parser("delete")
    common_store(p)
    p.add_argument("--id", required=True)

    p = sub.add_parser("get")
    common_store(p)
    p.add_argument("--id", required=True)

    p = sub.add_parser("list")
    common_store(p)
    p.add_argument("--include-deleted", action="store_true")
    p.add_argument("--type", default=None, dest="type")

    p = sub.add_parser("snapshot")
    common_store(p)

    p = sub.add_parser("verify")
    common_store(p)

    p = sub.add_parser("repair")
    common_store(p)
    p.add_argument("--mirror-dir", default=None)

    p = sub.add_parser("salvage")
    common_store(p)

    p = sub.add_parser("export")
    common_store(p)
    p.add_argument("--out", required=True)

    p = sub.add_parser("import")
    common_store(p)
    p.add_argument("--in", "--file", "--path", dest="infile", required=True)
    p.add_argument("--mode", default="merge", choices=("merge", "replace"))

    p = sub.add_parser("quarantine")
    common_store(p)
    p.add_argument("--src", required=True)
    return parser


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    cmd = args.cmd
    if cmd == "put":
        store = _open_store(args)
        try:
            tags = [t for t in args.tags.split(",") if t]
            entry = {
                "id": args.id,
                "type": args.type,
                "content": args.content,
                "tags": tags,
            }
            if args.ts is not None:
                entry["ts"] = args.ts
            _print(store.put(entry))
            return 0
        finally:
            store.close()
    if cmd == "delete":
        store = _open_store(args)
        try:
            _print(store.delete(args.id))
            return 0
        except KeyError:
            print(f"not found: {args.id}", file=sys.stderr)
            return 1
        finally:
            store.close()
    if cmd == "get":
        store = _open_store(args)
        try:
            entry = store.get(args.id)
            _print(entry)
            return 0 if entry is not None else 1
        finally:
            store.close()
    if cmd == "list":
        store = _open_store(args)
        try:
            _print(store.list(include_deleted=args.include_deleted, type=args.type))
            return 0
        finally:
            store.close()
    if cmd == "snapshot":
        store = _open_store(args)
        try:
            _print(store.snapshot())
            return 0
        finally:
            store.close()
    if cmd == "verify":
        result = verify(args.root)
        _print(result)
        return 0 if result["ok"] else 1
    if cmd == "repair":
        result = repair(args.root, mirror_dir=args.mirror_dir)
        _print(result)
        return 0 if result["repaired"] or not result["problems"] else 1
    if cmd == "salvage":
        _print(salvage(args.root))
        return 0
    if cmd == "export":
        store = _open_store(args)
        try:
            _print(store.export_jsonl(args.out))
            return 0
        finally:
            store.close()
    if cmd == "import":
        result = import_jsonl(args.root, args.infile, mode=args.mode)
        _print(result)
        return 0
    if cmd == "quarantine":
        from .health import quarantine

        _print({"quarantined": quarantine(args.root, args.src)})
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
