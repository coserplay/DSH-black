#!/usr/bin/env bash
set -uo pipefail
cd "$(dirname "$0")/.."
python3 -m unittest tests.test_compact -v 2>&1 | tee VERIFY-S8.txt
rc=${PIPESTATUS[0]}
if [ "$rc" -eq 0 ]; then
  echo "PASS compact-core" | tee -a VERIFY-S8.txt
fi
exit "$rc"
