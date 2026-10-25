#!/bin/bash
# orchestrator v2 —— 與 v1（~/.claude/skills/dispatch/dispatch.sh）**並存**，不取代它。
#
# 用法：
#   orch.sh <slug> <name> <prompt-file> --expect <p> [--project <名>] [--add-dir <p>]...
#                                          派發（需 ACTIVE=v2；--expect 必填，K-2）
#   orch.sh --projects [--scan]            登記表／漂移偵測（唯讀，v2 新增）
#   orch.sh --active [v1|v2]               看／切當班者
#   orch.sh --control [--apply]            控制迴路（steer），預設 dry-run
#   orch.sh --requests [--execute <id>]    派工請求佇列（預設 auto_execute=OFF）
#   orch.sh --doctor                       模組解析與共用狀態（v2 新增）
#   orch.sh --inbox | --handoff | --report <id> | --verify <id> | --status
#                                          唯讀，**兩邊都跑得動，這是要拿來比對的**
#   orch.sh --drain                        釋放佇列裡等最久的一筆（需 ACTIVE=v2）
#   orch.sh --respawn <id> [--dry-run] [--force]
#                                          叫回被閒置回收的 worker（四道檢查，見 respawn.py）
#
# ⚠️ 這支腳本從不寫入 ~/.claude/skills/dispatch/。v1 是**正在服役**的控制平面。
set -uo pipefail
# 跑腳本自己所在的那一份：release 裡就是 release、checkout 就是 checkout。
# 以前寫死 ~/orchestrator，release 裡的 orch.sh 實際上跑的是 live 那份。
# 用邏輯路徑（abspath，不解析 symlink），理由同 dispatch.sh：保留呼叫者給的路徑，不改變既有 job 記下的路徑字串。
V2_DIR="${ORCH_V2_DIR:-$(python3 -c 'import os,sys;print(os.path.dirname(os.path.abspath(sys.argv[1])))' "$0")}"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
# 不用 cd：gvm 的 shell function 覆寫過 cd，而且一次 cd 會把整支 script 搬離目錄。
# 一律絕對路徑 + `env -C` / `git -C`。
PY() { python3 "$V2_DIR/_run.py" "$@"; }

EVENTS_PY="$V2_DIR/../eval/events.py"      # 同一個 release 裡的 eval；事件檔位置由它讀設定（paths.eval_events）
V1_DIR="$(python3 -c "import sys;sys.path.insert(0,'$V2_DIR');import config;print(config.V1_LIB)")"
CONTRACT="$V1_DIR/worker-contract.md"
# 私有契約層（gitignore）：與 dispatch.sh 同一份。release 是唯讀的，先找 dispatch 的 config.private_dir()，沒有再找契約旁邊。
LOCAL_CONTRACT="$(python3 -c "import sys;sys.path.insert(0,'$V1_DIR');import config;print(config.private_dir())" 2>/dev/null)/worker-contract.local.md"
[ -f "$LOCAL_CONTRACT" ] || LOCAL_CONTRACT="${CONTRACT%.md}.local.md"
# 渲染位置由 config 決定（release 裡在 ~/.chill-work/shared/orchestrator/；DESIGN-release-deploy R1）。失敗退回舊位置，驗證不過就拒派。
SETTINGS="$(python3 -c "import sys;sys.path.insert(0,'$V2_DIR');import config;print(config.render_worker_settings())" 2>/dev/null)"
[ -n "$SETTINGS" ] && [ -f "$SETTINGS" ] || SETTINGS="$V2_DIR/worker-settings.json"

