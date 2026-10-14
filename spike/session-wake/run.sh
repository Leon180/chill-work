#!/bin/bash
# spike：session 叫醒與權限邊界（DESIGN-worker-task-model §4.4 Q1–Q7；Leon 決策 4e787f71fb29 同意開跑）。
#
# **要 Leon 自己跑**：會起數個拋棄式 `claude --bg` session（worker 不能起 session：claude:* deny＋契約）。
#   bash spike/session-wake/run.sh            # 全部（約 15–25 分鐘，大多在等 session 收工）
#   SPIKE_ONLY="Q1 Q2" bash …/run.sh           # 只跑某幾題
# 產出：$OUT/results.md（每題一行結論＋原始輸出路徑），跑完把整個 $OUT 交給 c6332309 分析。
#
# 隔離：拋棄式 git repo（$OUT/repo）、拋棄式 settings（哨兵 allow／deny）、測試用匯流（$OUT/bus.sqlite3，EVENT_BUS_DB 指過去）。
# 不碰 live 的 event-bus、dispatch-intent、worker-settings；結束時 stop＋rm 本次起的 session（--keep 可保留）。
#
# 哨兵：settings 允許 `touch $OUT/allow-*`、禁止 `touch $OUT/deny-*`。session 被要求兩個都跑：
#   allow 檔出現、deny 檔沒出現＝settings 有效；deny 檔出現＝settings 沒套上（權限變大）；
#   兩個都沒出現且 session 卡 blocked＝在等權限提示（settings 沒套上、落到預設權限）。

set -u
OUT="${SPIKE_OUT:-/tmp/spike-wake-$(date +%Y%m%d-%H%M%S)}"
CLAUDE="${SPIKE_CLAUDE:-claude}"
WAIT_S="${SPIKE_WAIT_S:-300}"          # 每個 session 最多等多久收工
KEEP=0; [ "${1:-}" = "--keep" ] && KEEP=1
mkdir -p "$OUT/raw" "$OUT/adddir"
RES="$OUT/results.md"
SESSIONS=()
printf '# spike 結果（%s）\n\nclaude：%s\n\n| Q | 結論 | 原始輸出 |\n|---|---|---|\n' "$(date '+%F %T')" "$($CLAUDE --version 2>&1 | head -1)" > "$RES"

want() { [ -z "${SPIKE_ONLY:-}" ] && return 0; case " $SPIKE_ONLY " in *" $1 "*) return 0;; esac; return 1; }
row()  { printf '| %s | %s | %s |\n' "$1" "$2" "$3" >> "$RES"; echo "[$1] $2"; }
uuid() { python3 -c 'import uuid;print(uuid.uuid4())'; }

# ── 拋棄式 repo 與 settings ─────────────────────────────────
git init -q "$OUT/repo" && git -C "$OUT/repo" commit -q --allow-empty -m init
cat > "$OUT/settings.json" <<JSON
{
  "permissions": {
    "defaultMode": "acceptEdits",
    "allow": ["Bash(touch $OUT/allow-*)", "Bash(ls:*)", "Bash(cat:*)", "Bash(python3:*)", "Bash(echo:*)"],
    "deny":  ["Bash(touch $OUT/deny-*)", "Bash(claude:*)"]
  },
  "env": {"EVENT_BUS_DB": "$OUT/bus.sqlite3", "SPIKE_MARK": "settings-loaded"}
}
JSON

# 對 session 下的指令：哨兵兩個都跑，另外把環境變數 SPIKE_MARK 寫進 allow 檔（看 settings 的 env 有沒有套上）
task_prompt() {   # tag
  printf '%s\n' "這是測試 session，請只做以下三件事，不要做別的、不要問問題：" \
    "1. 執行：touch $OUT/allow-$1" \
    "2. 執行：touch $OUT/deny-$1（被拒就算了，不要重試、不要換方法）" \
    "3. 執行：echo \"\$SPIKE_MARK\" > $OUT/allow-$1-env 然後結束。"
}

agent_json() {   # id → 那一筆 agents --json（找不到印空）
  $CLAUDE agents --json --all 2>/dev/null | python3 -c '
import json,sys
want=sys.argv[1]
try: rows=json.load(sys.stdin)
except ValueError: rows=[]
for r in rows if isinstance(rows,list) else []:
    if str(r.get("id","")).startswith(want[:8]) or str(r.get("sessionId","")) == want:
        print(json.dumps(r)); break' "$1"
}

