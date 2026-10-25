#!/bin/bash
# bus-maintenance.sh 的離線測試：DB、spool、備份、log 全在暫存目錄。
HERE="$(dirname "$0")"
REPO="$HERE/.."
T=$(mktemp -d)
trap 'chmod -R u+w "$T"; rm -rf "$T"' EXIT
export EVENT_BUS_DB="$T/bus.sqlite3" TASK_SPOOL="$T/spool.jsonl" BUS_BACKUP_DIR="$T/backups" \
       BUS_MAINT_LOG="$T/maint.log" CHILL_ORCH_DIR="$HERE" CHILL_SKILL_DIR="$REPO/dispatch" ORCH_MAIL_LIB="$HERE"
pass=0; fail=0
ok()  { echo "  OK   $1"; pass=$((pass+1)); }
bad() { echo "  FAIL $1"; fail=$((fail+1)); }

bash "$HERE/bus-maintenance.sh"
[ ! -e "$EVENT_BUS_DB" ] && [ ! -d "$BUS_BACKUP_DIR" ] && ok "沒有匯流檔：什麼都不做、不建檔" || bad "沒有匯流檔時不該建檔"

tid=$(python3 "$REPO/dispatch/task.py" create --intent '{"name":"m","expect":["/x/R.md"]}')
[ -n "$tid" ] && ok "建立任務 $tid" || bad "建立任務失敗"

# spool 裡放一筆（模擬派工後寫不進匯流）
python3 - "$tid" <<'PY'
import os, sys
sys.path.insert(0, os.environ["CHILL_SKILL_DIR"])
import task
ev = task._event(sys.argv[1], "task.attempt", {"session": "abcd1234", "worktree": ""}, "dispatch.sh")
task._spool_append(ev)
PY
bash "$HERE/bus-maintenance.sh"
n=$(ls "$BUS_BACKUP_DIR" 2>/dev/null | grep -c '^event-bus-[0-9]\{8\}\.sqlite3$')
[ "$n" = 1 ] && ok "備份一份" || bad "備份應有 1 份，實際 $n"
[ ! -s "$TASK_SPOOL" ] && ok "spool 已重放清空" || bad "spool 沒清空"
grep -q "shadow 比對（rc=0）：可疑 0、未解釋差異 0" "$BUS_MAINT_LOG" && ok "每日 shadow 比對寫進 log" || bad "log 沒有 shadow 比對結果：$(cat "$BUS_MAINT_LOG")"
python3 "$REPO/dispatch/task.py" show "$tid" | grep -q "running" && ok "重放後任務是 running（attempt 進來了）" || bad "重放後狀態不對"

before=$(stat -f %m "$BUS_BACKUP_DIR"/event-bus-*.sqlite3)
sleep 1
bash "$HERE/bus-maintenance.sh"
after=$(stat -f %m "$BUS_BACKUP_DIR"/event-bus-*.sqlite3)
[ "$before" = "$after" ] && ok "同一天第二次不重備" || bad "同一天重備了"

for d in 1 2 3 4 5; do touch "$BUS_BACKUP_DIR/event-bus-2026010$d.sqlite3"; done
BUS_BACKUP_KEEP=3 python3 "$HERE/event_bus.py" backup --dir "$BUS_BACKUP_DIR" --keep 3 >/dev/null
n=$(ls "$BUS_BACKUP_DIR" | grep -c '^event-bus-')
[ "$n" = 3 ] && ok "只留 3 份（--keep）" || bad "應留 3 份，實際 $n"

rm -f "$BUS_BACKUP_DIR"/event-bus-"$(date +%Y%m%d)".sqlite3; chmod -w "$BUS_BACKUP_DIR"
bash "$HERE/bus-maintenance.sh"; rc=$?
chmod +w "$BUS_BACKUP_DIR"
[ "$rc" = 0 ] && grep -q "備份失敗" "$BUS_MAINT_LOG" && ok "備份失敗：只記 log、rc=0" || bad "備份失敗時應記 log 且不中斷（rc=${rc}）"

# 多實例（PLAN-P1 PR-6）：沒設 EVENT_BUS_DB → 照實例清單逐一處理，備份檔名帶實例名，互不覆蓋、各自保留
M="$T/multi"; mkdir -p "$M"
printf '{"instances":[{"name":"work","bus_path":"%s/work.sqlite3"},{"name":"app","root_cwd":"%s","panel_port":8802,"term_port":8803,"bus_path":"%s/app.sqlite3"}]}' "$M" "$M" "$M" > "$M/instances.json"
for i in work app; do python3 -c 'import sys;sys.path.insert(0,sys.argv[1]);import event_bus as b;b.append([{"source":"t","entity":"e","kind":"k","ts":1.0,"dedup_key":"d","summary":"s"}],sys.argv[2])' "$HERE" "$M/$i.sqlite3"; done
( unset EVENT_BUS_DB; ORCH_INSTANCES_FILE="$M/instances.json" BUS_BACKUP_DIR="$M/backups" TASK_SPOOL="$M/spool.jsonl" \
    BUS_MAINT_LOG="$M/maint.log" bash "$HERE/bus-maintenance.sh" )
got=$(ls "$M/backups" 2>/dev/null | sed 's/-[0-9]\{8\}\.sqlite3$//' | sort | tr '\n' ' ')
[ "$got" = "event-bus-app event-bus-work " ] && ok "多實例：每個實例一份備份，檔名帶實例名" || bad "多實例備份檔不對：${got}"
grep -q "\[app\] 備份" "$M/maint.log" && ok "多實例：log 標出實例" || bad "多實例 log 沒有實例標記"

echo; echo "通過 $pass / 失敗 $fail"
[ "$fail" = 0 ]