# settings 壞掉不能派：JSON 無效時 worker 可能整份設定失效，deny 規則
# （rm / curl / git push / 寫 ~/.claude）就不生效了。寧可不派也不要裸奔。
_validate_settings() {
python3 - "$SETTINGS" <<'VALIDATE'
import json, os, sys
d = json.load(open(sys.argv[1]))          # JSON 壞掉在這裡就爆
p = d["permissions"]
# 2026-10-14：打包時被寫死成 /Users/me（同 dispatch.sh）——裝到 live 會拒絕所有派發。用實際家目錄。
home = os.path.expanduser("~")
need = {"Bash(rm:*)", "Bash(curl:*)",
        f"Write({home}/.claude/settings.json)",
        f"Write({home}/.claude/hooks/**)",
        f"Write({home}/.claude/skills/**)",
        f"Write({home}/.chill-work/**)"}        # release 與 shared 設定（DESIGN-release-deploy R5）
missing = need - set(p.get("deny", []))
if missing:
    print("deny 規則缺少:", ", ".join(sorted(missing)), file=sys.stderr)
    sys.exit(1)
if p.get("defaultMode") != "acceptEdits":
    print("defaultMode 不是 acceptEdits:", p.get("defaultMode"), file=sys.stderr)
    sys.exit(1)
# K-2 ②：收工自動 verify 的 Stop hook 不在，派出去的 worker 收工時就沒人驗——拒派。
stops = [h.get("command", "") for g in (d.get("hooks") or {}).get("Stop") or [] for h in g.get("hooks") or []]
if not any("auto_verify.py hook" in c for c in stops):
    print("Stop hook 缺少 auto_verify.py hook（K-2 收工自動 verify）", file=sys.stderr)
    sys.exit(1)
VALIDATE
}

# ACTIVE 守門。唯讀動作不受限（active.py 的 READ_ONLY_ACTIONS）。
_require_active() {
  python3 -c "
import sys; sys.path.insert(0,'$V2_DIR')
import active; sys.exit(0 if active.require(sys.argv[1]) else 1)" "$1"
}