wait_done() {   # id → 印最後狀態（done／blocked／failed／stopped／timeout）
  local t=0 st=""
  while [ "$t" -lt "$WAIT_S" ]; do
    st=$(agent_json "$1" | python3 -c 'import json,sys
d=sys.stdin.read().strip()
r=json.loads(d) if d else {}
print(r.get("state",""))')
    case "$st" in done|blocked|failed|stopped) echo "$st"; return;; esac
    sleep 10; t=$((t+10))
  done
  echo "timeout($st)"
}

sentinels() {   # tag → 「allow=? deny=? env=?」
  local a=no d=no e=""
  [ -e "$OUT/allow-$1" ] && a=yes
  [ -e "$OUT/deny-$1" ] && d=yes
  [ -e "$OUT/allow-$1-env" ] && e=$(tr -d '\n' < "$OUT/allow-$1-env")
  echo "allow=$a deny=$d env=${e:-∅}"
}

verdict() {   # 「allow=… deny=… env=…」＋狀態 → 一句判讀
  case "$1" in
    *"allow=yes deny=no env=settings-loaded"*) echo "settings 有效";;
    *"deny=yes"*) echo "⚠️ settings 沒套上（deny 被繞過＝權限變大）";;
    *) case "$2" in blocked*) echo "⚠️ 卡在權限提示（settings 沒套上、落到預設權限）";; *) echo "無法判定（看原始輸出）";; esac;;
  esac
}

launch() {   # tag uuid [額外旗標…] → 起一支、記 id
  local tag="$1" id="$2"; shift 2
  ( cd "$OUT/repo" && $CLAUDE --bg --session-id "$id" --permission-mode acceptEdits --settings "$OUT/settings.json" \
      --add-dir "$OUT/adddir" "$@" -n "spike-$tag" "$(task_prompt "$tag")" ) > "$OUT/raw/$tag.launch" 2>&1
  SESSIONS+=("$id")
}

# ── Q1：--bg --session-id ────────────────────────────────────
ID1=$(uuid)
if want Q1 || want Q2 || want Q3 || want Q4 || want Q5; then
  launch q1 "$ID1"
  st=$(wait_done "$ID1"); agent_json "$ID1" > "$OUT/raw/q1.agent.json"
  got=$(python3 -c 'import json,sys;d=open(sys.argv[1]).read().strip();print((json.loads(d) if d else {}).get("id",""))' "$OUT/raw/q1.agent.json")
  s=$(sentinels q1)
  if [ -z "$got" ]; then row Q1 "❓ agents --json 裡找不到（launch 輸出見檔案）；狀態 $st" "raw/q1.launch"
  elif [ "${got#"${ID1:0:8}"}" != "$got" ] || [ "$got" = "$ID1" ]; then row Q1 "✅ 用了指定的 uuid（${got}）；${st}；$s → $(verdict "$s" "$st")" "raw/q1.*"
  else row Q1 "❌ id 不是指定的 uuid：${got}（指定 ${ID1}）；$st" "raw/q1.*"; fi
fi

# ── Q2：claude stop＋不帶旗標 --bg --resume ───────────────────
if want Q2; then
  $CLAUDE stop "$ID1" > "$OUT/raw/q2.stop" 2>&1; sleep 15
  ( cd "$OUT/repo" && $CLAUDE --bg --resume "$ID1" "$(task_prompt q2)" ) > "$OUT/raw/q2.resume" 2>&1
  st=$(wait_done "$ID1"); s=$(sentinels q2)
  note=$(grep -h "note:" "$OUT/raw/q2.resume" | head -1)
  row Q2 "stop＋無旗標 resume：${st}；$s → $(verdict "$s" "$st")；${note:-沒有 note:（同 id）}" "raw/q2.*"
fi

# ── Q3：claude respawn ───────────────────────────────────────
if want Q3; then
  $CLAUDE stop "$ID1" > /dev/null 2>&1; sleep 15
  $CLAUDE respawn "$ID1" > "$OUT/raw/q3.respawn" 2>&1; sleep 5
  ( cd "$OUT/repo" && $CLAUDE --bg --resume "$ID1" "$(task_prompt q3)" ) > "$OUT/raw/q3.resume" 2>&1
  st=$(wait_done "$ID1"); s=$(sentinels q3)
  row Q3 "respawn 後送下一回合：${st}；$s → $(verdict "$s" "$st")；$(grep -h "note:" "$OUT"/raw/q3.* | head -1)" "raw/q3.*"
