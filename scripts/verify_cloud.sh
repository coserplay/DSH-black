#!/usr/bin/env bash
set -o pipefail
cd "$(dirname "$0")/.."
python3 -m unittest tests.test_cloud -v 2>&1 | tee VERIFY-S7.txt
status=${PIPESTATUS[0]}
if [ "$status" -eq 0 ]; then
  tail -n 3 VERIFY-S7.txt
  echo "PASS cloud-core"
else
  echo "FAIL cloud-core" >&2
fi
exit "$status"
