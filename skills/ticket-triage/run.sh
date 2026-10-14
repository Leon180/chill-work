#!/usr/bin/env bash
# 排程進入點：抓 GitHub inbox → 機械類直接列表、需查程式碼的才跑 agent → 產本機報告。
# 唯讀是結構性保證：報告由 shell 重導向寫入，agent 沒有 Write/Edit 權限。
#
# 設定來源（先環境變數，否則讀 ~/.config/chill-work/ticket-triage.yaml，需 python3 + PyYAML）：
#   TRIAGE_REPO_ROOT   ← repo.root     目標 repo 的本機 checkout（必填）
#   TRIAGE_GH_USER     ← gh.account    要切換的 gh 帳號（選填）
#   TRIAGE_REPOS       ← triage.repos  只處理這些 owner/repo（空白分隔，選填；空 = 全部）
#   TRIAGE_OUT_DIR     ← triage.out_dir 報告目錄（預設 ~/reports/ticket-triage）
#   TRIAGE_MODEL / TRIAGE_EFFORT / TRIAGE_AGENT_MAX
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CONFIG="${TRIAGE_CONFIG:-$HOME/.config/chill-work/ticket-triage.yaml}"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$PATH"

# 讀 YAML 的單一 dotted key；檔案不存在回空字串，解析失敗則明確報錯。
cfg() {
  [[ -r "$CONFIG" ]] || return 0
  python3 - "$CONFIG" "$1" <<'PY'
import sys
try:
    import yaml
except ImportError:
    sys.stderr.write("[ticket-triage] PyYAML 未安裝：改用環境變數設定，或 pip install pyyaml\n")
    sys.exit(3)
with open(sys.argv[1], encoding="utf-8") as fh:
    node = yaml.safe_load(fh) or {}
for part in sys.argv[2].split("."):
    node = node.get(part) if isinstance(node, dict) else None
    if node is None:
        sys.exit(0)
print(" ".join(map(str, node)) if isinstance(node, list) else node)
PY
}

REPO="${TRIAGE_REPO_ROOT:-$(cfg repo.root)}"
REPO="${REPO/#\~/$HOME}"
OUT="${TRIAGE_OUT_DIR:-$(cfg triage.out_dir)}"
OUT="${OUT:-$HOME/reports/ticket-triage}"
OUT="${OUT/#\~/$HOME}"
export TRIAGE_GH_USER="${TRIAGE_GH_USER:-$(cfg gh.account)}"
export TRIAGE_REPOS="${TRIAGE_REPOS:-$(cfg triage.repos)}"
STATE_DIR="${XDG_STATE_HOME:-$HOME/.local/state}/chill-work/ticket-triage"
export TRIAGE_SEEN_FILE="${TRIAGE_SEEN_FILE:-$STATE_DIR/reviewed.json}"

STAMP="$(date +%Y-%m-%d-%H%M)"
MODEL="${TRIAGE_MODEL:-claude-sonnet-5}"
EFFORT="${TRIAGE_EFFORT:-medium}"
AGENT_MAX="${TRIAGE_AGENT_MAX:-8}"        # 一次最多丟幾項給 agent

if [[ -z "$REPO" || ! -d "$REPO" ]]; then
  echo "[ticket-triage] repo 路徑未設定或不存在：'${REPO}'（設 TRIAGE_REPO_ROOT 或 config 的 repo.root）" >&2
  exit 78
fi
for bin in gh jq claude; do
  command -v "$bin" >/dev/null || { echo "[ticket-triage] 缺少 $bin" >&2; exit 78; }
done
mkdir -p "$OUT" "$STATE_DIR"

INBOX="$OUT/$STAMP-inbox.json"
if ! "$DIR/fetch_github_inbox.sh" > "$INBOX" 2> "$OUT/$STAMP-fetch.log"; then
  echo "[ticket-triage] fetch 失敗，見 $OUT/$STAMP-fetch.log" >&2; exit 1
fi
COUNT="$(jq 'length' "$INBOX")"
if [[ "$COUNT" -eq 0 ]]; then
  echo "[ticket-triage] $(date +%F) inbox 乾淨，不產報告"; rm -f "$INBOX"; exit 0
fi