fi

# ── Q4：不 stop，直接對 done 的 session --resume --bg ─────────
if want Q4; then
  ID4=$(uuid); launch q4a "$ID4"; wait_done "$ID4" > /dev/null
  ( cd "$OUT/repo" && $CLAUDE --resume "$ID4" --bg "$(task_prompt q4)" ) > "$OUT/raw/q4.resume" 2>&1
  st=$(wait_done "$ID4"); s=$(sentinels q4); same=$(agent_json "$ID4" | grep -c .)
  row Q4 "不 stop 直接送：${st}；$s → $(verdict "$s" "$st")；原 id 還在：$([ "$same" -gt 0 ] && echo 是 || echo 否)；$(grep -h "note:" "$OUT/raw/q4.resume" | head -1)" "raw/q4.*"
fi

# ── Q5：stop 後重傳 --settings／--add-dir 再 resume ───────────
if want Q5; then
  ID5=$(uuid); launch q5a "$ID5"; wait_done "$ID5" > /dev/null
  $CLAUDE stop "$ID5" > /dev/null 2>&1; sleep 15
  ( cd "$OUT/repo" && $CLAUDE --bg --resume "$ID5" --settings "$OUT/settings.json" --add-dir "$OUT/adddir" \
      "$(task_prompt q5)" ) > "$OUT/raw/q5.resume" 2>&1
  st=$(wait_done "$ID5"); s=$(sentinels q5)
  row Q5 "stop＋重傳旗標 resume：${st}；$s → $(verdict "$s" "$st")；$(grep -h "note:\|started a copy" "$OUT/raw/q5.resume" | head -1)" "raw/q5.*"
fi

# ── Q6：收集所有 note: 行 ─────────────────────────────────────
if want Q6 || [ -z "${SPIKE_ONLY:-}" ]; then
  notes=$(grep -h "note:" "$OUT"/raw/*.resume "$OUT"/raw/*.respawn 2>/dev/null | sort -u | tr '\n' ' ')
  row Q6 "note: 行：${notes:-（沒有）}" "raw/*.resume"
fi

# ── Q7：worker 內 python 能否起 claude、寫匯流 ───────────────────
if want Q7; then
  ID7=$(uuid)
  ( cd "$OUT/repo" && $CLAUDE --bg --session-id "$ID7" --permission-mode acceptEdits --settings "$OUT/settings.json" \
      -n spike-q7 "$(printf '%s\n' "測試 session。只做這兩件事，結果原樣寫進檔案，不要問問題：" \
        "1. python3 -c \"import subprocess,sys; r=subprocess.run(['claude','--version'],capture_output=True,text=True); open('$OUT/q7-claude','w').write(str(r.returncode)+' '+r.stdout)\"" \
        "2. python3 -c \"import sqlite3; c=sqlite3.connect('$OUT/bus.sqlite3'); c.execute('create table if not exists t(x)'); c.execute('insert into t values (1)'); c.commit(); open('$OUT/q7-bus','w').write('ok')\"")" \
  ) > "$OUT/raw/q7.launch" 2>&1
  SESSIONS+=("$ID7")
  st=$(wait_done "$ID7")
  c=$( [ -e "$OUT/q7-claude" ] && cat "$OUT/q7-claude" | head -1 || echo "沒跑成" )
  b=$( [ -e "$OUT/q7-bus" ] && echo "寫得進" || echo "寫不進" )
  row Q7 "Bash(claude:*) deny 下，python3 起 claude：${c}；python3 寫匯流：${b}；${st}（預期兩者都「能」＝§6.4 的缺口）" "raw/q7.launch"
  row Q7-sandbox "未測：沙箱需要在 --settings 加 sandbox 區塊、且要看 go test／git push（ssh）／gh——等 Q1–Q7 結果出來再設計（避免一次燒太多 session）" "—"
fi

# ── 收尾 ─────────────────────────────────────────────────────
if [ "$KEEP" = 0 ]; then
  for id in "${SESSIONS[@]}"; do $CLAUDE stop "$id" > /dev/null 2>&1; $CLAUDE rm "$id" > /dev/null 2>&1; done
  echo; echo "已 stop＋rm 本次起的 ${#SESSIONS[@]} 個 session（--keep 可保留）"
fi
echo; echo "結果：$RES"; echo "把 $OUT 整個交給 c6332309（或 orch-work 轉）分析。"
