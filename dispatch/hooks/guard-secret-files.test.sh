#!/bin/bash
# guard-secret-files.py 的案例在 test_guard_secret_files.py（CI 的 hooks 步驟只跑 *.test.sh）。
exec python3 "$(dirname "$0")/test_guard_secret_files.py"
