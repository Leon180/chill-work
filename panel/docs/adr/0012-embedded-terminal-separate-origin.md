# 0012：嵌入式終端——另一個 origin、只跑 `claude attach <id>`、之後嵌進右欄

- 狀態：Accepted
- 日期：2026-09-11（原型、獨立視窗）；2026-09-14（嵌入右欄）；2026-09-15（第二輪：常駐、分頁）
- 決策者：Leon（單一畫面原則 09-11；右欄 09-14 對 `PANEL-NEXT.md` §3「照建議」；第二輪需求 09-14）
- 出處：`TERMINAL.md`「一段話結論」、§1「設計」、§2.2、§2.3 #4、§2.6；`README.md`「安全」；commit `f4ac3bd`、`f24206c`、`07d4265` 訊息
- **編排層觀點與 shell 分頁／自動連線的完整決定**：orchestrator `docs/adr/0005-panel-terminal-embedding-shell-autoconnect.md`（本則不重寫，只記面板這一側的設計約束）

## 背景
[0008](0008-single-screen-complete-closed-strong-auth.md) 要求在面板上做完所有動作，而 [0006](0006-no-approve-button-show-pending-call.md) 已排除代按核可。剩下的路是讓人在面板裡對真的 `claude attach` TUI 自己按鍵。

## 決定（面板這一側）
- **終端開在另一個 origin（另一個 port，預設 `PANEL_PORT+1`）**：面板那一頁會畫 transcript 等不可信內容，任何一個 XSS 都不該等於本機 shell（`TERMINAL.md`「一段話結論」、§1）。
- 規則是**依權限分 origin**：會畫不可信內容的那一頁，不能同時握有 shell 等級的能力（`TERMINAL.md` §2.2）。
- 只跑 `claude attach <id>`，argv 寫死、id 過 `^[0-9a-f]{8}$` 兩次、型別必須是字串（`f4ac3bd`、§2.3 #9）。
- 防線全在連線認證層（Host／Origin／Sec-Fetch／`X-Term-Token`／tid／loopback），不在 PTY 層過濾 `!`——「不做假的防線」（§2.4 R1）。
- 本機預設開啟，`PANEL_TERMINAL=0` 關閉；是 README 原則③「唯一刻意開的例外」（`README.md`「安全」）。
- **09-14 嵌入右欄**：`frame-ancestors` 由 `'none'` 放寬為只准面板 origin，伺服器端再比對 Referer；自動連線、orchestrator 角色、`pending_tool` 全由伺服器寫進頁面，父頁傳不進來；遠端層移除 iframe 容器而不是用 CSS 藏（§2.3 #4、§2.6「採用的緩解」）。
- **09-15 第二輪**：常駐的 orchestrator 不套閒置逾時、斷線自動重連、常駐誰由伺服器挑（登記檔最後一支未結束的）；worker 分頁上限 3（§2.6「第二輪」1–3、`07d4265`）。分頁淘汰與自動連線政策見 [0015](0015-right-column-tab-eviction-and-autoconnect.md)。

## 理由
- 同源 XSS 讀得到任何 token；token、HttpOnly cookie 都擋不住同源 JS（§1 表「終端另開一個 origin」）。
- orchestrator 入口讓 orchestrator 進了可 attach 名單，另一個 origin 把 XSS 的後果鎖在「最多替你打開一頁」；「哪天為了方便把終端搬回面板 origin，這個入口必須跟著關掉」（§2.5）。
- Tauri 雙 webview 可消除點擊劫持前提，但記憶體淨增約 255 MB、新工具鏈，暫不做（`APP-ASSESSMENT.md` 結論，位於 worktree `panel-app-assessment`、未合併；orchestrator ADR-0005「理由」）。

## 後果與代價（殘餘風險，詳 `TERMINAL.md` §2.4、§2.6）
- R2：任何以 Leon 身分跑的本機行程都能開這個終端（今天邊際風險≈0，本來就能直接 `claude attach`）。
- R10：別的終端機可同時 attach 同一支 session，面板的「一條」是唯一的鎖（真機實測與文件相反）。
- R12／R14：嵌入後，被 XSS 的面板可把 iframe 疊在假輸入框上（keystroke hijacking），且可觸發 orchestrator 自動連線；第二輪常駐讓時間窗變成「面板開著的整段時間」。
- `←` 不會離開 attach，是產品本身行為，離開一律 `Ctrl+Z`（§3.1，`91623c1`）。
- 每個 attach 行程約 94–172 MB（orchestrator ADR-0005，09-15 實測）。

## 後續（2026-09-16：任務動態改從右側出現）

Leon：「動態的按鈕點擊後我希望他的面板是右側彈出，這樣點擊動態時他的相關任務顯示在左側，兩邊可以一起看。」

