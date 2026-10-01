#!/usr/bin/env python3
"""Local ground truth for the dispatch orchestrator. Read-only.

Emits JSON: {"sessions", "branches", "contention", "board"}

Design note: git is the only source of truth about code. ClickUp status and PR
state are *claims* about git. This script reports the git facts so the caller
can falsify those claims; it never reads ClickUp itself.
"""
import glob
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone

HOME = os.path.expanduser("~")
PROJECTS = os.path.join(HOME, ".claude", "projects")
BOARD_PATH = os.path.join(HOME, ".claude", "example-board.json")
import config

REPO = config.REPO
STALE_HOURS = 24

TICKET_RE = re.compile(r"\b(?:CU-)?(86[a-z0-9]{7})\b")
# 2026-09-03 實測：原本只有前四項，漏掉 84 支靜默失敗——
# "hit your session limit" 82 支（其中 82 支是 subagent，是目前最大的靜默失敗來源）、
# "Prompt is too long" 2 支。後者更陰險：它們的真實最後一則被 `len(text) > 40`
# 過濾掉，退回到更早的長訊息，看起來像「有豐富產物」。
DEAD_RE = re.compile(
    r"API Error|ENOTFOUND|Connection error|rate.?limit"
    r"|hit your session limit|Prompt is too long|context low",
    re.I,
)

# 每個功能都往同一個位置 append 的檔案。worktree 隔離不了它們——
# 衝突發生在 merge，不在工作區。這份清單就是 orchestrator 的爭用偵測範圍。
APPEND_POINTS = sorted(config.APPEND_POINTS)


def run(cmd, cwd=None, timeout=90):
    try:
        out = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return out.stdout if out.returncode == 0 else ""
    except Exception:
        return ""


def hours_since(iso):
    if not iso:
        return None
    try:
        then = datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    return round((datetime.now(timezone.utc) - then).total_seconds() / 3600, 1)


# ---------------------------------------------------------------- sessions

def block_text(message):
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(b.get("text", "") for b in content
                        if isinstance(b, dict) and b.get("type") == "text")
    return ""


def is_human_turn(text):
    if not text or text.startswith("<") or text.startswith("Caveat"):
        return False
    head = text[:80]
    return "system-reminder" not in head and "Base directory for this skill" not in head


def read_transcript(session_id):
    matches = glob.glob(os.path.join(PROJECTS, "**", f"{session_id}.jsonl"), recursive=True)
    if not matches:
        return {}
    humans, assistants, last_ts, planned, edited = [], [], None, False, False
    tool_uses = 0
    true_last = ""
    with open(matches[0], errors="replace") as handle:
        for line in handle:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("timestamp"):
                last_ts = event["timestamp"]
            message = event.get("message")
            if not isinstance(message, dict):
                continue
            if event.get("type") == "user":
                text = block_text(message).strip()
                if is_human_turn(text):
                    humans.append(text)
            elif event.get("type") == "assistant":
                text = block_text(message).strip()
                if text:
                    true_last = text     # 不套 >40 過濾。死因訊息常常很短,
                                         # 用過濾後的版本會看不到 session 是怎麼死的。
                if len(text) > 40:
                    assistants.append(text)
                for b in message.get("content") or []:
                    if isinstance(b, dict) and b.get("type") == "tool_use":
                        tool_uses += 1
                        if b.get("name") in ("ExitPlanMode", "EnterPlanMode"):
                            planned = True
                        if b.get("name") in ("Edit", "Write", "NotebookEdit"):
                            edited = True
    last_assistant = assistants[-1] if assistants else ""
    joined = " ".join(humans[:3]) + " " + " ".join(assistants[:2])
    return {
        "turns": len(humans),
        "last_activity": last_ts,
        "idle_hours": hours_since(last_ts),
        "first_instruction": humans[0][:200] if humans else "",
        "last_instruction": humans[-1][:200] if humans else "",
        "last_output": last_assistant[:300],
        # 真實長度。`last_output` 已被截成 300 字,拿它測「回報是否過短」恆為真。
        "last_output_len": len(last_assistant),
        "tickets": sorted(set(TICKET_RE.findall(joined))),
        # 死因判定要用未過濾的最後一則。過濾版會漏掉 "hit your session limit" 這種短訊息。
        "died_on_error": bool(DEAD_RE.search(true_last[:300]) or DEAD_RE.search(last_assistant[:200])),
        "true_last": true_last[:200],
        "planned_first": planned,
        "wrote_files": edited,
        "tool_uses": tool_uses,
    }


