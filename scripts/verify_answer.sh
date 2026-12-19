#!/usr/bin/env bash
set -o pipefail
cd "$(dirname "$0")/.."
python3 -m unittest tests.test_answer -v 2>&1 | tee VERIFY-S6.txt
status=${PIPESTATUS[0]}
if [ "$status" -eq 0 ]; then
  tail -n 3 VERIFY-S6.txt
  echo "PASS answer-core"
else
  echo "FAIL answer-core" >&2
fi
exit "$status"
