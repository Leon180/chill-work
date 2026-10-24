#!/bin/bash
# 只重跑「失敗原因是 runner 基礎設施」的 run：log 裡有 infra_patterns，而且沒有任何 code_patterns（程式層面的失敗）。
# 其他一律拒絕，要人看。從 ~/.claude/bin/rerun-infra.sh 搬進來（DESIGN-stage-dag §5.2）：repo 與樣式改由設定提供。
#   用法：rerun-infra.sh <run id>
set -euo pipefail
HERE="$(dirname "$(python3 -c 'import os,sys;print(os.path.realpath(sys.argv[1]))' "$0")")"
R="$(python3 "${HERE}/ghconf.py" repo)"
INFRA="$(python3 "${HERE}/ghconf.py" infra_patterns)"
CODE="$(python3 "${HERE}/ghconf.py" code_patterns)"
RUN="${1:?用法：rerun-infra.sh <run id>}"
[[ "${RUN}" =~ ^[0-9]+$ ]] || { echo "拒絕：run id 必須是數字"; exit 2; }

log=$(gh run view "${RUN}" -R "${R}" --log-failed 2>/dev/null || true)
[ -n "${log}" ] || { echo "拒絕：run ${RUN} 沒有失敗 log（可能還在跑或已成功）"; exit 3; }

infra=$(printf '%s\n' "${log}" | grep -c -E -f <(printf '%s\n' "${INFRA}") || true)
code=$(printf '%s\n' "${log}" | grep -v 'echo "::error' | grep -c -E -f <(printf '%s\n' "${CODE}") || true)

[ "${infra}" -gt 0 ] || { echo "拒絕：run ${RUN} 的失敗不是 runner 基礎設施"; exit 3; }
[ "${code}" -eq 0 ]  || { echo "拒絕：run ${RUN} 同時有 ${code} 行程式層面的失敗，要人看"; exit 3; }

gh run rerun "${RUN}" -R "${R}" --failed
echo "已重跑 run ${RUN} 的失敗 job（原因：runner 基礎設施，${infra} 行）"
