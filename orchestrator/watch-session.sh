#!/bin/zsh
# usage: watch-session.sh <id-prefix>
# 只在 STALL／RESUMED／EXIT 時輸出一行，給 Monitor 用。
# 活著 = claude agents 顯示 working/blocked，或舊式 `claude --resume <id> --print` 行程還在。
#   （2026-09-11 起 --wake 走 --bg --resume，行程是共用的 bg-spare，pgrep 找不到，只能看 agents。）
# transcript 會搬家（session 進 worktree 時換 cwd-key 目錄），每一輪都重新找。
id=$1
agent_state() {
  claude agents --json --all 2>/dev/null | python3 -c "
import json,sys
for x in json.load(sys.stdin):
    if str(x.get('id','')).startswith(sys.argv[1]): print(x.get('state','')); break" "$id"
}
T=$(ls -t ~/.claude/projects/*/${id}*.jsonl 2>/dev/null | head -1)
last=$(stat -f %z "$T"); start=$last; lastchg=$(date +%s); stalled=0
while true; do
  sleep 30
  T=$(ls -t ~/.claude/projects/*/${id}*.jsonl 2>/dev/null | head -1)
  now=$(date +%s); sz=$(stat -f %z "$T" 2>/dev/null || echo 0)
  st=$(agent_state)
  alive=0
  [[ $st == working || $st == blocked ]] && alive=1
  pgrep -f "claude --resume ${id}" >/dev/null && alive=1
  if [[ $sz -ne $last ]]; then
    last=$sz; lastchg=$now
    if [[ $stalled -eq 1 ]]; then echo "$(date +%H:%M) $id RESUMED growth size=$sz"; stalled=0; fi
  fi
  idle=$(( now - lastchg ))
  if [[ $alive -eq 0 ]]; then
    echo "$(date +%H:%M) $id EXIT state=${st:-?}; grew $(( sz - start )) bytes total; last growth ${idle}s ago"; exit 0
  fi
  if [[ $idle -ge 720 && $stalled -eq 0 ]]; then   # 12 分鐘：跑測試套件動輒 10 分鐘以上，6 分鐘會誤報
    why=$(tail -c 20000 "$T" | grep -oE "API Error[^\"]{0,80}|hit your session limit[^\"]{0,30}" | tail -1)
    echo "$(date +%H:%M) $id STALL state=$st but transcript flat ${idle}s (size=$sz)${why:+ reason: $why}"; stalled=1
  fi
done
