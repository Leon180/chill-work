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

INPUT=$(cat)
SID=$(printf '%s' "$INPUT" | jq -r '.session_id // empty')
[ -n "$SID" ] || exit 0

# jobs 目錄用 session id 前 8 碼當 key（實測：agents --json 的 id=f894184f、
# sessionId=f894184f-c510-…）。兩種都試，先精確再前綴。
BOX=""
for cand in "$HOME/.claude/jobs/$SID/inbox" "$HOME/.claude/jobs/${SID:0:8}/inbox"; do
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
    cat "$f"
    echo
  done
  echo "─────────────────────────────────────"
  echo "訊息已標記為已讀。處理完之後若沒有其他事就正常結束回合。"
} >&2

# 先搬再回傳：萬一 exit 2 之後這支 hook 又被叫一次，也不會重送。
for f in "${FILES[@]}"; do
  mv "$f" "$BOX/.done/$(date -u +%Y%m%dT%H%M%SZ)-$(basename "$f")" 2>/dev/null
done

exit 2
