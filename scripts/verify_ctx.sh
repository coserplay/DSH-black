#!/usr/bin/env bash
set -uo pipefail
cd "$(dirname "$0")/.."
python3 -m unittest tests.test_ctx -v 2>&1 | tee VERIFY-S3.txt
rc=${PIPESTATUS[0]}
[ $rc -eq 0 ] || { echo "FAIL ctx-core"; exit 1; }
echo "PASS ctx-core" | tee -a VERIFY-S3.txt
