#!/bin/bash
# watchdog.sh 的行為測試。全部用 fixture 檔跑，不碰真的 daemon.log、不呼叫真的 claude。
# 跑法：bash ~/orchestrator/test_watchdog.sh
set -uo pipefail

WD="$(dirname "${BASH_SOURCE[0]}")/watchdog.sh"
TMP=$(mktemp -d); trap 'rm -rf "$TMP"' EXIT
# watchdog 會在背景跑成本補寫、stage_runs 重建、每日對帳（PLAN-P1 PR-4/5）。有些案例沿用真的 HOME，
# 不關掉的話測試會對這台機器的匯流與 ~/.chill-work/state 動手（2026-10-25 實際發生過）。
export WATCHDOG_SWEEP=0
pass=0; fail=0

check() {
  if [ "$2" = "$3" ]; then pass=$((pass+1)); printf '  ✅ %s\n' "$1"
  else fail=$((fail+1)); printf '  ❌ %s\n     期望：%s\n     實際：%s\n' "$1" "$3" "$2"; fi
}
contains() {
  if printf '%s' "$2" | grep -q -- "$3"; then pass=$((pass+1)); printf '  ✅ %s\n' "$1"
  else fail=$((fail+1)); printf '  ❌ %s\n     應含：%s\n     實際：%s\n' "$1" "$3" "$2"; fi
}

# 假的 claude：auth 回已登入，respawn 只記一行證明有被呼叫
cat > "$TMP/claude" <<'FAKE'
#!/bin/bash
case "$1" in
  "auth")    echo '{"loggedIn":true}' ;;
  "respawn") echo "respawned $2"; printf '%s\n' "$2" >> "$FAKE_RESPAWN_LOG" ;;
esac
FAKE
chmod +x "$TMP/claude"

echo "v2" > "$TMP/active"
printf '# 355af22c  # 註解掉的舊任\n8e45a158  # 前一任\nd92c8abd  # 當班\n' > "$TMP/registry"

run() { # run <daemon.log 內容檔> [額外 env...]
  local logfile=$1; shift
  env CLAUDE_BIN="$TMP/claude" DAEMON_LOG="$logfile" ACTIVE_FILE="$TMP/active" \
      ORCH_REGISTRY="$TMP/registry" SKIP_STATE="$TMP/skip" KILL_SWITCH="$TMP/nokill" \
      INSTANCE_KILL_SWITCH="$TMP/nokill-instance" FAKE_RESPAWN_LOG="$TMP/respawned" \
      ORCH_REGISTRATIONS_FILE="$TMP/no-regs.json" "$@" /bin/bash "$WD" 2>&1
}
reset() { rm -f "$TMP/skip" "$TMP/respawned"; }

# ── fixture：daemon 重啟後只有 d92c8abd 被 claim
cat > "$TMP/log-live" <<'L'
[2026-09-14T04:36:36Z] [bg] bg claimed-spare 8e45a158 (shell)
[2026-09-19T15:44:28Z] [supervisor] ─── daemon start ─── version=2.1.278 pid=7757
[2026-09-19T15:44:31Z] [bg] bg claimed-spare d92c8abd (fleet)
L

echo "=== 1. ORCH_ID 從登記表解析 ==="
reset; out=$(run "$TMP/log-live" DRY_RUN=1)
check "當班 d92c8abd 在線 → 不動作、無輸出" "$out" ""
reset; out=$(run "$TMP/log-live" DRY_RUN=1 ORCH_ID=8e45a158)
contains "ORCH_ID 環境變數仍可覆寫（測試用）" "$out" "8e45a158"

echo "=== 2. 存活判斷（2.1.278 沒有 pid 欄位，改看 daemon.log）==="
reset; out=$(run "$TMP/log-live" DRY_RUN=1)
check "在線的當班 orchestrator 不會被重複 respawn" "$out" ""
cat > "$TMP/log-dead" <<'L'
[2026-09-18T09:51:44Z] [bg] bg claimed-spare d92c8abd (shell)
[2026-09-19T15:44:28Z] [supervisor] ─── daemon start ─── version=2.1.278 pid=7757
L
reset; out=$(run "$TMP/log-dead" DRY_RUN=1)
contains "daemon 重啟後沒被 claim → 判定不在線" "$out" "DRY_RUN：會 respawn d92c8abd"

