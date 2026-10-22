#!/bin/bash
# block-cd.sh 的正反案例。案例字串放檔案不放指令列——指令列會先經過 hook 自己。
# Test the repository copy by default. The installed hook is a separate local
# artifact and does not exist on a fresh CI runner; GUARD_UNDER_TEST still lets
# an installer test an explicit deployed copy.
H="${GUARD_UNDER_TEST:-$(dirname "$0")/block-cd.sh}"
run() { printf '%s' "$1" | jq -Rs '{tool_input:{command:.}}' | bash "$H" >/dev/null 2>&1; echo $?; }
pass=0; fail=0

echo "=== 必須擋（本 session 實際踩過的形狀都在裡面）==="
while IFS= read -r c; do
  [ -z "$c" ] && continue
  if [ "$(run "$c")" = 2 ]; then echo "  OK   BLOCK  $c"; pass=$((pass+1))
  else                            echo "  MISS 漏放!  $c"; fail=$((fail+1)); fi
done <<'CASES'
cd /Users/me/lab && ls
cd /tmp; python3 script.py
ls && cd /tmp
foo || cd /tmp
(cd /tmp && make test)
  cd /tmp
cd ~/lab/experiments && cat SPEC.md
gh pr list | head && cd /x
CASES

echo
echo "=== 必須放行（過度攔截的成本）==="
while IFS= read -r c; do
  [ -z "$c" ] && continue
  if [ "$(run "$c")" = 0 ]; then echo "  OK   PASS   $c"; pass=$((pass+1))
  else                           echo "  BAD  誤擋!  $c"; fail=$((fail+1)); fi
done <<'CASES'
env -C /Users/me/lab ls
/usr/bin/git -C /Users/me/repo status
ls -la /tmp
python3 /Users/me/tool.py
grep -rn "cdrom" /etc
echo "abcd efg"
gh pr checks 7137
find . -name '*.cd'
make lint
awk '{print $1}' file.txt
CASES

echo
echo "通過 $pass / 失敗 $fail"
[ "$fail" = 0 ]
