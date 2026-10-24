#!/bin/bash
# 派發 worker，先過入場管制。
#
# 為什麼包一層：併發度是派發決策，跟「派什麼」是同一個決策，所以歸 orchestrator。
# 另開一個 session 管硬體，等於用增加負載的方式管理負載，而且會有兩個東西決定派發。
#
# 用法：
#   dispatch.sh <slug> <name> <prompt-file> --expect <p> [--add-dir <path>]...
#                                              派發（滿載就排隊；--expect 必填，K-2）
#   dispatch.sh --drain                        釋放佇列裡等最久的一筆
#   dispatch.sh --status                       只看目前容量
#
# prompt 走檔案不走 argv：prompt 動輒數 KB，argv 有長度上限且引號容易爆。
#
# --add-dir 是 per-dispatch 的 capability boundary：worker-settings.json 是全體共用
# 的一份，只描述「能用哪些工具」，描述不了「這個 task 能碰哪些目錄」。2026-09-04
# 兩支 Measurer 停擺就是這個缺口——它們要寫 ~/lab，而 ~/lab 不在 worker 的工作區內，
# acceptEdits 於是退化成權限提示，session 站著等人核可，而 capacity.py 不把 blocked
# 算進 busy_count，從容量看起來像「它不在了」。
set -uo pipefail
# 跑腳本自己所在的那一份：從 release 跑就是 release、從 checkout 跑就是 checkout。
# 以前寫死 ~/.claude/skills/dispatch，release 裡的 dispatch.sh 實際上跑的是 live 那份。
# 用邏輯路徑（pwd，不加 -P）：保留呼叫者給的路徑。--wake 會拿 respawnFlags 裡的 --settings 字串逐字比對，
# 現有 job 記的都是 ~/.claude/skills/dispatch/...；換成實體路徑會讓它們全部比對失敗。要釘版本由呼叫者傳實體路徑（面板就是）。
SKILL_DIR="${CHILL_DISPATCH_DIR:-$(builtin cd "$(dirname "$0")" && pwd)}"
cd "$SKILL_DIR" || exit 1
# 同一個 release（或 checkout）裡的 eval；pwd -P 解開 ~/.claude/skills/dispatch 的連結（邏輯路徑的 .. 會走到 ~/.claude/skills）。
EVENTS_PY="$(pwd -P)/../eval/events.py"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"

CONTRACT="$SKILL_DIR/worker-contract.md"
# 私有契約層（gitignore）：release 是唯讀的，所以先找 config.private_dir()（release 裡＝~/.chill-work/shared/dispatch），
# 沒有再找契約旁邊（checkout）。
LOCAL_CONTRACT="$(python3 -c "import config; print(config.private_dir())" 2>/dev/null)/worker-contract.local.md"
[ -f "$LOCAL_CONTRACT" ] || LOCAL_CONTRACT="${CONTRACT%.md}.local.md"
# 渲染結果的位置由 config 決定（release 裡是 ~/.chill-work/shared/dispatch/，checkout 是程式碼旁邊；DESIGN-release-deploy R1）。
# 渲染失敗 → 退回舊位置；那裡沒有檔（release）就會在下面的驗證被拒派——寧可不派也不要拿舊設定裸奔。
SETTINGS="$(python3 -c "import config; print(config.render_worker_settings())" 2>/dev/null)"
[ -n "$SETTINGS" ] && [ -f "$SETTINGS" ] || SETTINGS="$SKILL_DIR/worker-settings.json"

# settings 壞掉不能派：JSON 無效時 worker 可能整份設定失效，deny 規則
# （rm / curl / git push / 寫 ~/.claude）就不生效了。寧可不派也不要裸奔。
python3 - "$SETTINGS" <<'VALIDATE' || { echo "worker-settings.json 無效，拒絕派發。修好再來。"; exit 2; }
import json, os, sys
d = json.load(open(sys.argv[1]))          # JSON 壞掉在這裡就爆
p = d["permissions"]
# 2026-10-14：打包時這裡被寫死成 /Users/me（同 worker 樣板 e24f348 的問題）——裝到 live 會拒絕所有派發。
# 用實際家目錄組，跟樣板的 {home} 渲染一致。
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
VALIDATE
REPO="$(python3 -c "import config; print(config.get('repo.root',''))")"

# 派到別的 repo。2026-09-07 之前 `_launch` 把 `cd "$REPO"` 寫死成 example-repo，
# 於是要在 example-service / example-portal-api 動工時完全沒有路可走。
# 用 `--repo <path>` 覆寫，且**必須是 git repo**——不是的話當場失敗，
# 因為 `-w <slug>` 會去開 worktree，在非 git 目錄底下會用一個難懂的錯誤失敗。
_set_repo() {
  local p="$1"
  [ -d "$p" ] || { echo "--repo 目錄不存在：$p" >&2; exit 1; }
  /usr/bin/git -C "$p" rev-parse --git-dir >/dev/null 2>&1 \
    || { echo "--repo 不是 git repo：${p}（-w 會開 worktree，需要 git）" >&2; exit 1; }
  # agent view **是依 cwd 分範圍的**（`claude agents --cwd <path>`）。派到別的 repo 的
  # session，在預設那個 repo 的視窗裡**看不到** —— 2026-09-07 實測：950bf3c9 在
  # `--cwd example-repo` 的清單中不存在，只在 `--cwd example-service` 出現。
  # 不講就會變成「派出去然後人間蒸發」。這裡只出聲不阻止：跨 repo 派工本身是對的。
  if [ "$p" != "$REPO" ]; then
    echo "⚠️ 跨 repo 派工：cwd = $p"
    echo "   它**不會**出現在 $REPO 的 agent view。要看它："
    echo "     claude agents --cwd ${p}　／　claude logs <id>　／　claude attach <id>（後兩者不分 cwd）"
    echo "   dispatch --inbox 與面板走 'claude agents --all'（不帶 --cwd），兩者都看得到。"
  fi
  REPO="$p"
}

# 每次派工各自一份（隔離稽核 #8：兩個實例同時派工時，共用的 /tmp/dispatch-capacity.json 會互相蓋掉判定）
CAPACITY_JSON="${TMPDIR:-/tmp}/dispatch-capacity.$$.json"
trap 'rm -f "$CAPACITY_JSON"' EXIT
_admit() { python3 capacity.py >"$CAPACITY_JSON" 2>&1; }
_reason() { python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['reason'])" "$CAPACITY_JSON" 2>/dev/null; }

