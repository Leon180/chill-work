#!/bin/bash
#
# Blocks git operations that destroy work or rewrite published history.
#
# 2026-08-25: the bare push pattern was removed. It blocked every push, a
# fast-forward to a private repo included, which is less destructive than
# `git reset --hard` — on this list because it discards uncommitted work
# outright. Adding commits to a remote is recoverable; rewriting or deleting
# what is already there is not, and that stays blocked.
#
# Removing it opened two holes, now closed explicitly:
#   - the short -f flag, which "push --force" never matched
#   - the three ways a push deletes a remote branch
#
# 2026-09-06: every pattern that started with a literal "git " was blind to
# `git -C <path> …` and to an absolute binary path. Measured, not theorised:
# two branches were deleted with `/usr/bin/git -C <path> branch -D <name>`
# and this hook never fired. The gap mattered because worker-contract.md
# actively teaches `/usr/bin/git` and `git -C` (to route around a gvm `cd`
# problem), so every worker following the contract passed straight through
# the whole list. Earlier "the hook blocked me" reports only proved that
# those particular commands happened to match — never coverage.
# Recorded as ~/lab/RETRACTIONS.md R26.
#
# The fix: anchor on the SUBCOMMAND, never on "git". Anything between the
# binary and the subcommand — -C, -c, --git-dir, --no-pager, a directory
# argument — is now irrelevant, because it is no longer part of the match.
#
# This trades precision for recall on purpose. A false positive is loud and
# a human unblocks it in seconds; a false negative is silent and looks
# exactly like "no dangerous command was run". After R26 the tie goes to noise.
#
# Patterns are ERE, matched against the whole command, so a compound command
# containing one is caught. Note this file cannot be edited from Bash while a
# pattern matches its own contents.

INPUT=$(cat)

# jq 的位置不能靠 PATH。**worker 的 PATH 未必有 homebrew**，而 jq 不在時
# `COMMAND` 會是空字串 → grep 找不到 → exit 0 → **整份守門安靜地變成 no-op**。
# 那正是 RETRACTIONS R26 的病：守門存在但不守，而且不出聲。
#
# 2026-10-14 嚴格模式（CHILL_GUARD_STRICT=1，worker 的 settings 用）：worker 無人看守，守門失效時
# **擋**（exit 2）而不是放行。互動 session 維持放行但大聲說——Leon 2026-10-14 的教訓：user 層 hook
# 指向不存在的檔會擋住所有 session，所以 fail-closed 只開在 worker 層（DESIGN-worker-task-model §10.3）。
# CHILL_GUARD_JQ_CANDIDATES 只給測試用（模擬找不到 jq）。
JQ=""
for c in ${CHILL_GUARD_JQ_CANDIDATES:-jq /opt/homebrew/bin/jq /usr/local/bin/jq /usr/bin/jq}; do
  command -v "$c" >/dev/null 2>&1 && { JQ="$c"; break; }
done
if [ -z "$JQ" ]; then
  if [ "${CHILL_GUARD_STRICT:-}" = 1 ]; then
    echo "BLOCKED: git guard cannot run (jq not found) and this session is in strict mode — refusing unchecked Bash. Fix PATH or install jq." >&2
    exit 2
  fi
  # 找不到 jq 就**大聲說**。放行是刻意的（擋掉全部工具呼叫代價太大），
  # 但絕不能安靜——安靜的放行與「沒有危險指令」長得一模一樣。
  echo "GUARD DISABLED: jq not found, this call was NOT checked. Fix PATH or install jq." >&2
  exit 0
fi
COMMAND=$(echo "$INPUT" | "$JQ" -r '.tool_input.command // empty')

DANGEROUS_PATTERNS=(
  # Discards work in the working tree or index.
  "reset +--hard"
  "clean +-[a-zA-Z]*f"
  "checkout +(-- +)?\."
  "restore +(-- +)?\."

  # Deletes a local branch that may hold unpushed commits. Both the short
  # form and the --delete --force spelling, in either order.
  #
  # 2026-09-08: the short form used to be "branch +.*-[a-zA-Z]*D". It blocked a
  # worker five times on a **read-only** batch. The trigger was not a git flag
  # at all — it was the worker's own echo separator `---LSFILES-DOCS---`, whose
  # "-D" (from "DOCS") fed `-[a-zA-Z]*D`. `.*` also let the word "branch" in one
  # command pair up with a `-D` in a *different* command of the same compound
  # line. Because a blocked hook kills the **whole** batch, one stray uppercase
  # D in an echo string took four unrelated read-only commands down with it —
  # which pushes workers back to running everything serially.
  #
  # Two changes, both strictly narrowing:
  #   [^;&|]*  the match may not cross a command separator
  #   ( |$)    the -D must be a standalone flag token, not letters inside a word
  #
  # Verified with the real blocked command plus 5 genuinely dangerous forms,
  # including `echo hi; git branch -D foo` (danger *after* a separator, still
  # blocked) and `/usr/bin/git -C <path> branch -D foo` (the `git -C` form from
  # the 2026-09-06 note above). All 5 still blocked; the false positive released.
  # Lowercase `-d` stays unblocked on purpose: it refuses to delete unmerged work.
  "branch +([^;&|]* )?-[a-zA-Z]*D( |\$)"
  "branch +.*--delete.*--force"
  "branch +.*--force.*--delete"

  # Same destructive power as `branch -D`, one layer down. Named explicitly
  # because it is the documented way people reach for when -D is refused.
  "update-ref +-d"

  # Rewrites history others may have pulled, long and short forms, in any
  # argument position. The leading space in " -f" keeps branch names like
  # fix-flaky from matching.
  "push --force"
  "push .*--force"
  "push -f( |$)"
  "push .* -f( |$)"

  # Deletes a remote branch: --delete, --mirror, or an empty-source refspec
  # such as `push origin :main`.
  "push .*--delete"
  "push .*--mirror"
  "push .* :[a-zA-Z0-9_/.-]+"

  # 2026-09-20: push 放開之後，直接推 main/master 是這個家族裡唯一不可回復、
  # 而且原本沒人守的形式。merge 進 main 屬於外部 harness 的職責，不是 session 的。
  # 一樣錨定 subcommand，不要錨 "git"（R26）。
  "push [^|;&]*(HEAD:)?(main|master)( |$)"
  "push [^|;&]*:(main|master)( |$)"
)

for pattern in "${DANGEROUS_PATTERNS[@]}"; do
  if echo "$COMMAND" | grep -qE "$pattern"; then
    echo "BLOCKED: '$COMMAND' matches dangerous pattern '$pattern'. The user has prevented you from doing this." >&2
    exit 2
  fi
done

exit 0
