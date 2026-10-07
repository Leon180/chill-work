#!/usr/bin/env python3
"""追蹤集：哪幾張 ClickUp 單需要逐輪深查。

## 為什麼需要它

`date_updated` 是會說謊的彙總值。2026-09-07 逐項實測 8 種操作，**只有 3 種會推進**
（頂層留言新增／改描述／改狀態）。**不推進的 5 種**裡包含 thread 內回覆與既有留言
被改寫 —— 而 PM 補規格的主要途徑正是 thread 回覆。

後果：那幾類異動**不會讓單浮到列表上層**，所以「追蹤集」推導不出來，只能顯式維護。
這是整套監聽唯一的結構性缺口。

## 但不新建一份清單

Leon 的原則：**資料已經本地化就不要再存一份**。所以追蹤集是每次「算」出來的，
不落地成第三份狀態：

  ① 派工意向書（`~/.claude/dispatch-intent.json`）裡每筆未結案 job 的 `ticket`
  ② ClickUp 上指派給自己、狀態未關閉的單

兩者聯集。任何一邊的變化會自動反映，不需要有人記得同步 —— 一份要人維護的追蹤集
必然會過期，而過期的追蹤集與「沒有追蹤集」的差別只在於它讓人以為自己看著。

回傳帶 `why`（來自哪一邊），因為「為什麼這張單在追蹤集裡」是要能回答的。
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import clickup  # noqa: E402
import config  # noqa: E402

INTENT_FILE = os.path.expanduser("~/.claude/dispatch-intent.json")
CLOSED_FILE = os.path.expanduser("~/.claude/dispatch-closed.json")


def _load(path, default):
    try:
        with open(path) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def normalize(ticket):
    """`TICKET-1` / `#86aaaaaa3` / `86aaaaaa3` → `86aaaaaa3`。

    派工時的 `--ticket` 兩種寫法都有人用（實測意向書裡同時存在）。不正規化的話，
    同一張單會在追蹤集裡出現兩次，而帶前綴的那一份**REST 查不到**——
    症狀是「這張單從來沒有異動」，與「真的沒異動」長得一模一樣。
    """
    t = str(ticket or "").strip()
    for prefix in ("CU-", "cu-", "#"):
        if t.startswith(prefix):
            t = t[len(prefix):]
    return t.strip()


def from_intents():
    """{ticket: [job_id, ...]}。人工標記結案的 job 不算。

    只有帶 `--ticket` 的派工會出現在這裡。**沒帶的不會被補上** ——
    這是刻意的：猜一個 ticket 比沒有 ticket 糟，因為猜錯會安靜地監聽錯的單。
    """
    intents = _load(INTENT_FILE, {})
    closed = set(_load(CLOSED_FILE, []))
    out = {}
    for job_id, obj in intents.items():
        if job_id[:8] in closed:
            continue
        ticket = (obj or {}).get("ticket")
        if ticket:
            out.setdefault(normalize(ticket), []).append(job_id[:8])
    return out


def from_assignments(user_id=None):
    """指派給自己、**狀態不是 closed** 的單。回 {ticket: name}。

    ⚠️ `include_closed` 的判準是 status 的 **type**，不是標籤字串 ——
    2026-09-07 實測 CS list 在兩種設定下是 11 筆 vs 100+ 筆，差一個數量級。
    這裡走 REST 且不帶 `include_closed`，取的就是未關閉的那一集。

    取不到回 `None`（不是空 dict）—— **數不到與數到零必須分得開**。
    """
    user_id = user_id or config.get("clickup.user_id", "")
    if not user_id:
        return None
    data = clickup._get(f"/team/{clickup.TEAM_ID}/task?assignees%5B%5D={user_id}&subtasks=false")
    if not data or "tasks" not in data:
        return None
    return {t["id"]: t.get("name", "") for t in data["tasks"]}


def tracking_set():
    """回 [{ticket, why, jobs, name}]，依 ticket 排序。

    `why` ∈ {"派工中", "指派給我", "兩者"} —— 讓「為什麼這張在裡面」看得見。
    """
    by_job = from_intents()
    assigned = from_assignments()
    tickets = set(by_job) | set(assigned or {})
    rows = []
    for ticket in sorted(tickets):
        in_job, in_assigned = ticket in by_job, bool(assigned) and ticket in assigned
        rows.append({
            "ticket": ticket,
            "why": "兩者" if (in_job and in_assigned) else ("派工中" if in_job else "指派給我"),
            "jobs": by_job.get(ticket, []),
            "name": (assigned or {}).get(ticket, ""),
        })
    return rows, (assigned is not None)


if __name__ == "__main__":
    rows, assigned_ok = tracking_set()
    if "--json" in sys.argv:
        print(json.dumps({"tracked": rows, "assignments_available": assigned_ok},
                         ensure_ascii=False, indent=2))
        raise SystemExit(0)
    if not assigned_ok:
        # 數不到就要說。安靜地只回派工那一半，看起來與「指派給我的單剛好是零」一樣。
        print("⚠️ 取不到「指派給我」那一半（缺 clickup.user_id 或 REST 失敗）——"
              "以下只涵蓋派工中的單。\n")
    for row in rows:
        jobs = f"　job={','.join(row['jobs'])}" if row["jobs"] else ""
        print(f"  {row['ticket']}　[{row['why']}]{jobs}　{row['name'][:44]}")
    print(f"\n合計 {len(rows)} 張")