_admit() { python3 -c "
import sys, os; sys.path.insert(0,'$V2_DIR')
import config; sys.path.insert(1, config.V1_LIB)
import capacity, json
# 多實例：有實例設定檔才計實例配額；沒有＝與舊版逐字相同。
try:
    import instances
    who = instances.current() if os.path.exists(instances.config_path()) else None
except ImportError:
    who = None
ok, why, snap = capacity.admit(instance=who)
print(json.dumps({'admit': ok, 'reason': why, **snap}, ensure_ascii=False, indent=2))
sys.exit(0 if ok else 1)" >/tmp/orch-v2-capacity.json 2>&1; }
_reason() { python3 -c "import json;print(json.load(open('/tmp/orch-v2-capacity.json'))['reason'])" 2>/dev/null; }

# --add-dir 路徑守門：目錄必須存在，且不得涵蓋工具自己
# （把 ~/.claude 加進工作區 = worker 取得改 skills / hooks / settings 的能力）。
# ⚠️ v2 額外拒絕 $V2_DIR 自己——理由同上：控制平面不該讓 worker 改得動。
_canon_dir() {
  local d
  d="$(python3 -c "
import os,sys
p=os.path.realpath(os.path.expanduser(sys.argv[1]))
sys.exit(1) if not os.path.isdir(p) else print(p)" "$1")" \
    || { echo "--add-dir 路徑不存在：$1" >&2; return 1; }
  case "$d" in
    "/"|"$HOME"|"$HOME/.claude"|"$HOME/.claude"/*|"$V2_DIR"|"$V2_DIR"/*)
      echo "--add-dir 拒絕：${d}（worker 會取得改動工具本身的能力）" >&2; return 1 ;;
  esac
  printf '%s' "$d"
}

_compose_prompt() {   # prompt_file -> stdout
  [ -f "$CONTRACT" ] || { echo "worker-contract.md 不存在（${CONTRACT}），拒絕派發。" >&2; return 1; }
  cat "$1"; printf '\n\n'; cat "$CONTRACT"
  # 私有設定層（gitignore）：與 dispatch.sh 同一份 worker-contract.local.md。
  if [ -f "$LOCAL_CONTRACT" ]; then printf '\n\n'; cat "$LOCAL_CONTRACT"; fi
}

PERMISSION_MODE_PY='import config, sys
try:
    print(config.permission_mode())
except ValueError as error:
    sys.exit(str(error))'

# 第 1a 期的 task 事件旗標：跟 dispatch.sh 同一個（DISPATCH_TASKS 優先，其次旗標檔 ~/.claude/dispatch-tasks.on）。
_tasks_on() {
  case "${DISPATCH_TASKS:-}" in
    1) echo 1; return ;;
    0) echo 0; return ;;
  esac
  [ -f "$HOME/.claude/dispatch-tasks.on" ] && echo 1 || echo 0
}

_launch() {   # cwd slug name prompt_file [add_dir...]
  local cwd="$1" slug="$2" name="$3" prompt_file="$4"; shift 4
  local args=() d body
  for d in "$@"; do args+=(--add-dir "$d"); done
  body="$(_compose_prompt "$prompt_file")" || return 1
  # 權限模式開關：與 dispatch.sh 同一個 config key／環境變數（config.permission_mode）。值不合法就不派。
  local mode
  mode="$(env -C "$V2_DIR" python3 -c "$PERMISSION_MODE_PY")" || { echo "權限模式設定無效，拒絕派發。" >&2; return 1; }
  # 按角色的 model：與 dispatch.sh 同一個規則（instances.model("worker")），config 用 v2 這份。
  local model
  model="$(env -C "$V2_DIR" python3 -c "import sys;sys.path.insert(1,'$V1_DIR');import instances
try:
    print(instances.model('worker', instances.current()))
except (ValueError, KeyError, instances.InstanceConfigError) as error:
    sys.exit(str(error))")" || { echo "worker model 設定無效，拒絕派發。" >&2; return 1; }
  [ -n "$model" ] && args+=(--model "$model")
  local out sid
  out=$( env -C "$cwd" claude --bg --permission-mode "$mode" --remote-control "$slug" \
      --settings "$SETTINGS" ${args[@]+"${args[@]}"} \
      -w "$slug" -n "$name" "$body" 2>&1 \
    | grep -E "backgrounded" | head -1 )
  echo "$out"
  # 意向書**共用 v1 的那一份**（~/.claude/dispatch-intent.json）。
  # 分家的話兩邊的 --inbox 都會看到對方派的 session 卻沒有 why。
  sid=$(printf '%s' "$out" | awk '{print $3}')
  # attempt id（PLAN-P1 PR-1）：與 dispatch.sh 同一套（v1 lib 的 attempts.py）；fail-open。
  local ij="${INTENT_JSON:-}" tid="" aid=""
  [ -n "$ij" ] || ij='{}'
  if [ -n "$sid" ]; then
    tid=$(python3 -c "import json,sys;print(json.loads(sys.argv[1]).get('task',''))" "$ij" 2>/dev/null)
    aid=$(env -C "$V1_DIR" python3 attempts.py mint --session "$sid" --task "$tid" 2>/dev/null)
  fi
  [ -n "$sid" ] && python3 "$EVENTS_PY" "$sid" dispatch --actor orchestrator --detail "{\"slug\":\"$slug\",\"launcher\":\"orch.sh\",\"attempt\":\"$aid\"}" >/dev/null 2>&1 || true
  if [ -n "$sid" ] && [ -n "${INTENT_JSON:-}" ]; then
    python3 -c "
import json,sys; sys.path.insert(0,'$V2_DIR')
import config; sys.path.insert(1, config.V1_LIB)
import inbox
obj = json.loads(sys.argv[2]); obj['dispatched_by'] = 'v2'
if sys.argv[3]: obj['attempt'] = sys.argv[3]
inbox.record_intent(sys.argv[1], obj)" "$sid" "$INTENT_JSON" "$aid" 2>/dev/null
  fi
  # task.attempt：與 dispatch.sh 相同（旗標開著、intent 帶 task id 才寫；寫不進匯流就 spool）。
  if [ -n "$sid" ] && [ -n "$tid" ] && [ "$(_tasks_on)" = 1 ]; then
    env -C "$V1_DIR" python3 task.py attempt "$tid" --session "$sid" --attempt-id "$aid" --launcher orch.sh --writer orch.sh >/dev/null \
      || echo "⚠️ task.attempt 寫不進去（連 spool 都失敗）：${tid}／${sid}" >&2
  fi
  if [ -n "$sid" ] && [ "${DISPATCH_LABEL:-1}" = "1" ]; then
    python3 -c "
import sys; sys.path.insert(0,'$V2_DIR')
import config; sys.path.insert(1, config.V1_LIB)
import relabel; relabel.label(sys.argv[1])" "$sid" >/dev/null 2>&1
  fi
  # 歸屬（2026-10-15）：寫 jobs/<id>/orch-owner.json＋orch-instance 標記＝派它的 session 的實例（instances.own）。
  # 失敗不擋（worker 已起來），但要看得見。
  if [ -n "$sid" ]; then
    python3 -c "
import sys; sys.path.insert(0,'$V2_DIR')
import config; sys.path.insert(1, config.V1_LIB)
import instances; instances.own(sys.argv[1])" "$sid" >/dev/null \
      || echo "⚠️ 歸屬沒寫成：${sid}（面板會把它列成未歸屬）。補寫：python3 instances.py own ${sid}" >&2
  fi
  python3 -c "
import sys; sys.path.insert(0,'$V2_DIR')
import config; sys.path.insert(1, config.V1_LIB)
import capacity; capacity.protect()" >/dev/null 2>&1
}

# review 任務共用的清單：派 review 時接在個別 prompt 後面。專案專屬段落在私有層（gitignore；release 唯讀，
# 所以先找 config.private_dir()/prompts/，再找程式碼旁邊），存在就接在通用清單後面。
_review_common() {
  local base="$V2_DIR/prompts/review-common.md" priv
  [ -f "$base" ] || { echo "找不到 $base" >&2; return 1; }
  cat "$base"
  priv="$(python3 -c "import sys;sys.path.insert(0,'$V2_DIR');import config;print(config.private_dir())" 2>/dev/null)/prompts/review-common.local.md"
  [ -f "$priv" ] || priv="$V2_DIR/prompts/review-common.local.md"
  if [ -f "$priv" ]; then printf '\n'; cat "$priv"; fi
}

case "${1:-}" in
  --doctor)   PY --doctor; exit 0 ;;
  --projects) shift; python3 "$V2_DIR/projects.py" "$@"; exit $? ;;
  --active)
    if [ -n "${2:-}" ]; then python3 "$V2_DIR/active.py" "$2"; else python3 "$V2_DIR/active.py"; fi
    exit $? ;;
  --control)  shift; python3 "$V2_DIR/control.py" "$@"; exit $? ;;
  --requests) shift; python3 "$V2_DIR/spawn_requests.py" "$@"; exit $? ;;
  --status)   _admit; cat /tmp/orch-v2-capacity.json; exit 0 ;;
  --inbox)    PY --inbox; exit $? ;;
  --sync)     PY --sync; exit $? ;;
  --links)    PY --links; exit $? ;;
  --handoff)  PY --handoff; exit $? ;;
  --review-common) _review_common; exit $? ;;
  --report)   PY --report "${2:?用法: --report <session-id>}"; exit $? ;;
  --verify)   PY --verify "${2:?用法: --verify <session-id>}"; exit $? ;;
  --close)    _require_active --close || exit 4; PY --close "${2:?用法: --close <id> [理由]}" "${3:-}"; _rc=$?; if [ "$_rc" = 0 ]; then python3 "$EVENTS_PY" "${2}" close --actor orchestrator >/dev/null 2>&1 || true; fi; exit "$_rc" ;;
  --reopen)   _require_active --reopen || exit 4; PY --reopen "${2:?用法: --reopen <id>}"; exit $? ;;
  --respawn)  _require_active --respawn || exit 4; shift; python3 "$V2_DIR/respawn.py" "$@"; exit $? ;;
  --drain)
    _require_active --drain || exit 4
    _validate_settings || { echo "worker-settings.json 無效，拒絕派發。" >&2; exit 2; }
    _admit || { echo "仍然滿載：$(_reason)"; exit 1; }
    # K-2 ①：佇列裡沒有 intent.expect 的（本修正之前排進來的）不派，跳過並列出——
    # 不刪它（那是別人的資料），也不讓它卡住後面的。
    NEXT=$(python3 -c "
import sys; sys.path.insert(0,'$V2_DIR')
import config; sys.path.insert(1, config.V1_LIB)
import capacity, json
q = capacity.queued(capacity._current_instance())   # 多實例：只放自己實例排的
ok = [x for x in q if ((x.get('intent') or {}).get('expect'))]
for x in q:
    if x not in ok:
        print('跳過（沒有 --expect，拒絕派發；請用 orch.sh 帶 --expect 重派）：' + str(x.get('slug')), file=sys.stderr)
print(json.dumps(ok[0], ensure_ascii=False) if ok else '')")
    [ -z "$NEXT" ] && { echo "佇列裡沒有可派的（空的，或全部缺 --expect）"; exit 0; }
    INTENT_JSON=$(python3 -c "import json,sys;print(json.dumps(json.loads(sys.argv[1])['intent'], ensure_ascii=False))" "$NEXT")
    export INTENT_JSON
    SLUG=$(python3 -c "import json,sys;print(json.loads(sys.argv[1])['slug'])" "$NEXT")
    NAME=$(python3 -c "import json,sys;print(json.loads(sys.argv[1])['name'])" "$NEXT")
    CWD=$(python3 -c "import json,sys;print(json.loads(sys.argv[1]).get('cwd') or '')" "$NEXT")
    TMP=$(mktemp) || exit 1
    python3 -c "import json,sys;open(sys.argv[2],'w').write(json.loads(sys.argv[1])['prompt'])" "$NEXT" "$TMP"
    DIRS=()
    while IFS= read -r d; do [ -n "$d" ] && DIRS+=("$d"); done < <(
      python3 -c "import json,sys;print('\n'.join(json.loads(sys.argv[1]).get('add_dirs') or []))" "$NEXT")
    _launch "${CWD:-$(python3 -c "import sys;sys.path.insert(0,'$V2_DIR');import config;print(config.REPO)")}" \
            "$SLUG" "$NAME" "$TMP" ${DIRS[@]+"${DIRS[@]}"}
    rm -f "$TMP"
    python3 -c "
import sys; sys.path.insert(0,'$V2_DIR')
import config; sys.path.insert(1, config.V1_LIB)
import capacity; capacity.dequeue(sys.argv[1])" "$SLUG"
    echo "已從佇列釋放：$SLUG"; exit 0 ;;
  --help|-h|"")
    sed -n '2,26p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
esac

# ---------------- 派發 ----------------
_require_active dispatch || exit 4
_validate_settings || { echo "worker-settings.json 無效，拒絕派發。修好再來。" >&2; exit 2; }

SLUG="${1:?用法: orch.sh <slug> <name> <prompt-file> [--project <名>] [--add-dir <p>]...}"
NAME="${2:?缺 name}"
PROMPT_FILE="${3:?缺 prompt-file}"
shift 3
[ -f "$PROMPT_FILE" ] || { echo "prompt 檔不存在：$PROMPT_FILE"; exit 1; }

ADD_DIRS=(); EXPECT=(); AFTER=(); WHY=""; TICKET=""; REQUIRE=""; FORCE=0; PROJECT=""; SUBMIT=0
while [ $# -gt 0 ]; do
  case "$1" in
    --add-dir) D="$(_canon_dir "${2:?--add-dir 缺路徑}")" || exit 1; ADD_DIRS+=("$D"); shift 2 ;;
    --expect)  EXPECT+=("${2:?--expect 缺路徑}"); shift 2 ;;
    --after)   AFTER+=("${2:?--after 缺 session id}"); shift 2 ;;
    --why)     WHY="${2:?--why 缺說明}"; shift 2 ;;
    --ticket)  TICKET="${2:?--ticket 缺單號}"; shift 2 ;;
    --require) REQUIRE="${2:?--require 缺述詞清單（逗號分隔）}"; shift 2 ;;
    # 【v2】--project 取代 --repo。--repo 保留為別名（吃路徑），與 config 的
    # `repo.* → projects[default].*` 別名同一個相容策略。
    --project) PROJECT="${2:?--project 缺專案名}"; shift 2 ;;
    --repo)    PROJECT="${2:?--repo 缺路徑}"; shift 2 ;;
    # 不立即派發，只登記成 spawn request（研究 §④）。
    --submit)  SUBMIT=1; shift ;;
    --force)   FORCE=1; shift ;;
    *) echo "未知參數：$1" >&2; exit 1 ;;
  esac
done

# K-2 ①：沒有 --expect 就拒絕派發（含 --submit 與 --force）。與「settings 驗不過拒派」
# 「契約檔不存在拒派」同一個形狀：寧可不派，也不要派出一支收工時沒有東西可驗的 worker。
# 沒有 expect，verify.py 的 required() 是空集合，worker 可以一條 claim 都不列而 exit 0 以外
# 的結果只剩「沒驗」——那正是 F1（done／34,398 tokens／零 commit）能發生的原因。
_require_expect() {
  [ "$1" -gt 0 ] && return 0
  echo "沒有 --expect，拒絕派發。" >&2
  echo "  至少宣告一個預期產物：--expect <路徑>（worker 收工時必須為它列一條 file_exists，" >&2
  echo "  收工時的自動 verify 會檢查）。研究類任務就宣告報告檔。" >&2
  return 1
}
_require_expect "${#EXPECT[@]}" || exit 2

# 專案解析。**查無此專案就當場失敗，不 fallback 到預設專案**——
# 靜默用錯專案的規則正是 v1 branch_rules 單例造成的那個 bug。
PROJ_JSON=$(python3 -c "
import json,sys; sys.path.insert(0,'$V2_DIR')
import config
try:
    spec = config.project(sys.argv[1] or None)
except config.UnknownProject as exc:
    print(exc, file=sys.stderr); sys.exit(1)
print(json.dumps({'name': spec['name'], 'root': spec['root'],
                  'main_branch': spec.get('main_branch'), 'slug': spec.get('slug'),
                  'gh_account': spec.get('gh_account')}, ensure_ascii=False))
" "$PROJECT") || exit 1
PROJ_NAME=$(python3 -c "import json,sys;print(json.loads(sys.argv[1])['name'])" "$PROJ_JSON")
PROJ_ROOT=$(python3 -c "import json,sys;print(json.loads(sys.argv[1])['root'])" "$PROJ_JSON")
PROJ_BASE=$(python3 -c "import json,sys;print(json.loads(sys.argv[1])['main_branch'])" "$PROJ_JSON")

git -C "$PROJ_ROOT" rev-parse --git-dir >/dev/null 2>&1 \
  || { echo "專案 root 不是 git repo：${PROJ_ROOT}（-w 會開 worktree，需要 git）" >&2; exit 1; }

DEFAULT_PROJ=$(python3 -c "import sys;sys.path.insert(0,'$V2_DIR');import config;print(config.default_project())")
if [ "$PROJ_NAME" != "$DEFAULT_PROJ" ]; then
  # ⚠️ 變數一律用 ${} 包起來。**全形空白（U+3000）在 bash 眼裡是名字的一部分**，
  # `${PROJ_NAME}　cwd` 會被解析成變數 `PROJ_NAME　cwd` → set -u 下 unbound variable。
  # 2026-09-08 實測踩到（這一行本身），而它只在「跨專案派工」這條分支才會執行，
  # 平常測不到。這也是為什麼要用 --submit 把派工參數路徑走過一遍。
  echo "⚠️ 跨專案派工：${PROJ_NAME}　cwd = ${PROJ_ROOT}"
  echo "   它**不會**出現在預設專案的桌面 agent view。要看它："
  echo "     claude agents --cwd ${PROJ_ROOT}　／　claude logs <id>　／　claude attach <id>"
  echo "   orch.sh --inbox 與面板走 'claude agents --all'（不帶 --cwd），兩者都看得到。"
  echo "   這個專案的 base 是 origin/${PROJ_BASE}（登記表），不是 origin/main。"
fi

INTENT_JSON=$(python3 -c "
import json,sys
n=int(sys.argv[1]); m=int(sys.argv[2])
print(json.dumps({'slug':sys.argv[3],'name':sys.argv[4],'why':sys.argv[5],'ticket':sys.argv[6],
                  'project':sys.argv[7],
                  'expect':sys.argv[8:8+n],'after':sys.argv[8+n:8+n+m],
                  'require':[x for x in sys.argv[-1].split(',') if x]}, ensure_ascii=False))
" "${#EXPECT[@]}" "${#AFTER[@]}" "$SLUG" "$NAME" "$WHY" "$TICKET" "$PROJ_NAME" \
  ${EXPECT[@]+"${EXPECT[@]}"} ${AFTER[@]+"${AFTER[@]}"} "$REQUIRE")
export INTENT_JSON

# 派工（或排隊）前先寫 task.created：與 dispatch.sh 同一個旗標、同一個 fail-closed 規則（PLAN-P1 PR-1）。
# 以前 orch.sh 完全不寫 task 事件，它派的 worker 在匯流裡沒有任務、也就沒有 attempt。
if [ "$SUBMIT" != 1 ] && [ "$(_tasks_on)" = 1 ]; then
  TASK_ID=$(env -C "$V1_DIR" python3 task.py create --dedup --intent "$INTENT_JSON" --writer orch.sh) || {
    echo "task.created 寫不進事件匯流，拒絕派發。原因見上一行；DISPATCH_TASKS=0 可暫時退回舊路徑。" >&2
    exit 2
  }
  INTENT_JSON=$(python3 -c "import json,sys;d=json.loads(sys.argv[1]);d['task']=sys.argv[2];print(json.dumps(d,ensure_ascii=False))" \
    "$INTENT_JSON" "$TASK_ID")
  export INTENT_JSON
  echo "任務 ${TASK_ID}"
fi

# 把「必須提出的宣稱」寫進 prompt——worker 不知道要求就交不出來。
REQ_PROMPT="$PROMPT_FILE"
if [ -n "$REQUIRE" ] || [ ${#EXPECT[@]} -gt 0 ]; then
  # BSD 的 mktemp 不接受 X 後面還有後綴。空檔名會讓 worker 只收到契約沒收到任務。
  REQ_PROMPT=$(mktemp /tmp/orch-v2-req.XXXXXX) || { echo "mktemp 失敗，拒絕派發。" >&2; exit 1; }
  cat "$PROMPT_FILE" > "$REQ_PROMPT" || { echo "讀不到 prompt：$PROMPT_FILE" >&2; exit 1; }
  {
    printf '\n\n## 收工前，`CLAIMS.jsonl` 必須包含以下項目（派工方指定）\n\n'
    IFS=','; for k in $REQUIRE; do [ -n "$k" ] && printf -- '- 一條 `%s` 述詞\n' "$k"; done; unset IFS
    for e in ${EXPECT[@]+"${EXPECT[@]}"}; do
      printf -- '- 一條 `file_exists` 指向 `%s`（派工時宣告的預期產物）\n' "$e"
    done
    printf '\n少了任何一項，`orch.sh --verify` 會判定**不通過**——那不是形式，\n'
    printf '是因為「只列會過的項目」與「什麼都沒做」在報告裡長得一模一樣。\n'
  } >> "$REQ_PROMPT"
fi

if [ "$SUBMIT" = 1 ]; then
  python3 -c "
import sys, json; sys.path.insert(0,'$V2_DIR')
import spawn_requests
n=int(sys.argv[1])
path, item = spawn_requests.submit(sys.argv[2], sys.argv[3], sys.argv[4],
    project=sys.argv[5], why=sys.argv[6], ticket=sys.argv[7],
    expect=sys.argv[9:9+n], require=[x for x in sys.argv[8].split(',') if x],
    add_dirs=sys.argv[9+n:])
print('已登記派工請求（未啟動任何 session）：', item['id'])
print('  ', path)
print('  auto_execute =', spawn_requests.auto_execute(), '→ 請求留在目錄裡，不失敗也不刪除')
print('  要執行：orch.sh --requests --execute ' + item['id'])
" "${#EXPECT[@]}" "$SLUG" "$NAME" "$REQ_PROMPT" "$PROJ_NAME" "$WHY" "$TICKET" "$REQUIRE" \
  ${EXPECT[@]+"${EXPECT[@]}"} ${ADD_DIRS[@]+"${ADD_DIRS[@]}"}
  exit $?
fi

if [ "$FORCE" = 1 ]; then
  echo "⚠️ --force：略過入場管制。原因：$(_admit >/dev/null 2>&1; _reason)"
  echo "   評審頻寬的瓶頸沒有因此消失，只是你決定先派。"
  _launch "$PROJ_ROOT" "$SLUG" "$NAME" "$REQ_PROMPT" ${ADD_DIRS[@]+"${ADD_DIRS[@]}"}
elif _admit; then
  echo "入場通過（$(_reason)）"
  _launch "$PROJ_ROOT" "$SLUG" "$NAME" "$REQ_PROMPT" ${ADD_DIRS[@]+"${ADD_DIRS[@]}"}
else
  python3 -c "
import sys; sys.path.insert(0,'$V2_DIR')
import config; sys.path.insert(1, config.V1_LIB)
import capacity
import json
# intent 跟著佇列走：drain 時沒有它，verify 就不知道這支該交什麼（K-2 在排隊路徑上會失效）
capacity.enqueue(sys.argv[1], sys.argv[2], open(sys.argv[3]).read(),
                 cwd=sys.argv[4], add_dirs=sys.argv[6:], intent=json.loads(sys.argv[5]))
" "$SLUG" "$NAME" "$REQ_PROMPT" "$PROJ_ROOT" "$INTENT_JSON" ${ADD_DIRS[@]+"${ADD_DIRS[@]}"}
  echo "已排隊，未派發：$(_reason)"
  echo "  佇列：$(python3 -c "
import sys; sys.path.insert(0,'$V2_DIR')
import config; sys.path.insert(1, config.V1_LIB)
import capacity; print(len(capacity.queued(capacity._current_instance())))") 筆（本實例，與 v1 共用佇列目錄）。收工後跑 orch.sh --drain 釋放。"
fi
