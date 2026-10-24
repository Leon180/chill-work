#!/bin/bash
# 我開的 open PR：衝突與 CI 一覽。READY = 無衝突、非 draft、所有 check 通過（skipped 視為通過）。只讀。
# 從 ~/lab/orch-tools/pr_ready.sh 搬進來（DESIGN-stage-dag §5.2）：repo 由設定提供，日期門檻改成 --since 天數。
#   用法：pr-ready.sh [--since <天數，預設 14>]
set -euo pipefail
HERE="$(dirname "$(python3 -c 'import os,sys;print(os.path.realpath(sys.argv[1]))' "$0")")"
R="$(python3 "${HERE}/ghconf.py" repo)"
DAYS=14
[ "${1:-}" = "--since" ] && DAYS="${2:?--since 要天數}"
[[ "${DAYS}" =~ ^[0-9]+$ ]] || { echo "--since 要整數天數"; exit 2; }
SINCE="$(python3 -c 'import datetime,sys;print((datetime.date.today()-datetime.timedelta(days=int(sys.argv[1]))).isoformat())' "${DAYS}")"

PRS=$(gh pr list -R "${R}" --author @me --state open --limit 40 --json number,createdAt \
  -q "[.[] | select(.createdAt >= \"${SINCE}\")] | .[].number" | sort -n)
printf '%-6s %-9s %-12s %-6s %-26s %s\n' PR base merge draft checks title
for p in ${PRS}; do
  info=$(gh pr view "${p}" -R "${R}" --json baseRefName,mergeable,mergeStateStatus,isDraft,title \
    -q '"\(.baseRefName)|\(.mergeable)/\(.mergeStateStatus)|\(.isDraft)|\(.title[0:48])"')
  checks=$(gh pr checks "${p}" -R "${R}" 2>/dev/null | awk -F'\t' '{print $2}' | sort | uniq -c | awk '{printf "%s=%s ", $2, $1}')
  base=$(echo "${info}" | cut -d'|' -f1); merge=$(echo "${info}" | cut -d'|' -f2)
  draft=$(echo "${info}" | cut -d'|' -f3); title=$(echo "${info}" | cut -d'|' -f4)
  state=WAIT
  case "${checks}" in *fail*) state=FAIL;; esac
  if [ "${state}" = WAIT ] && ! echo "${checks}" | grep -q pending && echo "${merge}" | grep -q '^MERGEABLE/CLEAN' && [ "${draft}" = false ]; then state=READY; fi
  echo "${merge}" | grep -q CONFLICTING && state=CONFLICT
  printf '%-6s %-9s %-12s %-6s %-26s %s  [%s]\n' "#${p}" "${base}" "${merge%%/*}" "${draft}" "${checks}" "${title}" "${state}"
done
