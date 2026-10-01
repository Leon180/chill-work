"""任務自動追蹤的「綁定層」：哪一隻貓追哪幾張單／issue／PR。

**不發明綁定。** 只用面板既有的兩個來源，每一條綁定都記下它是哪一種（`via`），畫面上照樣標出來：

| via | 來源 | 追什麼 |
|---|---|---|
| `intent` | `~/.claude/dispatch-intent.json` 的 `ticket`（派工時寫下的單號） | 那張單，以及 `/api/board` 裡同單號項目的 issue 與 OPEN 的 PR |
| `worktree` | session 的 cwd 最後一段 == `/api/board` 某項目的 worktree 目錄名 | 那個項目的單、issue、OPEN 的 PR |
| `transcript` | session 的 `tickets`（transcript 開頭提到的單號）含某項目的單號 | 同上——**只在這支 session 沒有派工單號時才用** |

**派工單號優先（2026-09-11 上線後的修正）**：`ed1cf4c4` 派工時漏寫 intent，prompt 裡順帶提到
「CF1036（86eyv0evz）」→ 被 transcript 規則綁去 86eyv0evz，自己的 86eyvaa9k 反而沒追，Leon 在那張單的留言
面板沒抓到。transcript 提到的單號是「順帶提過」，不是「在做這張」；有派工單號時就不再用它。

**與 graph.html 刻意不同的一處**：worktree 比對只收 cwd 在 `/.claude/worktrees/` 底下的。
實測 12 支 session 裡有 5 支的 cwd 是 repo 根目錄（`example-repo`），若照字面比對，
主 checkout 目前在哪條分支，這 5 支就全部被綁到那條分支的 PR 上——那是巧合不是綁定。

沒有任何一條命中的貓一律不追。已結案（closed）的貓也不追。
"""
import os
import re

TICKET_RE = re.compile(r"^(?:CU-)?([0-9a-z]{6,12})$")
ISSUE_RE = re.compile(r"^#?([0-9]{1,7})$")
CAT_RE = re.compile(r"^[0-9a-f]{8}$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}/[A-Za-z0-9_.-]{1,100}$")
WORKTREE_MARK = "/.claude/worktrees/"


def ticket_of(value):
    m = TICKET_RE.match(str(value or "").strip())
    return m.group(1) if m else ""


def _basename(path):
    return str(path or "").rstrip("/").split("/")[-1]


def _worktree_of(cwd):
    cwd = str(cwd or "")
    return _basename(cwd) if WORKTREE_MARK in cwd else ""


def _pr_numbers(item):
    out = []
    for pr in item.get("prs") or []:
        if not isinstance(pr, dict):
            continue
        n, state = pr.get("number"), str(pr.get("state") or "").upper()
        if isinstance(n, int) and 0 < n < 10_000_000 and state == "OPEN":
            out.append(n)
    return out


def _issue_numbers(item):
    out = []
    for ref in item.get("issues") or []:
        m = ISSUE_RE.match(str(ref))
        if m:
            out.append(int(m.group(1)))
    return out


VIA_LABEL = {"intent": "派工單號", "worktree": "worktree", "transcript": "transcript 提到"}


def started_epoch(value):
    """`claude agents` 的 startedAt → epoch 秒。認得毫秒、秒與 ISO 字串；認不得回 None（不猜）。"""
    if isinstance(value, bool) or value in (None, "", 0):
        return None
    if isinstance(value, (int, float)) or (isinstance(value, str) and value.strip().isdigit()):
        v = float(value)
        return v / 1000 if v > 1e11 else v
    try:
        from datetime import datetime
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def compute(cats, board_data, intents, agents, repo):
    """回 (by_cat, targets)。

    by_cat  = {cat_id: {"name", "group", "started", "targets": [target_id, …]}}
    targets = {target_id: {"source", "ref", "kind", "label", "url", "cats": [...],
                           "why": {cat: [說明…]}, "via": {cat: [intent|worktree|transcript…]}}}
    """
    board_data = board_data if isinstance(board_data, dict) else {}
    sessions = {str((se or {}).get("session_id") or "")[:8]: se for se in board_data.get("sessions") or []}
    agent_of = {str(a.get("id") or "")[:8]: a for a in (agents or []) if isinstance(a, dict)}
    items = [i for i in board_data.get("items") or [] if isinstance(i, dict)]
    repo_ok = bool(repo and REPO_RE.match(repo))
    by_cat, targets = {}, {}

    def bind(cat, tid, spec, via, why):
        t = targets.setdefault(tid, {**spec, "cats": [], "why": {}, "via": {}})
        if cat not in t["cats"]:
            t["cats"].append(cat)
        for key, value in (("why", why), ("via", via)):
            bucket = t[key].setdefault(cat, [])
            if value not in bucket:
                bucket.append(value)
        if tid not in by_cat[cat]["targets"]:
            by_cat[cat]["targets"].append(tid)

    def bind_item(cat, item, ticket, via, why):
        if ticket:
            bind(cat, f"cu:{ticket}", {"source": "clickup", "ref": ticket, "kind": "task", "label": f"CU-{ticket}",
                                       "url": f"https://app.clickup.com/t/{ticket}"}, via, why)
        if not repo_ok or not item:
            return
        for kind, nums in (("issue", _issue_numbers(item)), ("pr", _pr_numbers(item))):
            path = "pull" if kind == "pr" else "issues"
            for n in nums:
                bind(cat, f"gh:{repo}#{n}", {"source": "github", "ref": n, "kind": kind, "label": f"#{n}", "repo": repo,
                                             "url": f"https://github.com/{repo}/{path}/{n}"}, via, why)

    for cat in cats or []:
        cid = str((cat or {}).get("id") or "")
        if not CAT_RE.match(cid) or cat.get("group") == "closed":
            continue
        agent, se = agent_of.get(cid) or {}, sessions.get(cid) or {}
        by_cat[cid] = {"name": str(cat.get("name") or cid)[:80], "group": str(cat.get("group") or ""),
                       "started": started_epoch(agent.get("startedAt")), "targets": []}
        intent = intents.get(cid) if isinstance(intents, dict) else None
        own = ticket_of(intent.get("ticket")) if isinstance(intent, dict) else ""
        if own:
            bind_item(cid, None, own, "intent", "派工單號（dispatch-intent）")
        mentioned = set() if own else set(se.get("tickets") or [])     # 有派工單號就不用 transcript
        wt = _worktree_of(se.get("cwd") or agent.get("cwd"))
        for item in items:
            it = ticket_of(item.get("ticket"))
            if own and it == own:
                bind_item(cid, item, it, "intent", "派工單號（dispatch-intent）")
            elif wt and wt in (item.get("worktrees") or []):
                bind_item(cid, item, it, "worktree", f"worktree 相同（{wt}）")
            elif it and it in mentioned:
                bind_item(cid, item, it, "transcript", f"transcript 開頭提到 {it}（沒有派工單號時才用）")
        if not by_cat[cid]["targets"]:
            del by_cat[cid]
    return by_cat, targets


def read_intents(path=None):
    """讀 dispatch-intent.json。讀不到回 ({}, 錯誤訊息)——錯誤要顯示，不要吞。"""
    import json
    path = path or os.path.expanduser("~/.claude/dispatch-intent.json")
    try:
        with open(path) as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}, ""
    except (OSError, ValueError) as exc:
        return {}, f"讀不到 dispatch-intent.json：{exc}"
    return (data if isinstance(data, dict) else {}), ""
