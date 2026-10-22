#!/bin/bash
# deliver-interrupt.sh 用的共用函式（被 source；自己不執行任何事）。
# deliver_one 的規則與 deliver-inbox.sh 相同（一行／≤280 字元或已是 [mail …] 指標 → 原樣；其餘放進指標倉只給指標）。
# deliver-inbox.sh 刻意**不**改成 source 這支：它是 live 的 Stop hook，少一個相依就少一種壞法。
# 兩份的一致性由 hooks/deliver-interrupt.test.sh 的「長訊息走指標倉」案例守。

HERE_LIB="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}" 2>/dev/null || echo "${BASH_SOURCE[0]}")")" && pwd)"
MAIL_PY=""
if [ -n "${ORCH_MAIL_PY:-}" ]; then
  _CANDS=("$ORCH_MAIL_PY")
else
  _CANDS=("$HERE_LIB/../orchestrator/orch_mail.py" "$HOME/orchestrator/orch_mail.py")
fi
for _cand in "${_CANDS[@]}"; do
  [ -f "$_cand" ] && { MAIL_PY="$_cand"; break; }
done

INLINE_MAX=280

# 檔名規則與 orchestrator/delivery.py 的 INT_NAME_RE 相同：…-int[-<n>]-<source>.md
is_interrupt_name() {
  [[ $1 =~ -int(-[0-9]+)?-[a-z]+\.md$ ]]
}

# 一則訊息 → stdout 印出要投遞的文字（指標行或原文）。檔名可能已經加了 .done 的時間前綴。
deliver_one() {  # file to_id
  local f="$1" to="$2" name kind from summary body pointer
  body=$(cat "$f") || return 0
  if [ "$(printf '%s' "$body" | wc -l | tr -d ' ')" -eq 0 ] && [ "${#body}" -le "$INLINE_MAX" ] \
     || printf '%s' "$body" | head -1 | grep -q '^\[mail [0-9a-f]\{16\}\]'; then
    printf '%s\n' "$body"
    return
  fi
  name=$(basename "$f")
  case "$name" in
    *dec-*) kind=decision ;;
    *) kind=fyi ;;
  esac
  case "$name" in
    *-orchestrator.md) from=orchestrator ;;
    *-panel.md) from=panel ;;
    *) from=inbox ;;
  esac
  summary=$(printf '%s\n' "$body" | grep -m1 -v '^[[:space:]]*$' | sed 's/^[#>*[:space:]-]*//' | cut -c1-100)
  if [ -n "$MAIL_PY" ] && pointer=$(printf '%s' "$body" | python3 "$MAIL_PY" put --kind "$kind" --from "$from" \
       --to "$to" --recipient "$to" --summary "${summary:-$name}" --ref "$name" --no-inline 2>/dev/null) \
       && [ -n "$pointer" ]; then
    printf '%s\n' "$pointer"
  else
    printf '%s\n' "$body"
  fi
}
