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

: "${DISPATCH_DIR:=$HERE/dispatch}"   # P2 起內建；設 DISPATCH_DIR 可指向外部安裝
if [ ! -d "$DISPATCH_DIR" ]; then
  echo "找不到 dispatch：$DISPATCH_DIR" >&2; exit 1
fi
# config.json 是本機產物（gitignore，含你的路徑／識別碼）；第一次跑從範本複製一份
[ -f "$DISPATCH_DIR/config.json" ] || cp "$DISPATCH_DIR/config.example.json" "$DISPATCH_DIR/config.json"

# 面板用 PORT，嵌入式終端用 PORT+1，兩個都要空。預設從 8910 起（刻意避開你真實面板的 8787），
# 往上找到連號兩個都空的。設 PANEL_PORT 可自訂。
pick_port() {
  python3 - "$@" <<'PY'
import socket, sys
start = int(sys.argv[1]) if len(sys.argv) > 1 else 8910
def free(p):
    with socket.socket() as s:
        try: s.bind(("127.0.0.1", p)); return True
        except OSError: return False
p = start
while p < start + 200:
    if free(p) and free(p + 1):
        print(p); break
    p += 1
else:
    sys.exit("找不到連號的空 port")
PY
}
PORT="${PANEL_PORT:-$(pick_port 8910)}"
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

echo ""
echo "  ┌─────────────────────────────────────────────┐"
echo "  │  chill-work panel                           │"
echo "  │  → http://127.0.0.1:$PORT/"
echo "  │  （開這個網址，不是 8787——那是你真實面板的 port）  │"
echo "  └─────────────────────────────────────────────┘"
echo "  嵌入式終端用 $((PORT+1))；隔離資料在 $DATA/；DISPATCH_DIR=$DISPATCH_DIR"
echo ""
exec python3 "$PANEL/panel.py"