# --add-dir 的路徑守門：目錄必須存在（打錯字要當場失敗，不要派出去才發現），
# 且不得涵蓋工具自己——把 ~/.claude 加進工作區等於讓 worker 取得改 skills / hooks /
# settings 的能力，worker-settings 的 deny 規則就白寫了。
_canon_dir() {
  local d
  d="$(cd "$1" 2>/dev/null && pwd -P)" || { echo "--add-dir 路徑不存在：$1" >&2; return 1; }
  case "$d" in
    "/"|"$HOME"|"$HOME/.claude"|"$HOME/.claude"/*)
      echo "--add-dir 拒絕：${d}（worker 會取得改動工具本身的能力）" >&2; return 1 ;;
  esac
  printf '%s' "$d"
}

# 通用契約自動附加在每份 prompt 後面。
#
# 為什麼機械化：實測 prompt 層的規則在「遵守規則」與「完成任務」衝突時遵守率歸零
# ——一支 worker 派了 5 支 peer session、一支開了 PR、一支因為我漏寫「每完成一項就寫檔」
# 而在連線中斷時損失 12,792 tokens 零產出。靠 orchestrator 每次記得手寫，本身就是失敗來源。
#
# fail-closed：契約檔不見就拒絕派發。跟 settings 驗證同一個理由——寧可不派也不要裸奔。
_compose_prompt() {   # prompt_file -> stdout
  [ -f "$CONTRACT" ] || { echo "worker-contract.md 不存在，拒絕派發。" >&2; return 1; }
  cat "$1"; printf '\n\n'; cat "$CONTRACT"
  # 私有設定層（gitignore）：專案專屬的寫碼規則等，附在通用契約之後。沒有就不附。
  if [ -f "$LOCAL_CONTRACT" ]; then printf '\n\n'; cat "$LOCAL_CONTRACT"; fi
}

# K-2 ②：收工自動 verify 的 Stop hook 不在 settings 裡，派出去的 worker 收工時就沒人驗——拒派。
# 只在派發路徑（一般派發與 --drain）呼叫，不放頂層 VALIDATE：頂層那段對 --wake／--inbox 也會跑。
_require_verify_hook() {
python3 - "$SETTINGS" <<'HOOKCHECK'
import json, sys
d = json.load(open(sys.argv[1]))
stops = [h.get("command", "") for g in (d.get("hooks") or {}).get("Stop") or [] for h in g.get("hooks") or []]
if not any("auto_verify.py hook" in c for c in stops):
    print("Stop hook 缺少 auto_verify.py hook（K-2 收工自動 verify）", file=sys.stderr)
    sys.exit(1)
HOOKCHECK
}

# 第 1a 期的開關：環境變數 DISPATCH_TASKS（0／1）優先；沒設時看旗標檔 ~/.claude/dispatch-tasks.on（Leon 開關用，rm 即關）。
_tasks_on() {
  if [ -n "${DISPATCH_TASKS:-}" ]; then [ "$DISPATCH_TASKS" = 1 ] && echo 1 || echo 0; return; fi
  [ -e "$HOME/.claude/dispatch-tasks.on" ] && echo 1 || echo 0
}

PERMISSION_MODE_PY='import config, sys
try:
    print(config.permission_mode())
except ValueError as error:
    sys.exit(str(error))'
# 按角色的 model（DESIGN-stage-dag §5.5 第 8 項）：實例的 models.worker → config models.worker；空＝不帶 --model。
# 只用在新派發；resume 不能加旗標（會開複本），而且 bg session 本來就沿用派發時的 --model。
WORKER_MODEL_PY='import instances, sys
try:
    print(instances.model("worker", instances.current()))
except (ValueError, KeyError, instances.InstanceConfigError) as error:
    sys.exit(f"worker model 設定無效：{error}")'

# LAUNCH_CWD 有值時（--wake 分岔後的改派）：在**既有** worktree 裡起，不帶 -w（-w 會另開新 worktree）。
# 其餘旗標與一般派發完全相同——改派的意義就是讓它跟一般派發同一套 settings／權限模式。
_launch() {   # slug name prompt_file [add_dir...]
  local slug="$1" name="$2" prompt_file="$3"; shift 3
  local args=() d body where="$REPO" wt=(-w "$slug")
  for d in "$@"; do args+=(--add-dir "$d"); done
  if [ -n "${LAUNCH_CWD:-}" ]; then where="$LAUNCH_CWD"; wt=(); fi
  body="$(_compose_prompt "$prompt_file")" || return 1
  # 權限模式開關（config.permission_mode：預設 auto，CHILL_PERMISSION_MODE 可覆寫）。值不合法就不派。
  local mode
  mode="$(python3 -c "$PERMISSION_MODE_PY")" || { echo "權限模式設定無效，拒絕派發。" >&2; return 1; }
  local model
  model="$(python3 -c "$WORKER_MODEL_PY")" || { echo "worker model 設定無效，拒絕派發。" >&2; return 1; }
  [ -n "$model" ] && args+=(--model "$model")
  local out sid
  out=$( ( cd "$where" && claude --bg --permission-mode "$mode" --remote-control "$slug" \
      --settings "$SETTINGS" ${args[@]+"${args[@]}"} \
      ${wt[@]+"${wt[@]}"} -n "$name" "$body" ) 2>&1 \
    | grep -E "backgrounded" | head -1 )
  echo "$out"
  # 派工當下就記下「為什麼派／預期產出什麼／接續誰」。
  # 這是 agent view 結構上不可能有的資料，也是驗「done 是不是真的完成」的唯一依據。
  # 用參數而不是事後補記：orchestrator「記得手寫」今天已經失敗過一次。
  sid=$(printf '%s' "$out" | awk '{print $3}')
  # attempt id（PLAN-P1 PR-1）：同一個任務的第幾次嘗試，串起 eval 事件、意向書、task.attempt、verify 記錄。
  # fail-open：產不出來就是空字串，下面照舊寫、只是少這個欄位。
  local ij="${INTENT_JSON:-}" tid="" aid=""
  [ -n "$ij" ] || ij='{}'
  if [ -n "$sid" ]; then
    tid=$(python3 -c "import json,sys;print(json.loads(sys.argv[1]).get('task',''))" "$ij" 2>/dev/null)
    aid=$(python3 "$SKILL_DIR/attempts.py" mint --session "$sid" --task "$tid" 2>/dev/null)
  fi
  # ADR 0022 步驟②：派工當下記一筆 dispatch 事件（success_rate 分母、latency 起點）。非致命。
  [ -n "$sid" ] && python3 "$EVENTS_PY" "$sid" dispatch \
    --actor orchestrator --detail "{\"slug\":\"$slug\",\"launcher\":\"dispatch.sh\",\"attempt\":\"$aid\"}" >/dev/null 2>&1 || true
  if [ -n "$sid" ] && [ -n "${INTENT_JSON:-}" ]; then
    python3 -c "
import json,sys
sys.path.insert(0,'$SKILL_DIR'); import inbox
obj = json.loads(sys.argv[2])
if sys.argv[3]: obj['attempt'] = sys.argv[3]
inbox.record_intent(sys.argv[1], obj)" "$sid" "$INTENT_JSON" "$aid" 2>/dev/null
  fi
  # 第 1a 期（DESIGN-worker-task-model §14；DISPATCH_TASKS=1 才開）：派出後記 task.attempt{session, attempt_id}。
  # session 已經起來了，寫不進匯流就進 spool（task.py 自己處理），這裡只在連 spool 都失敗時出聲。
  if [ -n "$sid" ] && [ -n "$tid" ] && [ "$(_tasks_on)" = 1 ]; then
    python3 "$SKILL_DIR/task.py" attempt "$tid" --session "$sid" --attempt-id "$aid" --launcher dispatch.sh >/dev/null \
      || echo "⚠️ task.attempt 寫不進去（連 spool 都失敗）：${tid}／${sid}。補記：python3 ${SKILL_DIR}/task.py attempt ${tid} --session ${sid} --attempt-id ${aid}" >&2
  fi
  # 把 8 碼 id 放進標題最前面。orchestrator 在對話裡用 id 稱呼 session，
  # 而 agent view 顯示的是名字 —— 不放進去，人就得手動對照兩份清單。
  # PR 編號這裡不查（剛派出去必然還沒有），由 `--relabel` 之後補。
  # **2026-09-08 改回預設開啟。** 前一天為了診斷「session 在 UI 看不到」暫時關掉，
  # 因為當時懷疑是這個前綴造成的 —— 後來查出真因是 `block-cd.sh` 掉了執行位
  # （每個 Bash 呼叫都變權限提示），**前綴從頭到尾沒有被牽連**。
  # 診斷結束了卻忘了把開關轉回來，於是新派的 session 全部沒有前綴。
  # 教訓：為了排除變因而關掉的東西，要跟「什麼條件下轉回來」寫在一起。
  # 設 DISPATCH_LABEL=0 可以個別關掉。
  if [ -n "$sid" ] && [ "${DISPATCH_LABEL:-1}" = "1" ]; then
    python3 -c "
import sys; sys.path.insert(0,'$SKILL_DIR')
import relabel; relabel.label(sys.argv[1])" "$sid" >/dev/null 2>&1
  fi
  # 歸屬（2026-10-15，Leon：「屬於 work 的 orchestrator assign 出去的 worker 應該只出現在那個對應的 panel」）：
  # 寫 jobs/<id>/orch-owner.json {instance, orchestrator, parent} 與 orch-instance 標記。
  # 實例＝派它的 session 的實例：父 session 有歸屬就繼承；父 session 是登記的 orchestrator 就是它的實例；否則 ORCH_INSTANCE／work。
  # 失敗不擋派發（worker 已經起來了），但要看得見：沒歸屬的會列成未歸屬。
  if [ -n "$sid" ]; then
    python3 instances.py own "$sid" >/dev/null \
      || echo "⚠️ 歸屬沒寫成：${sid}（面板會把它列成未歸屬）。補寫：python3 $SKILL_DIR/instances.py own ${sid}" >&2
  fi
  # 保證 orchestrator 有資源：把漏在 nice 0 的 bg 行程補到 nice 5。
  # runtime 本來就把多數 bg 行程起在 nice 5，這只是補漏網的。
  python3 capacity.py --protect >/dev/null 2>&1
}

# ── --wake 分岔後的改派（2026-10-13）────────────────────────────────
# resume 分岔出的複本跑在**使用者預設權限**（state.json 的 respawnFlags 是 []、沒有 worktreePath），
# 白名單內的指令也會卡權限提示。所以分岔時：停複本 → 在原 worktree 用 _launch 同一套旗標改派。
# 原 worktree 以 jobs/<id>/state.json 的 worktreePath 為準：agents --json 的 cwd 是主 checkout，不是 worktree。

# id8 agents_cwd -> 第 1 行 worktree（空＝取不到），其後每行一個原派發的 --add-dir
_wake_origin() {
python3 - "$HOME/.claude/jobs/$1/state.json" "$2" <<'ORIGIN'
import json, sys
try:
    d = json.load(open(sys.argv[1]))
except (OSError, ValueError):
    d = {}
marker = "/.claude/worktrees/"
print(next((c for c in (d.get("worktreePath") or "", sys.argv[2]) if marker in c), ""))
flags = d.get("respawnFlags") or []
for i, x in enumerate(flags[:-1]):
    if x == "--add-dir":
        print(flags[i + 1])
ORIGIN
}

# id8 -> rc 0＝respawnFlags 含 --settings <SETTINGS>。這是 runtime 記下的「重生旗標」，
# 不是行程實際載入的設定（行程 argv 是共用的 bg-spare，看不出來），只能當間接證據。
_wake_has_settings() {
python3 - "$HOME/.claude/jobs/$1/state.json" "$SETTINGS" <<'HAS'
import json, sys
try:
    flags = json.load(open(sys.argv[1])).get("respawnFlags") or []
except (OSError, ValueError):
    sys.exit(2)
pairs = zip(flags, flags[1:])
sys.exit(0 if ("--settings", sys.argv[2]) in pairs else 1)
HAS
}

# 停複本並在帳上結案（比照 --close：inbox.mark_closed）。不 rm：可能與原 session 共用 worktree。
_wake_stop_fork() {   # fork_id orig_id
  claude stop "$1" 2>&1 | grep -v 'Permission allow rule' | head -3
  python3 -c "import inbox,sys; inbox.mark_closed(sys.argv[1], sys.argv[2])" \
    "$1" "--wake ${2} 分岔出的複本（預設權限），已 claude stop" \
    || echo "⚠️ 複本 ${1} 結案登記失敗；手動：dispatch.sh --close ${1} 'wake 分岔複本'" >&2
}

# orig_id orig_name msg_file prompt_out -> stdout：新 worker 的 INTENT_JSON（沿用原 intent 的 expect／require）
_wake_takeover_prompt() {
python3 - "$1" "$2" "$3" "$4" <<'TAKEOVER'
import json, sys
import inbox
orig, name, msg, out = sys.argv[1:5]
base = inbox.intents().get(orig[:8]) or {}
intent = {**base, "name": f"接手 {orig}：{name}", "why": f"--wake {orig} 分岔，改派帶 settings 的新 worker",
          "after": [orig[:8]], "expect": base.get("expect") or [], "require": base.get("require") or []}
lines = [f"接手 {orig}：{name}。先讀 worktree 根目錄的 REPORT-*.md／CLAIMS.jsonl 與 git log 了解進度。", "",
         open(msg).read()]
if intent["expect"] or intent["require"]:
    lines += ["", "## 收工前，`CLAIMS.jsonl` 必須包含以下項目（沿用原派工）", ""]
    lines += [f"- 一條 `{k}` 述詞" for k in intent["require"]]
    lines += [f"- 一條 `file_exists` 指向 `{e}`（原派工宣告的預期產物）" for e in intent["expect"]]
with open(out, "w") as handle:
    handle.write("\n".join(lines) + "\n")
print(json.dumps(intent, ensure_ascii=False))
TAKEOVER
}

# orig_id orig_name agents_cwd msg_file fork_id -> exit code（0＝已改派）
_wake_relaunch() {
  local orig="$1" oname="$2" acwd="$3" msg="$4" fork="$5" wt d c tmp out new dirs=()
  [ -n "$fork" ] && _wake_stop_fork "$fork" "$orig"
  { read -r wt; while IFS= read -r d; do
      [ -n "$d" ] || continue
      if c="$(_canon_dir "$d")"; then dirs+=("$c"); else echo "   （略過原 --add-dir：${d}）" >&2; fi
    done; } < <(_wake_origin "${orig:0:8}" "$acwd")
  if [ -z "$wt" ] || [ ! -d "$wt" ]; then
    echo "⚠️ 不改派：取不到 ${orig} 的原 worktree（state.json 無 worktreePath、cwd=${acwd} 也不在 .claude/worktrees/ 下，或目錄已不存在）。" >&2
    echo "   原 session 沒收到訊息、狀態未變更。請人工決定：重派一般 worker，或 claude attach ${orig}。" >&2
    return 4
  fi
  _require_verify_hook || { echo "worker-settings.json 缺 Stop hook，拒絕改派。" >&2; return 2; }
  tmp=$(mktemp /tmp/dispatch-wake.XXXXXX) || { echo "mktemp 失敗，拒絕改派。" >&2; return 1; }
  INTENT_JSON=$(_wake_takeover_prompt "$orig" "$oname" "$msg" "$tmp") || { rm -f "$tmp"; echo "改派 prompt 組裝失敗。" >&2; return 1; }
  export INTENT_JSON
  out=$(LAUNCH_CWD="$wt" _launch "$(basename "$wt")-takeover" "接手 ${orig}：${oname}" "$tmp" ${dirs[@]+"${dirs[@]}"})
  rm -f "$tmp"
  new=$(printf '%s\n' "$out" | perl -pe 's/\e\[[0-9;]*m//g' | sed -n 's/.*backgrounded · \([0-9a-f]\{8\}\).*/\1/p' | head -1)
  [ -n "$new" ] || { echo "❌ 改派失敗：沒拿到新 session id。原 ${orig} 狀態未變更。輸出：${out:-（空）}" >&2; return 5; }
  python3 -c "import inbox,sys; inbox.mark_closed(sys.argv[1], sys.argv[2])" "$orig" "--wake 分岔，改派 ${new}（帶 settings）接手" \
    || echo "⚠️ 原 session 結案登記失敗；手動：dispatch.sh --close ${orig} '改派 ${new}'" >&2
  echo "🔁 已停複本 ${fork:-（無）}，改派新 worker ${new}（帶 settings：--settings ${SETTINGS}、acceptEdits、cwd=${wt}${dirs[*]:+、--add-dir ${dirs[*]}}）"
  echo "   原 ${orig} 已標記結案（--reopen ${orig} 可取消）。回覆看：claude logs ${new}"
}

