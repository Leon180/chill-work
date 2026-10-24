#!/bin/bash
# 每支 PR 失敗 check 的原因：印出符合 infra_patterns 或 code_patterns 的 log 行（每個 run 最多 4 行）。只讀。
# 從 ~/lab/orch-tools/fail_cause.sh 搬進來（DESIGN-stage-dag §5.2）：repo 與樣式改由設定提供。
#   用法：fail-cause.sh <PR 號>...
set -euo pipefail
HERE="$(dirname "$(python3 -c 'import os,sys;print(os.path.realpath(sys.argv[1]))' "$0")")"
R="$(python3 "${HERE}/ghconf.py" repo)"
PATTERNS="$(python3 "${HERE}/ghconf.py" infra_patterns; python3 "${HERE}/ghconf.py" code_patterns)"
[ "$#" -gt 0 ] || { echo "用法：fail-cause.sh <PR 號>..."; exit 2; }
for p in "$@"; do
  [[ "${p}" =~ ^[0-9]+$ ]] || { echo "略過：${p} 不是 PR 號"; continue; }
  echo "== #${p}"
  runs=$(gh pr checks "${p}" -R "${R}" --json state,link -q '.[] | select(.state=="FAILURE") | .link' \
    | grep -o 'runs/[0-9]*' | cut -d/ -f2 | sort -u || true)
  for id in ${runs}; do
    gh run view "${id}" -R "${R}" --log-failed 2>/dev/null \
      | grep -E -f <(printf '%s\n' "${PATTERNS}") | grep -v 'echo "::error' \
      | head -4 | cut -c1-230 || true
  done
done
