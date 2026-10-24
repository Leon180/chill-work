# ASSESS：chill-work 面板 vs. Claude desktop app UI

> 狀態：**唯讀評估**（2026-10-24）。沒有改任何程式、plist 或 `~/.chill-work`。
> 證據標記沿用 DESIGN：🟢 讀過檔案或實測過、🟡 推論、🔴 猜測。
> 對照：`main`（692c0f5）的 `panel/`、`mods/chill-guards/`、`orchestrator/`、`dispatch/`；長期方向 `docs/DESIGN-stage-dag.md`（`docs/stage-dag-design` 分支，v3）。

## 結論

**不要整個換成 Claude UI，也不要再擴大面板。** chill-work 仍然要擁有**狀態和動作**（決策檔、結案帳本、event bus、各種守門），但**大部分畫面**可以不自己做。原因有三：
1. Claude desktop app 的 session 功能（側欄、linked session、SendMessage、PR 監看和 auto-fix）**只管 app 自己開的 session**。chill-work 的 worker 和 orchestrator 都是 `claude --bg` 開的：app 的 session 清單裡看不到它們，SendMessage 對它們回 not found（🟢，見 §2）。
2. DESIGN 的排程器是由事件觸發的**短命 Python**（§5.5 決定 A）。`start_session` 是 Claude session 才能呼叫的工具，排程器叫不到。所以「worker 改由 app 開」跟長期方向衝突。
3. 決策收件匣在 DESIGN 裡是一個**獨立角色**（§1.2），規定等人回覆時不佔用任何 session。如果改用 app「某個 session 在等你」的機制，等待就得一直佔著一個 session。

**建議路線**：
- 先做一個本機 MCP server `chill-work`（唯讀查詢，加上一組封閉的動作），作為**唯一的 API**。
- 畫面分給四個既有的出口：
  - **Remote Control**：已經有了，所有 worker 和 orchestrator 都帶 `--remote-control`。
  - **Artifact 頁**：用 `mcp: host:chill-work` 讀資料。
  - **chill-guards mod**：狀態列和 toast，已經在 Claude UI 裡。
  - **ChillPets 桌寵**。
- 面板縮成一頁很薄的「決策收件匣＋板子」，等 Artifact 版實際用過證明可行再退場。
- 角色、場景這些視覺功能凍結。

---

## 1. 功能清單與分類

分類只看**畫面**歸誰：
- **A** 現在的 Claude desktop app 已經涵蓋
- **B** Artifact 頁、chill-guards mod 或桌寵可以涵蓋
- **C** 需要 chill-work 自己的 UI

另外一欄「資料／動作」：**幾乎全部都要留在 chill-work**，這也是「不能整個換掉」的根本原因。