case "${1:-}" in
  --status) _admit; cat "$CAPACITY_JSON"; exit 0 ;;
  --inbox)
    # orchestrator 每輪該跑的：誰卡著、卡在什麼、手上有什麼會遺失。
    # R-3 失效過至少兩次，不是規則錯是沒人輪詢——把它變成一個指令才有機會被執行。
    python3 inbox.py; exit $? ;;
  --sync)    python3 -c "import inbox,sys; sys.exit(inbox.sync_view())"; exit $? ;;
  --links)   python3 -c "import inbox,sys; sys.exit(inbox.links())"; exit $? ;;
  --report)  python3 -c "import inbox,sys; sys.exit(inbox.report(sys.argv[1]))" "${2:?用法: --report <session-id>}"; exit $? ;;
  --close)   python3 -c "import inbox,sys; print('已標記結案:', inbox.mark_closed(sys.argv[1], sys.argv[2] if len(sys.argv)>2 else ''))" "${2:?用法: --close <session-id> [理由]}" "${3:-}"; exit $? ;;
  --reopen)  python3 -c "import inbox,sys; print('已取消結案:', inbox.unmark_closed(sys.argv[1]))" "${2:?用法: --reopen <session-id>}"; exit $? ;;
  # 獨立重跑 worker 宣稱的依據。**不是重做任務**——只驗它拿來說服人的那幾件事。
  # 沒有 CLAIMS.jsonl 回 exit 2：那是「沒驗」不是「通過」。
  --verify)  python3 verify.py "${2:?用法: --verify <session-id>}"; _vrc=$?
             # K-2b：收工記錄在等 CI（awaiting_ci／ci_stale）就順便重判寫回；其他狀態不動
             python3 auto_verify.py refresh "${2}"; exit "${_vrc}" ;;
  # 重跑標題前綴（補上剛開的 PR、修復被 peer 蓋回去的）。`--strip` 是反路。
  --relabel) shift; python3 relabel.py "$@"; exit $? ;;
  # 交接文件：靜態部分存 HANDOFF-static.md、動態的板子現算。
  # 手寫的交接是快照，而快照一小時後就過期——**過期的快照看起來仍然有效**。
  --handoff) python3 -c "import inbox; print(inbox.handoff())"; exit $? ;;
  # 貓咪咖啡廳面板。已抽成獨立 repo（example-org/chill-work），
  # 因為它的變動節奏是外觀與互動，跟編排邏輯不同。耦合仍在：它讀這裡的
  # capacity.py 與 inbox.py。路徑可用 CAT_PANEL 覆寫。
  # 唯讀 + 封閉動作集合，只綁 127.0.0.1。
  # 輸入沿用 Claude Code 自己的框——點一隻貓就在終端機開 `claude attach`。
  # 預設＝同一個 repo 的 panel/（SKILL_DIR 是指向 repo 內 dispatch/ 的 symlink 時，.. 依實體路徑解析）
  --panel)   python3 "${CAT_PANEL:-$SKILL_DIR/../panel}/panel.py"; exit $? ;;
  # 送訊息給 worker。**這是 orchestrator → worker 唯一走得通的路。**
  # `mcp__ccd_session_mgmt__send_message` 對 --bg session 兩種 id 都回 not found
  # （2026-09-06 實測），但檔案寫得進去，而 worker 自己的 Stop hook 會遞給它。
  # 生效條件：該 worker 必須在 Stop hook 註冊之後才啟動（hook 於 session 啟動時固化）。
  --tell)
    _id="${2:?用法: --tell <session-id> <訊息檔>}"; _msg="${3:?需要訊息檔（prompt 一律走檔案不走 argv）}"
    [ -f "$_msg" ] || { echo "訊息檔不存在：$_msg" >&2; exit 1; }
    [ -d "$HOME/.claude/jobs/$_id" ] || { echo "查無此 job：${_id}（用 --inbox 看清單）" >&2; exit 1; }
    # **沒有行程就拒絕投遞。** 遞送靠的是該 session 的 Stop hook，行程不在就沒有
    # 任何東西會觸發它 —— 訊息會躺在 inbox 目錄裡，永遠不會被讀。
    #
    # 前一版只印一句軟性提醒（「已經 idle 的 session…會等到它下次被喚醒才送達」）。
    # 那句話讀起來像「會晚一點到」，實際是「永遠不會到」。2026-09-08 清點時發現
    # 兩則躺著沒人讀的訊息，其中一則是我以為自己已經回覆了 `e548980b` ——
    # 它因此空等了 8 小時，而我一直以為那條通道是通的。
    #
    # 判準用 `~/.claude/sessions/` 的登記檔（有行程才有），**不用 pid**
    # —— pid 是共用的 `claude bg-spare`，`pid=None` 不能讀成「它死了」。
    if ! python3 -c "
