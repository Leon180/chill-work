# 0004：worker 的交付報告與 CLAIMS 不進版控，歸檔到 lab

- 狀態：Accepted（但執行不一致，見「後果與代價」）
- 日期：2026-09-08
- 決策者：🟡 未記載；commit 訊息寫「比照 example-repo 的慣例（#7137）」
- 出處：commit `3e61e3f`、`2a07d6f`、`284380c` 訊息；`.gitignore`；09-14 起各 merge 訊息（`2e7d250`、`f24206c`、`07d4265`、`7647937`、`d44f5ab`、`d66b5b4`、`caf3dc6`、`03d3e6d`）

## 背景
每一輪 worker 都在 worktree 根目錄交一份大寫 `.md` 報告與 `CLAIMS.jsonl`。

## 決定
- 交付報告與驗證依據是**過程產物，不是這個 repo 的內容**，不進版控（`3e61e3f`）。
- 歸檔到 `~/lab/experiments/<日期>-panel-<主題>/`（`3e61e3f` 把 `PANEL-REFACTOR.md` 放進 `2026-09-07-panel-refactor/`；`2a07d6f` 同樣處理 `SKIN-WORK.md`、`WORLD-WORK.md`）。
- `.gitignore` 列 `CLAIMS.jsonl` 與這幾份報告名，並排除 `.claude/worktrees/`（`2a07d6f`）。

## 理由
- 比照 example-repo #7137 的慣例（`3e61e3f`）。
- 🟡 推論：報告記的是「那一輪做了什麼、怎麼驗」，屬於時間點快照；長期有效的設計應寫進 `README.md`／`TERMINAL.md`／`TRACKING.md` 這類活文件。

## 後果與代價
- **09-08～09-14 之間有 5 份交付報告仍進了版控**，commit 裡找不到說明：`PANEL-APPROVE-IMPORT.md`（`f381b8b`）、`PANEL-ORCH-CONTROLS.md`（`58d9d09`）、`PANEL-CONFIRM-LINKS.md`（`72845d6`）、`PANEL-XSS-AUDIT.md`（`b4943bc`）、`ORCH-ENTRY.md`（`2f76241`）。🔴 當時為何沒比照，未找到依據。
- `ARCHIVE-SCENE.md` 依 `284380c` 不進版控、「內容改放進 PR body」，但沒有歸檔到 lab；目前只在 worktree `panel-archive-scene` 裡（🟢 `find` 找到）。
- 09-14 之後每支 merge 都寫「報告歸檔 lab」，實際目錄 🟢 存在：`~/lab/experiments/2026-09-14-panel-{right-term,tracking-tabs}`、`2026-09-15-panel-{right-term-2,tab-evict,github-tracking,resource-telemetry,tell-pending,task-progress}`。
- 代價：看 repo 的人要知道去 lab 找「當時為什麼」；[`../ITERATIONS.md`](../ITERATIONS.md) 就是這份索引。

## 相關
- [`../ITERATIONS.md`](../ITERATIONS.md)
