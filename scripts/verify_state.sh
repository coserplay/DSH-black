#!/usr/bin/env bash
set -uo pipefail
cd "$(dirname "$0")/.."
python3 -m unittest tests.test_state -v 2>&1 | tee VERIFY-S9.txt
rc=${PIPESTATUS[0]}
if [ "$rc" -eq 0 ]; then
  echo "PASS state-core" | tee -a VERIFY-S9.txt
fi
exit "$rc"
