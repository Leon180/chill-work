#!/usr/bin/env bash
# 安裝 chill-guards mod（user scope），然後讓 settings.json 的 askguard／ctxguard command hook 退場。冪等：重跑不會壞。
#
#   bash <chill-work 主 checkout 的絕對路徑>/mods/install.sh
#
# 順序刻意如此：先確認 mod 裝好，才拿掉 settings hook——中間任何一步失敗，askguard 都不會出現空窗。
# marketplace 是這個資料夾本身（相對 source），所以之後改 mods/chill-guards/ 只要 /reload-plugins。
set -euo pipefail

MODS="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
MARKET="chill-work"
PLUGIN="chill-guards"

if [ ! -f "$MODS/$PLUGIN/.claude-plugin/plugin.json" ] || [ ! -f "$MODS/.claude-plugin/marketplace.json" ]; then
  echo "❌ $MODS 底下沒有 $PLUGIN 或 marketplace.json——未變更任何東西。" >&2
  exit 1
fi
case "$MODS" in
  */.claude/worktrees/*)
    echo "❌ $MODS 在 agent worktree 裡；worktree 刪掉後 mod 會靜默消失。請在主 checkout 跑。未變更任何東西。" >&2
    exit 1 ;;
esac
command -v claude >/dev/null || { echo "❌ 找不到 claude CLI" >&2; exit 1; }

if claude plugin marketplace list 2>/dev/null | grep -q "$MARKET"; then
  echo "· marketplace $MARKET 已存在"
else
  claude plugin marketplace add "$MODS"
fi

if claude plugin list 2>/dev/null | grep -q "$PLUGIN"; then
  echo "· $PLUGIN 已安裝"
else
  claude plugin install "$PLUGIN@$MARKET" --scope user
fi

if ! claude plugin list 2>/dev/null | grep -q "$PLUGIN"; then
  echo "❌ $PLUGIN 沒出現在 claude plugin list；settings.json 不動（askguard 照舊由 settings hook 負責）。" >&2
  exit 1
fi

python3 "$MODS/settings_hooks.py" retire
echo "完成。新開的 session 會載入 ${PLUGIN}；已開著的 session 跑 /reload-plugins。"
echo "驗證：claude plugin list | grep ${PLUGIN}；在任一 session 打 /token-audit --days 1"
