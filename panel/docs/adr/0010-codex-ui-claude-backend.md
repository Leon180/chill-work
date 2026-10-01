# 0010：Codex 與 Claude 的分工——視覺／版面歸 Codex，後端、控制與測試歸 Claude；例外由 Leon 指定

- 狀態：Accepted
- 日期：2026-09-11（第一次協調）；2026-09-15（telemetry handoff 重申）
- 決策者：Leon（要求 Codex 做 UI、要求同步；例外逐次指定）；分工文字由 Codex 提案、Claude 回覆同意
- 出處：`docs/CODEX-CLAUDE-SYNC-2026-09-11.md`「Proposed ownership」；`/Users/me/cat-cafe-panel/docs/CLAUDE-CODEX-ACK-2026-09-11.md`（**未 commit**，只在主 checkout）；`/Users/me/.claude/jobs/8e45a158/tmp/codex-handoff-resource-telemetry.md`「Ownership boundary」；commit `d66b5b4`、`97f2531`、`3b15e06` 訊息；orchestrator memory `panel_main_checkout_shared_with_codex.md`

## 背景
Leon 09-11：「work panel 目前有更新，我是請 codex 幫我做的，要請你幫我注意」（memory）。同一天 orchestrator 在主 checkout `git add panel.html` 誤把 Codex 未提交的 meadow 改動收進自己的 commit（`38f7ad1`，已拆回 `e16255e`）。

## 決定
- **Codex**：meadow 美術／設定、主題 CSS 與 selector、角色渲染／匯出品質與其測試；在自己的分支／worktree（`codex/ui-ux` → 之後 `codex/layout-ux`）做（SYNC、ACK）。
- **Claude**：任務控制（respawn、喚醒、便條、`claude rm`、全部復原）、任務追蹤、終端，以及合併進 main／推 `personal`／重啟 8787 的整合動作，每次先經 Leon 同意（ACK）。
- 09-15 telemetry 重申：「Claude owns the backend telemetry collector, API contract, and automated tests」「Codex owns `panel.html`, visual hierarchy, drawer behavior, and rendering」（handoff 原文）；merge `d66b5b4`：「後端歸 Claude、UI 歸 Codex」。
- `panel.html` 共用：改共用 DOM／API 契約前先留言；不自動 commit Codex 的新改動（ACK）。
- **例外由 Leon 指定**：
  - 09-11 `97f2531`：Leon 選「選項 b」把 Codex 未完成的 meadow 原封不動收進版控。
  - 09-12 `3b15e06`：Leon「codex 那邊我們可以接手幫忙完成」——只接 meadow 收尾，UI-UX-AUDIT 改版提案不在範圍（ACK「更新 09-12 18:45」）。
  - 09-15 字級／深色模式：「平常視覺歸 Codex，這輪 Leon 指定我們做」（dispatch prompt `prompt-panel-fontsize-darkmode.md`；見 [0019](0019-font-size-and-dark-mode.md)）。

## 理由
- 主 checkout 同時被 Codex（直接改，不開分支）、orchestrator、worker 合併使用；`git add` 整個檔會收走別人的半成品並張冠李戴（memory「Why」）。

## 後果與代價
- Claude worker 交 UI 時要「沿用 Codex 最新版面、不改版面結構」；確認框這類元件自己 inject 樣式、`panel.html` 只加一行 script，縮小共用面（`PANEL-CONFIRM-LINKS.md` §2(a)）。
- Codex 的 `02e9bcb`、`b4a20de` 直接以 first-parent 進 main（沒有 merge commit），`git log --first-parent` 看不到分支邊界。
- 🔴 `CLAUDE-CODEX-ACK-2026-09-11.md` 從未進版控；這份 ADR 是它在 repo 裡唯一的轉述。

## 相關
- [0009](0009-repo-pushes-personal-not-origin.md)、[0019](0019-font-size-and-dark-mode.md)
