#!/usr/bin/env bash
# 抓出「指派給我、還開著、且我還沒回覆」的 ClickUp ticket（tracker.kind = clickup 時使用）。
# 純 REST + jq，不依賴 MCP —— 排程/headless 沒有互動式 OAuth 也能跑。
# 輸出：stdout 一份 JSON array；stderr 人類可讀摘要。
#
# 設計約束：ClickUp 限流 100 req/min，而未關閉的指派單可能有數百張。
# 因此(1)先用 date_updated_gt 把範圍收斂 (2)留言查詢限併發 (3)任何 API 失敗一律
# 顯性報錯，絕不當成「沒有留言」——那會把限流誤判成「全部都沒回」。
#
# 環境變數：
#   CLICKUP_TEAM_ID     ← tracker.workspace_id（必填）
#   CLICKUP_TOKEN_FILE  個人 API token 檔（預設 ~/.config/chill-work/clickup_token，chmod 600）
#   TRIAGE_WINDOW_DAYS / TRIAGE_CONCURRENCY / TRIAGE_ZOMBIE_DAYS
set -euo pipefail

TOKEN_FILE="${CLICKUP_TOKEN_FILE:-$HOME/.config/chill-work/clickup_token}"
TEAM_ID="${CLICKUP_TEAM_ID:-}"
WINDOW_DAYS="${TRIAGE_WINDOW_DAYS:-45}"     # 只看這段期間內有更新的單
CONCURRENCY="${TRIAGE_CONCURRENCY:-4}"
ZOMBIE_DAYS="${TRIAGE_ZOMBIE_DAYS:-180}"    # 對方留言比這更久遠的單視為該關單，不列入
API="https://api.clickup.com/api/v2"

for bin in curl jq; do
  command -v "$bin" >/dev/null || { echo "缺少 $bin" >&2; exit 78; }
done
if [[ -z "$TEAM_ID" ]]; then
  echo "缺少 CLICKUP_TEAM_ID（config 的 tracker.workspace_id）" >&2
  exit 78
fi
if [[ ! -r "$TOKEN_FILE" ]]; then
  echo "缺少 ClickUp token：ClickUp → Settings → Apps → Generate (pk_...)，存到 $TOKEN_FILE 並 chmod 600" >&2
  exit 78
fi
TOKEN="$(tr -d '[:space:]' < "$TOKEN_FILE")"
export TOKEN API

# 帶 429 退避的 GET；非 200 一律回傳失敗，不吞。
api() {
  local attempt=0 resp code body
  while :; do
    resp="$(curl -sS -w $'\n%{http_code}' -H "Authorization: $TOKEN" "$@")" || return 1
    code="${resp##*$'\n'}"; body="${resp%$'\n'*}"
    case "$code" in
      200) printf '%s' "$body"; return 0 ;;
      429) attempt=$((attempt+1))
           (( attempt > 4 )) && { echo "限流重試 4 次仍失敗" >&2; return 1; }
           echo "  …限流，等 25s 後重試 ($attempt/4)" >&2; sleep 25 ;;
      *)   echo "HTTP $code: $(head -c 200 <<<"$body")" >&2; return 1 ;;
    esac
  done
}

ME="$(api "$API/user" | jq -r '.user.id')" || { echo "取不到 user（token 無效或網路錯誤）" >&2; exit 78; }
[[ -n "$ME" && "$ME" != "null" ]] || { echo "token 無效，取不到 user id" >&2; exit 78; }

CUTOFF_MS=$(( ($(date +%s) - WINDOW_DAYS * 86400) * 1000 ))
ZOMBIE_MS=$(( ($(date +%s) - ZOMBIE_DAYS * 86400) * 1000 ))

