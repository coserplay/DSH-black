"""Crash-test helper: spawn a writer subprocess (for SIGKILL tests)."""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time

from .durability import CommitLog


def run_writer(root: str, n: int, delay_ms: float, ready_file: str | None = None,
               payload_chars: int = 200) -> int:
    log = CommitLog(root)
    if ready_file:
        with open(ready_file, "w", encoding="utf-8") as fh:
            fh.write("ready\n")
    payload = "x" * payload_chars
    for i in range(n):
        log.append({"op": "event", "event": {"i": i, "payload": payload}})
        if delay_ms > 0:
            time.sleep(delay_ms / 1000.0)
    return 0


def spawn_writer(root: str, n: int = 100000, delay_ms: float = 0.0,
                 ready_file: str | None = None, payload_chars: int = 200) -> subprocess.Popen:
    pkg_parent = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    cmd = [sys.executable, "-m", "statecore.kill", "--writer", os.path.abspath(root),
           "--n", str(n), "--delay-ms", str(delay_ms)]
    if ready_file:
        cmd += ["--ready-file", ready_file]
    env = os.environ.copy()
    env["PYTHONPATH"] = pkg_parent + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.Popen(cmd, env=env, cwd=pkg_parent)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--writer", required=True)
    ap.add_argument("--n", type=int, default=100000)
    ap.add_argument("--delay-ms", type=float, default=0.0)
    ap.add_argument("--ready-file", default=None)
    args = ap.parse_args(argv)
    return run_writer(args.writer, args.n, args.delay_ms, args.ready_file)


if __name__ == "__main__":
    sys.exit(main())
