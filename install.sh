#!/usr/bin/env bash
# chill-work · 一次性安裝：備好設定、檢查相依，然後你就能 ./demo.sh。
# 刻意**不**動你的 ~/.claude（不自動註冊 hooks／skills）——那是侵入性動作，
# 最後印出「要怎麼接」讓你自己決定。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"

echo "== chill-work 安裝 =="

# 1) python
if ! command -v python3 >/dev/null 2>&1; then
  echo "✗ 找不到 python3（建議 3.12+）" >&2; exit 1
fi
PYV="$(python3 -c 'import sys;print(".".join(map(str,sys.version_info[:2])))')"
echo "✓ python3 $PYV"

# 2) 從範本備好 config.json（本機產物，gitignore；含你的路徑／識別碼）
for d in dispatch orchestrator; do
  ex="$HERE/$d/config.example.json"; cfg="$HERE/$d/config.json"
  if [ -f "$ex" ] && [ ! -f "$cfg" ]; then
    cp "$ex" "$cfg"; echo "✓ 建立 $d/config.json（從範本；請填你自己的值）"
  else
    echo "· $d/config.json 已存在，略過"
  fi
done

# 3) 可執行權限
chmod +x "$HERE/demo.sh" 2>/dev/null || true

# 4) 渲染 orchestrator Stop hook 片段（本機產物，gitignore；指令是各檔的 realpath）。
#    只寫在 repo 裡，不動 ~/.claude/settings.json——要不要接由你決定。
for guard in askguard ctxguard; do
  python3 "$HERE/orchestrator/$guard.py" --print-hook > "$HERE/orchestrator/$guard.hook.json"
  echo "✓ 渲染 orchestrator/$guard.hook.json"
done

echo ""
echo "完成。接下來："
echo "  ./demo.sh                 # 隔離資料、開瀏覽器、面板＋內建 dispatch"
echo "  \$EDITOR dispatch/config.json orchestrator/config.json   # 填你的 repo 路徑／ClickUp 等"
echo ""
echo "選用（要自己決定、install.sh 不自動做）："
echo "  · 把 skills/ 的 skill 接進 Claude Code：ln -s \$PWD/skills/<name> ~/.claude/skills/"
echo "  · 把 hooks/ 的守門 hook 接進 Claude Code settings 的 hooks 區（見 hooks/ 內各檔）"
echo "  · askguard（orchestrator 提問沒附決策 id 就擋）：把 orchestrator/askguard.hook.json 的內容"
echo "    加進 ~/.claude/settings.json 的 hooks.Stop 陣列（見 orchestrator/README.md「askguard」）"
echo "  · ctxguard（orchestrator context 50/60% 提醒、≥70% 擋下要求交接）：同上，用 orchestrator/ctxguard.hook.json"
echo "  · 看真實艦隊：demo.sh 前先 export PANEL_SESSIONS_DIR=~/.claude/sessions 等"
