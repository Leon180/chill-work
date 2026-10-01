#!/bin/bash
# dispatch 排程 runner。
#
# 排程只負責偵測與通知，不開啟卡住等回答的 session——通知是 pull 的起點，
# 由 Leon 手機接進常駐 orchestrator 才開始問答。
#
# 只有兩種情況發通知：四項檢查全過的 P0、有 session 卡住。其餘無聲落檔。
set -uo pipefail

SKILL_DIR="$HOME/.claude/skills/dispatch"
OUT_DIR="$HOME/reports/dispatch"
STAMP="$(date +%Y-%m-%d-%H%M)"
mkdir -p "$OUT_DIR"

export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"
command -v gh >/dev/null 2>&1 || { echo "gh 不存在，略過"; exit 78; }
GH_ACCOUNT="$(cd "$SKILL_DIR" && python3 -c "import config; print(config.get('repo.gh_account',''))" 2>/dev/null)"
[ -n "$GH_ACCOUNT" ] && gh auth switch --user "$GH_ACCOUNT" >/dev/null 2>&1
(cd "$SKILL_DIR" && python3 -c "import config; config.render_worker_settings()" 2>/dev/null)

BOARD="$OUT_DIR/$STAMP-board.json"
if ! (cd "$SKILL_DIR" && timeout 900 python3 -c "
import sys, json; sys.path.insert(0, '.')
import board
json.dump(board.build(), open('$BOARD', 'w'), ensure_ascii=False, indent=2)
") 2>"$OUT_DIR/$STAMP-run.log"; then
  echo "盤點失敗，見 $OUT_DIR/$STAMP-run.log"
  osascript -e 'display notification "dispatch 盤點失敗" with title "dispatch"' 2>/dev/null
  exit 1
fi

# 產報告並決定要不要打擾人
python3 - "$BOARD" "$OUT_DIR/$STAMP-report.md" <<'PY'
import json, sys, subprocess

board_path, report_path = sys.argv[1], sys.argv[2]
data = json.load(open(board_path))

p0 = [i for i in data["items"]
      if (i.get("p0_assessment") or {}).get("verdict") == "p0"]
# 用 confidence 而非只看 p0_assessment——任何沒把握的判定都要現身
needs_confirmation = data.get("needs_confirmation") or []
behind = [i for i in data["items"] if i["divergence"] == "BEHIND"]
blocked = data.get("blocked_sessions") or []

gate = data.get("gate") or {}
stage = gate.get("stage", 1)
marks = {1: "①", 2: "②", 3: "③"}
lines = [f"# dispatch 盤點 {board_path.split('/')[-1][:16]}", ""]
lines += [f"> {marks.get(stage,'')} **第 {stage} 步：{gate.get('name','')}**",
          f"> {gate.get('next_action','')}"]
if gate.get("reason"):
    lines.append(f"> （{gate['reason']}）")
lines.append("")
lines.append(f"items {len(data['items'])} ／ P0 {len(p0)} ／ 待你確認 {len(needs_confirmation)} "
             f"／ 落後 {len(behind)} ／ 卡住 {len(blocked)}")

# ── 任務列表：這才是板子本體，例外報告放後面 ────────────────────
def next_step(item):
    """下一步。只寫做得到的動作，不寫『請檢查』這種沒資訊量的話。"""
    prs = item.get("prs") or []
    open_prs = [p for p in prs if p.get("state") == "OPEN"]
    if item.get("confidence", {}).get("level") == "needs_confirmation":
        return "等你確認進度"
    for pr in open_prs:
        if not pr.get("reviewers"):
            return f"#{pr['number']} 沒指定 reviewer"
        if (pr.get("review_decision") or "").upper() == "APPROVED":
            return f"#{pr['number']} 已核准，可合併"
        return f"#{pr['number']} 等 {', '.join(pr['reviewers'])} review"
    if item.get("dirty"):
        return "工作區有未提交變更"
    if not prs and not item.get("merged_prs"):
        return "有分支未開 PR"
    return "—"

def sort_key(item):
    verdict = (item.get("p0_assessment") or {}).get("verdict")
    unconfirmed = item.get("confidence", {}).get("level") == "needs_confirmation"
    has_open_pr = any(p.get("state") == "OPEN" for p in item.get("prs") or [])
    return (0 if verdict == "p0" else 1, 0 if unconfirmed else 1,
            0 if has_open_pr else 1, str(item.get("ticket") or "zz"))

def render_rows(rows, columns):
    out = ["| " + " | ".join(columns) + " |",
           "|" + "|".join("---" for _ in columns) + "|"]
    for item in sorted(rows, key=sort_key):
        prs = item.get("prs") or []
        pr_cell = " ".join(f"#{p['number']}" for p in prs) or (
            " ".join(item.get("merged_prs") or [])[:18] or "—")
        cells = [item.get("ticket") or "—",
                 (item.get("title") or item["key"])[:26],
                 item.get("observed") or "—",
                 item.get("clickup_claim") or "—",
                 f"{len(item.get('branches') or [])} 條",
                 pr_cell,
                 next_step(item)]
        out.append("| " + " | ".join(cells) + " |")
    return out

COLUMNS = ["單號", "標題", "真實狀態", "票面狀態", "分支", "PR", "下一步"]
uncertain = [i for i in data["items"]
             if i.get("confidence", {}).get("level") == "needs_confirmation"]
certain = [i for i in data["items"]
           if i.get("confidence", {}).get("level") != "needs_confirmation"]

# 先分「確定」與「待確認」——這是這套工具的主張：把知道的和猜的分開。
lines += ["", f"## 第 1 步：確認這 {len(uncertain)} 筆的真實狀態", "",
          "程式看得到跡象但推論不了，**不當結論**。確認並同步完才進下一步。", ""]
if uncertain:
    for row in needs_confirmation:
        rec = row.get("record") or {}
        cu, cm = rec.get("clickup") or {}, rec.get("comments") or {}
        gh, local = rec.get("github") or {}, rec.get("local") or []
        lines += ["", f"### {row['ticket']} {(rec.get('title') or '')[:44]}",
                  f"{rec.get('url','')}", ""]

        owner = "／".join(cu.get("assignees") or []) or "**無人認領**"
        flags = []
        if cu.get("from_cs"): flags.append("**CS 開的**")
        if cu.get("priority") in ("urgent", "high"): flags.append(f"**{cu['priority']}**")
        if cu.get("parent"): flags.append(f"子票（父 {cu['parent']}）")
        lines.append(f"- **票面** `{cu.get('status')}`（{cu.get('list')}）"
                     f"／指派 {owner}／開票 {cu.get('creator')} {' '.join(flags)}")

        qa = cm.get("qa_verified")
        lines.append(f"- **QA 驗證** " + (f"✅ {qa['by']} 在 {qa['env']} 驗過"
                     if qa else "❌ 無驗證紀錄")
                     + f"／最後留言 {cm.get('last_comment_by') or '—'}")
        # 對方在你之後留言時，一定把原話印出來——判斷是提問還是回報是人的事
        their = cm.get("their_last")
        if cm.get("replied_after_me") and their:
            lines.append(f"- **{their['who']} 在你之後說**："
                         f"「{their['text'][:180]}」")

        bot = cm.get("bot_triage")
        if bot:
            lines.append(f"- **Bot 研判** {bot.get('domain','?')}"
                         f"（信心 {bot.get('confidence','?')}%）"
                         f"：{(bot.get('cause') or '')[:80]}")

        issues = gh.get("issues") or []
        if issues:
            lines.append("- **issue** " + "／".join(
                f"#{i['number']} {i['state']}{'('+i['stateReason']+')' if i.get('stateReason') else ''}"
                for i in issues))
        for pr in gh.get("prs") or []:
            stuck = f" ← **{pr['why_stuck']}**" if pr.get("why_stuck") else ""
            extra = (f" merged {pr['merged_at']}" if pr.get("merged_at") else
                     f" reviewer={'／'.join(pr['reviewers']) or '無'}")
            lines.append(f"- **PR #{pr['number']}** {pr['state']}{extra}"
                         f"{' base=' + pr['base'] if pr.get('base') not in (None,'main') else ''}"
                         f"{stuck}")
        for wt in local:
            marks = []
            if wt["dirty"]: marks.append("**工作區有未提交變更**")
            if wt["unpushed"]: marks.append(f"未推 {wt['unpushed']} 個 commit")
            lines.append(f"- **本地** `{wt['branch']}` {' '.join(marks) or '乾淨'}")

        fam = rec.get("family") or {}
        parent, subs = fam.get("parent"), fam.get("subtasks") or []
        if parent:
            sibs = parent.get("siblings") or []
            lines.append(f"- **母單** `{parent['id']}` [{parent['status']}] "
                         f"{(parent['title'] or '')[:40]}（共 {len(sibs)} 張子單）")
            for sib in sibs:
                mark = "**←本單**" if sib["id"] == row["ticket"] else ""
                lines.append(f"    - `{sib['id']}` [{sib['status']}] "
                             f"{(sib['title'] or '')[:44]} {mark}")
        if subs:
            lines.append(f"- **子單**（{len(subs)} 張）")
            for sub in subs:
                who = "／".join(sub["assignees"]) or "無人認領"
                lines.append(f"    - `{sub['id']}` [{sub['status']}] "
                             f"{(sub['title'] or '')[:44]}　{who}")
        if fam.get("linked"):
            lines.append(f"- **關聯單** {'　'.join('`'+x+'`' for x in fam['linked'])}")

        recent = cm.get("recent") or []
        if recent:
            lines += ["", "  最近的動態（舊 → 新）："]
            for c in recent:
                lines.append(f"  - {c['by']}：{c['text'][:150]}")

        pre = rec.get("preliminary") or {}
        if pre:
            lines += ["", f"- **我的初步判斷**：{pre.get('suggest')}"
                          f"（{pre.get('why','')[:110]}）"
                      + (f"　⚠ {pre['caveat']}" if pre.get("caveat") else "")]
        lines.append(f"- **最終判斷是你的**——程式沒把握的原因：{'；'.join(row['reasons'])}")
else:
    lines.append("（無，來源狀態已對齊）")

if stage == 1:
    lines += ["", f"## 其餘 {len(certain)} 筆（等第 1 步完成才處理）", ""]
    lines += render_rows(certain, COLUMNS) if certain else ["（無）"]
else:
    pickable = [i for i in certain if i.get("ticket")]
    others = [i for i in certain if not i.get("ticket")]
    lines += ["", f"## 第 2 步：挑任務（回覆單號，可多筆）", ""]
    lines += render_rows(pickable, COLUMNS) if pickable else ["（無可挑選的單）"]
    if others:
        lines += ["", f"### 無單號的分支（{len(others)}）", ""]
        lines += render_rows(others, COLUMNS)

sessions = data.get("sessions") or []
if sessions:
    lines += ["", "## Session", ""]
    for session in sessions:
        bits = []
        if session.get("blocked_since"):
            waiting = (session.get("waiting_on") or {}).get("tool", "?")
            bits.append(f"**卡在 {waiting}**")
        if session.get("intent_drift"):
            bits.append("**收到板外指示**")
        summary = " ".join((session.get("last_output") or "").split())[:70]
        lines.append(f"- `{session.get('name')}` {session.get('state','')} "
                     f"{' '.join(bits)} — {summary}")

orphans = [i for i in data["items"]
           if not (i.get("prs") or i.get("merged_prs")) and not i.get("ticket")]
if orphans:
    lines += ["", "## 孤兒分支（無單號、無 PR）", ""]
    for item in orphans:
        lines.append(f"- {', '.join(item.get('branches') or [])}"
                     + ("（工作區有未提交變更）" if item.get("dirty") else ""))

if data.get("issues_without_ticket"):
    lines += ["", "## 無 CU 單號的 issue（master 從一開始就在 GitHub）", "",
              "  " + " ".join(data["issues_without_ticket"][:15])]

if p0:
    lines += ["", "## P0：票面宣稱已上線，四項檢查全指向程式不在 main"]
    for item in p0:
        lines.append(f"- `{item['ticket']}` 票={item['clickup_claim']} 證據={item['observed']} "
                     f"分支×{len(item['branches'])}")
if blocked:
    lines += ["", "## 卡住的 session"]
    for session in blocked:
        waiting = session.get("waiting_on") or {}
        lines.append(f"- `{session['session_id'][:8]}` 自 {session['blocked_since']} 起，"
                     f"卡在 {waiting.get('tool')}：{str(waiting.get('input'))[:80]}")

if behind:
    lines += ["", "## 平台落後（安全，待回寫）"]
    for item in behind:
        lines.append(f"- `{item['ticket']}` 票={item['clickup_claim']} → 應為 {item['observed']}")
if data.get("branch_violations"):
    lines += ["", "## 分支規則違規（僅 Leon）"]
    for violation in data["branch_violations"]:
        lines.append(f"- {violation['rule']}")

open(report_path, "w").write("\n".join(lines) + "\n")

# 通知內容要能單獨行動——「CF1009 標 ready to prod 但程式不在 main」勝過「盤點完成」
message = None
if p0:
    first = p0[0]
    message = (f"{first['ticket']} 標 {first['clickup_claim']} 但程式不在 main"
               + (f"（另有 {len(p0)-1} 筆）" if len(p0) > 1 else ""))
elif blocked:
    first = blocked[0]
    tool = (first.get("waiting_on") or {}).get("tool", "?")
    message = f"{len(blocked)} 個 session 卡住，最舊的卡在 {tool}"
# needs_confirmation 不發通知——那是「有空再看」，不是「現在要行動」

if message:
    subprocess.run(["osascript", "-e",
                    f'display notification "{message}" with title "dispatch"'],
                   capture_output=True)
    print(f"NOTIFY: {message}")
else:
    print("無 P0、無卡住的 session，無聲落檔")
PY

echo "報告：$OUT_DIR/$STAMP-report.md"
