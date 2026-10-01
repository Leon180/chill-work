# 0019：字型大小調整與深色模式

- 狀態：**Accepted**（2026-09-16 實作完成，分支 `worktree-panel-fontsize-darkmode`，
  三個 commit：字級 → 顏色變數化 → 深色模式）
- 日期：2026-09-15 提議／2026-09-16 實作
- 決策者：Leon（「順便整一下 work panel 的字型大小調整和深色模式功能」；並指定這輪由 Claude worker 做）
- 出處：dispatch prompt `/Users/me/.claude/jobs/8e45a158/tmp/prompt-panel-fontsize-darkmode.md`（未 commit）
- 報告：worktree 根目錄 `FONTSIZE-DARKMODE.md`（未 commit）

## 背景

面板沒有字級調整；`panel.html` 沒有 `prefers-color-scheme`，顏色與字級都寫死在規則裡。

**動工前重數的數字（2026-09-16，HEAD `4889278`，`tests/count_colors.py`）**：

| | 寫死 hex（規則裡） | px 字級 |
|---|---|---|
| `panel.html` | **137** | 134 |
| `js/tracking.js` | 12 | 25 |
| `term.html` | 9 | 9 |
| `js/close-sweep.js` / `confirm.js` / `progress.js` | 4 / 4 / 3 | 8 / 2 / 6 |

09-15 盤點寫的是「242 處 hex、138 處 px 字級」。**hex 那個數字高估了**：naive grep 會把
`#cafe` 這個 id 選擇器算成顏色（它剛好是合法的四位 hex），另外還有 41 處是舞台插畫、
33 處本來就是色票定義。`tests/count_colors.py` 用 brace 深度＋屬性名兩道判準分開這三類，
之後要再數請跑它，不要 grep。

## 決定（＝實際做的）

- 版面與視覺語言**沿用 Codex 最新版，不改版面結構**（平常視覺歸 Codex，見
  [0010](0010-codex-ui-claude-backend.md)，這輪是 Leon 指定的例外）。
- 字級四段 90%／100%／115%／130%，預設 100%，存 `localStorage`（讀寫包 try/catch，
  讀到的值過白名單）；面板主體用 CSS `zoom` 整體縮放，不逐一改 px；
  **不攔**瀏覽器的 `Ctrl/Cmd + = / - / 0`。
- 終端字級與配色經 `postMessage` 送進終端頁（另一個 origin，[0012](0012-embedded-terminal-separate-origin.md)），
  兩端各自驗白名單與來源。
- 深色三態：淺色／深色／跟隨系統（預設跟隨系統），寫 `<html data-color-scheme="light|dark">`。
- 顏色先收進語意色票，再做深色。舞台插畫不重繪，只 `filter:brightness(.85)`。
- 對比度：正文 ≥ 4.5:1、次要文字 ≥ 3:1，兩種模式、三個 skin，在瀏覽器裡算 WCAG
  相對亮度並斷言；兩引擎（[0014](0014-browser-tests-two-engines.md)）。

偏好的唯一擁有者是 `js/prefs.js`（新檔）。

## 實作時才知道的三件事（兩引擎實測，Chromium 140 / WebKit 26）

這三條是 `zoom` 這個選擇真正的代價，也是程式裡那幾處換算的唯一理由：

1. **`100dvh` 在 `zoom` 底下仍然解析成整個視窗的高，再被乘上倍率。**
   130% 時 `#app-shell` 會變成視窗高的 1.3 倍，整頁長出縱向捲軸。
   → 18 處 `vh/dvh/vw` 一律改走 `--vh`／`--vw`（自己除掉倍率）。
2. **`getBoundingClientRect()` 與 `e.clientX` 含 zoom（視覺 px）。**
3. **`clientWidth`／`offsetWidth` 不含 zoom（版面 px）。**

2 與 3 讓 `js/splitter.js` 非改不可：`--rt-w`／`MIN_RT`／`MIN_STAGE` 都是版面 px，
130% 下直接把 rect 與 clientX 相減會得到大 1.3 倍的寬度。換算集中在 `zoomOf()`。
`fitStage()` 本來就用 `clientWidth`，不必動；`feedWidth()` 改用 `offsetWidth`。

兩引擎對這三條的行為**完全一致**，`currentCSSZoom` 兩邊都有。

## 與提議不同之處

- **色票的定義位置比預期重要。** 基底寫在 `:root`（html），但 skin 寫在 `body`，
  而 CSS 繼承是「近的贏」——深色只蓋 html 的話 pocket 會原封不動留在淺色。
  每個 skin 各有一條 `[data-color-scheme="dark"] body[…]`。
- **prompt 沒提到 on-color。** `accent`（lime）與 `blue` 在深色下仍然是亮色（品牌色不翻），
  所以底色與字色要成對出現；這一輪補了 18 處 `--on-accent`／`--on-blue`。
  淺色模式看不出這個問題，因為 `--text` 本來就是深的。
- **範圍比 prompt 列的多三支。** prompt 只點名 `panel.html`／`js/tracking.js`／`term.html`，
  但對話框與燈箱的樣式在 `js/confirm.js`、`js/close-sweep.js`、`js/progress.js` 裡，
  漏掉就會在深色模式留下三塊白。
- **順手修了 pocket 一個既有的對比不足**：焦點外框 `#b98caf` 對 `--app` 只有 2.68:1，
  低於 WCAG 非文字元素的 3:1。同色相加深到 `#a2739a`（3.65:1）。
- **`#detail`／`#import` 的深色沒有另做**：它們用的就是 `--surface`，色票換掉就跟著換。
- 字級與配色的 UI 放在頂列既有的按鈕區（`.topbar-actions`），沒有新增一列。

## 後果與代價

- `postMessage` 多了**父 → 子頁**的兩個訊息型別（`panel-font-scale`、`panel-color-scheme`），
  `TERMINAL.md` R17 那條「反方向沒有開任何 message 處理」要改寫。
  兩個型別共用同一份來源檢查（`parentOrigin()`），且**收訊端自己再驗一次白名單**——
  面板同源的任何 script 都發得出這個訊息。
- 顏色以後只准寫在色票區與舞台插畫裡。新增 UI 規則時寫死 hex 不會有人擋，
  但深色模式會在那一塊留下一片原色；`tests/count_colors.py` 的「規則」欄就是為了讓這件事被數出來。
- `zoom` 讓「視覺 px」與「版面 px」變成兩種單位。往後任何拿 `getBoundingClientRect()`
  去算版面尺寸的程式都要先除掉 `currentCSSZoom`。
- 舞台在深色下只降亮度，所以它仍然比周圍亮。那是刻意的（插畫不重繪），
  不是還沒做完。

## 測試

- `tests/prefs.cjs`（9 條）、`tests/splitter.cjs`（多一條 `zoomOf` 的退路）
- `tests/fontsize-darkmode-browser.cjs`（新，兩引擎）：四段切換與保留、localStorage 丟例外、
  130% 下的貓／分隔線／抽屜／捲軸、三態與跟隨系統、對比度、舞台只降亮度、每個 skin 的淺深截圖
- `tests/right-term-browser.cjs` 的 `RA` 組（跨 origin 的字級與配色）
- `tests/appearance_mutants.py`（新）：13 條突變全中；`--cross` 另外三條終端跨 origin 的也全中

## 相關

- [0010](0010-codex-ui-claude-backend.md)、[0012](0012-embedded-terminal-separate-origin.md)、
  [0014](0014-browser-tests-two-engines.md)、[0003](0003-appearance-as-data-four-layers.md)