# ── 分流：需要查程式碼的 vs 只需機械動作的 ──────────────────────
NEEDS_DIVE='["CI 紅","有衝突","有未回覆的 review 意見","有人在等我回","未動工","值得 review"]'
DIVE="$OUT/$STAMP-dive.json"
jq --argjson b "$NEEDS_DIVE" --argjson n "$AGENT_MAX" \
   '[.[] | select(.bucket as $x | $b | index($x))] | .[0:$n]' "$INBOX" > "$DIVE"
DIVE_N="$(jq 'length' "$DIVE")"
DIVE_ALL="$(jq --argjson b "$NEEDS_DIVE" '[.[] | select(.bucket as $x | $b | index($x))] | length' "$INBOX")"
DEFERRED=$(( DIVE_ALL - DIVE_N ))

REPORT="$OUT/$STAMP-report.md"
{
  echo "# Ticket Triage — $(date +%F)"
  echo
  echo "掃到 **$COUNT** 項待辦，其中 **$DIVE_N** 項由 agent 排查，其餘為機械動作。"
  if [[ "$DEFERRED" -gt 0 ]]; then
    echo
    echo "> ⚠️ 另有 **$DEFERRED** 項符合排查條件但超過單次上限（${AGENT_MAX}），本輪未處理，下一輪會再進榜。"
    jq -r --argjson b "$NEEDS_DIVE" --argjson n "$AGENT_MAX" \
      "[.[] | select(.bucket as \$x | \$b | index(\$x))] | .[\$n:] | .[] | \"> · \(.repo | split(\"/\") | .[1])#\(.number) \(.bucket)\"" "$INBOX"
  fi
  echo
  echo "## 只需機械動作（未經 agent，成本為零）"
  echo
  echo "| 桶 | 項目 | 下一步 |"
  echo "|---|---|---|"
  jq -r --argjson b "$NEEDS_DIVE" '
    .[] | select(.bucket as $x | ($b | index($x)) | not)
    | "| \(.bucket) | [\(.repo | split("/") | .[1])#\(.number)](\(.url)) \(.title[0:44]) | \(.next) |"' "$INBOX"
  echo
} > "$REPORT"

if [[ "$DIVE_N" -gt 0 ]]; then
  echo "## Agent 排查（$MODEL / effort ${EFFORT}）" >> "$REPORT"
  echo >> "$REPORT"
  claude -p "使用 ticket-triage skill。待排查清單在 ${DIVE}（$DIVE_N 項，已排序）。
逐項依 skill 流程排查，輸出 Markdown 到 stdout。全程唯讀。
repo 在 ${REPO}；prod tag 用最新的 v* tag 並在開頭註明用了哪個 ref。" \
    --model "$MODEL" --effort "$EFFORT" --add-dir "$REPO" \
    --allowedTools "Read" "Grep" "Glob" "Bash(rg *)" "Bash(jq *)" \
                   "Bash(git log *)" "Bash(git show *)" "Bash(git diff *)" \
                   "Bash(git blame *)" "Bash(git grep *)" "Bash(git tag *)" \
                   "Bash(gh pr view *)" "Bash(gh pr diff *)" "Bash(gh pr checks *)" \
                   "Bash(gh issue view *)" "Bash(gh run view *)" "Bash(gh search *)" \
    --disallowedTools "Write" "Edit" "NotebookEdit" \
    >> "$REPORT" 2> "$OUT/$STAMP-agent.log" || {
      echo "[ticket-triage] agent 失敗，見 $OUT/$STAMP-agent.log" >&2; exit 1; }
fi

# 記錄本輪已審過的 PR（repo#num → head_sha），避免同一個 commit 下一輪再審一次
SEEN="$TRIAGE_SEEN_FILE"
[[ -r "$SEEN" ]] || echo '{}' > "$SEEN"
if ! jq -s '.[0] + (.[1] | map(select(.bucket == "值得 review"))
                    | map({key: "\(.repo)#\(.number)", value: .head_sha}) | from_entries)' \
     "$SEEN" "$DIVE" > "$SEEN.tmp"; then
  rm -f "$SEEN.tmp"
  echo "[ticket-triage] 更新 $SEEN 失敗；下一輪可能重審同一 commit" >&2; exit 1
fi
mv "$SEEN.tmp" "$SEEN"

if command -v osascript >/dev/null; then
  osascript -e "display notification \"$COUNT 項待辦（$DIVE_N 項已排查）\" with title \"Ticket Triage\"" \
    || echo "[ticket-triage] 系統通知送出失敗（不影響報告）" >&2
fi
echo "[ticket-triage] $REPORT"
