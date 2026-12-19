#!/usr/bin/env bash
set -uo pipefail
cd "$(dirname "$0")/.."
python3 -m unittest tests.test_plan -v 2>&1 | tee VERIFY-S4.txt
rc=${PIPESTATUS[0]}
[ $rc -eq 0 ] || { echo "FAIL plan-core"; exit 1; }
echo "PASS plan-core" | tee -a VERIFY-S4.txt