echo "=== 3. 黑名單：只有手動 kill 不叫回 ==="
cat > "$TMP/log-killed" <<'L'
[2026-09-18T09:51:44Z] [bg] bg claimed-spare d92c8abd (shell)
[2026-09-18T17:14:39Z] [bg] bg settled d92c8abd (killed)
[2026-09-19T15:44:28Z] [supervisor] ─── daemon start ─── version=2.1.278 pid=7757
L
reset; out=$(run "$TMP/log-killed" DRY_RUN=1)
contains "被手動 kill → 拒絕" "$out" "被手動 kill"
cat > "$TMP/log-retire-settled" <<'L'
[2026-09-18T16:07:51Z] [bg] bg claimed-spare d92c8abd (fleet)
[2026-09-18T17:14:39Z] [bg] bg retire d92c8abd: settled, idle 61m
[2026-09-18T17:14:39Z] [bg] bg settled d92c8abd (done)
[2026-09-19T15:44:28Z] [supervisor] ─── daemon start ─── version=2.1.278 pid=7757
L
reset; out=$(run "$TMP/log-retire-settled" DRY_RUN=1)
contains "retire:settled（舊白名單擋掉的）→ 現在會叫回" "$out" "retire:settled"
cat > "$TMP/log-idle" <<'L'
[2026-09-10T07:04:21Z] [bg] bg claimed-spare d92c8abd (fleet)
[2026-09-10T15:43:09Z] [bg] bg retire d92c8abd: idle-prompt, idle 8h
[2026-09-19T15:44:28Z] [supervisor] ─── daemon start ─── version=2.1.278 pid=7757
L
reset; out=$(run "$TMP/log-idle" DRY_RUN=1)
contains "retire:idle-prompt（原本就支援的）→ 仍會叫回" "$out" "retire:idle-prompt"
: > "$TMP/log-empty"
reset; out=$(run "$TMP/log-empty" DRY_RUN=1)
contains "daemon 猝死、查無任何記錄 → 會叫回（這是 09-14/09-18 的實際死法）" "$out" "查無記錄"

echo "=== 4. 真的會呼叫 claude respawn（DRY_RUN 關閉）==="
reset; out=$(run "$TMP/log-dead")
check "respawn 被呼叫一次，帶當班 id" "$(cat "$TMP/respawned" 2>/dev/null)" "d92c8abd"
contains "log 記下結果" "$out" "rc=0"

echo "=== 5. 閘門 ==="
reset; echo "v1" > "$TMP/active"; out=$(run "$TMP/log-dead" DRY_RUN=1)
contains "當班標記是 v1 → 不叫回" "$out" "當班標記是「v1」"
check "v1 當班時不呼叫 respawn" "$(cat "$TMP/respawned" 2>/dev/null)" ""
echo "v2" > "$TMP/active"
reset; touch "$TMP/nokill"; out=$(run "$TMP/log-dead"); rc=$?
check "kill switch 存在 → 靜默退出" "$out$rc" "0"
check "kill switch 存在時不呼叫 respawn" "$(cat "$TMP/respawned" 2>/dev/null)" ""
rm -f "$TMP/nokill"
reset; printf '' > "$TMP/registry"; out=$(run "$TMP/log-dead" DRY_RUN=1)
contains "登記表空 → 報錯不動作" "$out" "讀不到任何 orchestrator id"
printf '# 355af22c\n8e45a158\nd92c8abd\n' > "$TMP/registry"

echo "=== 6. 重複理由只記一次 ==="
reset; run "$TMP/log-killed" DRY_RUN=1 >/dev/null; out=$(run "$TMP/log-killed" DRY_RUN=1)
check "第二次同樣理由不再寫 log" "$out" ""

echo "=== 7. 多實例（2026-10-03）==="
printf '149c7ad6  # personal\n' > "$TMP/registry-personal"
cat > "$TMP/log-personal-dead" <<'L'
[2026-10-03T09:00:00Z] [bg] bg claimed-spare 149c7ad6 (shell)
[2026-10-03T10:00:00Z] [supervisor] ─── daemon start ─── version=2.1.278 pid=1
[2026-10-03T10:00:03Z] [bg] bg claimed-spare d92c8abd (fleet)
L
reset; out=$(run "$TMP/log-personal-dead" DRY_RUN=1 ORCH_INSTANCE=personal ORCH_REGISTRY="$TMP/registry-personal")
contains "personal 讀自己的登記檔 → 叫回 149c7ad6，不是 work 的當班" "$out" "會 respawn 149c7ad6"
contains "非 work 實例的 log 帶 [名字]" "$out" "\[personal\]"
reset; out=$(run "$TMP/log-personal-dead" DRY_RUN=1)
check "同一份 log 下 work 的當班在線 → 不動作（兩支互不影響）" "$out" ""
reset; touch "$TMP/nokill-instance"
out=$(run "$TMP/log-personal-dead" ORCH_INSTANCE=personal ORCH_REGISTRY="$TMP/registry-personal"); rc=$?
check "實例停用檔存在 → 靜默退出" "$out$rc" "0"
check "實例停用時不呼叫 respawn" "$(cat "$TMP/respawned" 2>/dev/null)" ""
rm -f "$TMP/nokill-instance"
# SKIP_STATE 預設路徑：不給 SKIP_STATE，HOME 指到暫存，看落在哪個檔
mkdir -p "$TMP/home/.claude"
reset; env HOME="$TMP/home" CLAUDE_BIN="$TMP/claude" DAEMON_LOG="$TMP/log-killed" ACTIVE_FILE="$TMP/active" \
  ORCH_REGISTRY="$TMP/registry" KILL_SWITCH="$TMP/nokill" ORCH_INSTANCE=personal DRY_RUN=1 \
  /bin/bash "$WD" >/dev/null 2>&1
