# DESIGN：ClickUp 異動 → work orchestrator 的變更 feed

Leon 決策 fb803a8aa146（答「chill」）；c6332309，2026-10-16。

**目標**：work orchestrator 不用自己輪詢 ClickUp。單有動靜就收到一封 orch-mail 指標，一輪最多一封。

## 已經有、直接沿用（🟢 讀碼）

面板的追蹤引擎（panel/tracking*.py）已經會做這些事：

- **REST 輪詢**：用 Leon 自己的 token，每輪 ClickUp 呼叫上限 80，遇到 429 依重設時間退避（tracking_pace）。
- **追蹤集**的來源：
  - `session`：在途 worker 綁定的單；
  - `assigned`：指派給 Leon 的單，`tracking_bus.fetch_assigned`，30 分鐘刷新一次；
  - `decision`：未回覆決策的 ref 指到的單。
- **逐張深抓**，把單轉成樹再比對：
  - 頂層留言帶 `reply_count`，只對 `reply_count` 變了的留言抓串。所以串內回覆抓得到；`date_updated` 不會因為串內回覆而變，這條路才補得到（memory clickup_mcp_change_detection）。
  - 產生的事件：`status`、`comment`、`reply`、`description`……
  - 去重鍵寫進事件匯流（`event_bus`）。
- **既有的「通知 orchestrator」**：`tracking_bus.notify_round`。一張單一行，直接寫進 inbox，**預設關**，只看留言。

## 這次加的（全部 opt-in，預設關）

1. **CS Customer Feedback list（900902239198）當成來源**
   - 每輪 1 個 REST 呼叫：`GET /list/900902239198/task?include_closed=true&subtasks=true&order_by=updated&page=0`。
   - `include_closed` 一定要帶。那張 list 的「Closed」狀態 type 是 `done`；不帶的話只回 11 筆，不是 100 筆（memory）。
   - 跟上一輪的快照比：
     - 沒看過的 id → `new_task`；
     - status 變了 → `status`。
   - 第一輪只建基準線，不報。
   - **還沒結案**而且 14 天內有動過的單，加進追蹤集（origin `feed`，上限 20 張），留言與串內回覆就交給既有的深抓。
   - list 支援多張，設定在 `config.feed.lists`。
2. **orch-mail 批次**（取代上面那條一行一張的通知）
   - 匯流訂閱者 `orchestrator-feed`。每輪讀游標之後的 ClickUp 事件，挑這幾種：
     - `new_task`、`status`、`comment`、`reply`；
     - 排除 Leon 自己的動作，以及 `PANEL_REPLY_IGNORE_ACTORS` 裡的 bot。
   - 依單合併成一封 fyi。TL;DR 一行一張單：`CU-<id> <標題>：<改了什麼>`。
   - `orch_mail.put` 寄給 work 實例的現任 orchestrator。指標用既有的 inbox 投遞（fyi 預設是 inbox 模式，§5.7）。
   - **投遞成功才前進游標**（至少一次）。
   - **去重**：
     - 事件層：匯流的 `dedup_key` 是 UNIQUE；
     - 封包層：同內容的信 id 相同（orch-mail 以內容 sha256 定址）；
     - 同一張單的同一種變更（例：list 與深抓都看到同一次 status 變更）合併成一行。
   - **一輪最多一封**：feed 每輪只跑一次。輪詢間隔由 tracking 決定，最短 120 秒，安靜時會拉長（tracking_pace）。
   - 第一次啟用：游標直接放到最新，**不把歷史灌給 orchestrator**。
3. **開關**：`config.feed.enabled` 或面板行程環境變數 `PANEL_TRACKING_FEED=1`，跟 `PANEL_TRACKING_NOTIFY` 同一個模式，只對那一個面板行程生效。
   - feed 開著的時候，舊的一行一張通知不再送，免得同一件事送兩次。

## 成本（ClickUp 每個 token 每分鐘 100 次）

- 每輪：
  - CS list 1 次；
  - feed 加進來的單最多 20 張，每張 1–3 次；
  - 其他追蹤目標照舊。
- 全部受既有的每輪 80 次上限與 429 退避保護。
- **完全不用 ClickUp MCP**：MCP 全組織共用，一天 300 次額度。

## 已知限制（照實寫）

- CS list 一頁只看 100 張（`order_by=updated`，最新的在前）。一輪內動過超過 100 張才會漏，CS list 不會有這種量。
- 已結案、或 14 天沒動的 CS 單不在深抓集裡。
  - 抓得到：重新打開（list 看得到 status 變更）。
  - 抓不到：單純的串內回覆。這兩種單出現串內回覆的機率低，但代價是看不到；要的話調大 `watch_days`／`watch_cap`。
- 「留言被改寫」「刪除」照既有引擎產生事件，但不進 feed，只報上面那四種。
- **live 狀態**：這些改動在 feat/phase1-sync，**沒有部署**。8787 跑的是 `~/cat-cafe-panel`，不會有這個功能；要等 release 切換，或在 8799 試跑時帶 `PANEL_TRACKING_FEED=1`。

## 驗證

- **單元測試**：tests/test_tracking_feed.py。
- **eval**（panel/evals/feed_eval.py，scenario 重播）：
  - 劇本：新單、狀態變更、頂層留言、只有串內回覆（`date_updated` 不動）、Leon 自己的留言、bot 留言、什麼都沒變的一輪、重複的一輪；
  - 量：召回、精準、每輪封數 ≤ 1、重送去重；
  - CI 也跑，門檻是全對。
