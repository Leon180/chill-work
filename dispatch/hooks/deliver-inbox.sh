#!/bin/bash
#
# Stop hook：session 準備結束時，把它 inbox 裡的未讀訊息遞進去並讓它繼續工作。
#
# ── 為什麼需要這個 ──
#
# 2026-09-06 量到：10 支 worker 停滯 12–103 小時，全部是「提問完就結束回合然後閒置」。
# 它們沒有壞、沒有卡權限，只是**沒有人回它們，而它們也沒有辦法被回**——
# orchestrator 拿 `mcp__ccd_session_mgmt__send_message` 送 `--bg` session，
# 兩種 id 格式都回 `Session not found`。所以每一則回覆都要 Leon 手動貼。
#
# 但 orchestrator **寫得了檔案**。這支 hook 就是那條缺的路：
# 檔案進 inbox → session 結束回合時 hook 撈出來 → exit 2 讓它繼續 → 它讀到訊息。
#
# 機制取自 chaitanyagiri/munder-difflin 的 HIVE.md §5（inbox + Stop hook 續跑），
# 但**不依賴它用的 `stop_hook_active`** —— 那個欄位在官方 hooks 文件裡查不到。
# 官方逐字保證的只有這一條：
#   「Exit code 2 | Stop | Yes | Prevents Claude from stopping, continues the conversation」
#
# ── 迴圈保護：靠 inbox 會空，不靠旗標 ──
#
# 每則訊息投遞後立刻搬進 `.done/`。inbox 空了就 exit 0，session 正常結束。
# 所以最多 block N 次（N = 訊息數），**結構上不可能無限**。
# 這比旗標可靠：旗標壞掉會變成無限迴圈，這裡壞掉最多是訊息沒送到。
#
# ⚠️ hook 註冊在 session 啟動時固化（RETRACTIONS R13 補述），
# **只對之後新開的 session 生效**。已經在跑的 session 收不到。
#
# ── 只投遞指標（2026-10-14，orch-mail phase b）──
#
# 投遞的每個字都進 session 的 context、之後每回合重讀。所以：
#   - 本來就是一行、≤ 280 字元的訊息，或已經是 `[mail <id>] …` 指標行 → 原樣投遞；
#   - 其餘 → `orch_mail.py put` 存進指標倉，只投遞一行指標（收件方用 get --tldr／--section 按需讀）。
# fail-open：找不到 orch_mail.py、或 put 失敗 → 退回原本的整份投遞。訊息絕不因為指標倉而遺失。
# 存到哪個實例的倉：依**收件 session**（--recipient；2026-10-14 起一個實例一個倉，hwmon／panel 的長訊息
# 不再全部堆進 work 的倉）。
# orch_mail.py 的位置：ORCH_MAIL_PY → 本檔 realpath 的 ../orchestrator/（chill-work）→ ~/orchestrator/（live）。

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}" 2>/dev/null || echo "${BASH_SOURCE[0]}")")" && pwd)"
MAIL_PY=""
if [ -n "${ORCH_MAIL_PY:-}" ]; then
  CANDS=("$ORCH_MAIL_PY")          # 明確指定就只用它（不存在＝停用指標倉、整份投遞）
else
  CANDS=("$HERE/../orchestrator/orch_mail.py" "$HOME/orchestrator/orch_mail.py")
fi
for cand in "${CANDS[@]}"; do
  [ -f "$cand" ] && { MAIL_PY="$cand"; break; }
done

INLINE_MAX=280

# 一則訊息 → stdout 印出要投遞的文字（指標行或原文）。
deliver_one() {  # file to_id
  local f="$1" to="$2" name kind from summary body pointer
  body=$(cat "$f")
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
    hwmon-*) from=hwmon ;;
    *-orchestrator.md|*-orchestrator.txt) from=orchestrator ;;
    *-panel.md) from=panel ;;
    *) from=inbox ;;
  esac
  summary=$(printf '%s\n' "$body" | grep -m1 -v '^[[:space:]]*$' | sed 's/^[#>*[:space:]-]*//' | cut -c1-100)
  if [ -n "$MAIL_PY" ] && pointer=$(printf '%s' "$body" | python3 "$MAIL_PY" put --kind "$kind" --from "$from" \
       --to "$to" --recipient "$to" --summary "${summary:-$name}" --ref "$name" --no-inline 2>/dev/null) \
       && [ -n "$pointer" ]; then
    printf '%s\n' "$pointer"
  else
    printf '%s\n' "$body"     # fail-open：指標倉不能用就整份投遞
  fi
}

INPUT=$(cat)
SID=$(printf '%s' "$INPUT" | jq -r '.session_id // empty')
[ -n "$SID" ] || exit 0

# jobs 目錄用 session id 前 8 碼當 key（實測：agents --json 的 id=f894184f、
# sessionId=f894184f-c510-…）。兩種都試，先精確再前綴。
BOX=""
# 桌面 app 的互動 session 沒有 jobs 目錄：以 kind=interactive 註冊成 orchestrator 時（orchestrators.py register），
# 信箱是 chill-inbox/<前 8 碼>/ 本身（orchestrator/delivery.py inbox_dir 同一條規則）。
for cand in "$HOME/.claude/jobs/$SID/inbox" "$HOME/.claude/jobs/${SID:0:8}/inbox" \
            "${CHILL_INBOX_DIR:-$HOME/.claude/chill-inbox}/${SID:0:8}"; do
  [ -d "$cand" ] && { BOX="$cand"; break; }
done
[ -n "$BOX" ] || exit 0

shopt -s nullglob
FILES=("$BOX"/*.md "$BOX"/*.txt)
[ ${#FILES[@]} -gt 0 ] || exit 0

mkdir -p "$BOX/.done"
{
  echo "你的 inbox 有 ${#FILES[@]} 則新訊息（來自 orchestrator）。先讀完再決定要不要繼續："
  echo
  for f in "${FILES[@]}"; do
    echo "───────── $(basename "$f") ─────────"
    deliver_one "$f" "${SID:0:8}"
    echo
  done
  echo "─────────────────────────────────────"
  if [ -n "$MAIL_PY" ]; then
    echo "[mail …] 是指標：內容在指標倉。讀摘要 python3 $MAIL_PY get <id> --tldr；讀一段 get <id> --section 標題；讀完 ack <id>。"
  fi
  echo "訊息已標記為已讀。處理完之後若沒有其他事就正常結束回合。"
} >&2

# 先搬再回傳：萬一 exit 2 之後這支 hook 又被叫一次，也不會重送。
for f in "${FILES[@]}"; do
  mv "$f" "$BOX/.done/$(date -u +%Y%m%dT%H%M%SZ)-$(basename "$f")" 2>/dev/null
done

exit 2