| # | 功能 | 入口（🟢 `panel/panel.py`） | 畫面 | 資料／動作歸屬 | 依賴它的 | 說明 |
|---|---|---|---|---|---|---|
| 1 | 工作場景／任務清單／狀態列／佇列 | `GET /api/state`；`panel.html` 的 `focus-view`、`list-view`、`status-strip`、`#queue` | **B** | chill-work（實例過濾 `panel_instance`、背景喚醒偵測 `panel_liveness`、訊息卡住 `panel_inbox`、`panel_next_action` 標記） | 桌寵 `pets.html`、`open_items`、restore 預覽 | app 側欄看不到 `--bg` worker（§2）。改用 Artifact 經 host MCP 讀；桌寵已經能畫 |
| 2 | dispatch 板子（ClickUp／GitHub／git／deploy 對帳） | `GET /api/board`、`POST /api/board/refresh` | **B**（部分 A） | chill-work（`dispatch/board.py`，跟 `/dispatch` skill 共用） | `/dispatch` skill | skill 已經能在對話裡出表（A 的部分）。要常駐看，就做成 Artifact dashboard |
| 3 | **決策收件匣**（列出、回覆、撤回、附報告） | `GET /api/decisions`、`POST /api/decisions/<id>/{reply,withdraw}` | 現在 **C**，P2 之後 **B** | **chill-work，一定要留**（`~/.claude/panel-decisions.json`＋`panel_decisions.py` CLI） | askguard ×2、orchestrator（`add`）、`deliver-inbox.sh`（`dec-*`）、`delivery.py`、桌寵、`open_items`、`panel_mail.link_decisions` | 見 §3.1。DESIGN P4 的核心元件 |
| 4 | 報告檢視＋段落評論＋生命週期 | `GET /api/mail[/<id>]`、`POST /api/mail/<id>/review`、`…/state` | **B**（有條件） | chill-work（`orchestrator/orch_mail.py` 指標倉；評論轉回寫報告的 session） | 決策附件、`orch_mail` | Artifact 的 `comments` 能錨定段落，但評論只回到**發佈那支 session**（ArtifactComments），回不到 `--bg` worker 🟡。轉回路徑還是要 chill-work 自己的 `deliver` |
| 5 | 對話歷史／跟牠說話／喚醒 | `GET /api/history`、`/api/reply`；`POST /api/tell`、`/api/wake` | **A**（部分） | chill-work（`dispatch.sh --tell` 寫 inbox，回合結束時由 Stop hook 遞送；`--wake`＝stop＋resume） | — | worker 用 `--remote-control` 啟動（🟢 `dispatch/dispatch.sh:155`），claude.ai/code 和手機都看得到、打得了字。但 Remote Control 打字是**直接插進 session**，不經過 inbox 的語意；`--wake` 對已停下的 session 能不能用 Remote Control 取代，沒驗過 🔴 |
| 6 | orchestrator 入口（常駐誰、跟牠說話） | `GET /api/orch/primary`、`POST /api/orch/tell` | **A** | chill-work（登記檔反向白名單） | `js/orch.js` | orchestrator 也帶 `--remote-control`（🟢 `orchestrator/orch.sh:128`） |
| 7 | 嵌入式終端（另一個 origin，8788） | `term.py`、`term_pty.py`、`panel_term_auto.py` | **A** | — | — | app 的 Terminal 面板跑 `claude attach <id>`，或用 Remote Control。這是最該退場的一塊：它是面板安全模型裡最重的部分（`term.py` 開頭） |
| 8 | 生命週期動作：停止、刪除、attach、結案、批次結案盤點、全部復原、respawn | `POST /api/{stop,rm,attach,close,close-sweep/close,restore/run,respawn}`、`GET /api/close-sweep`、`/api/restore/*` | **B**（或只留 CLI） | **chill-work**（`dispatch-closed.json`、`orch.sh --respawn` 的四道檢查、`panel_remove` 的強認證） | `close` → `inbox.mark_closed`（dispatch 讀）；respawn **沒有其他依賴者**（§3.2） | app 的停止和封存只對 app 自己的 session 有效。DESIGN P2/P3 的租約到期和自動重試會吸收「復原」「叫回」，到時候這些按鈕可以退場 |
| 9 | 便條 | `GET /api/notes`、`POST /api/note[/delete]` | **B** | 隨便 | — | Artifact `db` 的私人路徑 `data/users/<id>/` 就夠了。這是刻意不碰 Claude 的省 token 功能，搬家時要保留這個性質 |
| 10 | 任務動態（ClickUp／GitHub 綁定、GitHub 通知、釘選） | `GET /api/tracking`、`POST /api/tracking/*` | **B**（部分 A） | chill-work（輪詢、去重、已讀） | `progress`、`open_items` | app 的 PR 監看只管**綁在 app session 上**的 PR。Artifact 可以用 `mcp` 接 claude.ai 的 ClickUp connector（🟢 這個帳號已連），GitHub 走 host MCP |
| 11 | 任務進度（單 → PR → 合到哪些環境） | `GET /api/tasks/progress` | **B** | chill-work（`progress_*.py`） | `open_items` | 適合做 Artifact dashboard |
| 12 | 未結案清單＋ack | `GET /api/open-items`、`POST /api/open-items/ack` | **B** | chill-work（純函式，併 1、3、11） | — | 跟決策收件匣放在同一頁 |
| 13 | 資源／token／負載 | `GET /api/resources`、`panel_load`、`panel_tokens`、`panel_proctree` | **B** | chill-work（`capacity.snapshot()`） | — | mod 狀態列已經顯示 hwmon（🟢 `mods/chill-guards/hooks/register.tsx:175`）。DESIGN P4 的「stage 統計頁」直接做成 Artifact |
| 14 | release 版本與切換 | `GET /api/version`、`/api/releases`、`POST /api/releases/switch` | **只留 CLI** | chill-work（`chill_release.py`；之後是 `reconcile`） | — | 只接受本機來源，要按兩次確認。DESIGN §5.2 的 `reconcile` 本來就是 CLI，不需要畫面；版本號可以放進 mod 狀態列 |
| 15 | Slack 唯讀 | `GET /api/slack/*`、`POST /api/slack/*` | **A**（用 Slack 本身）或拿掉 | — | — | 預設關閉（`PANEL_SLACK=1` 才有） |
| 16 | 任務關係圖 | `/graph` | **B** | chill-work（任務資料） | 側欄跳轉 | Artifact 用 SVG 畫 |
| 17 | 桌寵 | `/pets.html`、`/pets.json`、`pets/ChillPets`（Swift 殼） | **B**（已經有了） | 讀 `/api/state`，寫 `/api/tell`、`/api/orch/tell`、`/api/decisions` | — | **全 repo 唯一呼叫面板 HTTP 的外部程式**（🟢 grep 結果只有 `pets/ChillPets`）。換成 MCP 時要給它一條 HTTP 讀取路徑，或讓殼直接讀 CLI |
| 18 | 世界／場景／匯入素材／預設組合／開發頁 | `/worlds/`、`/imported/`、`/api/world`、`POST /api/import/*`、`panel_default_pick`、`dev-*.html` | **C**（可有可無） | chill-work | 桌寵素材 | 純視覺，Claude UI 沒有對應的東西。建議凍結，只保留桌寵需要的素材 |
| 19 | chill-guards mod：askguard、ctxguard、狀態列、`/token-audit` | `mods/chill-guards/hooks/*` | **A**（本來就是 Claude UI） | 讀 `panel_decisions.py list` | — | 它已經示範了「畫面放進 Claude 自己的 UI」這條路。要注意它寫死的路徑：`~/cat-cafe-panel/panel_decisions.py`（🟢 `register.tsx:48`） |

