# 0013：本機層／遠端層分級——會開出新行程的動作只准本機

- 狀態：Accepted（遠端存取本身尚未實作）
- 日期：2026-09-14（界線寫進 README）；逐項裁示 09-14、09-15
- 決策者：Leon（「全部復原」執行歸本機層：09-14 裁示照判準；釘選歸本機層：09-15 核可 GitHub 追蹤 1+2）；🟡 判準文字本身未找到 Leon 逐字
- 出處：`README.md`「本機層 vs 遠端層」與註¹–⁴（`git log -S` 追到 `2f76241`）；`ORCH-ENTRY.md` §5、§7.1；`TRACKING.md`「本機層／遠端層」；`TERMINAL.md` §2.5 末段

## 背景
目標是電腦與手機都能用（`README.md`）。能開行程的端點若對手機開放，就等於把本機 shell 暴露到網路上。

## 決定（`README.md`）
- **本機層**：只准 127.0.0.1，將來也不對手機開放。**判準：會開出新行程，或等於本機 shell。**
- **遠端層**：將來可經 Tailscale 這類裝置層認證給手機用。這一輪沒有實作遠端存取。
- 伺服器端用**對方 IP 是否 loopback** 硬擋（`LOCAL_ONLY_POSTS`、`term.py` 的 `_peer_local`），不依賴綁定位址。
- 本機層：嵌入式終端全部、attach、停止、喚醒、叫回、`claude rm`、重算任務圖、全部復原的**執行**、釘選／停止追蹤。
- 遠端層：看狀態／動態／歷史／便條、跟牠說話、orchestrator 狀態、全部復原的**預覽**、便條與結案與追蹤設定、匯入素材。
  - 2026-09-16：「orchestrator 狀態」那一條的端點從 `GET /api/orch`（整份）縮成 `GET /api/orch/primary`（只回右欄常駐那一支）——右欄頂部那塊 orchestrator 卡片移除的連帶結果，**層的歸屬沒變**（仍是遠端層、仍然唯讀不開行程）。「跟牠說話」對 orchestrator 的 `POST /api/orch/tell` 也還在、也還是遠端層，見 [0005](0005-orchestrator-not-drawn-explicit-registry.md)。
- 右欄畫終端或退化版由伺服器依對方 IP 寫入 `LAYER`；前端移除 iframe 容器而不是用 CSS 藏（README 註³）。

## 理由
- 「今天只綁 127.0.0.1 所以擋不掉任何東西；寫成明確檢查是為了哪天改 bind 或加反向代理時它還站著」（`TERMINAL.md` §2.5）。
- 「全部復原」最初規格列在遠端層，但執行會跑 `orch.sh --respawn`／`dispatch.sh --wake`（開行程），依判準改歸本機（README 註²、`ORCH-ENTRY.md` §5-2、§7.1）。
- 釘選一條＝之後每一輪都對 GitHub 開 `gh` 行程，與「重算任務圖」同一類（`TRACKING.md`「本機層／遠端層」）。

## 後果與代價
- 手機將來只能看、說話、改設定，不能核可、叫回、刪除；核可要回到電腦或用手機 app（README 分層表「核可」列）。
- 每新增一個端點都要依判準歸層並加伺服器端守門與測試（例：`test_restore_run_is_local_layer_preview_is_remote_layer`，`ORCH-ENTRY.md` §7.1；pin／unpin 另有 `tracking_actions.LOCAL_ONLY_ACTIONS` 第二道）。
- `GET /api/resources` 也只本機層（`d66b5b4`）。

## 相關
- [0008](0008-single-screen-complete-closed-strong-auth.md)、[0012](0012-embedded-terminal-separate-origin.md)、[0016](0016-github-notifications-and-pins.md)
