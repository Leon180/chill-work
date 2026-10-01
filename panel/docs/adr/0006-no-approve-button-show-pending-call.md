# 0006：面板不做「代為核可權限」按鈕，改成顯示它在等核可什麼

- 狀態：Accepted（之後由嵌入式終端提供「在面板上由人自己按」的路，見 0012）
- 日期：2026-09-08（報告）／2026-09-09 合併
- 決策者：🟡 報告建議、orchestrator 合併（`c076c6f`）；未找到 Leon 對這一條的逐字裁示
- 出處：`PANEL-APPROVE-IMPORT.md` ①「建議：不要做」；commit `c076c6f` 訊息

## 背景
想在面板上按一下就核可 worker 卡住的權限提示。

## 決定
- **不做代按核可。**
- 改做唯讀替代品：讀 transcript 尾端，找最後一個沒有對應 `tool_result` 的 `tool_use`，把「它到底要執行什麼」畫出來，讓人不必 attach 就知道值不值得 attach（`PANEL-APPROVE-IMPORT.md` ①「改做的替代品」、`c076c6f`）。

## 理由（`PANEL-APPROVE-IMPORT.md` 原文三條，任一條就足夠）
1. 沒有受支援的通道；唯一可程式化的那條明文拒絕（`c076c6f`：「面板代按不算使用者的同意」）。
2. 剩下只有模擬鍵盤／pty，而失效的樣子與成功一模一樣。
3. 當時面板的 CSRF 擋不住 DNS rebinding，把「核可任意工具呼叫」放上去等於把理論缺口變成可利用的。
- 真正的解法在派工端：`worker-settings.json` allow rules／`PermissionRequest` hook，事前決定而不是事後核可。

## 後果與代價
- 核可仍要進終端或手機 app（`README.md` 分層表「核可」列）。
- 2026-09-11 起的嵌入式終端讓人在面板裡對真的 `claude attach` TUI 自己按鍵，性質不同於代按（`TERMINAL.md`「一段話結論」）。

## 相關
- [0012](0012-embedded-terminal-separate-origin.md)
