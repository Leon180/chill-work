#!/usr/bin/env bash
# chill-work · 一鍵本機 demo
#
# 起一份「隔離」的面板：預設把 notes／decisions／registry／sessions 等都指到
# ./demo-data/，不碰你真實的 ~/.claude 資料，也不會跟你正在跑的面板打架。
# 開瀏覽器給你看。Ctrl-C 結束。
#
# 需求：python3（建議 3.12+）。dispatch 已內建（./dispatch）；設 DISPATCH_DIR 可指向外部安裝。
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
# 多實例（dispatch/instances.py）：實例設定與 work 的登記檔也指到 demo-data，
# 否則保護名單會去讀真的 ~/.claude/orch-instances.json 與 ~/.claude/dispatch-orchestrators。
export ORCH_INSTANCES_FILE="${ORCH_INSTANCES_FILE:-$DATA/orch-instances.json}"
export ORCH_JOBS_DIR="$PANEL_JOBS_DIR"
[ -f "$ORCH_INSTANCES_FILE" ] || printf '{"instances": [{"name": "work", "registry": "%s"}]}\n' \
  "$PANEL_ORCH_REGISTRY" > "$ORCH_INSTANCES_FILE"
# 預設角色組合（吉伊卡娃；素材是使用者自己匯入的，沒匯入就用內建角色）
export PANEL_DEFAULT_PICK_PATH="${PANEL_DEFAULT_PICK_PATH:-$DATA/default-pick.json}"

echo ""
echo "  ┌─────────────────────────────────────────────┐"
echo "  │  chill-work panel                           │"
echo "  │  → http://127.0.0.1:$PORT/"
echo "  │  （開這個網址，不是 8787——那是你真實面板的 port）  │"
echo "  └─────────────────────────────────────────────┘"
echo "  嵌入式終端用 $((PORT+1))；隔離資料在 $DATA/；DISPATCH_DIR=$DISPATCH_DIR"
echo ""
exec python3 "$PANEL/panel.py"
