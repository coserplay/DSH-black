#!/usr/bin/env bash
set -uo pipefail
cd "$(dirname "$0")/.."
python3 -m unittest tests.test_mem -v 2>&1 | tee VERIFY-S2.txt
rc=${PIPESTATUS[0]}
[ $rc -eq 0 ] || { echo "FAIL mem-core"; exit 1; }
python3 -m memcore.cli put --root data/mem --id smoke1 --type memory --content "冒烟测试" >> VERIFY-S2.txt 2>&1
python3 -m memcore.cli verify --root data/mem >> VERIFY-S2.txt 2>&1
python3 -m memcore.cli export --root data/mem --out data/mem.jsonl >> VERIFY-S2.txt 2>&1
echo "PASS mem-core"
