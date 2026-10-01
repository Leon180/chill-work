#!/bin/bash
# deliver-inbox.sh 的正反案例。用假的 session id 與暫時的 jobs 目錄，不碰真的 job。
H="$HOME/.claude/hooks/deliver-inbox.sh"
SID="deadbeef-0000-0000-0000-000000000000"
BOX="$HOME/.claude/jobs/${SID:0:8}/inbox"
pass=0; fail=0

check() {  # check <期望exit> <說明>
  local want="$1" desc="$2" got
  printf '{"session_id":"%s","hook_event_name":"Stop"}' "$SID" | bash "$H" >/dev/null 2>/tmp/inbox-err.txt
  got=$?
  if [ "$got" = "$want" ]; then echo "  OK   exit=$got  $desc"; pass=$((pass+1))
  else echo "  BAD  exit=$got 期望 $want  $desc"; fail=$((fail+1)); fi
}

rm -rf "$HOME/.claude/jobs/${SID:0:8}"

echo "=== 反路：沒有 inbox 目錄 → 必須放行（exit 0）==="
check 0 "沒有 inbox 目錄時不可以擋住 session 結束"

echo "=== 反路：inbox 存在但空的 → 必須放行 ==="
mkdir -p "$BOX"
check 0 "空 inbox 不可以擋"

echo "=== 正路：有一則訊息 → 必須擋（exit 2）並把內容送到 stderr ==="
printf 'D1 = 150，照這個做。\n' > "$BOX/decision.md"
check 2 "有訊息時要擋住並遞送"
if grep -q 'D1 = 150' /tmp/inbox-err.txt; then
  echo "  OK   訊息內容有出現在 stderr"; pass=$((pass+1))
else
  echo "  BAD  stderr 沒有訊息內容"; fail=$((fail+1)); fi

echo "=== 迴圈保護：同一則不可以送第二次 ==="
check 0 "投遞過的訊息必須已搬進 .done，第二次要放行"
n=$(ls "$BOX/.done" 2>/dev/null | wc -l | tr -d ' ')
if [ "$n" = "1" ]; then echo "  OK   .done 有 1 則存證"; pass=$((pass+1))
else echo "  BAD  .done 有 $n 則"; fail=$((fail+1)); fi

echo "=== 多則訊息一次遞送 ==="
printf 'A\n' > "$BOX/a.md"; printf 'B\n' > "$BOX/b.txt"
check 2 "兩則一起擋"
if grep -q 'a.md' /tmp/inbox-err.txt && grep -q 'b.txt' /tmp/inbox-err.txt; then
  echo "  OK   兩則都出現在 stderr"; pass=$((pass+1))
else echo "  BAD  有訊息漏送"; fail=$((fail+1)); fi
check 0 "兩則送完之後 inbox 空了，要放行"

echo "=== 邊界：沒有 session_id → 放行，不可以炸 ==="
if printf '{}' | bash "$H" >/dev/null 2>&1; then echo "  OK   exit=0"; pass=$((pass+1))
else echo "  BAD  沒有 session_id 時不應該擋"; fail=$((fail+1)); fi

rm -rf "$HOME/.claude/jobs/${SID:0:8}" /tmp/inbox-err.txt
echo
echo "通過 $pass / 失敗 $fail"
[ "$fail" = 0 ]