import sys; sys.path.insert(0,'$SKILL_DIR')
import inbox
sys.exit(0 if sys.argv[1][:8] in inbox._live_session_ids() else 1)" "$_id" 2>/dev/null; then
      echo "❌ 拒絕投遞：$_id **沒有行程**，訊息不會有任何東西去讀它。" >&2
      echo "   遞送靠該 session 的 Stop hook，行程不在就永遠不會觸發。" >&2
      echo "   要讓它收到，用：dispatch.sh --wake $_id $_msg" >&2
      echo "   （--wake 會從 transcript 重起一個行程，帶完整脈絡，實測可重複）" >&2
      exit 3
    fi
    _box="$HOME/.claude/jobs/$_id/inbox"
    # 桌面 app 的 orchestrator（orchestrators.py register 的 kind=interactive）沒有 jobs 目錄，信箱是 chill-inbox/<id>/（orchestrators.inbox_dir）
    _chill="${CHILL_INBOX_DIR:-$HOME/.claude/chill-inbox}/${_id:0:8}"
    if [ ! -d "$HOME/.claude/jobs/$_id" ] && [ -d "$_chill" ]; then _box="$_chill"; fi
    mkdir -p "$_box"
    _dst="$_box/$(date -u +%Y%m%dT%H%M%SZ)-orchestrator.md"
    cp "$_msg" "$_dst" && echo "已投遞 → $_dst"
    echo "⚠️ 它要等該 session **結束當前回合**時才收得到（Stop hook 的觸發點）。"
    exit 0 ;;
  # 喚醒 idle/blocked 的 session 並帶完整脈絡對話。
  #   claude stop <8碼>  →  claude --bg --resume <完整UUID> "<訊息>"
  # 這條路徑是 --tell 的補集：--tell 給還在跑的（不打斷），--wake 給已經停下的。
  #
  # 2026-09-11 前走的是 `claude --resume --print`：無頭、不登記，面板與 `claude agents`
  # 整輪都顯示上一輪的 done，Leon 只能一支支開 UI 確認。改走 `--bg --resume` 後
  # 同一個 id 會登記回 agent view、顯示 working→done，脈絡完整（丟棄用 session 實測）。
  # ⚠️ 前提是先 stop：done 的 session 行程其實還掛著，直接 `--bg --resume` 會分岔出
  #   **新 id 的複本**（CLI 印 "started a copy as <id>"）。下面對這個情況硬性檢查。
  #   2026-10-13 起分岔時不再只報錯：複本跑在預設權限、cwd 是主 checkout，白名單指令一直卡提示。
  #   改為 claude stop 複本 → 在原 worktree 用 _launch 同一套旗標（--settings、acceptEdits、原 --add-dir）
  #   改派接手的新 worker，原 session 與複本都比照 --close 記結案。取不到原 worktree 就不改派、rc=4。
  # ⚠️ 不再等回覆：指令立刻返回，回覆在 transcript／`claude logs <id>`。
  #
  # ⚠️ 兩個成本，都是實的：
  #   1. `claude stop` **會終止進行中的工作** → 下面硬擋 state=working
  #   2. 每次 resume 重讀整個前綴。那些 session 前綴 100–600K，
  #      一次來回就是那個量級的 rate limit（見 ~/lab/OBJECTIVE-token.md）
  --wake)
    _id="${2:?用法: --wake <8碼session-id> <訊息檔>}"; _msg="${3:?需要訊息檔}"
    [ -f "$_msg" ] || { echo "訊息檔不存在：$_msg" >&2; exit 1; }
    _info=$(claude agents --json --all 2>/dev/null | python3 -c "
import json,sys
want=sys.argv[1]
for x in json.load(sys.stdin):
    if str(x.get('id','')).startswith(want):
        print(x.get('sessionId',''), x.get('state',''), x.get('cwd') or '-', (x.get('name') or '')[:30]); break
" "$_id")
    [ -n "$_info" ] || { echo "查無此 session：$_id" >&2; exit 1; }
    _uuid=$(echo "$_info" | awk '{print $1}'); _state=$(echo "$_info" | awk '{print $2}')
    _cwd=$(echo "$_info" | awk '{print $3}'); [ -d "$_cwd" ] || _cwd="$HOME"
    echo "目標：$_id  state=$_state  $(echo "$_info" | cut -d' ' -f4-)"
    # orchestrator 不分 state 一律拒絕：wake 先 claude stop，對它等於停掉發 wake 的那一方。
    # 登記檔讀不到或 python 爆掉也是拒絕（rc 非 0）——寧可擋錯不要停錯。
    python3 wake_stuck.py guard-orchestrator "$_id" || exit 2
    if [ "$_state" = "working" ]; then
      # 這行原本寫成反引號包住指令名，被 shell 當成指令替換執行掉了（2026-09-06 當場踩到，
      # 就是 memory `dispatch-prompt-shell-escaping` 記的那個坑）。訊息裡一律不用反引號。
      #
      # 2026-09-15 起有條件旁路：agents 的 state 會留殘值（ba2a5900 撞用量上限停住仍報 working），
      # 而 claude stop 只在它真的在跑時才有代價。三條全成立才放行，否則照舊拒絕：
      # transcript（含 subagents）閒置 ≥15 分、行程樹兩次取樣 CPU 都 <1.0、兩者都讀得到。
      # 判定與拒絕原因由 wake_stuck.py 印出；沒有強制旗標。
      if ! python3 wake_stuck.py check "$_id" "$_uuid"; then
        echo "   claude stop 會把進行中的工作砍掉。想插話用 --tell（走 inbox，回合結束時才遞送，不打斷）。" >&2
        exit 2
      fi
    fi
    if [ "$_state" != "stopped" ]; then
      claude stop "$_id" 2>&1 | grep -v 'Permission allow rule' | head -3
    fi
    # `claude stop` 印完 stopped 時 bg-spare 還沒放手；立刻 resume 會被判成「還在跑」而分岔。
    # 2026-09-11 實測：stop 後 11 秒內 agents 的 state、state.json、timeline、
    # ~/.claude/sessions/ 登記、pgrep 全都不變——**沒有可輪詢的訊號**，只能固定等。
    # 立即接 2 次分岔 1 次；隔 ~2s 成功 1 次；隔 11s 成功。取 12s，下面的分岔檢查兜底。
    [ "$_state" != "stopped" ] && sleep 12
    # ⚠️ resume 不可加任何旗標（--settings、--permission-mode…）：加了 CLI 會開複本而不是接回原 session。
    # bg session 會沿用自己的 saved options（含派發時的 settings 與 --remote-control）。
    # 2026-10-01 加了 --settings／--permission-mode 後連續 3 次分岔，已撤回（memory dispatch-workers-remote-control）。
    # resume 在原 worktree 裡跑（2026-10-13）：agents 的 cwd 是主 checkout，在那裡 resume 出來的複本
    # cwd 也是主 checkout。worktree session 的 transcript 本來就存在 worktree 對應的 projects 目錄
    # （-Users-…-<repo>--claude-worktrees-<名>，實查 8a50c3e0／6105cadb／47514cef），
    # 從 worktree resume 是原生查找路徑。取不到 worktreePath 就退回原本的 agents cwd 並警告。
    _rcwd=$(_wake_origin "${_id:0:8}" "$_cwd" | head -1)
    if [ -z "$_rcwd" ] || [ ! -d "$_rcwd" ]; then
      echo "⚠️ 取不到 ${_id} 的 worktreePath，resume 退回 agents 的 cwd（${_cwd}）；接回後 cwd 可能是主 checkout。" >&2
      _rcwd="$_cwd"
    fi
    _out=$(env -C "$_rcwd" claude --bg --resume "$_uuid" "$(cat "$_msg")" < /dev/null 2>&1 \
      | grep -v 'Permission allow rule')
    # id 夾在 ANSI 色碼裡（backgrounded · ESC[36m64dfe5b1ESC[39m）；BSD sed 不認 \x1b，用 perl 剝。
    _got=$(printf '%s\n' "$_out" | perl -pe 's/\e\[[0-9;]*m//g' \
      | sed -n 's/.*backgrounded · \([0-9a-f]\{8\}\).*/\1/p' | head -1)
    if printf '%s' "$_out" | grep -q 'started a copy' || [ "${_got}" != "${_id:0:8}" ]; then
      # 複本 id：優先 backgrounded 那行；沒有就從 "started a copy as <id>" 撈。
      [ -n "$_got" ] || _got=$(printf '%s\n' "$_out" | perl -pe 's/\e\[[0-9;]*m//g' \
        | sed -n 's/.*started a copy as \([0-9a-f]\{8\}\).*/\1/p' | head -1)
      echo "❌ 沒有接回原 session：CLI 開了複本（${_got:-未知}），原本的 ${_id} 沒有收到訊息。" >&2
      printf '%s\n' "$_out" | head -3 >&2
      if [ -z "$_got" ]; then
        # 連複本 id 都拿不到：不知道有沒有東西在跑，不改派（避免同一 worktree 兩支並行）。
        echo "   取不到複本 id，不改派。先 claude agents --all 找出複本、claude stop 它（不要 rm），再決定是否重派。" >&2
        exit 3
      fi
      _wake_relaunch "$_id" "$(echo "$_info" | cut -d' ' -f4- | sed 's/^[0-9a-f]\{8\} · //')" "$_cwd" "$_msg" "$_got"
      exit $?
    fi
    # 變數一律 ${...}：bash 會把緊接的全形字元（「（」「　」）吃進變數名 → unbound variable。
    echo "✅ 接回原 session ${_id}（同一個 id，claude agents 與面板會顯示 working）"
    # 有沒有載入 worker-settings：agents --json 沒有這個欄位、行程 argv 是共用的 bg-spare，
    # 唯一讀得到的是 state.json 的 respawnFlags（runtime 記的重生旗標）——間接證據，不是實際載入的設定。
    if _wake_has_settings "${_id:0:8}"; then
      echo "   settings：respawnFlags 含 --settings worker-settings.json（間接證據，無法直接驗證行程實際載入）"
    else
      echo "⚠️ settings：respawnFlags 沒有 --settings（或讀不到）——這支可能跑在預設權限，白名單指令會卡提示。" >&2
      echo "   若真的卡住：claude stop ${_id} 後用一般派發在原 worktree 重派。" >&2
    fi
    echo "   回覆看：claude logs ${_id}　／　活體：~/.chill-work/current/orchestrator/watch-session.sh ${_id}"
    exit 0 ;;
  --watch)
    # 一個畫面看完 + 一個畫面操作。刻意不做桌面通知（Leon 2026-09-05）：
    # 通知會把注意力拉到別的地方，違反「統一在一個介面」。
    # 代價是這個畫面必須自己夠醒目——所以有頂端摘要、★ 新變動、以及可直接下指令。
    #
    # ⚠️ 唯一做不到的是「回答問題」：send_message 對 --bg session 一律 Session not found
    #    （實測兩次），答案仍須進該 session 自己的介面。本畫面告訴你「該去開哪一支」。
    # 預設「人工刷新」：畫面停著等你，不會讀到一半被刷掉。
    # 給秒數（--watch 20）才會自動刷新——但那會在你打字時把畫面換掉，多數情況不要用。
    IV="${2:-}"
    trap 'echo; echo "（離開監看）"; exit 0' INT
    while :; do
      clear 2>/dev/null || printf '\033[H\033[2J'   # TERM 沒設時 clear 會噴錯
      echo "dispatch 監看　$(date '+%H:%M:%S')　${IV:+每 ${IV}s 自動刷新}${IV:-人工刷新（按 Enter）}"
      echo "───────────────────────────────────────────────────────────"
      python3 inbox.py
      echo "───────────────────────────────────────────────────────────"
      # stdin 不是終端機時（被導向或 pipe），read -t 會立刻回非零 → 迴圈全速空轉燒 CPU。
      # 那種情況退回純刷新模式。
      if [ ! -t 0 ]; then sleep "${IV:-20}"; continue; fi
      echo "c <id> [理由]=結案   o <id>=取消結案   r <id>=報告   d=放行佇列   q=離開   Enter=立即刷新"
      if [ -n "$IV" ]; then read -t "$IV" -r line || line=""; else read -r line || line="q"; fi
      if true; then
        set -- $line
        case "${1:-}" in
          c) [ -n "${2:-}" ] && python3 -c "import inbox,sys; print(inbox.mark_closed(sys.argv[1], ' '.join(sys.argv[2:])))" "$2" "${@:3}" && sleep 1 ;;
          o) [ -n "${2:-}" ] && python3 -c "import inbox,sys; print(inbox.unmark_closed(sys.argv[1]))" "$2" && sleep 1 ;;
          r) [ -n "${2:-}" ] && { clear; python3 -c "import inbox,sys; sys.exit(inbox.report(sys.argv[1]))" "$2"; echo; read -r -p "按 Enter 返回"; } ;;
          d) bash "$SKILL_DIR/dispatch.sh" --drain; sleep 2 ;;
          q) echo "（離開監看）"; exit 0 ;;
        esac
      fi
    done ;;
  --prioritize)
    # dispatch.sh --prioritize <slug> [reason]  把佇列中的項目插到最前
    python3 -c "
