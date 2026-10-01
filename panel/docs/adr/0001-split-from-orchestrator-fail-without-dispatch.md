# 0001：面板從 orchestrator 抽成獨立 repo，但對 dispatch 的依賴不假裝獨立

- 狀態：Accepted
- 日期：2026-09-07
- 決策者：🟡 commit 作者 Leon Li（commit 由 Claude 協作寫成；訊息沒有寫明是誰拍板）
- 出處：commit `19a2bc3` 訊息；`README.md`「相依」

## 背景
面板最早長在 `orchestrator` 裡。兩者變動節奏不同：面板是外觀與互動，dispatch 是編排邏輯（`19a2bc3`）。

## 決定
- 抽成獨立 repo `cat-cafe-panel`。
- 仍讀 dispatch 的 `capacity.py` 與 `inbox.py`，預設找 `~/.claude/skills/dispatch`，可用 `DISPATCH_DIR` 覆寫。
- **找不到就直接失敗**，不退化成「畫得出來但數字是空的」（`19a2bc3`、`README.md`「相依」）。

## 理由
- 分開演進，互不拖累（`19a2bc3`）。
- 空數字看起來跟「沒事」一樣，比報錯更危險（同一句話的反面；README 原則②的同一種判準，見 [0002](0002-only-draw-verified-signals.md)）。

## 後果與代價
- 面板不能單獨跑；測試要自備假 dispatch 或指到真的 dispatch 目錄。
- 之後面板陸續多讀了 `~/.claude/dispatch-orchestrators`、`dispatch-intent.json`、呼叫 `dispatch.sh --wake`、`orch.sh --respawn`（`README.md` 分層表），耦合面比抽出當時更大。🟡 這是從端點清單推的，沒有逐一量測。

## 相關
- [0002](0002-only-draw-verified-signals.md)
