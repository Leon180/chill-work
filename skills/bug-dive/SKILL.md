---
name: bug-dive
description: Investigate one reported bug end-to-end — read the ticket and its attachments, find the governing spec paragraph, trace the code path on the deployed tag, hand the user SQL to verify DB state, then propose fix options before writing anything. Use when the user pastes a tracker task URL/id (ClickUp / GitHub / Jira), says "這個 bug 幫我看一下", "幫我看這張單", "查一下這個問題", "look at this bug", or asks for root cause on a reported defect.
---
<!-- version: 1.0.0 · ported 2026-10-07 from live (genericized) -->

# Bug Dive — 單張 bug 標準調查流程

The pattern that actually works: **spec first, data second, code third, fix last.** Do not
skip to a patch. A fix proposed before the DB state is confirmed has been wrong often
enough that confirming is cheaper than redoing.

Config: `~/.config/chill-work/bug-dive.yaml`（private, not in the repo）。**先讀它的 `approval_gate`：
工作流中任何涉及改動的步驟，一律先分析、回報、等使用者確認後才執行。**
本文的 Phase 6 之前全部是唯讀調查；沒有明確授權不要進入 Phase 6。

Config keys used here: `repo.root`, `repo.slug`, `repo.prod_tag`, `repo.pr_base`,
`tracker.kind` (`clickup` | `github` | `jira`), `tracker.workspace_id`, `tracker.url_pattern`,
`spec.locations`, `spec.domains`, `domain.identifiers`, `verify.commands`,
`verify.integration_note`, `commit.ticket_tag_format`, `gh.account`, `people.reporters`.

Input: a tracker task URL (matching `tracker.url_pattern`) or a bare task id.

---

## Phase 1 — Read the ticket completely

Use the tracker tools for `tracker.kind`. For ClickUp, load
`select:mcp__clickup__clickup_get_task,mcp__clickup__clickup_get_task_comments,mcp__clickup__clickup_download_task_attachment,mcp__clickup__clickup_search`:

```
clickup_get_task(task_id, include: ["description","custom_fields","attachments","subtasks","linked_tasks"])
clickup_get_task_comments(task_id)
```
For GitHub: `gh issue view <n> --repo <repo.slug> --json title,body,comments,labels`.

Download and **actually view** every image attachment — the reproduction steps and the
wrong number on screen are usually only in the screenshot, not the text.

Extract and restate, in ≤6 lines:
- Steps / Expected / Actual
- The concrete identifiers in the report (the kinds listed in `domain.identifiers`: e.g. a
  human-facing record number, internal id, tenant id, currency, API path, amounts)
- Who filed it (if the filer is in `people.reporters` — customer-facing roles — a real
  customer is blocked; say so)

If Steps/Expected are missing or contradictory, ask the user before investigating.

---

## Phase 2 — Find the governing spec (this is where most of the value is)

Never reason about intended behaviour from the code alone. Locate the written spec:

1. In-repo（`spec.locations`）：先定位檔案，再讀片段——spec 檔通常很長，整份讀進來多半是浪費：
   ```bash
   rg -c "<feature keyword>" <repo.root>/<spec dir>/ | sort -t: -k2 -rn | head   # 哪幾份、各幾處
   rg -n "<feature keyword>" <repo.root>/<spec dir>/<挑中的檔案> | head -20     # 再看行號
   ```
   然後用 Read 帶 `offset`/`limit` 只讀該章節。spec 依領域分（見 `spec.domains`）。
2. In the tracker: search for the feature (ClickUp: `clickup_search(keywords: "<feature>",
   filters: {asset_types: ["task","doc"]})`), then read the PRD / spec ticket's description.
3. Linked tickets on the bug itself often point at the original spec ticket.

Report the spec finding as: **which document, which section**, and quote the governing
sentence. The user will ask "你有原規格並且告訴我在第幾個段落嗎" — pre-empt it.

Then state explicitly which of these it is:
- **A. 實作違反規格** → fix the code.
- **B. 規格未涵蓋此情境** → the answer is a PM decision, not a code change. Draft the
  question for PM and stop.
- **C. 規格已變更、實作是舊版** → confirm which version is current before touching code.

Getting A/B/C wrong wastes the whole session. If unsure, ask.

---

