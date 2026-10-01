#!/usr/bin/env python3
"""任務分類規則（Leon 定義）。

這裡放的是**工作流語意**，不是從證據推論出來的狀態。兩者的差別很重要：
`state.observe()` 是「程式看到什麼」，這裡是「這個組合代表什麼」。
先前把兩者混在一起，導致「有已合併的 PR」被推論成「整張單已上 main」。

每條規則明確寫出條件與結論；條件不成立就回 None，交給下一條或人判斷。
"""
import config
import state as st

# 規則 1（Leon 2026-08-31）
_RULE1_STATUSES = ("open", "ready for development")


def classify(*, clickup_status, assigned_to_me, has_issue, has_pr, has_branch=False):
    """回傳 (canonical_state, action)。判不出來回 (None, 需要調查的理由)。"""
    status = (clickup_status or "").strip().lower()

    if status in _RULE1_STATUSES:
        if assigned_to_me and not has_issue and not has_pr:
            # 指派給我、還沒有任何 GitHub 產物 → 真的還沒開工
            return st.PENDING_RD, None
        # 有產物或不是我的 → 不能只看票面，要看 PR/issue 的實際狀態再本地同步
        return None, "要調查 PR 與 issue 狀態後本地同步"

    return None, f"尚未定義 {status!r} 的分類規則"


def unclassified_statuses(tickets):
    """哪些狀態還沒有規則。給 Leon 補規則用——只列真的出現過的。"""
    seen = {}
    for ticket in tickets:
        status = (ticket.get("status") or "").strip().lower()
        if not status:
            continue
        canonical, _ = classify(clickup_status=status, assigned_to_me=True,
                                has_issue=False, has_pr=False)
        if canonical is None:
            seen.setdefault(status, 0)
            seen[status] += 1
    return dict(sorted(seen.items(), key=lambda kv: -kv[1]))