**統計**：19 項裡，A 有 5 項（5、6、7、15、19），B 有 11 項，只需要 CLI 的 1 項（14），C 有 2 項：決策收件匣是暫時的，世界素材是可有可無的。

---

## 2. 關鍵事實：Claude desktop app 管不到 chill-work 的 session

| 事實 | 證據 |
|---|---|
| worker 用 `claude --bg … --remote-control <slug>` 啟動 | 🟢 `dispatch/dispatch.sh:155`；orchestrator 同樣，見 `orchestrator/orch.sh:128` |
| app 的 session 清單（`list_sessions`）只有 `local_*` 的 app session，沒有任何 chill-work worker。`~/.claude/jobs/` 當下有 512 個 job 目錄 | 🟢 2026-10-24 實測 |
| `mcp__ccd_session_mgmt__send_message` 對 `--bg` session 兩種 id 都回 not found，所以 orchestrator → worker 唯一的路是寫 inbox 檔，再由 Stop hook 遞送 | 🟢 `dispatch/dispatch.sh:330-333`（2026-09-06 實測） |
| app 的 PR 監看和 auto-fix 要先把 PR 綁到 app session（`bind_pr`） | 🟢 這個 session 的工具說明 |
| Artifact 頁可以呼叫**檢視者本機**的 MCP server（`host:<name>`），但只在 Claude desktop app 裡開、而且那台 app 有連同一個 server 時才有回應 | 🟢 artifact-capabilities（runtime contract 0.2.89） |
| 面板只綁 `127.0.0.1`，所以**現在手機本來就看不到面板**；手機唯一的通道是 Remote Control | 🟢 `panel/panel.py:2064` |

