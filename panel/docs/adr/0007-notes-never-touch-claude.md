# 0007：個人便條紙完全不碰 Claude

- 狀態：Accepted
- 日期：2026-09-09（規格）／2026-09-11 實作合併（`f85a687`）
- 決策者：Leon（`panel_notes.py` docstring：「規格（Leon 2026-09-09 定的，照做）」）
- 出處：`panel_notes.py` 模組 docstring；`PANEL-ORCH-CONTROLS.md` §1「三、個人便條紙」

## 背景
目的是「來不及處理但不想立刻動手」時快速記一筆待辦，**省 token**（`panel_notes.py`）。

## 決定（`panel_notes.py` docstring）
- 不發通知、不進任何 session 的 context、不觸發任何 session、不寫 `dispatch-intent.json` 或任何控制平面狀態。可用 grep 驗：本檔不 import `subprocess`、`inbox`、`capacity`。
- 存在 `~/.claude/panel-notes.json`（`PANEL_NOTES_PATH` 可覆寫，測試一律用暫存路徑），**獨立於 session 生命週期**，`claude rm` 刪不到。
- 原子寫入（暫存檔＋fsync＋`os.replace`）；行程內 `threading.Lock`、行程之間 `fcntl.flock`（8787 與 8797 可能同時開著）。
- 超過上限就拒絕、不截斷；檔案壞了就不寫；清成空白＝刪掉那一筆。

## 理由
- 「便條寫完自動送給 orchestrator 是完全反效果——等於把一個省 token 的功能變成燒 token 的功能」（docstring 原文）。
- 截斷等於靜靜吃掉 Leon 寫的字；覆寫壞檔會讓舊便條全沒（docstring「刻意的決定」）。

## 後果與代價
- orchestrator 看不到便條；要讓 Claude 知道就得另外「跟牠說話」。
- 同一原則延伸到任務追蹤：「完全不碰 Claude」（見 [0011](0011-tracking-bound-only-panel-only-default-off.md)）。

## 相關
- [0008](0008-single-screen-complete-closed-strong-auth.md)、[0011](0011-tracking-bound-only-panel-only-default-off.md)
