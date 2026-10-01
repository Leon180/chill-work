# 0009：面板 repo 只推個人帳號 `personal`，不推 `origin`

- 狀態：Accepted
- 日期：2026-09-11
- 決策者：Leon（「面板的保留在我這邊好了，我怕被別人抄」；「我不想放在組織上」；最後選「放個人」）
- 出處：orchestrator memory `panel_repo_stays_local.md`；orchestrator `docs/adr/0006-panel-worktrees-branch-from-local-head.md`「背景」

## 背景
`origin` 是 `example-org/cat-cafe-panel`（example-org＝跟 example-org 綁定的工作帳號，PRIVATE，停在 `2a07d6f`）。Leon 在意的是面板不要跟工作身分／組織綁在一起、不要被複製（memory）。

## 決定（memory「2026-09-11 定案」）
- 建 `Leon180/cat-cafe-panel`（PRIVATE），本機 remote 名 `personal`（`git@github.com:Leon180/...`）。
- 推面板一律推 `personal`，**不推 `origin`**；推完 `gh auth switch --user example-org` 切回工作帳號。
- orchestrator 不主動建議推遠端；派面板 worker 時寫明「不 push、不開 PR」；合併、重啟都在本機做。

## 理由
- 面板的設計與美術是 Leon 自己的東西（memory「Why」）。
- 「只有一份在本機」的風險改用本機備份或個人帳號處理，不用推工作帳號解（memory「How to apply」）。

## 後果與代價
- `origin/main` 永遠停在 `2a07d6f`，Claude Code worktree 預設的 `baseRef: fresh` 會從舊版開始 → 促成 [0017](0017-worktrees-branch-from-local-head.md)。
- 🟢 本輪查到 `git remote -v` 仍有 `origin`（工作帳號）與 `personal` 兩個 remote；`personal/main` 在 `3b15e06`。
- ⚠️ 🟡 本輪 `git branch -a` 看到 remote-tracking ref `origin/codex/layout-ux`（`b4a20de`）——表示那條 Codex 分支曾出現在 `origin` 上。是誰、何時推的未查；與本決定是否衝突交 Leon 判斷。

## 相關
- [0017](0017-worktrees-branch-from-local-head.md)、[0010](0010-codex-ui-claude-backend.md)