# ── 1. 分頁抓指派給我、未關閉、且近期有更新的單 ───────────────────
tmpd="$(mktemp -d)"; trap 'rm -rf "$tmpd"' EXIT
tasks="$tmpd/tasks.jsonl"; : > "$tasks"
page=0
while :; do
  chunk="$(api -G "$API/team/$TEAM_ID/task" \
      --data-urlencode "assignees[]=$ME" \
      --data-urlencode "include_closed=false" \
      --data-urlencode "subtasks=true" \
      --data-urlencode "date_updated_gt=$CUTOFF_MS" \
      --data-urlencode "page=$page")" || { echo "抓 task 清單失敗（page ${page}）" >&2; exit 1; }
  n="$(jq '.tasks | length' <<<"$chunk")"
  jq -c '.tasks[] | select(.status.type != "done" and .status.type != "closed")' <<<"$chunk" >> "$tasks"
  (( n < 100 )) && break
  page=$((page + 1))
  if (( page > 20 )); then
    echo "  ⚠ 超過 20 頁上限，結果被截斷（清單不完整）" >&2; break
  fi
done
total="$(wc -l < "$tasks" | tr -d ' ')"
echo "指派給我 / 未關閉 / 近 ${WINDOW_DAYS} 天有更新：${total} 張" >&2
(( total == 0 )) && { echo '[]'; exit 0; }

# ── 2. 併發抓留言（每張一個檔，附 HTTP code 供驗證）─────────────────
cdir="$tmpd/comments"; mkdir -p "$cdir"
jq -r '.id' "$tasks" | xargs -P "$CONCURRENCY" -I{} bash --noprofile --norc -c '
  id="$1"; out="$2/$id.json"
  code="$(curl -sS -o "$out" -w "%{http_code}" -H "Authorization: $TOKEN" "$API/task/$id/comment")" || code="000"
  if [[ "$code" == "429" ]]; then
    sleep 25
    code="$(curl -sS -o "$out" -w "%{http_code}" -H "Authorization: $TOKEN" "$API/task/$id/comment")" || code="000"
  fi
  printf "%s" "$code" > "$2/$id.code"
' _ {} "$cdir"

failed=0
zombie=0
: > "$tmpd/rows.jsonl"
while read -r task; do
  id="$(jq -r '.id' <<<"$task")"
  code="000"
  [[ -r "$cdir/$id.code" ]] && code="$(cat "$cdir/$id.code")"
  if [[ "$code" != "200" ]]; then
    failed=$((failed + 1))
    echo "  ⚠ $id 留言抓取失敗 (HTTP $code) — 已略過，未當成零留言" >&2
    continue
  fi

  read -r c_total my_last other_last other_by <<<"$(jq -r --arg me "$ME" '
    (.comments // []) as $c
    | ($c | map(select(.user.id|tostring == $me)) | map(.date|tonumber) | max // 0) as $mine
    | ($c | map(select(.user.id|tostring != $me)) | sort_by(.date|tonumber) | last) as $other
    | [ ($c|length), $mine, (($other.date // 0)|tonumber), ($other.user.username // "-") ] | @tsv
  ' "$cdir/$id.json")"

  reason=""
  if   (( c_total == 0 ));            then reason="從未討論（零留言）"
  elif (( my_last == 0 ));            then reason="從未回覆（${other_by} 已留言）"
  elif (( other_last > my_last ));    then reason="${other_by} 在我最後一則之後又留言"
  fi
  [[ -z "$reason" ]] && continue

  ref=$(( other_last > 0 ? other_last : $(jq -r ".date_created" <<<"$task") ))
  if (( ref < ZOMBIE_MS )); then
    zombie=$((zombie + 1)); continue
  fi

  jq -c --argjson t "$task" --arg reason "$reason" \
        --argjson mine "$my_last" --argjson other "$other_last" --argjson ctotal "$c_total" '
    {id: $t.id, name: $t.name, url: $t.url,
     status: $t.status.status, priority: ($t.priority.priority // "none"),
     creator: $t.creator.username, list: $t.list.name,
     date_created: ($t.date_created|tonumber), date_updated: ($t.date_updated|tonumber),
     comment_count: $ctotal, my_last_comment: $mine, their_last_comment: $other,
     reason: $reason}' <<<'null' >> "$tmpd/rows.jsonl"
done < "$tasks"

# 排序：對方等最久的排前面
jq -s 'sort_by(if .their_last_comment > 0 then .their_last_comment else .date_created end)' "$tmpd/rows.jsonl"

hit="$(wc -l < "$tmpd/rows.jsonl" | tr -d ' ')"
echo "→ 我尚未回覆：${hit} 張（殭屍單略過 ${zombie} 張、留言抓取失敗 ${failed} 張）" >&2
