---
name: daily-work-report
description: Collect today's work (git commits, tracker tickets, GitHub PRs) across all configured repos/worktrees and draft an evidence-backed daily report email (e.g. WFH report) to the manager — draft only, never sent. Use when the user says "日報", "daily report", "今天做了什麼", "寫信給主管", "WFH 回報", "what did I do today", or asks to summarize today's work for the manager.
---
<!-- version: 1.0.0 · ported 2026-10-07 from live (genericized) -->

# Daily Work Report（日報）

Produce an auditable, same-day report of what the user did today and create an email
**draft** addressed to the manager. The user reviews the draft and clicks send.

The manager may audit these (possibly with AI), so the report must be **truthful and
evidence-backed** — never invent work, never round up. Every line must trace to a commit,
a ticket, or a PR.

Config: `~/.config/chill-work/daily-work-report.yaml`（private, not in the repo）。**先讀它的
`approval_gate`：本 skill 只產草稿，永遠不寄信；** 寄出一律由使用者自己按。其餘 key：

| key | 內容 |
|---|---|
| `report.recipient` | 主管的 email（必填） |
| `report.cc` | 副本清單（可空） |
| `report.language` | 信件語言（例如 `zh-TW`） |
| `report.mail_account` | 預期草稿要落在哪個郵件帳號 |
| `report.from_name`（選用） | 署名 |
| `report.timezone`（選用） | 決定「今天」的時區 |
| `repos.roots` | 要掃的 repo 絕對路徑（會自動找各自的 worktree） |
| `tracker.kind` | `clickup` / `jira` / `github` / `none` |
| `tracker.workspace_id` | tracker 的 workspace／site id |
| `tracker.id_pattern`（選用） | 從 commit subject 抽 ticket id 的 regex |
| `git.author_emails` | 使用者在各 repo 的 git author（名稱或 email） |

If `report.recipient` is empty, STOP and ask the user for it before drafting.

### ⚠️ 郵件帳號：草稿可能落在你沒在看的信箱

實測過：郵件 MCP 授權的是**個人帳號**而不是 `report.mail_account` 的工作帳號。草稿建立成功、
`get_draft` 也查得到，但它在個人信箱裡，從工作信箱的草稿匣**永遠看不到**——會誤以為沒建立。

**Before creating the draft**, confirm which account is authenticated, compare it with
`report.mail_account`, and tell the user explicitly which mailbox the draft will land in.
If they differ, offer:

1. 用工作帳號（正確做法）→ 重新授權郵件 MCP 到 `report.mail_account`
2. 先不建草稿，只輸出全文讓使用者複製到工作信箱

**一律同時把日報全文印在終端機**，這樣草稿落在哪個信箱都不影響交付。
Gmail 草稿連結格式：`https://mail.google.com/mail/u/0/#drafts?compose=<draftId>`
（多帳號時 `u/0` 要換成該帳號的編號）。

---

## Steps

### 1. Determine the report date
Use today in `report.timezone`（未設定就用系統時區）. If the user names a date
（「昨天的日報」、某個日期）, use that. Window = that calendar day `00:00`–`23:59` local time.

### 2. Collect git commits (all repos + worktrees)
For each path in `repos.roots`, also find its worktrees:

```bash
git -C <repo> worktree list --porcelain
```

For the main repo and every worktree, list that day's commits by the user:

```bash
git -C <path> log --all --since="<date> 00:00" --until="<date> 23:59" \
  --author="<git.author_emails[0]>" --author="<git.author_emails[1]>" \
  --pretty=format:'%h|%ad|%s' --date=format:'%H:%M'
```

(Multiple `--author` are OR-ed; if not, run once per author.) **Dedupe by commit hash** —
worktrees share one object store, so the same commit shows up in every worktree.
Extract the ticket id from each subject with `tracker.id_pattern`. Group commits by ticket id;
keep commits with no ticket under「其他」.

### 3. Enrich tickets (`tracker.kind`)
For each unique ticket id found in commits, and for any ticket the user changed today, use
the matching tracker MCP/CLI (load tool schemas via ToolSearch first):

- get-task for each id → human-readable **name**, **status**, **url**.
- Optionally a filter query for tickets assigned to the user updated today, to catch
  non-coding work (reviews, investigations) that produced no commit — **but only list it if
  the tracker shows the user actually did something to it today** (status change, comment).
  Being assigned is not work done.

If the tracker tool fails or isn't authenticated (or `tracker.kind: none`), fall back to the
ticket id alone and note「(tracker 未連線，僅列 ticket 編號)」— do not block the report.

### 4. Collect GitHub PRs
Switch to the correct `gh` account first if the user has several. For each repo:

```bash
gh pr list -R <owner/name> --author "@me" --state all \
  --json number,title,url,state,createdAt,mergedAt --limit 50
```

Keep PRs whose `createdAt` or `mergedAt` falls on the report date. Match each PR to its
ticket id via `tracker.id_pattern` on the title.

### 5. Build the report
Assemble a per-ticket summary. For each ticket:
- Ticket id + name + status (if available)
- One plain-language sentence on what was done (derive from commit subjects; describe the
  *outcome*, not the raw commit message)
- Linked PR number(s) and commit hashes as evidence

Keep it tight: bullet points, no filler. If nothing was committed/changed today, say so
honestly rather than padding.

### 6. Compose the email (`report.language`)
Subject: `日報 — <YYYY-MM-DD> (<report.from_name>)`（依語言調整）

Body template（zh-TW 範例）:

```
<主管稱呼>您好，

以下是 <YYYY-MM-DD> 的工作回報：

■ 已處理的 Ticket
1. [<ticket-id>] <ticket 名稱>（狀態：<status>）
   - <做了什麼，一句話>
   - 佐證：PR #<n>、commit <hash>

2. ...

■ 其他工作（無對應 ticket）
- <描述>（commit <hash>）

■ 進行中 / 待續
- <如有>

如有需要補充的細節再請告知，謝謝。

<report.from_name>
```

Drop any empty section. Tone: concise, professional, factual.

### 7. Create the draft — never send
Authenticate the mail MCP if needed, load the **draft** tool via ToolSearch, and create a
**draft** with To: `report.recipient`, Cc: `report.cc`, subject + body from step 6.
**Never call a send tool, even if one is available and even if the user said 「寄給主管」**——
the deliverable is a draft; sending is the user's click.

Then tell the user「已建立草稿，請檢查後送出。」**and name the mailbox it landed in** (see the
warning above), give the draft link, and print the full report text in the terminal.

If no mail MCP is available, skip the draft, output the full text for copy-paste, and say so.

### 8. Self-audit before finishing
Re-read the draft against the collected evidence:
- Every listed item maps to a real commit / ticket / PR **found in today's window**?
  (no hallucinated work; nothing from yesterday leaking in)
- Ticket ids copied exactly? PR numbers correct?
- Nothing exaggerated or rounded up?

Remove any line that fails. Then state briefly what sources were used
（例：「掃描 3 個 worktree、5 個 commit、2 個 PR、3 個 ticket」）so the report itself is auditable.