推論 🟡：
- 「把 worker 改成 app session」要改的不是 UI，而是**派工的執行器**。它會碰到 DESIGN P1.5 的 R1（dispatch.sh／orch.sh 收斂成 Python launcher）。
- 而且 launcher 沒辦法呼叫 `start_session`。所以這條路不成立，除非 Anthropic 提供 CLI 或 API，讓外部程式建立 app session（🔴 沒查到有這種介面）。

---

## 3. 依賴關係

### 3.1 決策收件匣：被依賴最多

依賴的是**檔案和 CLI**，不是 HTTP 端點：
- **寫入者**：只有 orchestrator，用 `python3 panel_decisions.py add …` 寫入（🟢 `panel_decisions.py` 的 docstring）。
- **askguard（兩份）**：
  - `orchestrator/askguard.py:216-234`（settings hook 版）跑 `panel_decisions.py list`。決策檔路徑由實例決定。
  - `mods/chill-guards/hooks/register.tsx:46-55`（mod 版）跑同一個 CLI，但路徑寫死成 `~/cat-cafe-panel/…`。可以用環境變數覆寫。
- **回覆的遞送**：面板呼叫 `do_tell`，寫進 orchestrator 的 inbox；`hooks/deliver-inbox.sh:63` 把 `dec-*` 判成 `kind=decision`；`orchestrator/delivery.py:32` 讓 `leon` 的 decision 和 review 優先遞送。
- **讀取者**：桌寵（決策泡泡）、`open_items`、`panel_mail.link_decisions`。
- **DESIGN**：
  - §1.2 把它列為獨立角色。
  - §4.1 有 `waiting_human ─(decision inbox 回覆)─▶`。
  - §4.3 把「decision inbox 回覆」列為排程迴圈的觸發點。
  - §5.1 第 5 項要求它的回覆能**打斷**正在工作的 orchestrator。
  - P4 要決策單附選項，人只要點選項。

**含意**：
- 決策收件匣的**資料層**必須留在 chill-work。DESIGN 還要把它搬進 bus（「決策單和回覆都寫在 bus 裡」）。
- 畫面可以換，但每一個畫面都必須走同一個封閉動作：回覆。它在一把鎖裡依序做「先送出、再寫入」，同一則連按兩次會回 409。不能讓 Artifact 的 `db` 變成第二份真相。

### 3.2 respawn：沒有依賴者

- 題目的前提是「respawn 被 watchdog 流程使用」。**這個前提不成立** 🟢。
- watchdog 叫回 orchestrator 時，直接跑 `claude respawn`（`orchestrator/watchdog.sh:136`），不經過面板。
- 面板的按鈕只是固定參數呼叫 `orch.sh --respawn`，由 `respawn.py` 做四道檢查（`panel_respawn.py`）。
- 「全部復原」（`panel_restore_run`）內部也走同一套 respawn 和 wake。
- 所以按鈕拿掉不會影響任何自動流程，只少了一個人工入口。CLI 還在。

### 3.3 其他

- **桌寵**：全 repo 唯一呼叫面板 HTTP 的程式（§1 #17）。
- **`close`**：寫 `~/.claude/dispatch-closed.json`，dispatch 的 `inbox.closed()` 會讀，屬於控制平面。
- **launchd**：`orch_instance.py` 為每個實例產生 `com.leon.cat-panel.<name>.plist`，`release/converge.py` 用它計算期望值。面板退場時，`reconcile` 的期望狀態要跟著改。
- **`dispatch.sh --panel`**：啟動面板的 CLI 入口（`dispatch/dispatch.sh:329`）。

