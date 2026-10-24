#!/bin/bash
# 每隔一段時間重算 pr-ready.sh；某支 PR 的狀態變了才印一行。只觀察、不做任何動作。
# （自動合併／重跑的版本被 auto mode 分類器判為 bypass，所以只觀察：動作由 orchestrator 逐件用 merge-guarded.sh／rerun-infra.sh 做。）
# 從 ~/lab/orch-tools/watch_prs.sh 搬進來（DESIGN-stage-dag §5.2）：狀態檔放 ~/.chill-work/state/gh/pr-state。
#   用法：watch-prs.sh [--interval <秒，預設 180>] [--once]
set -uo pipefail
HERE="$(dirname "$(python3 -c 'import os,sys;print(os.path.realpath(sys.argv[1]))' "$0")")"
S="$(python3 "${HERE}/ghconf.py" state_dir)/pr-state"
INTERVAL=180; ONCE=0
while [ "$#" -gt 0 ]; do
  case "$1" in
    --interval) INTERVAL="${2:?--interval 要秒數}"; shift 2 ;;
    --once) ONCE=1; shift ;;
    *) echo "用法：watch-prs.sh [--interval 秒] [--once]"; exit 2 ;;
  esac
done
mkdir -p "${S}"
while true; do
  bash "${HERE}/pr-ready.sh" 2>/dev/null | tail -n +2 | while read -r line; do
    pr=$(echo "${line}" | awk '{print $1}' | tr -d '#')
    base=$(echo "${line}" | awk '{print $2}')
    st=$(echo "${line}" | grep -o '\[[A-Z]*\]$')
    prev=$(cat "${S}/${pr}" 2>/dev/null)
    [ "${prev}" = "${st}" ] && continue
    echo "${st}" > "${S}/${pr}"
    extra=""
    if [ "${st}" = "[FAIL]" ]; then
      n=$(bash "${HERE}/fail-cause.sh" "${pr}" 2>/dev/null | grep -c -E -f <(python3 "${HERE}/ghconf.py" infra_patterns))
      [ "${n}" -gt 0 ] && extra=" (runner)"
    fi
    echo "[$(date +%H:%M)] #${pr} base=${base} ${prev:-start} -> ${st}${extra}"
  done
  [ "${ONCE}" = 1 ] && exit 0
  sleep "${INTERVAL}"
done
