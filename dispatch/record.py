#!/usr/bin/env python3
"""單一任務的完整狀態紀錄——把所有能幫助判斷的都放進來。

分四類：平台宣稱（ClickUp）／人的動向（留言）／程式事實（GitHub + git）／
執行現況（session）。每個欄位都標明取得方式，拿不到的明說拿不到。
"""
import json
import re
import subprocess
import urllib.request

import clickup
import config

REPO = config.REPO
# 單一來源在 pool.QA_VERIFIED——寫法不只一種（in／on），別在這裡另立一份
import pool as _pool
QA_VERIFIED = _pool.QA_VERIFIED
# Claude Bot 會在留言裡貼初步研判。ClickUp 公開 API 沒有 activity 端點
# （/history、/activity 皆 404），但 bot 的結論本來就是留言，撈得到。
BOT_AUTHORS = ("Claude Bot",)
_BOT_FIELDS = {
    "domain": re.compile(r"研判領域[：:]\s*(?P<v>[^\n（(]+)"),
    "confidence": re.compile(r"信心\s*(?P<v>\d+)\s*%"),
    "cause": re.compile(r"可能原因[：:]\s*(?P<v>[^\n]+)"),
    "files": re.compile(r"相關檔案[：:]\s*(?P<v>[^\n]+)"),
    "reason": re.compile(r"研判理由[：:]\s*(?P<v>[^\n]+)"),
}
# CS 開票的人（依 skill yaml 的 bug-inbox 規則：CS 開的不論 assignee 都算）。
# 從 config clickup.cs_creators 讀；沒設＝沒有人被當成 CS（from_cs 一律 False，不會誤收別人的票）。
CS_CREATORS = tuple(config.get("clickup.cs_creators", []) or ())


def _me_id():
    """我的 ClickUp user id：config scope.me_clickup_id → clickup.user_id；都沒設＝空字串＝沒有票算「指派給我」。"""
    return str(config.get("scope.me_clickup_id", "") or config.get("clickup.user_id", "") or "")


def _gh(args):
    out = subprocess.run(["gh", *args], cwd=REPO, capture_output=True, text=True, timeout=90)
    return out.stdout if out.returncode == 0 else ""


def _git(args, cwd=REPO):
    out = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=60)
    return out.stdout.strip() if out.returncode == 0 else ""


def _clickup(path):
    token = clickup._token()
    if not token:
        return None
    request = urllib.request.Request(f"{clickup.API}{path}", headers={"Authorization": token})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except Exception:
        return None


def _comment_signals(ticket, me="Leon Li"):
    """留言能給的三件事：誰最後說話、QA 驗過沒、誰在等誰。

    注意：這是**代理訊號**。ClickUp 公開 API 沒有 history 端點
    （v3 → 404、time_in_status → 403），所以「誰改的狀態」拿不到，
    只能用「誰最後留言」與「有沒有 QA 驗證標記」逼近。
    """
    data = _clickup(f"/task/{ticket}/comment")
    if data is None:
        return {"available": False, "why": "留言讀取失敗"}
    comments = data.get("comments") or []
    qa_verified, last_by_me, last_by_other, bot = None, None, None, None
    for comment in comments:                      # 新到舊
        who = (comment.get("user") or {}).get("username")
        text = comment.get("comment_text") or ""
        if who in BOT_AUTHORS and bot is None:
            parsed = {}
            for field, pattern in _BOT_FIELDS.items():
                matched = pattern.search(text)
                if matched:
                    parsed[field] = matched.group("v").strip()[:200]
            bot = {"at": comment.get("date"), "by": who,
                   **parsed,
                   "raw": " ".join(text.split())[:300]}
        matched = QA_VERIFIED.search(text)
        if matched and qa_verified is None:
            qa_verified = {"by": who, "env": matched.group("env"), "at": comment.get("date")}
        if who == me and last_by_me is None:
            last_by_me = comment.get("date")
        if who != me and last_by_other is None:
            last_by_other = {"who": who, "at": comment.get("date"),
                             "text": " ".join(text.split())[:120]}
    # 最近幾則留言＝這張單可得的 activity 軌跡（ClickUp 公開 API 沒有
    # activity/history 端點，留言是唯一能看到「發生過什麼」的來源）。
    #
    # **ClickUp 回的是新到舊。** 呈現時一律反轉成時間順序——2026-08-31 因為
    # 照原順序印，把「PM 提規格 → Dev 說做不到 → PM 收回給 PM」讀成
    # 「PM 收回 → Dev 說做不到 → PM 提規格」，結論完全相反。
    recent = []
    for comment in reversed(comments[:5]):          # 舊 → 新
        recent.append({
            "by": (comment.get("user") or {}).get("username"),
            "at": comment.get("date"),
            "text": " ".join((comment.get("comment_text") or "").split())[:220],
        })

    return {
        "available": True,
        "count": len(comments),
        "recent": recent,
        "qa_verified": qa_verified,                     # 你的規則靠這個
        "last_comment_by": (comments[0].get("user") or {}).get("username") if comments else None,
        # 只判斷得出「對方在你之後留言」——判斷不出那是提問還是回報。
        # 實測 TICKET-1：a teammate 最後說「已經修正」，是回報不是問題，
        # 卻被舊的 waiting_on_me 標成「在等你回」。所以改成中性命名，
        # 並且**一定要把對方原話印出來**讓人自己判斷。
        "replied_after_me": bool(last_by_other and (not last_by_me
                                 or float(last_by_other["at"]) > float(last_by_me))),
        "their_last": last_by_other,
        # Claude Bot 的初步研判——**是參考不是結論**，它自己也標了信心值
        "bot_triage": bot,
    }


