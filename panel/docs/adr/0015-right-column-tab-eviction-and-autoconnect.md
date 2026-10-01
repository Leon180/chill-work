# 0015：右欄分頁——滿了不淘汰等權限的；自動連線由伺服器決定

- 狀態：Accepted（面板 main 現況：只有 orchestrator 自動連線。orchestrator ADR-0005 C「worker 第一次開啟自動連線」與 shell 分頁在 `worktree-panel-shell-and-jump`，**尚未合進面板 main**：本輪 `git merge-base --is-ancestor 5724cdd main` → rc=1）
- 日期：2026-09-14（worker 不自動連）；2026-09-15（淘汰規則 A+B）
- 決策者：Leon（09-14 對 `PANEL-NEXT.md` §3「照建議」；09-15 回報「點上方的權限 chip 快速切到 session 分頁，有時候會蓋掉舊的」後核可 A+B）
- 出處：`TERMINAL.md` §2.6「第二輪」第 3 點、§2.3 #7、§1 表「worker 頁面不自動連線」；`~/lab/experiments/2026-09-15-panel-tab-evict/TAB-EVICT.md`；commit `7647937` 訊息；dispatch prompt `prompt-panel-tab-evict.md`、`prompt-panel-right-term.md`
- **自動連線政策的編排層決定（含 09-15 的 C）**：orchestrator `docs/adr/0005-panel-terminal-embedding-shell-autoconnect.md`

## 背景
右欄每個對象一個 iframe：orchestrator 常駐＋worker 分頁最多 3。開第 4 支時 `planOpen` **靜默**淘汰最久沒用的那格，Leon 看起來像「蓋掉」（`prompt-panel-tab-evict.md`）。

## 決定
- **B**：淘汰只挑**不在等權限**的 worker 分頁；全部都在等時不淘汰、不開新分頁，在分頁列下方問「要關掉最久沒用的 <id> 並開 <新 id> 嗎？」（`TAB-EVICT.md` §1「B」、`TERMINAL.md` §2.6）。
- **A**：有淘汰時分頁列下方提示「已關閉最久沒用的分頁 <id> · 復原」，約 8 秒自動收；焦點在提示裡時不收（`TAB-EVICT.md` §1「A」）。
- **自動連線（面板 main 現況）**：只對「面板 iframe ＋ 登記檔 orchestrator」由伺服器寫 `term-autoconnect=1`；網址帶 `autoconnect=1` 無效；worker 分頁維持在 iframe 內按一次「連線」（嵌入時要游標停 1 秒）（`TERMINAL.md` §2.3 #7、§2.6 表；`prompt-panel-right-term.md` 第 4 點：「不做 `?autoconnect=1` 讓面板 origin 能開 worker PTY」）。

## 理由
- 等權限的分頁是人最需要回去按的那格，被淘汰就是漏看（🟡 推論自 Leon 的回報與 B 的形狀；`TAB-EVICT.md` 未寫成一句理由）。
- 靜默的狀態改變與「點了沒反應」長得一樣，所以淘汰要講、要能復原（同一判準見 `d394c36`「安靜的失敗與『點了沒反應』長得一樣」）。
- worker 自動連線會讓面板 origin 能開 worker PTY；准不准必須由伺服器決定（`TERMINAL.md` §2.6「採用的緩解」）。

## 後果與代價
- 全部在等時要多按一次確認。
- 復原只回到最近一次淘汰（`TAB-EVICT.md`「新的淘汰取代舊提示」）。
- 若 shell-and-jump 合併，worker 第一次開啟會改成伺服器判定行程在跑就自動連（orchestrator ADR-0005 C），R14 的範圍隨之擴大——屆時本則狀態要更新或以新 ADR 取代。

## 後續（2026-09-16，不改寫原決定）
- **自動連線政策一個字都沒改**：仍然只對「面板 iframe ＋ 登記檔 orchestrator（嚴格解析）」由伺服器寫
  `term-autoconnect=1`，仍然由 `term.py` 決定、不看網址。
- 變的只是**前端從哪裡拿到那一支的 id**：右欄頂部的 orchestrator 卡片移除後，
  `GET /api/orch`（整份狀態）換成 `GET /api/orch/primary`（只回常駐那一支），
  `js/orch.js` 砍成只做這件事再交給 `right-term.setOrchestrator()`。
  輪詢從「收著 30 秒／展開 5 秒」變成固定 30 秒（沒有「展開」這個狀態了），
  影響的是 `TERMINAL.md` R18 的殘留時間上限，見該處註記。
- 回歸測試：`tests/orch-primary-browser.cjs`（B1／B2 釘住「右欄第一格仍會自動連上伺服器挑的那一支」，
  走真的 `panel.py` → `term.py`，用假 claude 的 argv 記錄驗 attach 了誰）。

## 相關
- [0012](0012-embedded-terminal-separate-origin.md)、[0005](0005-orchestrator-not-drawn-explicit-registry.md)、orchestrator `docs/adr/0005-panel-terminal-embedding-shell-autoconnect.md`