## Phase 3 — Trace the code path on the *deployed* version

The bug was observed on production or test, not on `main`. Read the code at the tag that is
actually deployed (`repo.prod_tag`); if the config's `prod_tag` is stale or `DISCOVER`, ask
the user which tag the environment is on, and note in the output which ref you reviewed.

```bash
git -C <repo.root> fetch --tags
git -C <repo.root> show <tag>:<path/to/file>   # read without checking out
```

Trace from the reported API endpoint down through every layer (handler → service →
data access). Note every place the value is written, not just where it is read — the
recurring class of bug in long-lived codebases is *one write path was updated and a second
was not* (v1 vs v2 endpoints, detail vs overview endpoint, create vs modify, UI form vs
public API import).

Explicitly enumerate: **all write paths** and **all read paths** for the affected field.
Say which ones you checked.

---

## Phase 4 — Hand over SQL, then wait

You cannot reach the database. The user runs the queries (or forwards them to someone with
access) and pastes results back.

Produce a small numbered set of read-only `SELECT`s that will *discriminate between*
hypotheses — not a data dump. For each query state: what result means hypothesis X, what
result means hypothesis Y. Each query must run on its own (no dependency on a previous
query's result) and must be scoped by tenant id.

```sql
-- Q1: 這筆紀錄的落地狀態（判斷是寫入時就錯，還是讀取時才錯）
SELECT tenant_id, record_id, record_no, status, <affected_field>, updated_at, updated_by
FROM <main_table>
WHERE record_no = '<record number from ticket>' AND tenant_id = '<tenant_id>';
-- 若 <affected_field> 為 NULL → 寫入路徑漏接（Phase 3 的 write path）
-- 若有值但 API 回 0      → 讀取/序列化路徑問題
```

Then **stop and wait**. Do not proceed to a fix on assumed data. While waiting, it is fine
to keep reading code, but say clearly that the conclusion is pending Q1–Qn.

---

## Phase 5 — Root cause + fix options

Once data confirms, write:

```
## 根因
<一句話。哪一行 / 哪個條件 / 漏了哪條路徑>
證據：<spec 段落> + <SQL 結果> + <file:line>

## 影響範圍
- 受影響的紀錄類型/幣別/租戶：<具體>
- 既有髒資料：<有/無，幾筆> → 需不需要回填 migration
- 其他共用同一路徑的功能：<列出>

## 修法選項
A. <最小修> — 風險 <低>，改動 <n 檔>
B. <正規修> — 風險 <中>，需要 migration
建議：A，理由 <...>
```

Always ask before implementing. Standing instruction: 「有需要問我的問題一定要問我,
不確定的事情也請問我」. Questions that must be asked, never assumed:
- 舊資料要不要回填？
- 這是 hotfix（從 prod tag 拉）還是 main？
- 拆 follow-up ticket 還是同一個 PR？

---

## Phase 6 — Implement (only after approval)

Follow the repo's own coding-standards skill / guide if one exists. Then:

1. **Worktree, always** — `EnterWorktree`, branched from the right base (`repo.pr_base` for
   normal fixes; the prod tag for hotfixes). Never work in the main checkout.
2. Verify before claiming anything — run each command in `verify.commands` (format, build,
   vet/lint, architecture tests, targeted unit tests) and paste the output. Filter noisy
   test output down to pass/fail lines (e.g. `| grep -E '^(FAIL|ok|--- FAIL)'`): test runs
   that print every ORM SQL statement add 40+ lines per run without changing the verdict.
   If integration tests can only be run by the user, say so (`verify.integration_note`).
3. `git branch --show-current` before committing — HEAD can land on a shared integration
   branch by accident.
4. Conventional commit with the ticket tag in `commit.ticket_tag_format`:
   `fix(scope): 說明 [<ticket tag>]`
5. Switch to `gh.account` if configured, then `gh pr create --base <repo.pr_base>` (hotfix:
   base the release branch instead — confirm with the user).
6. Offer an agent review before merge. Only spawn review agents if the user says yes.
7. Bind the PR back to the ticket: a tracker comment with the PR link and a root-cause
   summary in the team's language.

---

## Output discipline

- zh-TW（或使用者的語言）, no filler, no emoji.
- Never state that something is fixed without pasted command output.
- If you did not check a path, say you did not check it.
