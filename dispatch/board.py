#!/usr/bin/env python3
"""把各來源接成一張板子：session / branch / PR / issue / ClickUp / 部署證據。

主鍵依序 fallback：CU 單號 → GitHub issue 編號 → 分支名。
不可假設每筆工作都有 CU 單號（實測 38 張 open issue 中 12 張有），
也不可假設 issue 都沒有。
"""
import json
import os
import re
import subprocess
import sys
import time

import branch_rules
import clickup
import config
import record as record_mod
import evidence as evidence_mod
import reconcile
import state as state_mod

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "hooks"))
import _common as hook_events

REPO = branch_rules.REPO
COST_LOG = os.path.expanduser("~/.claude/example-board-cost.jsonl")
_PROVABLE_ENVS = frozenset()
TICKET_RE = re.compile(r"\b(?:CU-)?(86[a-z0-9]{7})\b")
# cd.yml 自動開的部署核准 issue，是部署證據、不是待辦
_APPROVAL_NOISE = re.compile(r"Manual approval required", re.I)


def _gh(args, timeout=90):
    try:
        out = subprocess.run(["gh", *args], cwd=REPO, capture_output=True,
                             text=True, timeout=timeout)
        return out.stdout if out.returncode == 0 else ""
    except Exception:
        return ""


def issues():
    """Leon 相關的 open issue。過濾掉部署核准 issue（那是證據不是待辦）。"""
    raw = _gh(["issue", "list", "--state", "open", "--limit", "100",
               "--json", "number,title,state,stateReason,assignees,updatedAt,url"])
    try:
        rows = json.loads(raw) if raw.strip() else []
    except ValueError:
        return []
    out = []
    for row in rows:
        if _APPROVAL_NOISE.search(row.get("title") or ""):
            continue
        found = TICKET_RE.findall(row.get("title") or "")
        out.append({**row, "tickets": sorted(set(found))})
    return out


def merged_prs_for(ticket):
    """該單號**已合併**的 PR。

    這是 2026-08-31 抓到的一個假警報根因：板子以單號為主鍵、證據卻只取自
    worktree 裡的分支。已合併 PR 的 worktree 早就刪了，所以一張「主修正已上線、
    額外加固被放棄」的票，會只看到被放棄的那條分支而被誤判成「票在說謊」。
    CF1009 就是這樣被誤標成 P0（#6765 已合併，#6775 被放棄）。
    """
    raw = _gh(["pr", "list", "--search", f"CU-{ticket} in:title", "--state", "merged",
               "--limit", "20", "--json", "number,title,mergedAt,mergeCommit"])
    try:
        return json.loads(raw) if raw.strip() else []
    except ValueError:
        return []


def _deployed_envs(worktree, head, tags):
    """該 commit 已被證實部署到的環境。tag 不在本機就跳過，不臆測。"""
    reached = set()
    for env, info in (tags or {}).items():
        git_tag = branch_rules._as_git_tag(info["tag"])
        if not git_tag:
            continue
        exists = subprocess.run(["git", "rev-parse", "-q", "--verify", git_tag],
                                cwd=REPO, capture_output=True)
        if exists.returncode != 0:
            continue
        ok = subprocess.run(["git", "merge-base", "--is-ancestor", head, git_tag],
                            cwd=worktree, capture_output=True)
        if ok.returncode == 0:
            reached.add(env)
    return reached


def fold_events(events):
    """把 append-only 的 hook 事件摺疊成每個 session 的最新狀態。

    事件檔是按時間 append 的，所以後到的覆蓋先到的。`stop` 代表該回合結束，
    因此會清掉阻塞狀態——卡在權限提示時 turn 還沒結束，Stop 不會發。
    """
    by_session = {}
    for event in events:
        session_id = event.get("session_id")
        if not session_id:
            continue
        row = by_session.setdefault(session_id,
                                    {"session_id": session_id, "cwd": event.get("cwd")})
        kind = event.get("kind")
        if kind == "notification":
            if event.get("blocked"):
                row["blocked_since"] = event["ts"]
                row["blocked_kind"] = event.get("notification_type")
            else:
                row["idle_since"] = event["ts"]
        elif kind == "permission_request":
            row["waiting_on"] = {"tool": event.get("tool_name"),
                                 "input": (event.get("tool_input") or "")[:160]}
        elif kind == "stop":
            row["last_output"] = event.get("last_output")
            row["last_stop_at"] = event["ts"]
            for cleared in ("blocked_since", "blocked_kind", "waiting_on"):
                row.pop(cleared, None)
            if event.get("tickets"):
                row["tickets"] = event["tickets"]
        elif kind == "user_prompt" and event.get("user_message"):
            row["last_human_input"] = event["user_message"]
            row["last_human_input_at"] = event["ts"]
    return by_session