# 假成功的判準。經過兩輪調整,以下是**被實測淘汰的三個版本**與淘汰理由——
# 寫下來是為了讓下一個人不要再走一遍。
#
# v1「wrote_files=False」——假陽性 24%。「沒有 Write/Edit 但 tool_use > 5」的 28 支
#    抽樣全是真正完成的純調查任務（驗證報告當訊息交出、CI 根因分析、誠實回報查無資料、
#    透過 Gmail MCP 建草稿——MCP 副作用也不在 Edit/Write 偵測範圍）。
#
# v2「tool_uses <= 4 且 len(last_output) < 400」——247 支判出 115 支(47%)。
#    因為 `last_output` 已被截成 300 字,拿它測「過短」恆為真。
#
# v3「tool_uses <= 4 且 last_output_len < 200 或 STALL_RE」——降到 27 支,但實測三個致命問題:
#    (a) **抓不到觸發整條補丁的那個案例**。該 subagent 的真實最後一則是 458 字的
#        「搜尋代理已在背景運行。我啟動了 search-specialist…結果會在幾分鐘內以通知形式送回」
#        ——長度不短、STALL_RE 也不命中。正則是照事後的口述摘要寫的,不是照 transcript 原文。
#    (b) **漏掉真正的 worker 假成功**。0bdcdf5e：正式契約派工、**12 次 tool_use**、31 秒、
#        零文字零檔案,被 `tool_uses <= 4` 放掉判成 stale。
#    (c) **200 字切穿了成長日誌家族**（158/213/259/334/407/432 字）,同一種任務只因為
#        那天寫短了 55 字就換標籤。敏感度掃描顯示 200 坐在約 +1支/50字 的緩坡上,不是平台。
#    另外 tool_uses 這一維淨效益為 0：上限從 4 拉到無限大只多 2 支,一支真陽性一支假陽性。
#    STALL_RE 的邊際貢獻也是 0（會走到那行的集合是空的）,而它的底噪打在 `rd in progress`
#    ——ClickUp 的狀態字面值,正好出現在這個分類器唯一服務的那條工作線的產出裡。
#
# **v4（現行）：完全沒產出實質訊息,且沒寫檔,且已停下。** 只有一維,唯一的平台區
# （敏感度掃描 [1,50] 字穩定 16 支）。它抓得到 0bdcdf5e,碰不到任何裁決型或日誌型任務。
#
# ⚠️ **它抓不到觸發本補丁的那個案例,而且沒有任何機械訊號抓得到**——那則回報看起來
# 完全像正常的中間進度。這一點不要粉飾:這條防線擋的是「什麼都沒產出」,
# 不是「產出看起來合理但其實沒做事」。後者目前只能靠人在收到報告時判斷。


def classify_session(row):
    if row.get("died_on_error"):
        return "dead"
    if row.get("wrote_files") and not row.get("planned_first"):
        return "unplanned-write"
    # 必須排在 stale 之前。排在後面的話，任何已 idle 的 session 都會先被 stale
    # 攔截，這條分支永遠執行不到＝死碼。
    if _looks_like_no_deliverable(row):
        return "no-deliverable"
    idle = row.get("idle_hours")
    if idle is not None and idle > STALE_HOURS:
        return "stale"
    return "live"


def _looks_like_no_deliverable(row):
    """已經停下來、沒寫檔、而且從頭到尾沒產出任何實質訊息。

    `last_output_len` 來自 `assistants`,那個清單只收 >40 字的訊息。所以 0 的語意是
    「整場沒有一則超過 40 字的回覆」——不是「最後一則很短」。這正是要抓的東西。
    刻意不看 tool_uses：實測那一維淨效益為 0,而且會把 0bdcdf5e 那種
    「跑了 12 次工具卻什麼都沒說」的真陽性擋掉。
    """
    idle = row.get("idle_hours")
    if idle is None or idle <= STALE_HOURS:
        return False          # 還在跑就不判，避免打斷正常工作
    if row.get("wrote_files"):
        return False          # 有產物就不是假成功
    return (row.get("last_output_len") or 0) == 0


def sessions():
    raw = run(["claude", "agents", "--json"])
    try:
        live = json.loads(raw) if raw.strip() else []
    except ValueError:
        live = []
    rows = []
    for entry in live:
        row = {
            "session_id": entry.get("sessionId"),
            "pid": entry.get("pid"),
            "name": entry.get("name"),
            "cwd": entry.get("cwd"),
        }
        row.update(read_transcript(entry.get("sessionId", "")))
        row["state"] = classify_session(row)
        rows.append(row)
    return rows