import capacity, sys
ok = capacity.prioritize(sys.argv[1], -1, sys.argv[2] if len(sys.argv) > 2 else '')
print('已插隊：' + sys.argv[1] if ok else '佇列中沒有：' + sys.argv[1])
sys.exit(0 if ok else 1)" "${2:?缺 slug}" "${3:-}"
    exit $? ;;
  --drain)
    _require_verify_hook || { echo "worker-settings.json 無效，拒絕派發。" >&2; exit 2; }
    _admit || { echo "仍然滿載：$(_reason)"; exit 1; }
    # K-2 ①：沒有 intent.expect 的（本修正之前排進來的）不派，跳過並列出，不刪。
    NEXT=$(python3 -c "
import capacity, json, sys
q = capacity.queued(capacity._current_instance())   # 多實例：只放自己實例排的
ok = [x for x in q if ((x.get('intent') or {}).get('expect'))]
for x in q:
    if x not in ok:
        print('跳過（沒有 --expect，拒絕派發；請帶 --expect 重派）：' + str(x.get('slug')), file=sys.stderr)
print(json.dumps(ok[0], ensure_ascii=False) if ok else '')")
    [ -z "$NEXT" ] && { echo "佇列裡沒有可派的（空的，或全部缺 --expect）"; exit 0; }
    INTENT_JSON=$(python3 -c "import json,sys;print(json.dumps(json.loads(sys.argv[1])['intent'], ensure_ascii=False))" "$NEXT")
    export INTENT_JSON
    SLUG=$(python3 -c "import json,sys;print(json.loads(sys.argv[1])['slug'])" "$NEXT")
    NAME=$(python3 -c "import json,sys;print(json.loads(sys.argv[1])['name'])" "$NEXT")
    TMP=$(mktemp); python3 -c "import json,sys;open(sys.argv[2],'w').write(json.loads(sys.argv[1])['prompt'])" "$NEXT" "$TMP"
    # 佇列裡的 add_dirs 要跟著回來，否則排隊過的 worker 會少掉 capability 而卡權限提示。
    DIRS=()
    while IFS= read -r d; do [ -n "$d" ] && DIRS+=("$d"); done < <(
      python3 -c "import json,sys;print('\n'.join(json.loads(sys.argv[1]).get('add_dirs') or []))" "$NEXT")
    _launch "$SLUG" "$NAME" "$TMP" ${DIRS[@]+"${DIRS[@]}"}; rm -f "$TMP"
    python3 -c "import capacity,sys; capacity.dequeue(sys.argv[1])" "$SLUG"
    echo "已從佇列釋放：$SLUG"; exit 0 ;;
esac

SLUG="${1:?用法: dispatch.sh <slug> <name> <prompt-file> [--add-dir <path>]...}"
NAME="${2:?缺 name}"
PROMPT_FILE="${3:?缺 prompt-file}"
shift 3
[ -f "$PROMPT_FILE" ] || { echo "prompt 檔不存在：$PROMPT_FILE"; exit 1; }

ADD_DIRS=(); EXPECT=(); AFTER=(); WHY=""; TICKET=""; REQUIRE=""; FORCE=0
while [ $# -gt 0 ]; do
  case "$1" in
    --add-dir)
      D="$(_canon_dir "${2:?--add-dir 缺路徑}")" || exit 1
      ADD_DIRS+=("$D"); shift 2 ;;
    --expect) EXPECT+=("${2:?--expect 缺路徑}"); shift 2 ;;   # 預期產物，驗 done 真偽用
    --after)  AFTER+=("${2:?--after 缺 session id}"); shift 2 ;;  # 接續誰 → 算優先序與任務鏈
    --why)    WHY="${2:?--why 缺說明}"; shift 2 ;;
    --ticket) TICKET="${2:?--ticket 缺單號}"; shift 2 ;;   # CU 單號 → 工作項脈絡的最準來源
    # 派工當下指定「收工時必須提出哪幾種可驗證的宣稱」。
    # 沒有這個的話 claims 完全由 worker 自選——它可以只列必然為真的，或一條都不列，
    # 那還是自報，只是換了個格式。**由派工方指定，worker 就不能靠省略過關。**
    --repo)    _set_repo "${2:?--repo 缺路徑}"; shift 2 ;;
    --require) REQUIRE="${2:?--require 缺述詞清單（逗號分隔）}"; shift 2 ;;
    # 評審頻寬閘門的明示繞過。**必須是明示的**——閘門原本的訊息寫「手動派工繞過」，
    # 而手動派工走同一道閘門也會被擋，那句話是假的（2026-09-07 實測）。
    # 與其留一句做不到的話，不如給一個要人打出來的旗標。
    --force)   FORCE=1; shift ;;
    *) echo "未知參數：$1"; echo "用法: dispatch.sh <slug> <name> <prompt-file> --expect <p> [--add-dir <p>] [--require <kind,kind>] [--force] [--after <id>] [--why <說明>] [--ticket <CU單號>]"; exit 1 ;;
  esac
