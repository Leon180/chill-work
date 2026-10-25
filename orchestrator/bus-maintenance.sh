#!/bin/bash
# 事件匯流的例行維護（DESIGN-worker-task-model §5.6；Leon 決策 4e787f71fb29：本機備份、留 14 份）。
#   1. 重放 task spool（派工後寫不進匯流的 attempt／verified／closed）
#   2. 每天一份線上備份到 ~/lab/backups/event-bus-YYYYMMDD.sqlite3（今天已有就跳過），留 14 份
#   3. 每天一次 shadow 比對（task.py check），結果進 log
#   4. 匯流檔不存在就什麼都不做（不替還沒啟用的人建檔）
# 每個實例一個匯流（instances.py 的 bus_path）：逐一處理，備份檔名帶實例名（event-bus-<實例>-YYYYMMDD），各留 14 份。
# 設了 EVENT_BUS_DB 就只處理那一個（舊的單一匯流模式，檔名 event-bus-YYYYMMDD 不變）。
# launchd 每小時跑一次：plist com.leon.bus-maintenance 由 release/converge.py 定義、`converge.py apply` 安裝（PLAN-P1 PR-6）。
# 也可以手動跑。失敗只記 log、不中斷。
# 路徑都可用環境變數改（測試用）：EVENT_BUS_DB、TASK_SPOOL、BUS_BACKUP_DIR、BUS_MAINT_LOG、CHILL_ORCH_DIR、CHILL_SKILL_DIR。

LOG="${BUS_MAINT_LOG:-$HOME/.claude/logs/bus-maintenance.log}"
# 預設跑這支旁邊的 event_bus.py（release 裡就是 release 那份）；~/orchestrator 是凍結的舊版，不能再當預設。
ORCH_DIR="${CHILL_ORCH_DIR:-$(python3 -c 'import os,sys;print(os.path.dirname(os.path.abspath(sys.argv[1])))' "$0")}"
BACKUP_DIR="${BUS_BACKUP_DIR:-$(python3 -c 'import sys;sys.path.insert(0,sys.argv[1]);import config;print(config.path("paths.bus_backups"))' "$ORCH_DIR" 2>/dev/null || echo "$HOME/lab/backups")}"
SKILL_DIR="${CHILL_SKILL_DIR:-$HOME/.claude/skills/dispatch}"
KEEP="${BUS_BACKUP_KEEP:-14}"

mkdir -p "$(dirname "$LOG")"
log() { printf '%s %s\n' "$(date '+%F %T')" "$*" >> "$LOG"; }

maintain() {   # db 備份檔名前綴 [實例名（log 用）]
  local db="$1" name="$2" tag="${3:+[$3] }" out rc today
  [ -f "$db" ] || return 0
  if [ -f "$SKILL_DIR/task.py" ]; then
    out=$(EVENT_BUS_DB="$db" ORCH_MAIL_LIB="$ORCH_DIR" python3 "$SKILL_DIR/task.py" replay 2>&1) \
      || log "${tag}spool 重放失敗：$out"
    case "$out" in "重放 0 筆"|"") ;; *) log "${tag}$out" ;; esac
  fi
  today="$BACKUP_DIR/${name}-$(date +%Y%m%d).sqlite3"
  [ -f "$today" ] && return 0
  if out=$(EVENT_BUS_DB="$db" python3 "$ORCH_DIR/event_bus.py" backup --dir "$BACKUP_DIR" --keep "$KEEP" --name "$name" 2>&1); then
    log "${tag}備份：$out"
  else
    log "${tag}備份失敗：$out"
  fi
  # 第 1a 期驗收 5：每天一次 shadow 比對（投影 vs intent／dispatch-verify），結果記 log；有未解釋差異或可疑事件 rc=1。
  if [ -f "$SKILL_DIR/task.py" ]; then
    out=$(EVENT_BUS_DB="$db" ORCH_MAIL_LIB="$ORCH_DIR" python3 "$SKILL_DIR/task.py" check 2>&1); rc=$?
    log "${tag}shadow 比對（rc=${rc}）：$(printf '%s' "$out" | head -1)"
    [ "$rc" = 0 ] || printf '%s\n' "$out" | tail -n +2 | head -20 | while IFS= read -r line; do log "  ${tag}$line"; done
  fi
}

if [ -n "${EVENT_BUS_DB:-}" ]; then
  maintain "$EVENT_BUS_DB" event-bus
  exit 0
fi
# 實例清單讀不到（instances.py 不在或設定壞了）就退回舊的單一匯流路徑，至少那一個還有備份。
pairs=$(python3 -c '
import sys; sys.path.insert(0, sys.argv[1]); import instances
for s in instances.load(): print(s["name"] + "\t" + s["bus_path"])' "$SKILL_DIR" 2>/dev/null) \
  || { log "讀不到實例清單，只處理 ~/.claude/event-bus.sqlite3"; pairs=$(printf 'work\t%s' "$HOME/.claude/event-bus.sqlite3"); }
while IFS=$'\t' read -r inst db; do
  [ -n "$inst" ] && maintain "$db" "event-bus-$inst" "$inst"
done <<< "$pairs"
exit 0
