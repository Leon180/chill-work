#!/bin/bash
# 事件匯流的例行維護（DESIGN-worker-task-model §5.6；Leon 決策 4e787f71fb29：本機備份、留 14 份）。
#   1. 重放 task spool（派工後寫不進匯流的 attempt／verified／closed）
#   2. 每天一份線上備份到 ~/lab/backups/event-bus-YYYYMMDD.sqlite3（今天已有就跳過），留 14 份
#   3. 每天一次 shadow 比對（task.py check），結果進 log
#   4. 匯流檔不存在就什麼都不做（不替還沒啟用的人建檔）
# launchd 每小時跑一次（plist 不進 repo——plist 都被 gitignore；樣板在 chill-work 的 live-patches/com.leon.bus-maintenance.plist）；也可以手動跑。失敗只記 log、不中斷。
# 路徑都可用環境變數改（測試用）：EVENT_BUS_DB、TASK_SPOOL、BUS_BACKUP_DIR、BUS_MAINT_LOG、CHILL_ORCH_DIR、CHILL_SKILL_DIR。

DB="${EVENT_BUS_DB:-$HOME/.claude/event-bus.sqlite3}"
LOG="${BUS_MAINT_LOG:-$HOME/.claude/logs/bus-maintenance.log}"
# 預設跑這支旁邊的 event_bus.py（release 裡就是 release 那份）；~/orchestrator 是凍結的舊版，不能再當預設。
ORCH_DIR="${CHILL_ORCH_DIR:-$(python3 -c 'import os,sys;print(os.path.dirname(os.path.abspath(sys.argv[1])))' "$0")}"
BACKUP_DIR="${BUS_BACKUP_DIR:-$(python3 -c 'import sys;sys.path.insert(0,sys.argv[1]);import config;print(config.path("paths.bus_backups"))' "$ORCH_DIR" 2>/dev/null || echo "$HOME/lab/backups")}"
SKILL_DIR="${CHILL_SKILL_DIR:-$HOME/.claude/skills/dispatch}"
KEEP="${BUS_BACKUP_KEEP:-14}"

mkdir -p "$(dirname "$LOG")"
log() { printf '%s %s\n' "$(date '+%F %T')" "$*" >> "$LOG"; }

[ -f "$DB" ] || exit 0

if [ -f "$SKILL_DIR/task.py" ]; then
  out=$(EVENT_BUS_DB="$DB" ORCH_MAIL_LIB="$ORCH_DIR" python3 "$SKILL_DIR/task.py" replay 2>&1) \
    || log "spool 重放失敗：$out"
  case "$out" in "重放 0 筆"|"") ;; *) log "$out" ;; esac
fi

today="$BACKUP_DIR/event-bus-$(date +%Y%m%d).sqlite3"
if [ ! -f "$today" ]; then
  if out=$(EVENT_BUS_DB="$DB" python3 "$ORCH_DIR/event_bus.py" backup --dir "$BACKUP_DIR" --keep "$KEEP" 2>&1); then
    log "備份：$out"
  else
    log "備份失敗：$out"
  fi
  # 第 1a 期驗收 5：每天一次 shadow 比對（投影 vs intent／dispatch-verify），結果記 log；有未解釋差異或可疑事件 rc=1。
  if [ -f "$SKILL_DIR/task.py" ]; then
    out=$(EVENT_BUS_DB="$DB" ORCH_MAIL_LIB="$ORCH_DIR" python3 "$SKILL_DIR/task.py" check 2>&1); rc=$?
    log "shadow 比對（rc=${rc}）：$(printf '%s' "$out" | head -1)"
    [ "$rc" = 0 ] || printf '%s\n' "$out" | tail -n +2 | head -20 | while IFS= read -r line; do log "  $line"; done
  fi
fi
exit 0
