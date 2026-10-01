# 0021：決策收件匣——orchestrator 登記、Leon 在面板就地回覆，回覆預設送給現任 orchestrator

- 狀態：Accepted（實作）；worker deny 規則為**草稿**，由 Leon 套到控制平面
- 日期：2026-09-22
- 決策者：Leon（09-22「需要我回覆的可以做成像是信箱那樣……讓我直接在那邊回覆，不用切來切去」；同日「需要我回覆的丟訊息在這邊（orchestrator），我不太喜歡一個一個切視窗」，memory `decisions_in_orchestrator_window`）；「預設送 orchestrator、只有兩條端點」由派工 prompt 指定
- 出處：`PANEL-DECISION-INBOX.md`；`panel_decisions.py` 模組說明；`js/decisions.js` 檔頭

## 背景
需要 Leon 決定的事散在各 session 的對話裡，他得一支一支切過去看、回。面板既有的「💬 回覆」只知道「哪支在等」，
不知道「在等什麼決定、有哪些選項、orchestrator 建議哪個」。

## 決定
1. **資料**：`~/.claude/panel-decisions.json`（`PANEL_DECISIONS_PATH` 可覆寫）。欄位：id（12 hex）、建立時間、
   來源 session（可空）、單號／PR、相關連結（≤5）、標題（≤120 字）、問題全文（markdown，≤8000 bytes）、
   選項（0～6，有選項就必須有一個 orchestrator 建議）、緊急度、狀態（open／answered／withdrawn）、回覆與投遞結果。
   寫法照 `panel_notes.py`（[0007](0007-notes-never-touch-claude.md)）：原子寫入＋flock、**超限拒絕不截斷**、**壞檔不寫**。
2. **寫入者只有 orchestrator**，用 `python3 panel_decisions.py add …`。CLI 另有防呆（`CLAUDE_JOB_DIR` 的 job 不在登記檔就拒），
   但那不是邊界——worker deny 草稿見 `PANEL-DECISION-INBOX.md` §7。
3. **UI**：頂列 segmented 多一顆「決策」（跟「訊息」同一種：換掉舞台那一格，不是覆蓋層），左列表、右閱讀窗格；
   待處理橫條多一組「🗳 決策 N」chip。
4. **回覆送到哪**：預設送**現任 orchestrator**（同右欄「現任」判定：登記檔最後一支沒有確定消失的，done 也算）的 inbox，
   走既有 `do_tell`，訊息開頭 `[決策 <id>] <標題>`。次要選項「同時直接送給來源 session」只送**這一則登記的那支**。
   **請求裡沒有收件人欄位**。
5. **端點只有兩條新 POST**：`/api/decisions/<id>/answer`、`/api/decisions/<id>/withdraw`（正規表達式封閉，其餘 404），
   外加唯讀 `GET /api/decisions`。POST 過既有 Host／Sec-Fetch-Site／Origin／token 四道（[0008](0008-single-screen-complete-closed-strong-auth.md)）。
   只寫 inbox 與決策檔、不開行程 → 遠端層（同 `/api/tell`，[0013](0013-local-vs-remote-layer.md)）。
6. **撤回**：送出的訊息收不回來，所以撤回＝標成 withdrawn＋送一則固定格式的撤回通知（「先不要照那個回覆執行」）
   給 orchestrator，回覆時送過來源 session 的也通知它。撤回後不能再回覆（要改主意，由 orchestrator 重新登記一則）。
7. **不做**：不代按權限（[0006](0006-no-approve-button-show-pending-call.md)）；不把回覆寫進 worker 的任何檔案（只有 inbox，那是既有通道）；
   面板不判斷、不執行決策。

## 理由
- **預設送 orchestrator，維持「單一執行者」**：決策常常牽動別的 session（派工、合併、停掉誰）。直接送 worker 會讓
  orchestrator 不知道 Leon 決定了什麼，下一輪就可能做出矛盾的事。orchestrator 是唯一看得到全局的那一個。
- **收件人由伺服器決定**：一旦請求可以指定收件人，這兩條就變成「對任意 session 說話」的第二個通道，
  繞過 `/api/tell` 對 orchestrator id 的硬擋與日後加在它身上的任何限制（0008 的「沒有通用指令 API」）。
- **先送再寫、整段持鎖**：送失敗時什麼都不寫（維持 open，可以重按）；連按兩次在鎖裡擋掉（409，不會送兩次）。
  反過來先寫 answered 再送，會留下「已回覆」但沒人收到的狀態。
- **inbox 檔名帶 `dec-<id>`**：`do_tell` 原本只用秒級時間戳命名，同一秒送兩則給同一支會互相覆蓋；
  決策收件匣連續回覆兩則的機率不低，所以加上 tag（`-panel.md` 結尾不變，計數與 Stop hook 照舊）。

## 後果與代價
- orchestrator 要學會一支新 CLI，並在收到 `[決策 …]` 訊息時自己轉達與執行；它沒做，Leon 的回覆就停在 orchestrator。
- 現任 orchestrator 是 done 時照樣投遞，但要等它下一次回合結束才讀得到（inbox 的既有限制）；回應訊息會寫明投遞結果。
- `PANEL_ORCH_ENTRY=0` 時兩條 POST 回 404（沒有 orchestrator 入口就沒有地方送）。
- 已回覆／已撤回的會一直留著，直到 orchestrator 跑 `prune`（上限 200 筆、未回覆上限 50 則，超過就拒絕新增）。
- worker 端的阻擋靠 deny 清單，面板這邊擋不到 worker 用 python 直接寫檔。

## 相關
- [0006](0006-no-approve-button-show-pending-call.md)、[0007](0007-notes-never-touch-claude.md)、[0008](0008-single-screen-complete-closed-strong-auth.md)、[0013](0013-local-vs-remote-layer.md)、[0014](0014-browser-tests-two-engines.md)
