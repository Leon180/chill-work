# 0014：瀏覽器測試跑兩個引擎（Chromium＋WebKit）；playwright 放穩定位置

- 狀態：Accepted
- 日期：2026-09-12（加 WebKit）；2026-09-14（playwright 搬到穩定位置、恢復 WebKit）
- 決策者：Leon（09-12「Leon 核可」Tauri 前置 1a，含 runner 加 WebKit：`docs/CLAUDE-CODEX-ACK-2026-09-11.md`「更新 09-12 16:30」，未 commit；09-14 裁示「③ WebKit 回歸恢復」：`ORCH-ENTRY.md` §7）
- 出處：`PANEL-CONFIRM-LINKS.md` 結論、§4、§6；`ORCH-ENTRY.md` §7.2、§7.3；`tests/run-browser-engines.py` 檔頭 docstring；commit `870b0c4`、`5bbd2ee`、`b0f2818`

## 背景
若將來把面板包成 Tauri，殼裡是系統 WebKit，不是 Chrome；Tauri 的 WKWebView 不實作 `confirm()`，按鈕會靜默失效（`run-browser-engines.py` 檔頭；ACK「更新 09-12 16:30」）。

## 決定
- `tests/run-browser-engines.py`：同一批瀏覽器測試在 Chromium 與 WebKit 各跑一輪；Chromium 那一輪用本機 Google Chrome（`executablePath`），原有 runner 一個字不改（`PANEL-CONFIRM-LINKS.md` §6）。
- 純機械改寫＋守門：換不掉引擎、WebKit 仍帶 `executablePath`、仍指 8797、仍寫 `docs/shots` → 整支拒絕執行（§6「runner 的做法與守門」）。
- 瀏覽器放 `PLAYWRIGHT_BROWSERS_PATH=~/.cache/cat-cafe-panel/playwright`（不碰 `~/Library/Caches/ms-playwright`）；**playwright node 套件放 `~/.cache/cat-cafe-panel/node`，版本 1.63.0 對齊既有的 `webkit-2359`**，可用 `PANEL_PLAYWRIGHT` 覆寫（`ORCH-ENTRY.md` §7.3、`run-browser-engines.py`）。
- 之後每一輪 worker 的交件都跑兩引擎（`b77537f`、`2e7d250`、`07d4265`、`7647937` 訊息皆寫「兩引擎」）。

## 理由
- 加跑 WebKit 不是形式：抓到兩個 Chromium 測不出來的真缺陷（WebKit 的 Tab 不停在按鈕上 → 焦點鎖等於沒鎖；另一條見 §4），且有一道防線只有 WebKit 那一輪抓得到（`PANEL-CONFIRM-LINKS.md` 結論）。
- playwright 原本在 `/private/tmp`，09-14 被系統例行清理剪掉 `package.json`／`index.js`，`require` 直接失敗；1.54.1 要 webkit-2191、手上只有 2359（`ORCH-ENTRY.md` §7.2、runner 註解）。

## 後果與代價
- 一輪五支約 Chromium 36.9s＋WebKit 34.6s（`PANEL-CONFIRM-LINKS.md` §6，當時的量測）；支數之後增加。
- Playwright 的 WebKit 不等於系統 Safari／Tauri 的 WebKit，真的殼要另外 smoke（runner 檔頭）。
- `~/.cache/cat-cafe-panel/node/` 是 worktree 外刻意留下的狀態（`ORCH-ENTRY.md` §6）。

## 相關
- [0012](0012-embedded-terminal-separate-origin.md)
