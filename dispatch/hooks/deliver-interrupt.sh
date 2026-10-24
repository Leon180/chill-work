#!/bin/bash
#
# PostToolUse hook：把 inbox 裡標成 interrupt 的訊息（檔名帶 -int，見 orchestrator/delivery.py）
# 在**下一次工具呼叫之後**遞給 session，不等回合結束（DESIGN-worker-task-model §5.7；Leon 決策 37d70c8b0072）。
#
# ── 為什麼 ──
# deliver-inbox.sh（Stop hook）只在回合結束時遞送：工作中的 session 要做完整輪才看得到 Leon 的回覆。
# 官方 hooks 文件：PostToolUse 的 `additionalContext` 會在下一次模型請求時給 Claude 看（包在 system reminder 裡）。
# 閒置的 session 不會跑工具、這支永遠不會觸發——那由 orchestrator 叫醒（§5.7 第 4 點），不是這支的事。
#
# ── 約束 ──
# - 每一次工具呼叫都會跑：沒有 interrupt 檔就**不叫 jq、不叫 python**，只做一次 glob 就 exit 0。
# - fail-open：任何錯誤都 exit 0、不輸出；訊息還在 inbox，Stop hook 回合結束時照樣遞送，不會遺失。
# - 先 mv 再輸出（原子取走）：同一則不會被這支與 Stop hook 各送一次。mv 失敗的那則留給 Stop hook。
# - 內容只會是一行指標或短訊息；長內容照 deliver-inbox.sh 的規則先放進指標倉（inbox-lib.sh 的 deliver_one）。

INPUT=$(cat)
[[ $INPUT =~ \"session_id\"[[:space:]]*:[[:space:]]*\"([0-9a-fA-F-]{8,64})\" ]] || exit 0
SID="${BASH_REMATCH[1]}"

BOX=""
# 桌面 app 的互動 session 沒有 jobs 目錄：以 kind=interactive 註冊成 orchestrator 時（orchestrators.py register），
# 信箱是 chill-inbox/<前 8 碼>/ 本身（orchestrator/delivery.py inbox_dir 同一條規則）。
for cand in "$HOME/.claude/jobs/$SID/inbox" "$HOME/.claude/jobs/${SID:0:8}/inbox" \
            "${CHILL_INBOX_DIR:-$HOME/.claude/chill-inbox}/${SID:0:8}"; do
  [ -d "$cand" ] && { BOX="$cand"; break; }
done
[ -n "$BOX" ] || exit 0

shopt -s nullglob
FILES=("$BOX"/*-int-*.md)
[ ${#FILES[@]} -gt 0 ] || exit 0

HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}" 2>/dev/null || echo "${BASH_SOURCE[0]}")")" && pwd)" || exit 0
# shellcheck source=inbox-lib.sh
. "$HERE/inbox-lib.sh" 2>/dev/null || exit 0
command -v jq >/dev/null 2>&1 || exit 0

mkdir -p "$BOX/.done" 2>/dev/null || exit 0
CLAIMED=()
for f in "${FILES[@]}"; do
  is_interrupt_name "$(basename "$f")" || continue
  dst="$BOX/.done/$(date -u +%Y%m%dT%H%M%SZ)-$(basename "$f")"
  mv "$f" "$dst" 2>/dev/null && CLAIMED+=("$dst")
done
[ ${#CLAIMED[@]} -gt 0 ] || exit 0

TEXT=$(
  echo "【打斷】你的 inbox 有 ${#CLAIMED[@]} 則標成 interrupt 的新訊息（Leon 或 orchestrator 要你現在看到）："
  for f in "${CLAIMED[@]}"; do
    deliver_one "$f" "${SID:0:8}"
  done
  [ -n "$MAIL_PY" ] && echo "[mail …] 是指標：讀摘要 python3 $MAIL_PY get <id> --tldr；讀完 ack <id>。"
  echo "先處理這些再繼續原本的工作；訊息已標記為已讀。"
)
if ! OUT=$(jq -n --arg ctx "$TEXT" '{hookSpecificOutput: {hookEventName: "PostToolUse", additionalContext: $ctx}}' 2>/dev/null) \
   || [ -z "$OUT" ]; then
  # 輸出不出去 → 放回 inbox，讓 Stop hook 回合結束時遞送（訊息不因這支而遺失）
  for f in "${CLAIMED[@]}"; do
    mv "$f" "$BOX/$(basename "$f" | sed 's/^[0-9]\{8\}T[0-9]\{6\}Z-//')" 2>/dev/null
  done
  exit 0
fi
printf '%s\n' "$OUT"
exit 0
