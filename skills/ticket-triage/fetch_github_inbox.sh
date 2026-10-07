#!/usr/bin/env bash
# 抓「GitHub 上正在等我的事」：等我 review 的 PR、我開的 open PR、指派給我的 issue。
# 全走 gh CLI（零 token 成本），分桶在 shell 裡算完，agent 只拿結論去查程式碼。
#
# 為什麼不看 tracker：tracker 的單噪音太高，且需要動程式碼的部分通常已收斂成
# GitHub issue（標題帶 tracker 單號）。從 GitHub 接手＝已經是工程師視角。
#
# 環境變數：
#   TRIAGE_GH_USER          切換到這個 gh 帳號（選填；切換失敗即中止）
#   TRIAGE_REPOS            只保留這些 owner/repo（空白分隔；空 = 全部）
#   TRIAGE_SEEN_FILE        已審過的 PR head sha 紀錄（預設 $XDG_STATE_HOME/chill-work/ticket-triage/reviewed.json）
#   TRIAGE_GENERATED_REGEX  視為「產生檔」的路徑 regex（jq/Oniguruma 語法）
#   TRIAGE_STALE_DAYS / TRIAGE_INCLUDE_STALE / TRIAGE_LIMIT / TRIAGE_REVIEW_MIN_LINES
set -euo pipefail

STALE_DAYS="${TRIAGE_STALE_DAYS:-21}"      # 超過這天數沒動的視為停滯
INCLUDE_STALE="${TRIAGE_INCLUDE_STALE:-0}" # 1 = 停滯項目也列出
LIMIT="${TRIAGE_LIMIT:-0}"                 # >0 = 只取前 N 筆（已排序）
REPOS_FILTER="${TRIAGE_REPOS:-}"
GEN_RE="${TRIAGE_GENERATED_REGEX:-_gen\\.go$|wire_gen|/mocks?/|_mock\\.go$|\\.pb\\.go$|go\\.sum$|package-lock\\.json$|yarn\\.lock$|pnpm-lock\\.yaml$|baseline\\.txt$|^docs/}"
TEST_RE='_test\.go$|\.test\.|/tests?/|_spec\.'
DATA_RE='\.(json|ya?ml|sql|txt|md|csv)$'

command -v gh >/dev/null || { echo "缺少 gh CLI" >&2; exit 78; }
command -v jq >/dev/null || { echo "缺少 jq" >&2; exit 78; }
if [[ -n "${TRIAGE_GH_USER:-}" ]]; then
  gh auth switch --user "$TRIAGE_GH_USER" >/dev/null \
    || { echo "gh auth switch --user $TRIAGE_GH_USER 失敗" >&2; exit 78; }
fi
ME="$(gh api user -q .login)" || { echo "gh 未登入" >&2; exit 78; }
NOW=$(date +%s)
STALE_TS=$(( NOW - STALE_DAYS * 86400 ))

repo_allowed() {  # $1=owner/repo；TRIAGE_REPOS 為空時全部放行
  [[ -z "$REPOS_FILTER" ]] && return 0
  local r
  for r in $REPOS_FILTER; do [[ "$r" == "$1" ]] && return 0; done
  return 1
}