check "personal 的 SKIP_STATE 預設加上名字" "$(ls "$TMP/home/.claude" | tr '\n' ' ')" "orch-watchdog.personal.last-skip "
env HOME="$TMP/home" CLAUDE_BIN="$TMP/claude" DAEMON_LOG="$TMP/log-killed" ACTIVE_FILE="$TMP/active" \
  ORCH_REGISTRY="$TMP/registry" KILL_SWITCH="$TMP/nokill" DRY_RUN=1 \
  /bin/bash "$WD" >/dev/null 2>&1
check "work 的 SKIP_STATE 維持舊路徑" "$(ls "$TMP/home/.claude" | tr '\n' ' ')" "orch-watchdog.last-skip orch-watchdog.personal.last-skip "

echo "=== 桌面 app 的 orchestrator（chill-inbox/<id>，沒有 jobs 目錄）→ 不叫回 ==="
mkdir -p "$TMP/jobs" "$TMP/chill/d92c8abd"
printf 'd92c8abd  # 當班\n' > "$TMP/registry"
reset; out=$(run "$TMP/log-dead" ORCH_JOBS_DIR="$TMP/jobs" CHILL_INBOX_DIR="$TMP/chill"); rc=$?
check "exit 0" "$rc" "0"
check "沒有呼叫 respawn" "$(cat "$TMP/respawned" 2>/dev/null)" ""
contains "log 寫明是互動 session" "$out" "互動 session"
mkdir -p "$TMP/jobs/d92c8abd"
reset; out=$(run "$TMP/log-dead" ORCH_JOBS_DIR="$TMP/jobs" CHILL_INBOX_DIR="$TMP/chill")
check "有 jobs 目錄（bg job）→ 照舊叫回" "$(cat "$TMP/respawned" 2>/dev/null)" "d92c8abd"

echo "=== 註冊紀錄說 kind=interactive → 不叫回（不靠 chill-inbox 目錄）==="
printf '{"d92c8abd": {"id": "d92c8abd", "kind": "interactive", "instance": "work"}}\n' > "$TMP/regs.json"
reset; out=$(run "$TMP/log-dead" ORCH_JOBS_DIR="$TMP/jobs" CHILL_INBOX_DIR="$TMP/no-chill" ORCH_REGISTRATIONS_FILE="$TMP/regs.json")
check "interactive 紀錄：沒有呼叫 respawn" "$(cat "$TMP/respawned" 2>/dev/null)" ""
contains "log 寫明 kind 不能 respawn" "$out" "kind 不能 respawn"
printf '{"d92c8abd": {"id": "d92c8abd", "kind": "bg", "instance": "work"}}\n' > "$TMP/regs.json"
reset; out=$(run "$TMP/log-dead" ORCH_JOBS_DIR="$TMP/jobs" CHILL_INBOX_DIR="$TMP/no-chill" ORCH_REGISTRATIONS_FILE="$TMP/regs.json")
check "bg 紀錄：照舊叫回" "$(cat "$TMP/respawned" 2>/dev/null)" "d92c8abd"
printf 'not json' > "$TMP/regs.json"
reset; out=$(run "$TMP/log-dead" ORCH_JOBS_DIR="$TMP/jobs" CHILL_INBOX_DIR="$TMP/no-chill" ORCH_REGISTRATIONS_FILE="$TMP/regs.json")
check "註冊檔壞掉：bg 照舊叫回（不因此停擺）" "$(cat "$TMP/respawned" 2>/dev/null)" "d92c8abd"

printf '\n通過 %d、失敗 %d\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