done

# K-2 ①：沒有 --expect 就拒絕派發（含 --force）。與 settings 驗證、契約檔存在同一個 fail-closed 形狀。
# v1 也要擋：v1 不讀 ACTIVE 標記（active.py 的單邊閘門），只擋 orch.sh 等於留一條繞路。
if [ ${#EXPECT[@]} -eq 0 ]; then
  echo "沒有 --expect，拒絕派發。至少宣告一個預期產物：--expect <路徑>（收工時自動 verify 會檢查）。" >&2
  exit 2
fi
_require_verify_hook || { echo "worker-settings.json 無效，拒絕派發。" >&2; exit 2; }

INTENT_JSON=$(python3 -c "
import json,sys
n=int(sys.argv[1]); m=int(sys.argv[2])
print(json.dumps({'slug':sys.argv[3],'name':sys.argv[4],'why':sys.argv[5],'ticket':sys.argv[6],
                  'expect':sys.argv[7:7+n],'after':sys.argv[7+n:7+n+m],
                  'require':[x for x in sys.argv[-1].split(',') if x]}, ensure_ascii=False))
" "${#EXPECT[@]}" "${#AFTER[@]}" "$SLUG" "$NAME" "$WHY" "$TICKET" ${EXPECT[@]+"${EXPECT[@]}"} ${AFTER[@]+"${AFTER[@]}"} "$REQUIRE")
export INTENT_JSON

# 第 1a 期（DESIGN-worker-task-model §14、§5.6；Leon 決策 4e787f71fb29：匯流寫不進去就拒派）：
# 派工（或排隊）前先寫 task.created。**fail-closed**——這時還沒起任何 session，拒派沒有副作用。
# DISPATCH_TASKS=0（預設）＝今天的行為、零匯流寫入。task id 放進 intent，之後的 attempt／verified 都靠它串起來。
if [ "$(_tasks_on)" = 1 ]; then
  TASK_ID=$(python3 "$SKILL_DIR/task.py" create --dedup --intent "$INTENT_JSON") || {
    echo "task.created 寫不進事件匯流，拒絕派發。原因見上一行；DISPATCH_TASKS=0 可暫時退回舊路徑。" >&2
    exit 2
  }
  INTENT_JSON=$(python3 -c "import json,sys;d=json.loads(sys.argv[1]);d['task']=sys.argv[2];print(json.dumps(d,ensure_ascii=False))" \
    "$INTENT_JSON" "$TASK_ID")
  export INTENT_JSON
  echo "任務 ${TASK_ID}（python3 ${SKILL_DIR}/task.py show ${TASK_ID}）"
fi

# 把「必須提出的宣稱」寫進 prompt——worker 不知道要求就交不出來，
# 而事後才說「你少列了」等於用驗證懲罰一個沒被告知的人。
REQ_PROMPT="$PROMPT_FILE"
if [ -n "$REQUIRE" ] || [ ${#EXPECT[@]} -gt 0 ]; then
  # BSD 的 mktemp 不接受 X 後面還有後綴（GNU 可以）。2026-09-07 踩到：
  # `mktemp /tmp/dispatch-req.XXXXXX.md` 在 macOS 失敗 → REQ_PROMPT 空字串
  # → _launch 拿到空檔名 → **worker 只收到契約沒收到任務**，
  # 而 dispatch.sh 照樣印「backgrounded」。又一個回報成功但實際是空的。
  REQ_PROMPT=$(mktemp /tmp/dispatch-req.XXXXXX) || { echo "mktemp 失敗，拒絕派發。" >&2; exit 1; }
  cat "$PROMPT_FILE" > "$REQ_PROMPT" || { echo "讀不到 prompt：$PROMPT_FILE" >&2; exit 1; }
  {
    printf '\n\n## 收工前，`CLAIMS.jsonl` 必須包含以下項目（派工方指定）\n\n'
    IFS=','; for k in $REQUIRE; do [ -n "$k" ] && printf -- '- 一條 `%s` 述詞\n' "$k"; done; unset IFS
    for e in ${EXPECT[@]+"${EXPECT[@]}"}; do
      printf -- '- 一條 `file_exists` 指向 `%s`（派工時宣告的預期產物）\n' "$e"
    done
    printf '\n少了任何一項，`dispatch.sh --verify` 會判定**不通過**——那不是形式，\n'
    printf '是因為「只列會過的項目」與「什麼都沒做」在報告裡長得一模一樣。\n'
  } >> "$REQ_PROMPT"
fi

if [ "$FORCE" = 1 ]; then
  echo "⚠️ --force：略過入場管制。原因：$(_admit >/dev/null 2>&1; _reason)"
  echo "   評審頻寬的瓶頸沒有因此消失，只是你決定先派。"
  _launch "$SLUG" "$NAME" "$REQ_PROMPT" ${ADD_DIRS[@]+"${ADD_DIRS[@]}"}
elif _admit; then
  echo "入場通過（$(_reason)）"
  _launch "$SLUG" "$NAME" "$REQ_PROMPT" ${ADD_DIRS[@]+"${ADD_DIRS[@]}"}
else
  python3 -c "
import capacity, sys
import json
# 排 REQ_PROMPT（含必備宣稱段落）而不是原 prompt，且 intent 跟著走——否則 drain 出去的 worker
# 不知道要交什麼、verify 也不知道要驗什麼（K-2 在排隊路徑上會失效）。
capacity.enqueue(sys.argv[1], sys.argv[2], open(sys.argv[3]).read(), add_dirs=sys.argv[5:],
                 intent=json.loads(sys.argv[4]))
" "$SLUG" "$NAME" "$REQ_PROMPT" "$INTENT_JSON" ${ADD_DIRS[@]+"${ADD_DIRS[@]}"}
  echo "已排隊，未派發：$(_reason)"
  echo "  佇列：$(python3 -c 'import capacity;print(len(capacity.queued(capacity._current_instance())))') 筆（本實例）。收工後跑 dispatch.sh --drain 釋放。"
fi