# GitHub 的資料只抓一次、全部快取起來。原本每張票各打一次
# `gh pr list --search`，6 張票就讓盤點從 55 秒變成 600 秒以上——
# search API 很慢，而且板子早就載入過同一批資料。
_GH_CACHE = {}


def prefetch_github(limit=300):
    """一次抓完所有帶 CU 單號的 PR 與 issue，之後全部從記憶體查。"""
    if _GH_CACHE:
        return _GH_CACHE
    prs = json.loads(_gh(["pr", "list", "--state", "all", "--limit", str(limit), "--json",
                          "number,title,state,isDraft,reviewDecision,reviewRequests,"
                          "mergeStateStatus,baseRefName,mergedAt,url"]) or "[]")
    issues = json.loads(_gh(["issue", "list", "--state", "all", "--limit", str(limit), "--json",
                             "number,title,state,stateReason,url"]) or "[]")
    ticket_re = re.compile(r"86[a-z0-9]{7}")
    by_ticket = {}
    for kind, rows in (("prs", prs), ("issues", issues)):
        for row in rows:
            for ticket in set(ticket_re.findall(row.get("title") or "")):
                by_ticket.setdefault(ticket, {"prs": [], "issues": []})[kind].append(row)
    _GH_CACHE.update(by_ticket)
    return _GH_CACHE


def _github(ticket):
    """issue 與 PR 的細狀態。PR 只給 OPEN/MERGED 不夠——實測他 6 個 open PR
    有 4 個沒指定 reviewer，那才是 PR 躺著不動的原因。"""
    cached = prefetch_github().get(ticket) or {"prs": [], "issues": []}
    prs, issues = cached["prs"], cached["issues"]
    shaped = []
    for pr in prs:
        # CI 結果批次查不到（statusCheckRollup 會讓清單查詢變很慢），
        # 只對還開著的 PR 個別補——已合併的 CI 結果沒有行動價值。
        failed = []
        if pr.get("state") == "OPEN":
            raw = _gh(["pr", "view", str(pr["number"]), "--json", "statusCheckRollup"])
            try:
                checks = (json.loads(raw) or {}).get("statusCheckRollup") or []
            except ValueError:
                checks = []
            failed = [c.get("name") for c in checks
                      if c.get("conclusion") in ("FAILURE", "TIMED_OUT", "CANCELLED")]
        reviewers = [r.get("login") for r in pr.get("reviewRequests") or []]
        shaped.append({
            "number": pr["number"], "state": pr["state"], "draft": pr.get("isDraft"),
            "base": pr.get("baseRefName"), "merged_at": (pr.get("mergedAt") or "")[:10],
            "reviewers": reviewers,
            "review_decision": pr.get("reviewDecision"),
            "conflict": pr.get("mergeStateStatus") == "DIRTY",
            "ci_failed": failed,
            # 這一欄是給人看的「為什麼它不動」
            "why_stuck": ("沒指定 reviewer" if pr["state"] == "OPEN" and not reviewers
                          else "CI 紅" if failed
                          else "有衝突" if pr.get("mergeStateStatus") == "DIRTY"
                          else "已核准可合" if pr.get("reviewDecision") == "APPROVED"
                          else None),
            "url": pr.get("url"),
        })
    return {"issues": issues, "prs": shaped}


def _local(ticket):
    """本地工作區：挑任務前必須知道有沒有沒收乾淨的東西。"""
    found = []
    for line in _git(["worktree", "list", "--porcelain"]).split("\n\n"):
        path = branch = None
        for row in line.splitlines():
            if row.startswith("worktree "):
                path = row.split(" ", 1)[1]
            elif row.startswith("branch "):
                branch = row.split(" ", 1)[1].replace("refs/heads/", "")
        if not path or not branch or ticket not in branch:
            continue
        found.append({
            "branch": branch, "path": path,
            "dirty": bool(_git(["status", "--porcelain"], cwd=path)),
            "unpushed": len([x for x in _git(["log", "--oneline",
                                              "origin/main..HEAD"], cwd=path).splitlines() if x]),
        })
    return found