# 把「我確定」與「我猜的」分開。只有 confirmed 的事實可以被當成結論輸出；
# 其餘一律進待確認清單去問 Leon。這是 2026-08-31 的教訓：
# 四筆假落差全部來自「程式對某件事沒把握卻仍然斷言」。
CONFIRMED = "confirmed"       # 直接觀測到的事實，可以斷言
NEEDS_CONFIRMATION = "needs_confirmation"   # 有跡象但推論不了，要問人


def _confidence(row):
    """這一列的判定有多少把握。沒把握的不准當結論用。

    只在「**想斷言但沒把握**」時才要求確認。完全沒有平台宣稱的項目（例如沒有
    CU 單號的分支）不算不確定——沒有斷言就沒有東西要被確認，那是噪音。
    """
    if row.get("clickup_claim") is None:
        # 沒有宣稱可比對，這一列只是「有這條分支」的事實陳述
        return {"level": CONFIRMED, "reasons": []}

    reasons = []
    if row.get("merged_prs"):
        reasons.append("已有合併的 PR——證明有進行，但進行中／已完成需人判斷")
    if row.get("divergence") == state_mod.UNKNOWN:
        reasons.append("缺少可證明的證據來源，無法判定落差")
    if not reasons:
        return {"level": CONFIRMED, "reasons": []}
    return {"level": NEEDS_CONFIRMATION, "reasons": reasons}


def _merge_by_ticket(items):
    """同一單號的多條分支收成一列。

    86eyne7b4 有 5 條分支，不該在落差清單裡出現 5 次。證據取「最進階」的那條
    ——只要有一條分支上了 prod，這張單的工作就是在 prod 上。
    """
    grouped, order = {}, []
    for item in items:
        key = item["key"]
        if key not in grouped:
            grouped[key] = {**item, "branches": [], "worktrees": [], "prs": []}
            order.append(key)
        row = grouped[key]
        row["branches"].append(item["branch"])
        row["worktrees"].append(item["worktree"])
        if item.get("pr"):
            row["prs"].append(item["pr"])
        row["deployed_envs"] = sorted(set(row.get("deployed_envs", [])) |
                                      set(item.get("deployed_envs", [])))
        row["issues"] = sorted(set(row.get("issues", [])) | set(item.get("issues", [])))
        row["touched_append_points"] = sorted(
            set(row.get("touched_append_points", [])) | set(item["touched_append_points"]))
        row["dirty"] = row.get("dirty") or item["dirty"]
        row["title"] = row.get("title") or item.get("title")
        row["merged_prs"] = sorted(set(row.get("merged_prs", [])) | set(item.get("merged_prs", [])))
        # 證據取最進階
        if state_mod.rank(item["observed"]) > state_mod.rank(row["observed"]):
            row["observed"] = item["observed"]
    merged = []
    for key in order:
        row = grouped[key]
        for dropped in ("branch", "worktree", "pr"):
            row.pop(dropped, None)
        row["divergence"] = state_mod.divergence(row["clickup_claim"], row["observed"],
                                                 provable_envs=_PROVABLE_ENVS)
        row["confidence"] = _confidence(row)
        merged.append(row)
    return merged


def _key_for(branch_row, issue_rows):
    """主鍵：CU 單號 → issue 編號 → 分支名。"""
    if branch_row["tickets"]:
        return branch_row["tickets"][0]
    for issue in issue_rows:
        if issue["tickets"] and set(issue["tickets"]) & set(branch_row["tickets"]):
            return f"#{issue['number']}"
    return branch_row["branch"]


def relations(branch_rows, issue_rows):
    """三類邊，全部機械推導、免人工維護。"""
    edges = []
    by_ticket = {}
    for row in branch_rows:
        for ticket in row["tickets"]:
            by_ticket.setdefault(ticket, []).append(row["branch"])
    for ticket, names in by_ticket.items():
        if len(names) > 1:
            edges.append({"kind": "same_ticket", "ticket": ticket, "members": sorted(names)})

    issues_by_ticket = {}
    for issue in issue_rows:
        for ticket in issue["tickets"]:
            issues_by_ticket.setdefault(ticket, []).append(f"#{issue['number']}")
    for ticket, nums in issues_by_ticket.items():
        if len(nums) > 1:
            edges.append({"kind": "issue_of_ticket", "ticket": ticket, "members": sorted(nums)})

    for row in branch_rows:
        pr = row.get("pr")
        if pr and pr.get("base") and pr["base"] not in ("main", "develop"):
            edges.append({"kind": "stacked_on", "branch": row["branch"],
                          "base": pr["base"], "pr": pr.get("number")})
    return edges


