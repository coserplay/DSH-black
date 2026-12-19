#!/usr/bin/env bash
set -o pipefail
cd "$(dirname "$0")/.."
python3 -m unittest tests.test_guard -v 2>&1 | tee VERIFY-S5.txt
status=${PIPESTATUS[0]}
if [ "$status" -eq 0 ]; then
  tail -n 3 VERIFY-S5.txt
  echo "PASS guard-core"
else
  echo "FAIL guard-core" >&2
fi
exit "$status"
