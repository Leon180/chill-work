#!/bin/bash
# deliver-inbox.sh 的正反案例。
# 隔離：測的是**本 repo 這份**（不是 ~/.claude/hooks 的 live 那份），HOME 與指標倉都指到暫存目錄。
# （2026-10-14 以前這支測的是 $HOME/.claude/hooks/deliver-inbox.sh、寫進真的 ~/.claude/jobs——測到的是 live，不是 repo。）
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
H="$HERE/deliver-inbox.sh"
# 根目錄 hooks/ 與 dispatch/hooks/（skill 那份，兩份必須相同）都要跑得起來：往上找 orchestrator/
MAIL_PY="$HERE/../orchestrator/orch_mail.py"
[ -f "$MAIL_PY" ] || MAIL_PY="$HERE/../../orchestrator/orch_mail.py"
TMPHOME="$(mktemp -d)"
ERR="$TMPHOME/err.txt"
SID="deadbeef-0000-0000-0000-000000000000"
BOX="$TMPHOME/.claude/jobs/${SID:0:8}/inbox"
STORE="$TMPHOME/.claude/orch-mail"
pass=0; fail=0

run_hook() {  # [ORCH_MAIL_PY 值]
  printf '{"session_id":"%s","hook_event_name":"Stop"}' "$SID" \
    | HOME="$TMPHOME" ORCH_MAIL_DIR="$STORE" ORCH_MAIL_PY="${1-$MAIL_PY}" bash "$H" >/dev/null 2>"$ERR"
}

check() {  # check <期望exit> <說明> [ORCH_MAIL_PY 值]
  local want="$1" desc="$2" got
  run_hook "${3-$MAIL_PY}"
  got=$?
  if [ "$got" = "$want" ]; then echo "  OK   exit=$got  $desc"; pass=$((pass+1))
  else echo "  BAD  exit=$got 期望 $want  $desc"; fail=$((fail+1)); fi
}

ok() {  # ok <條件指令…> -- <說明>
  local desc="${*: -1}"; set -- "${@:1:$#-2}"
  if "$@"; then echo "  OK   $desc"; pass=$((pass+1)); else echo "  BAD  $desc"; fail=$((fail+1)); fi
}

LONG_BODY() {
  printf '# 給 worker 的長指示\n\n## TL;DR\n- 先做 b 再做 c\n\n## 細節\n'
  for i in $(seq 1 60); do printf '第 %s 行說明，內容很長很長。\n' "$i"; done
}

echo "=== 反路：沒有 inbox 目錄 → 必須放行（exit 0）==="
check 0 "沒有 inbox 目錄時不可以擋住 session 結束"

echo "=== 反路：inbox 存在但空的 → 必須放行 ==="
mkdir -p "$BOX"
check 0 "空 inbox 不可以擋"

echo "=== 正路：一行短訊息 → 擋（exit 2）並原樣投遞 ==="
printf 'D1 = 150，照這個做。\n' > "$BOX/decision.md"
check 2 "有訊息時要擋住並遞送"
ok grep -q 'D1 = 150' "$ERR" -- "短訊息原文出現在 stderr"
ok test ! -d "$STORE" -- "短訊息不進指標倉"

echo "=== 迴圈保護：同一則不可以送第二次 ==="
check 0 "投遞過的訊息必須已搬進 .done，第二次要放行"
ok test "$(ls "$BOX/.done" | wc -l | tr -d ' ')" = 1 -- ".done 有 1 則存證"

echo "=== 長訊息 → 存進指標倉，只投遞一行指標 ==="
LONG_BODY > "$BOX/20261014T031247Z-orchestrator.md"
check 2 "長訊息要擋住並遞送"
ok grep -q '^\[mail [0-9a-f]\{16\}\] fyi from orchestrator: 給 worker 的長指示 → ' "$ERR" -- "stderr 有指標行（kind／from／summary 正確）"
ok bash -c "! grep -q '第 30 行說明' '$ERR'" -- "長內文沒有被投遞進 context"
ok test "$(ls "$STORE"/*.md 2>/dev/null | wc -l | tr -d ' ')" = 1 -- "指標倉裡有 1 封"
MID=$(grep -o '\[mail [0-9a-f]\{16\}\]' "$ERR" | head -1 | cut -c7-22)
ok bash -c "ORCH_MAIL_DIR='$STORE' python3 '$MAIL_PY' get '$MID' --tldr | grep -q '先做 b 再做 c'" -- "get --tldr 取得回原文摘要"
ok grep -q 'get <id> --tldr' "$ERR" -- "有一行讀法提示"