def build(clickup_status_by_ticket=None, keywords_by_ticket=None):
    """組板子。

    clickup_status_by_ticket 不給就自己從分支名與 issue 標題蒐集單號後去查
    （走 REST，不走 MCP）。keywords_by_ticket 不給就用 config 的迴歸案例。
    """
    started = time.time()
    local = {"sessions": reconcile.sessions(), "branches": reconcile.branches()}
    local["contention"] = reconcile.contention(local["branches"])
    issue_rows = issues()
    tags = branch_rules.deployed_tags()

    if clickup_status_by_ticket is None:
        found = set()
        for row in local["branches"]:
            found.update(row["tickets"])
        for issue in issue_rows:
            found.update(issue["tickets"])
        clickup_status_by_ticket = clickup.statuses_for(sorted(found)) if found else {}

    if keywords_by_ticket is None:
        keywords_by_ticket = {
            case["ticket"]: case.get("keywords", [])
            for name, case in (config.get("regression") or {}).items()
            if isinstance(case, dict) and case.get("ticket")
        }

    # 只有真的拿得到證據的環境才允許判落差。test 沒有可靠來源（cd.yml 以 tag 部署，
    # run 的 head_sha 不等於部署的 commit），所以不在此列。
    global _PROVABLE_ENVS
    provable_envs = frozenset(tags.keys())
    _PROVABLE_ENVS = provable_envs

    items = []
    for row in local["branches"]:
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=row["path"],
                              capture_output=True, text=True).stdout.strip()
        envs = _deployed_envs(row["path"], head, tags)
        ticket = row["tickets"][0] if row["tickets"] else None
        linked = [i for i in issue_rows if ticket and ticket in i["tickets"]]
        merged = merged_prs_for(ticket) if ticket else []
        observed = state_mod.observe(
            has_branch=True, has_commit=bool(row["changed_files"]),
            on_develop=row["on_develop"],
            # 這張單只要有任何一個 PR 已合併，就代表它的工作有落到 main 上——
            # 不能只看眼前這條 worktree 分支
            on_main=row["on_main"] or bool(merged),
            pr=row.get("pr"), deployed_envs=envs,
        )
        claimed, title, ticket_url = None, None, None
        if ticket and clickup_status_by_ticket:
            info = clickup_status_by_ticket.get(ticket) or {}
            title, ticket_url = info.get("name"), info.get("url")
            claimed = state_mod.from_clickup(info.get("status"),
                                             list_id=info.get("list_id"),
                                             space_id=info.get("space_id"))
        items.append({
            "key": _key_for(row, issue_rows),
            "ticket": ticket,
            "title": title,
            "ticket_url": ticket_url,
            "branch": row["branch"],
            "worktree": row["worktree"],
            "issues": [f"#{i['number']}" for i in linked],
            "master": state_mod.master_of(bool(linked)),
            "observed": observed,
            "clickup_claim": claimed,
            "divergence": state_mod.divergence(claimed, observed,
                                               provable_envs=provable_envs),
            "deployed_envs": sorted(envs),
            "pr": row.get("pr"),
            "touched_append_points": row["touched_append_points"],
            "dirty": row["dirty"],
            "merged_prs": [f"#{p['number']}" for p in merged],
        })

    items = _merge_by_ticket(items)

    # AHEAD 的項目要跑四項檢查才可標 P0——不自行升級
    for item in items:
        if item["divergence"] != state_mod.AHEAD:
            continue
        if item.get("merged_prs"):
            # 已合併的 PR 只證明「這張單有進行」，**不證明它已完成**——
            # 未落地的分支可能是額外加固，也可能是還沒做完的主線工作。
            # 進行中 vs 已完成只有 Leon 判得出來，程式不猜。
            item["p0_assessment"] = {
                "verdict": "needs_human",
                "reason": f"此單已有合併的 PR {', '.join(item['merged_prs'])}，"
                          f"代表**有進行**但不代表**已完成**；未落地的分支可能是額外加固、"
                          f"也可能是未做完的主線工作",
                "checks": [],
            }
            continue
        worktree = os.path.join(REPO, ".claude", "worktrees", item["worktrees"][0])
        base = reconcile.nearest_base(worktree)
        keywords = (keywords_by_ticket or {}).get(item["ticket"], ())
        item["p0_assessment"] = evidence_mod.assess(worktree, base, keywords)

    folded = fold_events(hook_events.load_events())
    live_ids = {s.get("session_id") for s in local["sessions"]}
    for session in local["sessions"]:
        session.update(folded.get(session.get("session_id"), {}))
        # 板外指示：orchestrator 派發的意圖 vs Leon 直接對該 session 說的話
        intent = session.get("dispatched_intent")
        human = session.get("last_human_input")
        if intent and human and intent[:60] not in human:
            session["intent_drift"] = True

    # 只對「第 1 步要確認的那幾筆」抓完整紀錄——每筆約 4 次 API 呼叫，
    # 對全部 items 抓會讓盤點從 55 秒變成好幾分鐘，而其餘項目此刻用不到。
    for item in items:
        if item.get("confidence", {}).get("level") == NEEDS_CONFIRMATION and item.get("ticket"):
            item["record"] = record_mod.build_with_suggestion(item["ticket"])

    needs_confirmation = [
        {"ticket": i.get("ticket"), "key": i["key"],
         "claim": i.get("clickup_claim"), "evidence": i.get("observed"),
         "divergence": i.get("divergence"),
         "reasons": i["confidence"]["reasons"],
         "record": i.get("record")}
        for i in items if i.get("confidence", {}).get("level") == NEEDS_CONFIRMATION
    ]

    gate = _stage_of(items, needs_confirmation, local["sessions"])

    payload = {
        "items": items,
        "gate": gate,
        # 程式沒把握的每一件事都在這裡，等 Leon 裁決——不會被寫進報告當結論
        "needs_confirmation": needs_confirmation,
        "sessions": local["sessions"],
        # 只算「還活著且仍卡住」的——被 stop 掉的 session 不會再發 stop 事件
        # 把阻塞清掉，所以要跟 live session 交叉比對。
        "blocked_sessions": [s for s in folded.values()
                             if s.get("blocked_since") and s["session_id"] in live_ids],
        "contention": local["contention"],
        "relations": relations(local["branches"], issue_rows),
        "issues_without_ticket": [f"#{i['number']}" for i in issue_rows if not i["tickets"]],
        "deploy": tags,
        "branch_violations": branch_rules.violations(),
    }
    _log_cost("board_build", started, payload)
    return payload