def preliminary(rec):
    """初步判斷——**是建議不是結論**，最終判斷是 Leon 的。

    只根據看得到的訊號給一個方向，並把理由寫出來讓他能推翻。
    """
    cu, cm = rec.get("clickup") or {}, rec.get("comments") or {}
    gh, local = rec.get("github") or {}, rec.get("local") or []
    prs = gh.get("prs") or []
    open_prs = [p for p in prs if p["state"] == "OPEN"]
    merged = [p for p in prs if p["state"] == "MERGED"]
    open_issues = [i for i in gh.get("issues") or [] if i["state"] == "OPEN"]

    qa = cm.get("qa_verified")
    if qa and not open_prs:
        return {"suggest": "可結案",
                "why": f"{qa['by']} 在 {qa['env']} 驗過，且無未合併的 PR",
                "caveat": f"{len(open_issues)} 個 issue 還開著" if open_issues else None}
    if open_prs:
        blocked = [p for p in open_prs if p.get("why_stuck")]
        if blocked:
            return {"suggest": "進行中（有東西卡住）",
                    "why": "；".join(f"#{p['number']} {p['why_stuck']}" for p in blocked),
                    "caveat": None}
        return {"suggest": "進行中（等 review）",
                "why": f"{len(open_prs)} 個 PR 開著且已指定 reviewer", "caveat": None}
    if merged and not qa:
        return {"suggest": "已合併但未經驗證",
                "why": f"{len(merged)} 個 PR 已合併，但沒有 QA 驗證紀錄",
                "caveat": "合併不等於這張單完成"}
    if local and any(w["dirty"] or w["unpushed"] for w in local):
        return {"suggest": "本地有未收乾淨的工作",
                "why": "；".join(f"{w['branch']}"
                                 + ("（未提交）" if w["dirty"] else f"（未推 {w['unpushed']}）")
                                 for w in local), "caveat": None}
    if not prs and not local:
        return {"suggest": "尚未開工", "why": "無分支、無 PR", "caveat": None}
    return {"suggest": "判不出來", "why": "訊號不足", "caveat": None}


def _family(task):
    """母單／子單／關聯單。遇到母單就把子單一起列出來——同一批 QA 測試單
    常常是一個母票掛十幾張子票，逐張看會失去全貌。"""
    subtasks = []
    for sub in task.get("subtasks") or []:
        subtasks.append({
            "id": sub.get("id"),
            "status": (sub.get("status") or {}).get("status"),
            "title": sub.get("name"),
            "assignees": [a.get("username") for a in sub.get("assignees") or []],
        })
    parent_id = task.get("parent")
    parent = None
    if parent_id:
        raw = _clickup(f"/task/{parent_id}?include_subtasks=true")
        if raw:
            parent = {
                "id": parent_id,
                "status": (raw.get("status") or {}).get("status"),
                "title": raw.get("name"),
                # 兄弟單：同一個母票下的其他票，判斷「這是一批的哪一張」
                "siblings": [{"id": s.get("id"),
                              "status": (s.get("status") or {}).get("status"),
                              "title": s.get("name")}
                             for s in (raw.get("subtasks") or [])],
            }
    return {
        "parent": parent,
        "subtasks": subtasks,
        "linked": [l.get("task_id") for l in task.get("linked_tasks") or []
                   if l.get("task_id") != task.get("id")],
    }


def build(ticket, me_id=None):
    me_id = _me_id() if me_id is None else str(me_id)
    task = _clickup(f"/task/{ticket}?include_subtasks=true")
    if not task:
        return {"ticket": ticket, "error": "ClickUp 讀取失敗"}
    assignees = [a.get("username") for a in task.get("assignees") or []]
    creator = (task.get("creator") or {}).get("username")
    return {
        "ticket": ticket,
        "title": task.get("name"),
        "url": task.get("url"),
        # ── 平台宣稱 ──
        "clickup": {
            "status": (task.get("status") or {}).get("status"),
            "list": (task.get("list") or {}).get("name"),
            "list_id": (task.get("list") or {}).get("id"),
            "space_id": (task.get("space") or {}).get("id"),
            "priority": (task.get("priority") or {}).get("priority"),
            "creator": creator,
            "from_cs": creator in CS_CREATORS,      # CS 開的不論 assignee 都算我的
            "assignees": assignees,
            "assigned_to_me": bool(me_id) and any(str(a.get("id")) == me_id for a in task.get("assignees") or []),
            "unassigned": not assignees,
            "parent": task.get("parent"),           # 是不是某張大單的一部分
            "created": task.get("date_created"),
            "updated": task.get("date_updated"),
            "time_spent_ms": task.get("time_spent"),
            "watchers": [w.get("username") for w in task.get("watchers") or []],
        },
        # ── 人的動向（代理訊號，非權威） ──
        "comments": _comment_signals(ticket),
        # ── 程式事實 ──
        "github": _github(ticket),
        "local": _local(ticket),
        "family": _family(task),
    }


def build_with_suggestion(ticket, me_id=None):
    rec = build(ticket, me_id)
    if "error" not in rec:
        rec["preliminary"] = preliminary(rec)
    return rec


if __name__ == "__main__":
    import sys
    for ticket in (sys.argv[1:] or ["86zz00010"]):
        print(json.dumps(build(ticket), ensure_ascii=False, indent=2))
