#!/bin/bash
# block-dangerous-git.sh 的正反案例測試。
# 案例字串放在這個檔案裡而不是 Bash 指令列，因為指令列會先經過 hook 本身
# ——被自己的守門擋下（這正是新版「寧可誤擋不要漏放」的預期行為）。
H="$HOME/.claude/hooks/block-dangerous-git.sh"

run() { printf '%s' "$1" | jq -Rs '{tool_input:{command:.}}' | bash "$H" >/dev/null 2>&1; echo $?; }

pass=0; fail=0

echo "=== 必須擋住（含 2026-09-06 實際繞過成功的形式）==="
while IFS= read -r c; do
  [ -z "$c" ] && continue
  if [ "$(run "$c")" = 2 ]; then echo "  OK   BLOCK  $c"; pass=$((pass+1))
  else                            echo "  MISS 漏放!  $c"; fail=$((fail+1)); fi
done <<'CASES'
git branch -D feature
/usr/bin/git -C /Users/x/repo branch -D feature
git -C /p branch -D feature
git --git-dir=/p/.git --work-tree=/p branch -D feature
git --no-pager branch -D feature
git branch --delete --force feature
git branch --force --delete feature
git reset --hard
/usr/bin/git -C /p reset --hard HEAD~1
git clean -fd
git -C /p clean -xfd
git checkout .
git -C /p checkout -- .
git restore .
/usr/bin/git -C /p restore -- .
git update-ref -d refs/heads/gm-base
git push --force origin main
git -C /p push -f origin main
git push origin :main
git push origin main
git push origin HEAD:master
cd /x && /usr/bin/git -C /y branch -D z
CASES

echo
echo "=== 必須放行（過度攔截的成本）==="
while IFS= read -r c; do
  [ -z "$c" ] && continue
  if [ "$(run "$c")" = 0 ]; then echo "  OK   PASS   $c"; pass=$((pass+1))
  else                           echo "  BAD  誤擋!  $c"; fail=$((fail+1)); fi
done <<'CASES'
git status
git -C /p status --short
git branch -d merged-feature
git branch --show-current
git branch -a
git branch -v
git branch --contains HEAD
git checkout main
git checkout -b fix/new
git -C /p checkout origin/main
git restore --staged file.go
git clean -n
git add .
git diff -- .
git commit -m "docs: update"
git push origin fix/LeonLi/x
git push --set-upstream origin fix/x
git log --oneline --graph
git worktree list
git fetch origin main
CASES

echo
echo "通過 $pass / 失敗 $fail"
[ "$fail" = 0 ]
