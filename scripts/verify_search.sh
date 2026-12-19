#!/usr/bin/env bash
# S1 全文检索验收脚本 (A40)
set -uo pipefail
cd "$(dirname "$0")/.."

python3 -m unittest tests.test_search -v 2>&1 | tee VERIFY-S1.txt
rc=${PIPESTATUS[0]}
if [ "$rc" -ne 0 ]; then
  echo "FAIL search-core" | tee -a VERIFY-S1.txt
  exit 1
fi

set -e
{
  python3 -m searchcore.cli index tests/fixtures/docs.jsonl --db data/idx.sqlite3
  python3 -m searchcore.cli search "存档" --db data/idx.sqlite3 --limit 50 --offset 0 --json
  python3 -m searchcore.cli check --db data/idx.sqlite3
} >> VERIFY-S1.txt 2>&1
set +e

echo "PASS search-core" | tee -a VERIFY-S1.txt
exit 0