---

## 4. 跟 DESIGN-stage-dag 的對齊

| DESIGN 要求 | 對畫面的含意 |
|---|---|
| §1.3 只在「危險」和「分類器沒信心」兩種情況停下來 | 人看的東西會從「每隻貓在做什麼」變成「**決策單**」和「**例外**」。工作場景（#1）的價值會下降，決策收件匣（#3）的價值會上升 |
| §4.3 排程器掛在既有觸發點上，不新增常駐行程（決定 A） | 新的 MCP server 應該**由 Claude app 依需求啟動**（stdio），不要做成常駐服務，才符合「不新增常駐」 🟡 |
| §4.5 `stage_runs` 存在 bus、可重建 | Artifact 和桌寵讀的應該是 bus 的投影（MCP 唯讀工具），不是面板的記憶體快取 |
| §4.6、P4「panel 加一頁 stage 統計」 | 直接做成 Artifact dashboard，不要再加進 `panel.html`（已經 3265 行） |
| §5.1 第 6 項：auto 模式風險提醒「要一直看得到」 | 放進 **chill-guards 狀態列**比放在面板更符合「一直看得到」，因為人整天都在 Claude 裡 |
| §5.2 `reconcile` | 面板的 plist 和 port 列在期望狀態裡。分期退場的每一步，都是改一次 `reconcile` 的期望值 |
| §5.3 strangler fig | 面板退場照同一個原則：先有新出口，兩邊並行一段時間，再拿掉舊的 |

**跟長期方向衝突的做法**（不建議）：
- 讓 orchestrator 改成 app session，用 app 的「等待使用者」機制取代決策收件匣。這會違反 §1.2「等人時不佔 session」。
- 開啟 app 的 PR auto-fix，跟 DESIGN 的 `ci` stage 自動重試和分類器搶同一個 PR，等於兩套自動化同時改同一個 PR。

---

## 5. 建議的遷移路線

每一期都可以單獨停下來，排在 DESIGN 的分期旁邊。

| 期 | 內容 | 結束條件 |
|---|---|---|
| **M0 凍結**（現在，不用等 cutover） | 面板不再加新功能；世界和匯入素材（#18）、Slack（#15）、嵌入式終端（#7）標成 deprecated；在 README 寫明對應的替代：Remote Control、app 的 Terminal 面板 | 一週內沒有新的 `panel.html` 功能 PR |
| **M1 API 抽層**（DESIGN P0 收斂之後） | 新增 `chill-work mcp`（stdio MCP）。唯讀工具：`state`、`board`、`decisions`、`tracking`、`progress`、`resources`。封閉動作：`decision_reply`、`decision_withdraw`、`tell`、`orch_tell`、`note_*`，**直接呼叫現有的 Python 函式**，守門照搬。lifecycle 動作（stop、rm、respawn、restore）**先不放進來** | MCP 的每個動作都有測試，證明跟 HTTP 端點的行為一致（409、超過長度就拒絕、反向白名單）；Claude session 裡用 MCP 可以完整回覆一則決策 |
| **M2 Artifact 出口** | 一頁「決策＋未結案」Artifact：`mcp: host:chill-work`、`comments`（報告評論）、`user`。再一頁「板子＋進度」dashboard，ClickUp 走 claude.ai connector | 連續兩週，決策都在 Artifact 回、面板沒用到；手機的缺口另外記錄（見風險 R2） |
| **M3 桌寵和狀態列** | ChillPets 改讀一個很小的唯讀 HTTP（或 MCP 的 HTTP 轉接），不再依賴 `panel.py`。auto 模式提醒和版本號放進 chill-guards 狀態列 | 面板關掉時，桌寵照常運作 |
| **M4 面板瘦身**（DESIGN P2/P3 之後） | 拿掉 #1、#7、#8 的復原和叫回（租約、自動重試已經接手）、#13、#16、#18；`panel.html` 只留「決策＋板子」的備援頁；`reconcile` 的期望狀態每個實例只剩一個 port | `panel.html` 少於 800 行；8799、8802 這類多開的 port 從 `reconcile` 的期望狀態移除 |
| **M5 面板退場**（可選，DESIGN P4 之後） | 決策單搬進 bus（DESIGN 本來就要搬），Artifact 成為主要畫面；面板只剩 `--panel` 這個 CLI，留給除錯 | 一個月沒有人開過面板 |