# ---------------------------------------------------------------- branches

def pr_for_branch(branch):
    """Latest PR for this head branch. MERGED is how we know a squash landed —
    the commit hash changes, so ancestry alone gives a false negative."""
    raw = run(["gh", "pr", "list", "--head", branch, "--state", "all", "--limit", "5",
               "--json", "number,state,isDraft,reviewDecision,reviewRequests,baseRefName,updatedAt"],
              cwd=REPO)
    try:
        prs = json.loads(raw) if raw.strip() else []
    except ValueError:
        return None
    if not prs:
        return None
    pr = sorted(prs, key=lambda p: p.get("updatedAt") or "")[-1]
    return {
        "number": pr.get("number"),
        "state": pr.get("state"),
        "draft": pr.get("isDraft"),
        "base": pr.get("baseRefName"),
        "review_decision": pr.get("reviewDecision"),
        "reviewers": [r.get("login") for r in pr.get("reviewRequests") or []],
    }


def nearest_base(path):
    """分支可能從 main 或 develop 切出去。取「較晚」的那個 merge-base——
    用 origin/main 當唯一基準，會把 develop 上別人的變更算成這條分支改的。"""
    best, best_ts = None, -1
    for ref in ("origin/main", "origin/develop"):
        mb = run(["git", "-C", path, "merge-base", "HEAD", ref]).strip()
        if not mb:
            continue
        ts = run(["git", "-C", path, "show", "-s", "--format=%ct", mb]).strip()
        ts = int(ts) if ts.isdigit() else -1
        if ts > best_ts:
            best, best_ts = mb, ts
    return best


def branches():
    run(["git", "fetch", "origin", "main", "develop", "--quiet"], cwd=REPO)
    rows = []
    for chunk in run(["git", "worktree", "list", "--porcelain"], cwd=REPO).split("\n\n"):
        path = branch = None
        for line in chunk.splitlines():
            if line.startswith("worktree "):
                path = line.split(" ", 1)[1]
            elif line.startswith("branch "):
                branch = line.split(" ", 1)[1].replace("refs/heads/", "")
        if not path or not branch or branch in ("main", "develop"):
            continue
        head = run(["git", "-C", path, "rev-parse", "HEAD"]).strip()
        base = nearest_base(path)
        changed = [f for f in run(
            ["git", "-C", path, "diff", "--name-only", base, "HEAD"]).splitlines() if f.strip()]
        pr = pr_for_branch(branch)
        on_main = bool(pr and pr["state"] == "MERGED") or subprocess.run(
            ["git", "-C", path, "merge-base", "--is-ancestor", head, "origin/main"],
            capture_output=True).returncode == 0
        on_develop = subprocess.run(
            ["git", "-C", path, "merge-base", "--is-ancestor", head, "origin/develop"],
            capture_output=True).returncode == 0
        rows.append({
            "worktree": os.path.basename(path),
            "path": path,
            "branch": branch,
            "tickets": sorted(set(TICKET_RE.findall(branch))),
            "dirty": bool(run(["git", "-C", path, "status", "--porcelain"]).strip()),
            "changed_files": changed,
            "touched_append_points": sorted(set(changed) & set(APPEND_POINTS)),
            "on_main": on_main,
            "on_develop": on_develop,
            "pr": pr,
        })
    return rows


def contention(rows):
    """Which branches queue up behind the same append point.
    Only reports points touched by 2+ branches that have NOT landed on main."""
    live = [r for r in rows if not r["on_main"]]
    out = {}
    for point in APPEND_POINTS:
        holders = [r["branch"] for r in live if point in r["touched_append_points"]]
        if len(holders) > 1:
            out[point] = sorted(holders)
    return out


def load_board():
    if not os.path.exists(BOARD_PATH):
        return {"items": {}}
    try:
        with open(BOARD_PATH) as handle:
            return json.load(handle)
    except ValueError:
        return {"items": {}}


if __name__ == "__main__":
    rows = branches()
    json.dump({
        "sessions": sessions(),
        "branches": rows,
        "contention": contention(rows),
        "board": load_board(),
        "board_path": BOARD_PATH,
    }, sys.stdout, ensure_ascii=False, indent=2)
