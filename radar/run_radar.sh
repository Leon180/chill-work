#!/bin/bash
# 排程進入點（launchd 呼叫）。launchd 不繼承 shell 環境，金鑰從 RADAR_ENV_FILE 讀（預設 ~/.config/tech-radar/env，
# 內容一行 `ANTHROPIC_API_KEY=...`，權限須為 600）。缺金鑰時 radar.py 以結束碼 5 失敗，不會退回無篩選模式。
set -euo pipefail

RADAR_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${RADAR_ENV_FILE:-$HOME/.config/tech-radar/env}"
PROPOSALS_DIR="${RADAR_PROPOSALS_DIR:-$HOME/lab/orch-tools/eval/proposals}"

if [[ -f "$ENV_FILE" ]]; then
  perms="$(stat -f '%Lp' "$ENV_FILE")"
  if [[ "$perms" != "600" ]]; then
    echo "$(date -u +%FT%TZ) 拒絕執行：${ENV_FILE} 權限是 ${perms}，須為 600" >&2
    exit 6
  fi
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi

mkdir -p "$RADAR_DIR/out"
echo "$(date -u +%FT%TZ) radar 開始"
status=0
python3 "$RADAR_DIR/radar.py" --llm anthropic --emit-proposals "$PROPOSALS_DIR" || status=$?
echo "$(date -u +%FT%TZ) radar 結束 exit=$status"
exit "$status"
