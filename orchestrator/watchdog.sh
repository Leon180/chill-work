#!/bin/bash
# orchestrator watchdog：把不在線的當班 orchestrator 叫回來。
# respawn 回來的 session 停在輸入框，不跑 turn、不耗 token。
#
# 2026-09-19 改寫。舊版三個地方在這台機器上結構性失效：
#
#   1. ORCH_ID 寫死在 plist 的 EnvironmentVariables。交接要手動改兩個地方
#      （repo + ~/Library/LaunchAgents），已經連漏兩次——裝上去的那份停在
#      355af22c（09-12 就被 kill），而當班的是 d92c8abd。
#      → 改讀 ~/.claude/dispatch-orchestrators 最後一行，交接寫登記表就生效。
#
#   2. 存活判斷看 `agents --json` 的 pid。2.1.278 起 background 記錄**沒有 pid 欄位**
#      （只有 interactive 有，而 interactive 沒有 id），舊檢查恆為 False。
#      state 也不能用：8e45a158 已死透，state 仍是 blocked（最後已知狀態，不是即時）。
#      → 改用 daemon.log：最後一次 `daemon start` 之後有 claimed-spare、
#        且之後沒有 retire/settled = 在線。2026-09-19 對 5 支實測，與 `bg adopt` 的
#        dead=11 完全一致。
#
#   3. 撤銷條件是白名單（只認 retire:idle-prompt）。但 daemon 猝死時
#      （`shutting down (cause=signal)`）全員同時陣亡，重啟後一句
#      `bg adopt: dead=11` 帶過，**不會逐一寫退場記錄**——白名單一支都救不到。
#      09-14 的 8e45a158 與 09-18 的 d92c8abd 都是這樣死的。
#      → 改成黑名單：只有「被手動 kill」不叫回，其餘含查無記錄一律叫回。
#
# daemon 沒在跑時不必另外處理：`claude respawn` 會順便把 daemon 叫起來（實測）。
set -uo pipefail

CLAUDE_BIN="${CLAUDE_BIN:-$HOME/.local/bin/claude}"
DAEMON_LOG="${DAEMON_LOG:-$HOME/.claude/daemon.log}"
ACTIVE_FILE="${ACTIVE_FILE:-$HOME/.claude/dispatch-active}"
ORCH_REGISTRY="${ORCH_REGISTRY:-$HOME/.claude/dispatch-orchestrators}"
EXPECT_ACTIVE="${EXPECT_ACTIVE:-v2}"
KILL_SWITCH="${KILL_SWITCH:-$HOME/.claude/orch-watchdog.disabled}"
# 2026-10-03 多實例：每個實例一份 plist（com.leon.orch-watchdog.<name>），各自的 ORCH_REGISTRY。
# 除了登記檔，原本寫死而會被兩支 watchdog 共用的只有 SKIP_STATE——共用會互相覆寫
# 「上次記過的不動作理由」，兩支輪流洗 log。work 維持舊路徑；其他實例預設加上名字。
# KILL_SWITCH 維持全域（一個檔停全部），另加每個實例自己的停用檔。
ORCH_INSTANCE="${ORCH_INSTANCE:-work}"
if [ "$ORCH_INSTANCE" = work ]; then
  SKIP_STATE="${SKIP_STATE:-$HOME/.claude/orch-watchdog.last-skip}"
  INSTANCE_KILL_SWITCH="${INSTANCE_KILL_SWITCH:-$HOME/.claude/orch-watchdog.work.disabled}"
else
  SKIP_STATE="${SKIP_STATE:-$HOME/.claude/orch-watchdog.${ORCH_INSTANCE}.last-skip}"
  INSTANCE_KILL_SWITCH="${INSTANCE_KILL_SWITCH:-$HOME/.claude/orch-watchdog.${ORCH_INSTANCE}.disabled}"
fi
DRY_RUN="${DRY_RUN:-0}"

# work 的 log 格式不變；其他實例加上 [名字]，同一個 log 檔也分得出是哪一支。
log() {
  if [ "$ORCH_INSTANCE" = work ]; then printf '[%s] %s\n' "$(date -u +%FT%TZ)" "$*"
  else printf '[%s] [%s] %s\n' "$(date -u +%FT%TZ)" "$ORCH_INSTANCE" "$*"; fi
}

