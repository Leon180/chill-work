#!/bin/bash
# 只合併符合全部條件的 PR：base 是設定的 merge_base、不是 draft、MERGEABLE/CLEAN、每個 check 都是 success 或 skipped。
# 任何一項不符就拒絕，不合併；合併時鎖定看到的 head（--match-head-commit），中間有人推新 commit 就失敗。
# 從 ~/.claude/bin/merge-develop.sh 搬進來（DESIGN-stage-dag §5.2）：repo 與 base 改由設定提供（ghconf.py）。
#   用法：merge-guarded.sh <PR 號>
set -euo pipefail
HERE="$(dirname "$(python3 -c 'import os,sys;print(os.path.realpath(sys.argv[1]))' "$0")")"
R="$(python3 "${HERE}/ghconf.py" repo)"
BASE="$(python3 "${HERE}/ghconf.py" merge_base)"
PR="${1:?用法：merge-guarded.sh <PR 號>}"
[[ "${PR}" =~ ^[0-9]+$ ]] || { echo "拒絕：PR 號必須是數字"; exit 2; }

read -r base draft mergeable state head < <(gh pr view "${PR}" -R "${R}" \
  --json baseRefName,isDraft,mergeable,mergeStateStatus,headRefOid \
  -q '"\(.baseRefName) \(.isDraft) \(.mergeable) \(.mergeStateStatus) \(.headRefOid)"')

[ "${base}" = "${BASE}" ] || { echo "拒絕：#${PR} 的 base 是 ${base}，不是 ${BASE}"; exit 3; }
[ "${draft}" = "false" ]  || { echo "拒絕：#${PR} 是 draft"; exit 3; }
[ "${mergeable}" = "MERGEABLE" ] && [ "${state}" = "CLEAN" ] \
  || { echo "拒絕：#${PR} 狀態 ${mergeable}/${state}（要 MERGEABLE/CLEAN）"; exit 3; }

bad=$(gh pr checks "${PR}" -R "${R}" --json state -q '[.[] | select(.state != "SUCCESS" and .state != "SKIPPED")] | length')
[ "${bad}" = "0" ] || { echo "拒絕：#${PR} 還有 ${bad} 項 check 不是 success/skipped"; exit 3; }

gh pr merge "${PR}" -R "${R}" --squash --match-head-commit "${head}"
echo "已合併 #${PR}（head ${head:0:10}）進 ${BASE}"
