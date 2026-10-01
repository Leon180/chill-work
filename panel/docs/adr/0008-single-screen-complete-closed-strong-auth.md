# 0008：單一畫面做完所有動作——完整＋封閉＋強認證

- 狀態：Accepted
- 日期：2026-09-11
- 決策者：Leon（原話：「work panel 的最終目的是在這個單一畫面上可以做完所有動作」）；「完整＋封閉＋強認證」的調和由 orchestrator 建議
- 出處：`README.md`「三個設計原則」③（commit `8708944`）；orchestrator memory `panel_single_screen_principle.md`；`PANEL-ORCH-CONTROLS.md` §1「五」；`TRACKING.md`「面板原則怎麼落實」

## 背景
README 原本的原則③是「唯讀＋封閉動作集合、沒有通用指令 API」。Leon 09-11 要求所有動作都能在面板上做，與「面板不能變成本機的 shell」衝突（memory `panel_single_screen_principle`）。

## 決定（`README.md` ③）
- **完整**：送訊息、喚醒、叫回、停止、標記結案、便條、attach、刪除 session……都在面板上做，不留「這一步去終端機做」的斷點。
- **封閉**：每個動作是一個明確的端點，參數各自驗證、固定 argv、不經 shell。**沒有通用指令 API**。
- **強認證**：所有 POST 都過 Host、Origin、token；**動作越不可逆，確認越強**。例：`claude rm` 有未提交／未推的 commit 一律拒絕、要逐字輸入 session id（`README.md`、`0d3f8db`）。

## 理由
- 面板能執行任意指令的那一刻，瀏覽器就變成本機的 shell，而任何你造訪的網站都能 POST 到 127.0.0.1（`README.md` ③）。
- 面板能做的事越多，被瀏覽器劫持的代價越大（memory `panel_single_screen_principle`「Why」；`TERMINAL.md` §2.2）。

## 後果與代價
- Origin 檢查擴到所有 POST（`54f4fc8`；`PANEL-ORCH-CONTROLS.md` §1「五」）。
- 嵌入式終端是**唯一刻意開的例外**（`README.md`「安全」、[0012](0012-embedded-terminal-separate-origin.md)）。
- 不適合做成按鈕的動作要給替代形式（表單＋二次確認），而不是直接排除（memory「How to apply」）。
- 後續每個功能都照這條落實，例如任務追蹤的設定全在側欄、`POST /api/tracking/<動作>` 封閉清單（`TRACKING.md`「面板原則怎麼落實」）。

## 相關
- [0012](0012-embedded-terminal-separate-origin.md)、[0013](0013-local-vs-remote-layer.md)、orchestrator `docs/adr/0005-panel-terminal-embedding-shell-autoconnect.md`