---

## 6. 風險

| # | 風險 | 影響 | 緩解 |
|---|---|---|---|
| R1 | **host MCP 只在 Claude desktop app 裡才有回應**（🟢 artifact-capabilities）。用瀏覽器開 claude.ai 或在手機上開，Artifact 都讀不到 chill-work | 決策只能在 Mac 上回 | 跟現況一樣：面板也只綁本機（🟢 `panel.py:2064`）。M2 的結束條件要明寫這一點 |
| R2 | 手機回決策：現在只能透過 Remote Control 跟 orchestrator 說話，但 askguard 規定提問必須附決策 id，回覆也要寫回決策檔 | 用手機回覆時，決策檔不會更新 | 選項：(a) orchestrator 收到 Remote Control 回覆後，自己呼叫 `decision_reply`（要加一條規則）；(b) Artifact `db` 做鏡像，再由 Claude session 用 ArtifactData 同步回來。(b) 會變成兩份真相，不建議 🟡 |
| R3 | Artifact 的段落評論只回到發佈那支 session，回不到 `--bg` worker 🟡 | 報告評論的轉回會斷掉 | 報告頁由 orchestrator 發佈和監看，收到評論後走既有的 `deliver`；或報告評論先留在面板，到 M4 再處理 |
| R4 | 兩份守門：HTTP 端點和 MCP 動作 | 兩邊遲早會分岔（`panel_respawn.py` 的 docstring 已經提醒過這種事） | MCP 只做薄薄一層，呼叫同一個函式；用一致性測試鎖住 |
| R5 | app 的功能是 Anthropic 的產品節奏，可能改變或收回 | 畫面突然不能用 | 資料和動作都留在 chill-work，畫面只是可以替換的出口；M4 之前面板的備援頁都還在 |
| R6 | cutover 期間的寫死路徑：mod 的 `~/cat-cafe-panel/panel_decisions.py`，桌寵的 8787 | B3/B5 切換後 askguard fail-open，等於沒擋 | 交給 cutover session 確認（不在這份評估的範圍）；M1 時改成走 MCP，或從實例設定讀路徑 |
| R7 | app 的 PR auto-fix 跟 DESIGN 的 `ci` stage 搶同一個 PR | 重複的 commit，或推上互相矛盾的修正 | chill-work 管的 PR 不要 `bind_pr` 到 app session；把這條寫進 orchestrator 規則 |
| R8 | 「app 看不到 `--bg` session」是 2026-10-24 的觀察 | 如果之後 app 開始列出它們，這份分類要重新評估（#1、#8 可能變成 A） | 每次 Claude Code 升版時，跑一次 `list_sessions` 對照 `~/.claude/jobs` |

---

## 7. 沒查證的

- 🔴 Remote Control 能不能叫醒已經停下的 `--bg` session，也就是取代 `--wake`。
- 🔴 chill-guards mod 的 pane 能力（plugin-authoring 提到「panel or pane beside the chat」）在 desktop app 的 Code tab 能不能用；目前 mod 只用了狀態列和 toast。
- 🔴 有沒有 CLI 或 API 能讓外部程式建立 desktop app session。
- 🟡 Artifact `comments` 能不能讓非發佈者的 session 透過 ArtifactComments 監看。