**這一則的 09-14／09-15 決定沒有被推翻，所以沒有 Superseded by。** 原決定的兩句是
「右欄常駐終端」與「貓詳情移左，不蓋右欄」——兩句都原封不動：詳情還是從左邊出來、
還是只蓋 `grid-area:main`，右欄終端還是常駐、還是沒有任何東西蓋在它上面。

變的是**中間多了一格**：`.work-layout` 從兩欄（`main` `rt`）在動態開著時變三欄
（`main` `feed` `rt`），動態面板佔中間那格。它是**推擠**不是覆蓋——舞台（`1fr`）讓寬，
右欄 `--rt-w` 一個 px 都不動。`<dialog>` 也從 `showModal()` 改成 `show()`：
modal 會把頁面其餘部分變成 inert，正在用的終端就打不了字了，那才會真的違反原決定。

- 回歸測試釘住的是**結果**不是寫法：`tests/shell-jump-browser.cjs` J10「動態開著時
  終端整塊在畫面內、不被蓋住、仍打得進 PTY」、J9「詳情在左、動態在右、終端在最右，三塊互不重疊」。
  把 `show()` 改回 `showModal()` 兩條都會紅（🟢 2026-09-16 實測對照組）。
- `js/splitter.js` 的 `bounds`／`clamp`／`keyWidth` 多一個 `reserved`，
  夾右欄寬時先扣掉中間那一格；`--rt-w` 的 localStorage 記憶與分隔線操作完全沒動。

## 後續（2026-09-17：欄序倒過來，動態貼畫面最右）

Leon 2026-09-17 把 09-16 訂的欄序倒過來：`.work-layout` 的三欄從 `"main feed rt"` 變成
**`"main rt feed"`**——動態貼畫面最右緣，終端退到中間。

**這一則的核心決定仍然沒有被推翻**，所以一樣沒有 Superseded by：終端還是常駐、還是沒有任何東西
蓋在它上面（動態仍是推擠出來的一格、仍用 `show()` 不是 `showModal()`）、詳情還是只蓋 `grid-area:main`。
變的只有那一格擺在終端的左邊還是右邊。

- 上一段（09-16）寫的「中間多了一格」「終端在最右」**自 09-17 起不再是現況**，其餘各句不受影響。
- 連帶必須改的是 `js/splitter.js` 的 `onMove`：拖曳的「游標 X → 右欄寬」原本算
  `layout.right - clientX`，**那個算式的前提是右欄緊貼版面右緣**。欄序倒過來之後右欄右邊還隔著
  `--feed-w`，不先扣掉 `reserved()` 就會多算整格動態寬，分隔線一拖就跳（🟢 對照組實測：
  拖 60px 右欄跳 120px，第二次拖因為卡在上限完全不動）。`bounds`／`clamp` 的夾限邏輯沒動——
  它處理的是「右欄不能把舞台壓沒」，跟指標映射是兩件事。
- 回歸測試釘的仍是**結果**：`panel-confirm` 與 `shell-jump` J9／J10 改成
  `rt.right ≈ feed.left` 且 `feed.right ≈ 視窗右緣`；倒回舊欄序三條都會紅（🟢 2026-09-17 實測對照組）。
  另外補了一條 splitter 拖曳測試——舊的 `reserved` 測試只打純函式，`onMove` 寫錯它照樣全綠。

## 後續（2026-09-17：動態改為右側 overlay）

Leon：「動態的按鈕點擊後出現的面板目前沒有像是點擊小動物那樣浮在畫面上，而是會擠壓其他區域的空間，我需要他浮在最上方。」

這項決定取代上面兩段的「第三個 grid 欄位」呈現方式，但不改資料、分頁、篩選或 terminal 連線：

- `.work-layout` 永遠維持 `main | rt` 兩欄；開啟動態不再改 `grid-template-columns`。
- `#tracking-dialog` 疊在 grid 第二列右側，寬 430px、層級高於舞台與 terminal。Focus Space 與 terminal
  在開啟前後的位置、寬度完全不變。
- dialog 仍使用非 modal 的 `show()`，所以底下的 terminal 不會被設成 inert 或斷線；被抽屜覆蓋的控制項要先關閉動態再操作。
- ≤760px 時動態改為全螢幕 fixed drawer，不把 terminal 推到頁面更下方。
- `panel-confirm` 驗證開啟前後幾何不變與 overlay hit-test；`shell-jump` J9／J10 驗證 terminal
  保持連線、關閉動態後可立即繼續輸入；`tracking-browser` 驗證手機全螢幕與左右抽屜可獨立關閉。

## 相關
- [0008](0008-single-screen-complete-closed-strong-auth.md)、[0013](0013-local-vs-remote-layer.md)、[0015](0015-right-column-tab-eviction-and-autoconnect.md)、orchestrator `docs/adr/0005-panel-terminal-embedding-shell-autoconnect.md`
