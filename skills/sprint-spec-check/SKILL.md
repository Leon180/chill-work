---
name: sprint-spec-check
description: Audit the current sprint's tickets for spec readiness and spec-vs-implementation drift in the target repo — find missing rules, PRD contradictions, spec updates that landed after the code, and open questions that need a PM answer. Use when the user says "規格確認", "核對規格", "sprint 規格", "這張單的規格有寫嗎", "規格有更新幫我核對", "spec check", "does this match the spec", or asks whether an implementation matches the spec.
---
<!-- version: 1.0.0 · ported 2026-10-07 from live (genericized) -->

# Sprint Spec Check — 規格確認

Two failure modes cost the most time on a product team, and this skill exists to catch both
*before* code is written:

1. **規格沒寫到這個情境** → implemented on a guess → PM says it's wrong → rework.
2. **規格改了但實作是舊版** → shipped → bug ticket comes back.

Config: `~/.config/chill-work/sprint-spec-check.yaml`（private, not in the repo）。**先讀它的
`approval_gate`：任何涉及改動的步驟都要先回報、等使用者確認。** 本 skill 預設全程唯讀——
連在 tracker 留言、開 follow-up 票都要先問。

Config keys used here: `repo.root`, `repo.slug`, `tracker.kind` (`clickup` | `github` | `jira`),
`tracker.workspace_id`, `tracker.sprint_list_ids`, `tracker.ticket_ref_pattern`,
`people.me`, `gh.account`, `spec.locations`, `spec.domains`, `domain.record_types`,
`domain.roles`, `spec.readiness_checklist_extra`.

Scope: the tickets in `tracker.sprint_list_ids`. If the user names specific tickets, use
those instead. If `sprint_list_ids` is `DISCOVER`, resolve it from the tracker's current
sprint (ask the user if ambiguous) and tell the user the value to write back into the config.

Single-point questions ("這個規格在第幾段？") do **not** need the whole sprint run — answer
just that (Step 2 for that one ticket).

---

## Step 1 — Assemble the sprint's ticket set

For ClickUp, load `select:mcp__clickup__clickup_filter_tasks,mcp__clickup__clickup_get_task,mcp__clickup__clickup_get_task_comments,mcp__clickup__clickup_search`

```
clickup_filter_tasks(list_ids: <sprint_list_ids>, include_closed: false, subtasks: true)
```
(GitHub: `gh issue list --repo <repo.slug> --milestone <sprint> --state open --json ...`.)
Paginate to exhaustion. Keep tickets assigned to `people.me` plus any unassigned features
they are likely to pick up. For each, fetch description, custom fields, attachments,
subtasks and linked tasks.

---

## Step 2 — For each ticket, locate the governing spec

Three sources, checked in this order:

1. In-repo spec (`spec.locations`)：先 `rg -c` 看分布、挑檔案，再 `rg -n` 看行號，最後用 Read 帶
   `offset`/`limit` 只讀該章節——spec 檔案很長，整份讀是浪費：
   ```bash
   rg -c "<keyword>" <repo.root>/<spec dir>/ | sort -t: -k2 -rn | head
   ```
   （依領域分，見 `spec.domains`）
2. The linked PRD / spec ticket in the tracker (`linked_tasks`, or a tracker search)
3. Decisions recorded only in ticket **comments** — read them. PM rulings frequently live
   in a comment, not in the spec body, and they override the spec body.

Record for each ticket: spec source + section, and the last-modified date of that spec.

---

## Step 3 — Readiness audit (for not-yet-implemented tickets)

Check each ticket's spec against this list. These are gaps that repeatedly bite
transactional business systems — worth checking every time. Append the project's own
items from `spec.readiness_checklist_extra`.

