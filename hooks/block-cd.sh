#!/bin/bash
#
# 擋掉 Bash 指令裡的 `cd`，要求改用 `env -C <dir>` 或絕對路徑。
#
# 2026-09-06。這條規則寫在 worker-contract.md 與 RETRACTIONS.md R13 裡已經兩天，
# 而 orchestrator 自己在同一個 session 內違反了四次以上，每次都要重跑整批指令。
# 提示型規則的遵守率在這件事上是實測失敗的，所以改成閘門。
#
# ── 機制（R13 的完整版，2026-09-06 補齊）──
#
# gvm 用 shell function 覆寫 `cd`；在非互動 shell 裡 GVM_ROOT 是空的，
# 於是 ~/.gvm/scripts/env/cd 印一行錯誤並 return 非零 → `cd X && rest` 短路，
# `rest` 整段不執行。修正前完全靜默，修正後變成一行看起來像 repo 壞掉的錯誤。
#
# **關鍵的那一塊**：Claude Code 在 session 啟動時把 shell 環境快照到
# ~/.claude/shell-snapshots/，之後每次 Bash 呼叫重放快照，**不重讀 ~/.zshrc**。
# 所以修 .zshrc 只對「之後新開的 session」生效；已經在跑的 session 會一直帶著
# 舊快照裡的壞 `cd`，直到它結束。實證：09-04 16:05 的快照 cd 覆寫=1，
# .zshrc 於 09-05 02:35 修好，09-06 建立的兩份快照 cd 覆寫=0。
#
# 這就是為什麼「已經修好了」與「又踩到了」兩句話可以同時為真。
#
# ── 為什麼不是只擋壞掉的那種 ──
#
# 就算 `cd` 能用也不該用：Bash 工具的 shell state 不跨呼叫保留，
# `cd` 的效果只在該次呼叫內存在，而 `env -C` 做同一件事且不會讓後續指令
# 在錯的目錄執行。**沒有一種 cd 的用法是 env -C 做不到的。**
#
# 誤擋的成本是一行訊息，漏放的成本是整批指令白跑而且輸出看起來像真的。

INPUT=$(cat)

# jq 的位置不能靠 PATH。**worker 的 PATH 未必有 homebrew**，而 jq 不在時
# `COMMAND` 會是空字串 → grep 找不到 → exit 0 → **整份守門安靜地變成 no-op**。
# 那正是 RETRACTIONS R26 的病：守門存在但不守，而且不出聲。
JQ=""
for c in jq /opt/homebrew/bin/jq /usr/local/bin/jq /usr/bin/jq; do
  command -v "$c" >/dev/null 2>&1 && { JQ="$c"; break; }
done
if [ -z "$JQ" ]; then
  # 找不到 jq 就**大聲說**。放行是刻意的（擋掉全部工具呼叫代價太大），
  # 但絕不能安靜——安靜的放行與「沒有危險指令」長得一模一樣。
  echo "GUARD DISABLED: jq not found, this call was NOT checked. Fix PATH or install jq." >&2
  exit 0
fi
COMMAND=$(echo "$INPUT" | "$JQ" -r '.tool_input.command // empty')

# 指令位置的 cd：行首、或在 ; && || | & ( 之後。
if echo "$COMMAND" | grep -qE '(^|[;&|(]|&&|\|\|)[[:space:]]*cd[[:space:]]'; then
  cat >&2 <<'MSG'
BLOCKED: 這條指令含有 `cd`。

改用其中一種：
  env -C /path/to/dir <command>      # 單一指令換目錄
  /usr/bin/git -C /path/to/dir ...   # git 專用
  <absolute path>                    # 直接用絕對路徑

原因：gvm 用 shell function 覆寫了 cd，非互動 shell 裡 GVM_ROOT 為空會 return 非零，
`cd X && rest` 於是短路、rest 整段不執行。而且 Claude Code 每次 Bash 呼叫重放
session 啟動時的 shell 快照、不重讀 ~/.zshrc——修過 .zshrc 的機器上，**已在跑的
session 仍然帶著舊的壞 cd**。詳見 ~/lab/RETRACTIONS.md R13。
MSG
  exit 2
fi

exit 0
