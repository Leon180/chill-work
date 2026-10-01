#!/usr/bin/env bash
# chill-work · 一鍵本機 demo
#
# 起一份「隔離」的面板：預設把 notes／decisions／registry／sessions 等都指到
# ./demo-data/，不碰你真實的 ~/.claude 資料，也不會跟你正在跑的面板打架。
# 開瀏覽器給你看。Ctrl-C 結束。
#
# 需求：python3（建議 3.12+）、一份已安裝的 orchestrator dispatch skill。
#       dispatch 目前還沒內建進本 repo（P2 才併入），所以用 DISPATCH_DIR 指向它，
#       預設 ~/.claude/skills/dispatch。
#
# 看真實艦隊：把 PANEL_SESSIONS_DIR / PANEL_JOBS_DIR 指回 ~/.claude 後再跑。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
PANEL="$HERE/panel"

: "${DISPATCH_DIR:=$HOME/.claude/skills/dispatch}"
if [ ! -d "$DISPATCH_DIR" ]; then
  echo "找不到 dispatch skill：$DISPATCH_DIR" >&2
  echo "用 DISPATCH_DIR=<path> 指定（P2 會把它內建進本 repo）。" >&2
  exit 1
fi

PORT="${PANEL_PORT:-$(python3 -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1]);s.close()')}"
DATA="$HERE/demo-data"; mkdir -p "$DATA"

export DISPATCH_DIR PANEL_PORT="$PORT"
export PANEL_NOTES_PATH="$DATA/notes.json"
export PANEL_DECISIONS_PATH="$DATA/decisions.json"
export PANEL_ORCH_REGISTRY="$DATA/orchestrators"
export PANEL_JOBS_DIR="${PANEL_JOBS_DIR:-$DATA/jobs}"
export PANEL_SESSIONS_DIR="${PANEL_SESSIONS_DIR:-$DATA/sessions}"
export PANEL_PROJECTS_DIR="${PANEL_PROJECTS_DIR:-$DATA/projects}"
export PANEL_TRACKING_DIR="$DATA/tracking"
mkdir -p "$PANEL_JOBS_DIR" "$PANEL_SESSIONS_DIR" "$PANEL_PROJECTS_DIR"

echo "chill-work panel → http://127.0.0.1:$PORT/"
echo "（隔離資料在 $DATA/；DISPATCH_DIR=$DISPATCH_DIR）"
exec python3 "$PANEL/panel.py"