# Leon 定義的操作迴圈。三步是**序列**不是平行——第 1 步沒過就不進第 2 步，
# 因為拿沒對齊的清單去挑任務，等於在錯誤的前提上做決定。
STAGE_ALIGN = 1      # 整理來源狀態 → Leon 確認並同步
STAGE_PICK = 2       # Leon 從一致的清單挑任務（回覆單號）
STAGE_DISPATCH = 3   # orchestrator 派發 session，遇到要確認的就問


def _stage_of(items, needs_confirmation, sessions):
    """現在在哪一步，以及下一個動作是什麼。"""
    if needs_confirmation:
        return {
            "stage": STAGE_ALIGN,
            "name": "對齊來源狀態",
            "blocked": True,
            "pending": len(needs_confirmation),
            "next_action": f"確認這 {len(needs_confirmation)} 筆的真實狀態，"
                           f"同步回平台後才進入挑選",
            "reason": "拿沒對齊的清單挑任務，等於在錯誤的前提上做決定",
        }
    live = [s for s in sessions if s.get("state") == "live"]
    if live:
        return {
            "stage": STAGE_DISPATCH,
            "name": "派發與問答",
            "blocked": False,
            "pending": len(live),
            "next_action": f"{len(live)} 個 session 進行中；"
                           f"卡住或需確認時會問你",
        }
    return {
        "stage": STAGE_PICK,
        "name": "挑任務",
        "blocked": False,
        "pending": 0,
        "next_action": "來源狀態已對齊。回覆要做的單號（可多筆），我來派發",
    }


def _log_cost(source, started, payload):
    """成本紀錄——沒有基線就無法判斷後續改動是變好還是變壞。"""
    try:
        blob = json.dumps(payload, ensure_ascii=False)
        line = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "source": source,
            "wall_ms": int((time.time() - started) * 1000),
            "bytes": len(blob.encode("utf-8")),
            "items": len(payload.get("items") or []),
            # 超載時跑出來的盤點，wall_ms 不能跟正常狀態比——沒有這欄就會把塞車誤讀成查詢退化
            "load_avg": round(os.getloadavg()[0], 2),
            "cores": os.cpu_count(),
        }
        with open(COST_LOG, "a") as handle:
            handle.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError:
        pass  # 成本紀錄失敗不該讓盤點失敗


if __name__ == "__main__":
    import sys
    json.dump(build(), sys.stdout, ensure_ascii=False, indent=2)
