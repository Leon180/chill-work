#!/bin/bash
# deliver-interrupt.sh（PostToolUse；§5.7）的正反案例。HOME 與指標倉都在暫存目錄，測的是本 repo 這份。
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
H="$HERE/deliver-interrupt.sh"
MAIL_PY="$HERE/../orchestrator/orch_mail.py"
[ -f "$MAIL_PY" ] || MAIL_PY="$HERE/../../orchestrator/orch_mail.py"
TMPHOME="$(mktemp -d)"
OUT="$TMPHOME/out.json"
SID="deadbeef-0000-0000-0000-000000000000"
BOX="$TMPHOME/.claude/jobs/${SID:0:8}/inbox"
STORE="$TMPHOME/.claude/orch-mail"
pass=0; fail=0

run_hook() {  # [PATH 值]
  printf '{"session_id":"%s","hook_event_name":"PostToolUse","tool_name":"Bash"}' "$SID" \
    | HOME="$TMPHOME" ORCH_MAIL_DIR="$STORE" ORCH_MAIL_PY="$MAIL_PY" PATH="${1-$PATH}" bash "$H" >"$OUT" 2>/dev/null
}

ok() {  # ok <條件指令…> -- <說明>
  local desc="${*: -1}"; set -- "${@:1:$#-2}"
  if "$@"; then echo "  OK   $desc"; pass=$((pass+1)); else echo "  BAD  $desc"; fail=$((fail+1)); fi
}
is_post_tool_use() { jq -e '.hookSpecificOutput.hookEventName == "PostToolUse"' "$OUT" >/dev/null; }
ctx() { jq -r '.hookSpecificOutput.additionalContext // empty' "$OUT"; }

echo "=== 反路：沒有 inbox → exit 0、沒有輸出 ==="
run_hook; rc=$?
ok test "$rc" = 0 -- "exit 0"
ok test ! -s "$OUT" -- "沒有輸出"

echo "=== 反路：只有一般（inbox 模式）的訊息 → 不碰，留給 Stop hook ==="
mkdir -p "$BOX"
printf '一般訊息\n' > "$BOX/20261015T000000Z-mail-review-panel.md"
printf '撤回\n' > "$BOX/20261015T000000Z-dec-0123456789ab-wd-panel.md"
run_hook; rc=$?
ok test "$rc" = 0 -- "exit 0"
ok test ! -s "$OUT" -- "沒有輸出"
ok test "$(ls "$BOX" | wc -l | tr -d ' ')" = 2 -- "兩則都還在 inbox"

echo "=== 正路：interrupt 短訊息 → additionalContext、取走；一般訊息不動 ==="
printf '[決策 0123456789ab] 照做\n' > "$BOX/20261015T000001Z-dec-0123456789ab-int-panel.md"
printf '第二則\n' > "$BOX/20261015T000001Z-mail-review-int-2-panel.md"
run_hook; rc=$?
ok test "$rc" = 0 -- "exit 0（PostToolUse 不擋工具結果）"
ok is_post_tool_use -- "輸出是 PostToolUse 的 JSON"
ok grep -q '照做' <(ctx) -- "第一則內容在 additionalContext"
ok grep -q '第二則' <(ctx) -- "第二則（-int-2）也在"
ok grep -q '2 則' <(ctx) -- "標頭寫 2 則"
ok test ! -e "$BOX/20261015T000001Z-dec-0123456789ab-int-panel.md" -- "interrupt 檔已取走"
ok test "$(ls "$BOX/.done" | wc -l | tr -d ' ')" = 2 -- ".done 有 2 則存證"
ok test -e "$BOX/20261015T000000Z-mail-review-panel.md" -- "一般訊息仍在 inbox（給 Stop hook）"

echo "=== 迴圈保護：同一則不送第二次 ==="
run_hook
ok test ! -s "$OUT" -- "第二次沒有輸出"

echo "=== 長訊息 → 指標倉，只給一行指標 ==="
{ printf '# 長的決策回覆\n\n## TL;DR\n- 改 b\n\n'; for i in $(seq 1 40); do printf '第 %s 行\n' "$i"; done; } \
  > "$BOX/20261015T000002Z-dec-0123456789ab-int-panel.md"
run_hook
ok grep -q '^\[mail [0-9a-f]\{16\}\] decision from panel: 長的決策回覆 → ' <(ctx) -- "context 裡是指標行"
ok test "$(ctx | grep -c '第 .* 行')" = 0 -- "沒有整份內文"

echo "=== fail-open：沒有 jq → 不取走、不輸出（留給 Stop hook）==="
BIN="$TMPHOME/bin"; mkdir -p "$BIN"
for t in bash cat readlink dirname mkdir date mv basename sed; do ln -sf "$(command -v "$t")" "$BIN/$t"; done
printf '沒有 jq 的時候\n' > "$BOX/20261015T000003Z-mail-fyi-int-mail.md"
run_hook "$BIN"; rc=$?
ok test "$rc" = 0 -- "exit 0"
ok test ! -s "$OUT" -- "沒有輸出"
ok test -e "$BOX/20261015T000003Z-mail-fyi-int-mail.md" -- "訊息還在 inbox"
run_hook
ok grep -q '沒有 jq 的時候' <(ctx) -- "有 jq 之後照常遞送"

echo "=== 反路：壞輸入 → exit 0、沒有輸出 ==="
for bad in '' 'not json' '{"session_id":"../../etc"}' '{"session_id":"x"}'; do
  printf '%s' "$bad" | HOME="$TMPHOME" bash "$H" >"$OUT" 2>/dev/null; rc=$?
  ok test "$rc" = 0 -a ! -s "$OUT" -- "輸入 [$bad] → 放行"
done

echo "=== 桌面 app 的 orchestrator：信箱在 chill-inbox/<前 8 碼>/ ==="
DSID="cafef00d-1111-2222-3333-444444444444"
DBOX="$TMPHOME/.claude/chill-inbox/${DSID:0:8}"
mkdir -p "$DBOX"; printf '先停手\n' > "$DBOX/20261024T000000Z-reply-int-panel.md"
printf '{"session_id":"%s","hook_event_name":"PostToolUse","tool_name":"Bash"}' "$DSID" \
  | HOME="$TMPHOME" ORCH_MAIL_DIR="$STORE" ORCH_MAIL_PY="$MAIL_PY" bash "$H" >"$OUT" 2>/dev/null
ok is_post_tool_use -- "輸出 PostToolUse additionalContext"
ok bash -c "jq -r '.hookSpecificOutput.additionalContext' '$OUT' | grep -q '先停手'" -- "內文在 additionalContext"
ok test ! -e "$DBOX/20261024T000000Z-reply-int-panel.md" -- "已從 chill-inbox 取走"

echo "=== 速度：沒有 interrupt 檔時（每次工具呼叫都會跑）==="
start=$(python3 -c 'import time; print(time.time())')
for _ in $(seq 1 20); do run_hook; done
ms=$(python3 -c "import time; print(int((time.time()-$start)*1000/20))")
echo "  平均 ${ms} ms／次"
ok test "$ms" -lt 100 -- "平均 < 100 ms（目標 < 20 ms；這裡含 printf 與子 shell，寬鬆門檻防 CI 抖動）"

rm -rf "$TMPHOME"
echo
echo "通過 $pass / 失敗 $fail"
[ "$fail" = 0 ]