# 同一個「不動作」理由只記一次，避免每 10 分鐘洗一行
log_skip_once() {
  [ "$(cat "$SKIP_STATE" 2>/dev/null)" = "$1" ] && return 0
  log "$1"; printf '%s' "$1" > "$SKIP_STATE"
}

# 登記表最後一行的短 id。`# 355af22c ...` 這種註解掉的行會被 sed 清成空字串。
resolve_orch_id() {
  sed 's/#.*//' "$ORCH_REGISTRY" 2>/dev/null \
    | tr -d ' \t' | grep -v '^$' | tail -1 | cut -c1-8
}

# 0=在線 1=不在線 2=讀不到 log
session_live() {
  awk -v id="$1" '
    index($0, "─── daemon start ───")        { live = 0; next }
    index($0, "bg claimed-spare " id " ")    { live = 1; next }
    index($0, "bg retire " id ": ")          { live = 0; next }
    index($0, "bg settled " id " ")          { live = 0; next }
    END { exit !live }' "$DAEMON_LOG" 2>/dev/null
  local rc=$?
  [ $rc -gt 1 ] && return 2
  return $rc
}

# 最後一次上線之後的退場原因。規則與 respawn.py 的 last_exit_reason 一致。
last_exit_reason() {
  awk -v id="$1" '
    index($0, "bg claimed-spare " id " ") { r = "claimed"; next }
    index($0, "bg retire " id ": ") {
      s = substr($0, index($0, "bg retire " id ": ") + length("bg retire " id ": "))
      split(s, p, ","); r = "retire:" p[1]; next
    }
    index($0, "bg settled " id " ") { if (r == "claimed") r = "settled:" $NF; next }
    END { print r }' "$DAEMON_LOG"
}

[ -e "$KILL_SWITCH" ] && exit 0
[ -e "$INSTANCE_KILL_SWITCH" ] && exit 0

# PLAN-P1 PR-4：補寫這個實例漏掉的 attempt 成本（Stop hook 背景那支沒寫成的）。丟到背景、不看結果，
# 不影響下面叫回 orchestrator 的判斷。同一個 release 裡的 dispatch/attempt_cost.py；找不到就略過。
SWEEP_PY="$(dirname "$(python3 -c 'import os,sys;print(os.path.realpath(sys.argv[1]))' "$0")")/../dispatch/attempt_cost.py"
[ -f "$SWEEP_PY" ] && [ "${WATCHDOG_SWEEP:-1}" = 1 ] \
  && ( { python3 "$SWEEP_PY" sweep --hours 6 --instance "$ORCH_INSTANCE"
         python3 "${SWEEP_PY%/*}/stage_runs.py" rebuild --instance "$ORCH_INSTANCE"; } >/dev/null 2>&1 & )
# PLAN-P1 PR-5：每日對帳（只有 work 這支跑，一天一次；看 stamp 檔的時間）。結果一行 JSON 附在 state/p1-reconcile.jsonl。
RECONCILE_STAMP="$HOME/.chill-work/state/p1-reconcile.stamp"
if [ "$ORCH_INSTANCE" = work ] && [ -f "$SWEEP_PY" ] && [ "${WATCHDOG_SWEEP:-1}" = 1 ] \
   && [ -z "$(find "$RECONCILE_STAMP" -mmin -1440 2>/dev/null)" ]; then
  mkdir -p "${RECONCILE_STAMP%/*}" && touch "$RECONCILE_STAMP"
  ( python3 "${SWEEP_PY%/*}/../eval/reconcile.py" --hours 24 \
      --append "$HOME/.chill-work/state/p1-reconcile.jsonl" >/dev/null 2>&1 & )
fi

ORCH_ID="${ORCH_ID:-$(resolve_orch_id)}"
if [ -z "$ORCH_ID" ]; then
  log "$ORCH_REGISTRY 讀不到任何 orchestrator id，不動作"; exit 1
fi