# ── PR 的完整狀態：一次 GraphQL 拿 mergeStateStatus + 未解決 review thread ──
pr_state() {  # $1=owner/repo $2=number
  local owner="${1%%/*}" repo="${1##*/}" num="$2"
  gh api graphql -f query='
    query($owner:String!,$repo:String!,$num:Int!){
      repository(owner:$owner,name:$repo){ pullRequest(number:$num){
        number title url isDraft mergeStateStatus reviewDecision updatedAt headRefOid
        author{login}
        reviewRequests(first:10){ totalCount }
        commits(last:1){ nodes{ commit{ committedDate
          statusCheckRollup{ state contexts(last:100){ nodes{
            ... on CheckRun{ name conclusion }
            ... on StatusContext{ context state } } } } } } }
        additions deletions changedFiles
        reviews(first:1){ totalCount }
        files(first:100){ nodes{ path additions deletions } }
        reviewThreads(first:50){ nodes{ isResolved isOutdated path
          comments(last:1){ nodes{ author{login} } } } }
      }}}' -F owner="$owner" -F repo="$repo" -F num="$num" 2>>"${TRIAGE_ERR:-/dev/stderr}" \
   | jq -c --arg me "$ME" --arg repo "$1" --arg gen "$GEN_RE" --arg test "$TEST_RE" --arg data "$DATA_RE" '
      .data.repository.pullRequest as $p
      | ($p.commits.nodes[0].commit.statusCheckRollup) as $roll
      | [ (($roll // {}).contexts.nodes // [])[]
          | select((.conclusion == "FAILURE") or (.state == "FAILURE") or (.state == "ERROR"))
          | (.name // .context) ] as $failed
      | [ $p.reviewThreads.nodes[]
          | select(.isResolved == false and .isOutdated == false)
          | select((.comments.nodes[0].author.login // "") != $me) ] as $waiting
      | ($p.files.nodes | map(. + {n: (.additions + .deletions)})) as $files
      | ([ $files[] | select(.path | test($gen)) | .n ] | add // 0) as $gen_lines
      | ([ $files[] | select(.path | test($test)) | .n ] | add // 0) as $test_lines
      | ([ $files[] | select(.path | test($data)) | .n ] | add // 0) as $data_lines
      | ([ $files[]
           | select((.path | test($gen)) or (.path | test($test)) or (.path | test($data)) | not)
           | .n ] | add // 0) as $logic_lines
      | (($p.additions + $p.deletions) | if . == 0 then 1 else . end) as $all_lines
      | {repo: $repo, kind: "pr", number: $p.number, title: $p.title, url: $p.url,
         draft: $p.isDraft, merge_state: ($p.mergeStateStatus // "UNKNOWN"),
         review_decision: ($p.reviewDecision // ""), reviewers: $p.reviewRequests.totalCount,
         review_count: $p.reviews.totalCount, head_sha: $p.headRefOid,
         diff_lines: ($p.additions + $p.deletions), changed_files: $p.changedFiles,
         logic_lines: $logic_lines, generated_lines: $gen_lines,
         test_lines: $test_lines, data_lines: $data_lines,
         generated_ratio: (($gen_lines / $all_lines) * 100 | round),
         top_files: [ $p.files.nodes | sort_by(-(.additions + .deletions))[0:5] | .[].path ],
         failed_checks: $failed, unresolved_threads: ($waiting | length),
         thread_paths: [$waiting[].path] | unique,
         updated: $p.updatedAt}'
}

search_list() {  # $1=prs|issues，其餘為 gh search 參數；輸出 "owner/repo<TAB>number"
  local kind="$1"; shift
  gh search "$kind" "$@" --state=open --limit 50 \
    --json repository,number -q '.[] | "\(.repository.nameWithOwner)\t\(.number)"' \
    || { echo "gh search $kind $* 失敗" >&2; return 1; }
}

tmp="$(mktemp)"; trap 'rm -f "$tmp"' EXIT
: > "$tmp"
failed=0

# ── ① 等我 review（別人被我擋住，最高優先）───────────────────────
list="$(search_list prs --review-requested=@me)"
while IFS=$'\t' read -r repo num; do
  [[ -z "${repo:-}" ]] && continue
  repo_allowed "$repo" || continue
  out="$(pr_state "$repo" "$num")" || out=""
  if [[ -z "$out" ]]; then
    failed=$((failed + 1)); echo "  ⚠ $repo#$num 抓取失敗，已略過（不是「沒問題」）" >&2; continue
  fi
  jq -c '. + {bucket: "等我 review", priority: 1,
    next: "審這支 PR，作者被擋住"}' <<<"$out" >> "$tmp"
done <<<"$list"

# ── ② 我開的 open PR ───────────────────────────────────────────
list="$(search_list prs --author=@me)"
while IFS=$'\t' read -r repo num; do
  [[ -z "${repo:-}" ]] && continue
  repo_allowed "$repo" || continue
  out="$(pr_state "$repo" "$num")" || out=""
  if [[ -z "$out" ]]; then
    failed=$((failed + 1)); echo "  ⚠ $repo#$num 抓取失敗，已略過（不是「沒問題」）" >&2; continue
  fi
  jq -c --argjson stale_ts "$STALE_TS" '
    (.updated | fromdateiso8601) as $upd
    | . + (
        if   (.failed_checks | length) > 0 then {bucket: "CI 紅", priority: 2,
               next: ("修 " + (.failed_checks | join(", ")))}
        elif .merge_state == "DIRTY"       then {bucket: "有衝突", priority: 2,
               next: "解衝突後重推"}
        elif .unresolved_threads > 0       then {bucket: "有未回覆的 review 意見", priority: 3,
               next: ("回覆 " + (.unresolved_threads|tostring) + " 條 thread："
                      + (.thread_paths | join(", ")))}
        elif .review_decision == "APPROVED" and .merge_state == "CLEAN"
                                           then {bucket: "已批准待合", priority: 4,
               next: "可以 merge 了"}
        elif .merge_state == "BEHIND"      then {bucket: "落後 base", priority: 5,
               next: "更新分支"}
        elif (.draft | not) and .review_count == 0
             and .logic_lines >= (env.TRIAGE_REVIEW_MIN_LINES // "20" | tonumber)
                                           then {bucket: "值得 review", priority: 6,
               next: ("尚無任何 review，實質邏輯 " + (.logic_lines|tostring)
                      + " 行（總 " + (.diff_lines|tostring) + "：產生檔 " + (.generated_lines|tostring)
                      + " / 測試 " + (.test_lines|tostring) + " / 資料 " + (.data_lines|tostring) + "）")}
        elif $upd < $stale_ts              then {bucket: "停滯", priority: 9,
               next: "決定續做或關掉"}
        else                                    {bucket: "進行中", priority: 8,
               next: "無阻塞"}
        end)' <<<"$out" >> "$tmp"
done <<<"$list"

# ── ③ 指派給我的 issue：看最後一則留言是不是別人 ────────────────
list="$(search_list issues --assignee=@me)"
while IFS=$'\t' read -r repo num; do
  [[ -z "${repo:-}" ]] && continue
  repo_allowed "$repo" || continue
  if ! issue="$(gh issue view "$num" --repo "$repo" --json number,title,url,comments,updatedAt,labels)"; then
    failed=$((failed + 1)); echo "  ⚠ $repo#$num issue 抓取失敗，已略過（不是「沒問題」）" >&2; continue
  fi
  jq -c --arg me "$ME" --arg repo "$repo" --argjson stale_ts "$STALE_TS" '
      (.comments // []) as $c
      | ($c | map(select(.author.login != $me)) | last) as $other
      | ($c | map(select(.author.login == $me)) | last) as $mine
      | (.updatedAt | fromdateiso8601) as $upd
      | {repo: $repo, kind: "issue", number: .number, title: .title, url: .url,
         labels: [.labels[].name], comment_count: ($c|length), updated: .updatedAt}
      + ( if   ($c | length) == 0 and $upd < $stale_ts
               then {bucket: "未動工（停滯）", priority: 9, next: "決定要不要做"}
          elif ($c | length) == 0
               then {bucket: "未動工", priority: 6, next: "開始調查"}
          elif $other != null and ($mine == null or $other.createdAt > $mine.createdAt)
               then {bucket: "有人在等我回", priority: 3,
                     next: ("回覆 " + $other.author.login)}
          else {bucket: "進行中", priority: 8, next: "無阻塞"} end )' <<<"$issue" >> "$tmp"
done <<<"$list"

# ── 排序、過濾、輸出 ────────────────────────────────────────────
# 已在同一個 head commit 上審過的，不重複審（我們不貼 GitHub review，得自己記）
SEEN="${TRIAGE_SEEN_FILE:-${XDG_STATE_HOME:-$HOME/.local/state}/chill-work/ticket-triage/reviewed.json}"
mkdir -p "$(dirname "$SEEN")"
[[ -r "$SEEN" ]] || echo '{}' > "$SEEN"

jq -s --argjson keep_stale "$INCLUDE_STALE" --argjson limit "$LIMIT" \
      --slurpfile seen "$SEEN" '
  ($seen[0] // {}) as $done
  | map(select($keep_stale == 1 or (.bucket | test("停滯") | not)))
  | map(select(.bucket != "進行中"))
  | map(select(
      (.bucket != "值得 review")
      or ($done["\(.repo)#\(.number)"] != .head_sha)))
  | sort_by(.priority, .updated)
  | if $limit > 0 then .[0:$limit] else . end' "$tmp"

total=$(wc -l < "$tmp" | tr -d ' ')
echo "GitHub inbox：掃描 ${total} 項（PR + issue），抓取失敗 ${failed} 項，停滯門檻 ${STALE_DAYS} 天" >&2
