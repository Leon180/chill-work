# 0017：面板 worktree 從本機 HEAD 開分支（面板觀點）

- 狀態：Accepted
- 日期：2026-09-15
- 決策者：Leon（「yes, set worktree baseRef to head」，引自 orchestrator ADR-0006）
- 出處：orchestrator `docs/adr/0006-panel-worktrees-branch-from-local-head.md`（**權威版本，本則不重寫決定內容**）；🟢 本輪讀 `/Users/me/cat-cafe-panel/.claude/settings.local.json` 確認含 `{"worktree": {"baseRef": "head"}}`

## 背景（面板這一側看到的症狀）
[0009](0009-repo-pushes-personal-not-origin.md) 讓 `origin/main` 停在 `2a07d6f`。在設定之前，面板 worker 的報告一再記下「worktree 開在 `2a07d6f`，先 `git merge --ff-only main` 才開工」：
- `PANEL-ORCH-CONTROLS.md` §0（快轉到 `73d272e`）
- `PANEL-XSS-AUDIT.md` §0（「落後 main 50+ 個 commit……在舊基準上稽核會得到一份看起來完整、但漏掉一半攻擊面的報告」）
- `TRACKING-TABS.md`、`RIGHT-TERM.md`、`RIGHT-TERM-2.md`、`TAB-EVICT.md`（lab 歸檔，開頭皆記 `2a07d6f` → ff）
- `ARCHIVE-SCENE.md`（base `origin/main` = `2a07d6f`）

## 決定
見 orchestrator ADR-0006：面板 repo 設 `worktree.baseRef: "head"`。

## 後果與代價（面板這一側）
- 🟢 09-15 之後的報告起點是本機 main：`GITHUB-TRACKING.md`「起點 main `7647937`」、`RESOURCE-TELEMETRY.md` §0（`main` 與 `HEAD` 皆 `7647937`）、`TELL-PENDING.md`（base main `d66b5b4`）。本輪 worktree 起點也是 `03d3e6d`＝本機 main。
- 設定在 gitignored 的 `settings.local.json`，換機器或重 clone 會失去；主 checkout 不在 main 時會從別的分支開（orchestrator ADR-0006）。

## 相關
- [0009](0009-repo-pushes-personal-not-origin.md)、orchestrator `docs/adr/0006-panel-worktrees-branch-from-local-head.md`
