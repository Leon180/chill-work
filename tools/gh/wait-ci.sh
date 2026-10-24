#!/bin/bash
# 等某個 commit 在某條分支上的 workflow 全部跑完，印結果。只讀。
# 從 ~/lab/orch-tools/wait_develop.sh 搬進來（DESIGN-stage-dag §5.2）：repo 由設定提供，分支預設是 merge_base。
#   用法：wait-ci.sh <sha 前綴> [--branch <分支>] [--tries <次數，預設 40>] [--interval <秒，預設 45>]
set -uo pipefail
HERE="$(dirname "$(python3 -c 'import os,sys;print(os.path.realpath(sys.argv[1]))' "$0")")"
R="$(python3 "${HERE}/ghconf.py" repo)" || exit 2
SHA="${1:?用法：wait-ci.sh <sha 前綴> [--branch B]}"; shift
[[ "${SHA}" =~ ^[0-9a-f]{7,40}$ ]] || { echo "sha 要 7–40 個小寫十六進位字元"; exit 2; }
BRANCH="$(python3 "${HERE}/ghconf.py" merge_base)"; TRIES=40; INTERVAL=45
while [ "$#" -gt 0 ]; do
  case "$1" in
    --branch) BRANCH="${2:?}"; shift 2 ;;
    --tries) TRIES="${2:?}"; shift 2 ;;
    --interval) INTERVAL="${2:?}"; shift 2 ;;
    *) echo "不認得的參數：$1"; exit 2 ;;
  esac
done
s=""
for _ in $(seq 1 "${TRIES}"); do
  s=$(gh run list -R "${R}" --branch "${BRANCH}" --limit 6 --json workflowName,status,conclusion,headSha \
    -q "[.[] | select(.headSha|startswith(\"${SHA}\"))] | map(\"\(.workflowName)=\(.status)/\(.conclusion)\") | join(\" \")")
  if [ -n "${s}" ] && ! echo "${s}" | grep -q -E "in_progress|queued|pending"; then echo "${SHA}: ${s}"; exit 0; fi
  sleep "${INTERVAL}"
done
echo "${SHA}: timeout, last: ${s}"
exit 1