| # | 檢查項 | 為什麼 |
|---|--------|--------|
| 1 | 幣別：外幣情境有寫嗎？原幣還是本位幣？ | 退款、額度水位類功能反覆在這裡出錯 |
| 2 | 匯率：來源、基準日、四捨五入位數 | 規格常只寫「換算本位幣」 |
| 3 | 取整時機：相加前還是相加後 | 分攤/退款金額對不上的根源 |
| 4 | 狀態機：駁回 / 作廢 / 取消 / 撤回 / 刪除 各自要不要 revert | 常只寫成功路徑，反向路徑漏掉 |
| 5 | 紀錄類型涵蓋：`domain.record_types` 中哪些適用 | 白名單漏一種就是一張 bug |
| 6 | v1 / v2 endpoint 都要改嗎？舊版 client（App 沒版更）會怎樣 | Web/App 版本落差 |
| 7 | 權限：`domain.roles` 各角色分別看得到什麼 | 「非建立者不應顯示」這類 bug |
| 8 | 舊資料：需要回填嗎？未回填的舊紀錄顯示什麼 | 決定要不要寫 migration |
| 9 | 多租戶 / 多法人：tenant id 等邊界欄位的行為 | 多租戶邊界 |
| 10 | 分攤：這個金額有分攤維度嗎 | 有些欄位語意上不可分攤 |

Also flag **internal contradictions**: PRD says X in the 前置條件 but the flow section
implies not-X (e.g. a precondition 「必須有一筆從未被使用過的 Y」 vs a flow that allows using
Y multiple times). Quote both sentences side by side.

Output per ticket: `規格就緒` / `有缺口(n)` / `矛盾` — with the specific unanswered
questions phrased so PM can answer them directly.

---

## Step 4 — Drift audit (for implemented / in-flight tickets)

For tickets with a branch, PR, or merged commits:

**一次抓完再本地比對**，不要每張票各打一次 API：

```bash
gh auth switch --user <gh.account>    # only if gh.account is set
gh pr list --repo <repo.slug> --author "@me" --state all --limit 100 --json number,state,mergedAt,title \
  -q '.[]|"\(.number)\t\(.state)\t\(.mergedAt // "-")\t\(.title)"' > /tmp/my_prs.tsv
git -C <repo.root> log --all --oneline --since="90 days ago" -E --grep='<tracker.ticket_ref_pattern>' > /tmp/ticket_commits.txt

grep "<task_id>" /tmp/my_prs.tsv /tmp/ticket_commits.txt    # 每張票零額外 API 呼叫
```

規格檔的最後修改時間（漂移比對的關鍵）：

```bash
git -C <repo.root> log -1 --format='%ad' --date=short -- <spec dir>/<那份檔案>
```

Compare the **spec's last-modified time** against the **PR merge time**:

- Spec modified *after* merge → the implementation may predate the current rule. Read the
  spec diff (tracker task history / git log on the spec dir) and check whether the changed
  clause is reflected in the merged code. This is the 「規格有部分更新,幫我核對一下」 case.
- Spec modified *before* merge → check the code implements the current clause, not a
  remembered earlier version.

For each rule in the spec that is testable, state: `已實作 (file:line)` /
`未實作` / `實作不同 (差異說明)`. Read the actual code — do not infer from the PR title.

---

## Step 5 — Output

```
## Sprint 規格確認 — YYYY-MM-DD  (N 張)

### 需要 PM 回答（擋住開發）
1. [<ticket id>] <標題>
   規格來源：<spec dir>/<domain>/xxx.md §3.2（最後更新 YYYY-MM-DD）
   缺口：外幣退款的取整時機未定義 — 相加前取整 vs 相加後取整會差 1 元
   建議問法：「退款分攤時，是先各幣別取整再相加，還是相加後才取整？」

### 規格已更新但實作是舊版
2. [<ticket id>] spec 於 MM-DD 更新（流程入口從 A 類紀錄改成 B 類紀錄），PR #1234 於 MM-DD merge
   → <file>:214 仍走舊入口

### 就緒可開工
3. [<ticket id>] <標題> — 規格完整

### 已實作且與規格一致
4. ...
```

Rules:
- Every gap must come with the question to ask PM, phrased for a non-engineer.
- Never mark 「一致」 without having read the code. If you only read the PR description, say
  so and mark it `未驗證`.
- Do not fix anything here. This skill reports; `bug-dive` or a feature session implements.
