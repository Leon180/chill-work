#!/usr/bin/env bash
# 移除 chill-guards mod，並把 askguard 的 settings hook 加回（包成 test -f … ; exit 0）。冪等。
#
#   bash <chill-work 主 checkout 的絕對路徑>/mods/uninstall.sh
#
# 順序與 install 相反：先加回 settings hook，再移除 mod——askguard 不會出現空窗。
# ctxguard 不加回 settings（它原本就沒進 live settings）；要的話用 settings_hooks.py 手動處理。
set -euo pipefail

MODS="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
ASKGUARD="${ASKGUARD_SCRIPT:-$HOME/orchestrator/askguard.py}"

python3 "$MODS/settings_hooks.py" restore --script "$ASKGUARD"

if claude plugin list 2>/dev/null | grep -q chill-guards; then
  claude plugin uninstall chill-guards@chill-work
else
  echo "· chill-guards 未安裝"
fi
echo "完成。marketplace chill-work 保留（無害）；要一併移除：claude plugin marketplace remove chill-work"