echo "=== 決策檔（dec-*）→ kind=decision ==="
LONG_BODY | sed 's/長指示/決策回覆/' > "$BOX/20261014T055012Z-dec-c5fadcab0582-panel.md"
check 2 "決策要擋住並遞送"
ok grep -q '^\[mail [0-9a-f]\{16\}\] decision from panel: ' "$ERR" -- "決策指標 kind=decision、from=panel"

echo "=== 已經是指標行 → 原樣投遞，不再存一次 ==="
printf '[mail 0123456789abcdef] report from c6332309: 已有指標 → /x/0123456789abcdef.md\n' > "$BOX/ptr.md"
before=$(ls "$STORE"/*.md | wc -l | tr -d ' ')
check 2 "指標行要擋住並遞送"
ok grep -q '^\[mail 0123456789abcdef\] report from c6332309' "$ERR" -- "指標行原樣出現"
ok test "$(ls "$STORE"/*.md | wc -l | tr -d ' ')" = "$before" -- "沒有多存一封"

echo "=== 依收件 session 的實例存放（--recipient；2026-10-14 實例隔離）==="
STUB="$TMPHOME/stub_mail.py"
printf '%s\n' 'import sys' "open('$TMPHOME/argv.txt','w').write(' '.join(sys.argv[1:]))" \
  'sys.stdin.read(); print("[mail 1111111111111111] fyi from x: s -> /p")' > "$STUB"
LONG_BODY | sed 's/長指示/收件者實例/' > "$BOX/recip.md"
check 2 "長訊息照常擋住並遞送" "$STUB"
ok grep -q -- "--recipient ${SID:0:8}" "$TMPHOME/argv.txt" -- "put 帶上 --recipient <收件 session>（決定放哪個實例的倉）"

echo "=== fail-open：找不到 orch_mail.py → 退回整份投遞 ==="
LONG_BODY > "$BOX/nomail.md"
check 2 "仍要擋住並遞送" "/nonexistent/orch_mail.py"
ok grep -q '第 30 行說明' "$ERR" -- "長內文整份投遞（沒有遺失）"
ok bash -c "! grep -q 'get <id> --tldr' '$ERR'" -- "沒有指標倉時不印讀法提示"

echo "=== fail-open：指標倉寫不進去 → 退回整份投遞 ==="
LONG_BODY | sed 's/長指示/寫不進去/' > "$BOX/ro.md"
chmod 500 "$STORE"
check 2 "仍要擋住並遞送"
chmod 700 "$STORE"
ok grep -q '寫不進去' "$ERR" -- "內文整份投遞（沒有遺失）"

echo "=== 多則訊息一次遞送 ==="
printf 'A\n' > "$BOX/a.md"; printf 'B\n' > "$BOX/b.txt"
check 2 "兩則一起擋"
ok bash -c "grep -q 'a.md' '$ERR' && grep -q 'b.txt' '$ERR'" -- "兩則都出現在 stderr"
check 0 "兩則送完之後 inbox 空了，要放行"

echo "=== 桌面 app 的 orchestrator：沒有 jobs 目錄，信箱在 chill-inbox/<前 8 碼>/ ==="
DSID="cafef00d-1111-2222-3333-444444444444"
DBOX="$TMPHOME/.claude/chill-inbox/${DSID:0:8}"
run_desk() { printf '{"session_id":"%s","hook_event_name":"Stop"}' "$DSID" \
  | HOME="$TMPHOME" ORCH_MAIL_DIR="$STORE" ORCH_MAIL_PY="$MAIL_PY" bash "$H" >/dev/null 2>"$ERR"; }
run_desk; rc=$?
ok test "$rc" = 0 -- "沒有 chill-inbox 目錄 → 放行"
mkdir -p "$DBOX"; printf 'worker 回報：完成\n' > "$DBOX/20261024T000000Z-report-worker.md"
run_desk; rc=$?
ok test "$rc" = 2 -- "chill-inbox 有信 → 擋住並遞送"
ok grep -q 'worker 回報：完成' "$ERR" -- "內文出現在 stderr"
ok test "$(ls "$DBOX/.done" | wc -l | tr -d ' ')" = 1 -- "搬進 chill-inbox/<id>/.done"
ok test ! -e "$TMPHOME/.claude/jobs/${DSID:0:8}" -- "沒有在 jobs/ 底下建目錄"
run_desk; rc=$?
ok test "$rc" = 0 -- "送過的不再送"

echo "=== 邊界：沒有 session_id → 放行，不可以炸 ==="
ok bash -c "printf '{}' | HOME='$TMPHOME' bash '$H' >/dev/null 2>&1" -- "exit=0"

chmod -R u+w "$TMPHOME" 2>/dev/null
rm -rf "$TMPHOME"
echo
echo "通過 $pass / 失敗 $fail"
[ "$fail" = 0 ]
