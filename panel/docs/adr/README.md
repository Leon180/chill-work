# Architecture Decision Records（工作面板 cat-cafe-panel）

記錄**面板這一側**已經做過的重要決定：當時的背景、決定、理由、代價。**已接受的 ADR 不改內容**；決定被推翻時新增一則 ADR 並把舊的標為 Superseded。

格式同 orchestrator 編排層 ADR（`orchestrator` repo `docs/adr/`）：`NNNN-<slug>.md`，欄位：狀態（Proposed／Accepted／Superseded）、日期、決策者、出處、背景、決定、理由、後果與代價、相關。

- 每則都附出處（檔名＋段落或 commit hash）。推論標 🟡、找不到依據標 🔴。
- 與編排層重疊的決定（嵌入式終端、自動連線、worktree baseRef）以 orchestrator ADR 為權威，這裡只寫面板觀點並連過去。
- 每一輪做了什麼、報告在哪：[`../ITERATIONS.md`](../ITERATIONS.md)。

| # | 標題 | 狀態 | 日期 |
|---|---|---|---|
| [0001](0001-split-from-orchestrator-fail-without-dispatch.md) | 面板從 orchestrator 抽成獨立 repo，但對 dispatch 的依賴不假裝獨立 | Accepted | 2026-09-07 |
| [0002](0002-only-draw-verified-signals.md) | 只畫驗證過是對的訊號；位置是主要訊號 | Accepted | 2026-09-07 |
| [0003](0003-appearance-as-data-four-layers.md) | 角色／擺設／場景／關係全部變成資料；座標不再反推動作 | Accepted | 2026-09-07 |
| [0004](0004-worker-reports-archived-to-lab.md) | worker 的交付報告與 CLAIMS 不進版控，歸檔到 lab | Accepted（執行不一致） | 2026-09-08 |
| [0005](0005-orchestrator-not-drawn-explicit-registry.md) | orchestrator 不畫在板上；判準用明寫的登記檔 | Accepted（「入口」那一條 Superseded 2026-09-16） | 2026-09-08 |
| [0006](0006-no-approve-button-show-pending-call.md) | 不做代為核可按鈕，改成顯示它在等核可什麼 | Accepted | 2026-09-08～09 |
| [0007](0007-notes-never-touch-claude.md) | 個人便條紙完全不碰 Claude | Accepted | 2026-09-09 |
| [0008](0008-single-screen-complete-closed-strong-auth.md) | 單一畫面做完所有動作——完整＋封閉＋強認證 | Accepted | 2026-09-11 |
| [0009](0009-repo-pushes-personal-not-origin.md) | 面板 repo 只推個人帳號 `personal`，不推 `origin` | Accepted | 2026-09-11 |
| [0010](0010-codex-ui-claude-backend.md) | Codex 與 Claude 的分工：視覺歸 Codex，後端／控制／測試歸 Claude；例外由 Leon 指定 | Accepted | 2026-09-11 |
| [0011](0011-tracking-bound-only-panel-only-default-off.md) | 任務自動追蹤：只追有綁定的、只在面板上提示、預設關 | Accepted | 2026-09-11 |
| [0012](0012-embedded-terminal-separate-origin.md) | 嵌入式終端：另一個 origin、只跑 `claude attach`、之後嵌進右欄 | Accepted | 2026-09-11～15 |
| [0013](0013-local-vs-remote-layer.md) | 本機層／遠端層分級：會開出新行程的動作只准本機 | Accepted | 2026-09-14 |
| [0014](0014-browser-tests-two-engines.md) | 瀏覽器測試跑兩個引擎；playwright 放穩定位置 | Accepted | 2026-09-12／14 |
| [0015](0015-right-column-tab-eviction-and-autoconnect.md) | 右欄分頁滿了不淘汰等權限的；自動連線由伺服器決定 | Accepted | 2026-09-14～15 |
| [0016](0016-github-notifications-and-pins.md) | 任務動態追 GitHub 通知＋手動釘選 PR／issue | Accepted | 2026-09-15 |
| [0017](0017-worktrees-branch-from-local-head.md) | 面板 worktree 從本機 HEAD 開分支（面板觀點） | Accepted | 2026-09-15 |
| [0018](0018-task-progress-ticket-centric.md) | 任務進度以 ClickUp 單為中心；第一階段只做 example-repo | Accepted | 2026-09-15 |
| [0019](0019-font-size-and-dark-mode.md) | 字型大小調整與深色模式 | **Proposed** | 2026-09-15 |
| [0020](0020-change-flow-pr-centric-read-only.md) | 變更流向以 PR 為主體；第 1 步只讀，test／stg 版本讀 cd.yml 的 validate_inputs log | Accepted（第 2 步待核可） | 2026-09-22 |
| [0021](0021-decision-inbox-answers-go-to-orchestrator.md) | 決策收件匣：orchestrator 登記、面板就地回覆，回覆預設送現任 orchestrator | Accepted（worker deny 待套） | 2026-09-22 |

## 編排層相關 ADR（orchestrator repo）
- `0005-panel-terminal-embedding-shell-autoconnect.md`：面板終端嵌入右欄、一般 shell 分頁、第一次開啟自動連線 → 本 repo [0012](0012-embedded-terminal-separate-origin.md)、[0015](0015-right-column-tab-eviction-and-autoconnect.md)
- `0006-panel-worktrees-branch-from-local-head.md` → 本 repo [0017](0017-worktrees-branch-from-local-head.md)
- `0007-dispatch-wake-stuck-bypass.md`（Proposed）：面板「跟牠說話」叫醒按鈕在 `state=working` 時會被 `dispatch.sh --wake` 拒絕的旁路（見 `caf3dc6` 已知限制）
