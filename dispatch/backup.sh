#!/bin/bash
# 把控制平面與 memory 推到備份 repo。
#
# 為什麼需要這支：2026-09-08 清點發現三個備份 repo **都是手動推的、而且都過期了**
#   orchestrator  遠端 28 檔 / 本機 33（缺 relabel.py、HANDOFF-static.md、clickup_watch/）
#   agent-memory          遠端 126 / 本機 139（13 則沒備份）
#   ~/orchestrator        **完全沒有 remote**
# 而 `~/.claude` 雖然是 git repo，`skills/dispatch` 與 `projects/*/memory` 都**沒被追蹤**。
# 也就是說：整個控制平面與 139 則記憶，只存在這顆磁碟上。
#
# **備份不會自己發生。** 手動推兩次然後停掉，就是這個結果。
#
# 全程用 `git -C` 不用 `cd` —— 這台機器的 gvm 覆寫了 cd（見 RETRACTIONS R13），
# 而且 hook 會擋含 cd 的指令。
set -uo pipefail
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

# 帳號、主機、目標全部從 dispatch 的 config.json `backup.*` 讀（範本見 config.example.json）。
# 2026-10-14 前寫死在這裡，P2 scrub 換成 example-org 後裝到 live 一跑就會推錯地方——
# 所以**沒設就拒跑**，不退回任何預設帳號。
HERE="$(python3 -c 'import os,sys;print(os.path.dirname(os.path.realpath(sys.argv[1])))' "$0")"
_cfg() { python3 - "$HERE" "$1" <<'CFG'
import sys
sys.path.insert(0, sys.argv[1])
import config
key = sys.argv[2]
if key == "targets":   # 一行一個：repo<TAB>src<TAB>label
    for t in config.get("backup.targets", []) or []:
        print("\t".join(str(t.get(k, "")) for k in ("repo", "src", "label")))
else:
    print(config.get(f"backup.{key}", "") or (config.get("repo.gh_account", "") if key == "gh_account" else "") or "")
CFG
}
GH_ACCOUNT="$(_cfg gh_account)"
GIT_HOST="$(_cfg git_host)"; GIT_HOST="${GIT_HOST:-github.com}"
COMMIT_EMAIL="$(_cfg commit_email)"
TARGETS="$(_cfg targets)"
if [ -z "$GH_ACCOUNT" ] || [ -z "$COMMIT_EMAIL" ] || [ -z "$TARGETS" ]; then
  echo "❌ config backup.{gh_account,commit_email,targets} 未設定（或 config.json 讀不到）——拒跑，不猜帳號。" >&2
  exit 2
fi
gh auth switch --user "$GH_ACCOUNT" >/dev/null 2>&1

STAMP="$(date '+%Y-%m-%d %H:%M')"
TMP="$(mktemp -d /tmp/orch-backup.XXXXXX)" || exit 1
trap 'rm -rf "$TMP"' EXIT
rc=0

sync_one() {  # repo 來源目錄 說明
  local repo="$1" src="$2" label="$3" dst n leaked
  dst="$TMP/$repo"
  echo "── $label → $GH_ACCOUNT/$repo ──"
  # ⚠️ 用 SSH 別名 clone，不要用 `gh repo clone`。
  # 這台機器的 git 設了 `url."git@github.com:".insteadOf "https://github.com/"`，
  # 而 `gh repo clone` 會留下 https 的 push URL → 推的時候回
  # 「Repository not found / 請確認存取權」——那個訊息長得像沒權限，實際是走錯協定。
  # 2026-09-08 第一版就這樣失敗兩次（wiki repo 那次也是同一個坑）。
  if ! /usr/bin/git clone -q "ssh://git@$GIT_HOST/$GH_ACCOUNT/$repo.git" "$dst" 2>/dev/null; then
    echo "   ❌ clone 失敗，略過 —— 這不是「沒有變更」，是**沒備份到**"; rc=1; return
  fi
  # --delete：本機刪掉的檔在備份也要消失。備份要反映現況，不是累積。
  # --filter=':- .gitignore'：尊重該 repo 既有的排除決定（config.json / worker-settings.json
  # 是本機產物與真值，前人刻意排除，不要推翻）。
  rsync -a --delete \
        --exclude='.git/' --exclude='__pycache__/' --exclude='*.pyc' \
        --exclude='.claude/' --exclude='.DS_Store' \
        --filter=':- .gitignore' \
        "$src/" "$dst/" 2>/dev/null

  # ⚠️ 機密守門。.gitignore 已經排除一次，這裡再查一次 ——
  # **靠單一機制守機密，那個機制壞掉時沒有人會知道。**
  leaked=$(/usr/bin/git -C "$dst" status --porcelain 2>/dev/null | awk '{print $NF}' \
           | grep -Ei '(^|/)(config\.json|worker-settings\.json|.*token.*|.*secret.*|\.env)$' || true)
  if [ -n "$leaked" ]; then
    echo "   🚨 拒絕推送：可能含機密的檔進了暫存區"
    echo "$leaked" | /usr/bin/sed 's/^/      /'
    rc=1; return
  fi

  n=$(/usr/bin/git -C "$dst" status --porcelain | wc -l | tr -d ' ')
  if [ "$n" = "0" ]; then echo "   ✅ 已是最新，無變更"; return; fi
  if /usr/bin/git -C "$dst" add -A \
     && /usr/bin/git -C "$dst" -c user.name="$GH_ACCOUNT" -c user.email="$COMMIT_EMAIL" \
            commit -q -m "backup: $label @ $STAMP" \
     && /usr/bin/git -C "$dst" push -q origin HEAD; then
    echo "   ✅ 已推 $n 項變更"
  else
    echo "   ❌ 推送失敗"; rc=1
  fi
}

while IFS=$'\t' read -r _repo _src _label; do
  [ -n "$_repo" ] || continue
  sync_one "$_repo" "${_src/#\~/$HOME}" "$_label"
done <<< "$TARGETS"

echo "── ~/orchestrator（v2）──"
if /usr/bin/git -C "$HOME/orchestrator" remote get-url origin >/dev/null 2>&1; then
  if /usr/bin/git -C "$HOME/orchestrator" push -q origin HEAD 2>/dev/null; then
    echo "   ✅ 已推"
  else
    echo "   ❌ 推送失敗"; rc=1
  fi
else
  echo "   ⚠️ 沒有 remote —— v2 只存在本機。建立："
  echo "      gh repo create $GH_ACCOUNT/orchestrator-v2 --private --source=$HOME/orchestrator --push"
  rc=1
fi

echo
if [ $rc -eq 0 ]; then
  echo "全部備份完成。"
else
  echo "⚠️ 有項目沒備份到（見上）——**不要當成完成**。"
fi
exit $rc