# 只有 kind 能 respawn 的 orchestrator 才叫回（dispatch/orchestrators.py 的註冊紀錄；沒有紀錄＝bg＝可以）。
# 桌面 app 的 session（kind=interactive）respawn 會從它的 transcript 另起一支 bg 複本——絕對不叫。
# exit 2（註冊檔讀不到）不擋：bg 照舊叫回；interactive 由下面那道 chill-inbox 檢查兜住。
ORCH_REGISTRATIONS_PY="${ORCH_REGISTRATIONS_PY:-$(dirname "${BASH_SOURCE[0]}")/../dispatch/orchestrators.py}"
if [ -f "$ORCH_REGISTRATIONS_PY" ]; then
  python3 "$ORCH_REGISTRATIONS_PY" can-respawn "$ORCH_ID" >/dev/null 2>&1
  if [ $? = 1 ]; then log_skip_once "$ORCH_ID 的 kind 不能 respawn（例如桌面 app 的 session），不叫回"; exit 0; fi
fi
# fail-safe：沒有 jobs 目錄、有 chill-inbox（register 替 interactive 建的）＝互動 session，不靠 python 也不叫回。
if [ ! -d "${ORCH_JOBS_DIR:-$HOME/.claude/jobs}/$ORCH_ID" ] \
   && [ -d "${CHILL_INBOX_DIR:-$HOME/.claude/chill-inbox}/$ORCH_ID" ]; then
  log_skip_once "$ORCH_ID 是桌面 app 的互動 session（chill-inbox），不叫回"; exit 0
fi

active=$(cat "$ACTIVE_FILE" 2>/dev/null) || { log "讀不到 ${ACTIVE_FILE}，不動作"; exit 1; }
if [ "$active" != "$EXPECT_ACTIVE" ]; then
  log_skip_once "當班標記是「${active}」不是「${EXPECT_ACTIVE}」，不叫回 $ORCH_ID"; exit 0
fi

# 登入失效時 Remote Control 會斷線、叫回來的 session 也打不了 API——respawn 沒用，只記一次。
# 不看 exit code：登出狀態下 auth status 可能回非零，但仍會印 JSON。
if [ -n "${AUTH_JSON_FILE:-}" ]; then
  auth=$(cat "$AUTH_JSON_FILE")
else
  auth=$("$CLAUDE_BIN" auth status 2>&1)
fi
logged_in=$(printf '%s' "$auth" | python3 -c '
import json, sys
try:
    print(json.load(sys.stdin).get("loggedIn") is True)
except ValueError as e:
    sys.exit(f"{type(e).__name__}: {e}")' 2>&1) \
  || { log "claude auth status 無法判讀：$logged_in"; exit 1; }
if [ "$logged_in" != "True" ]; then
  log_skip_once "Claude Code 登入已失效（Remote Control 會斷線），跑 /login 之後才會叫回 $ORCH_ID"; exit 0
fi

session_live "$ORCH_ID"; live_rc=$?
case $live_rc in
  0) rm -f "$SKIP_STATE"; exit 0 ;;                                  # 在線，收工
  2) log "讀 $DAEMON_LOG 失敗，不動作"; exit 1 ;;
esac

# 黑名單：只有 Leon 手動 kill 的不叫回。其餘（含 daemon 猝死後的查無記錄）都叫回。
reason=$(last_exit_reason "$ORCH_ID") || { log "讀 $DAEMON_LOG 失敗，不動作"; exit 1; }
if [ "$reason" = "settled:(killed)" ]; then
  log_skip_once "$ORCH_ID 上次是被手動 kill 的，不自動叫回（要的話手動 claude respawn ${ORCH_ID}）"
  exit 0
fi

if [ "$DRY_RUN" = 1 ]; then log "DRY_RUN：會 respawn ${ORCH_ID}（退場原因「${reason:-查無記錄}」）"; exit 0; fi
out=$("$CLAUDE_BIN" respawn "$ORCH_ID" 2>&1); rc=$?
log "respawn ${ORCH_ID}（退場原因「${reason:-查無記錄}」）→ rc=$rc $out"
rm -f "$SKIP_STATE"
exit $rc
