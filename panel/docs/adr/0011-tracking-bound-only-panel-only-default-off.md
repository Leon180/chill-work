# 0011：任務自動追蹤——只追有綁定的、只在面板上提示、預設關

- 狀態：Accepted（09-15 由 [0016](0016-github-notifications-and-pins.md) 擴充目標來源）
- 日期：2026-09-11
- 決策者：Leon（「快照＋比對」與兩個「動態在哪裡看」的需求是 Leon 09-11 的指示，`TRACKING.md`）；🟡「只追有綁定」「預設關」未找到逐字裁示，出自設計文件
- 出處：`TRACKING.md` 開頭、「怎麼開、怎麼關」、「只追有綁定的：綁定從哪來」、「動態在哪裡看」、「偵測方式：快照＋比對」；commit `67ca8e2`、`c812d3c`、`1204ae3` 訊息

## 背景
Leon 想知道 worker 在做的 ClickUp 單、GitHub issue／PR 有沒有新動態，但不能變成燒 token 或誤報的東西。

## 決定
- **只提示在面板**：貓身上 `🔔N`、header「動態」清單、貓詳細資訊裡的「任務動態」。**完全不碰 Claude**：沒有 `--tell`、`--wake`，不寫 inbox、不寫 `~/.claude/jobs/`（`TRACKING.md` 開頭）。
- **只追有綁定的**，而且沒有發明新的綁定：來源只有 `dispatch-intent.json` 的 `ticket` 與 `/api/board`；派工單號優先於 transcript 提到的單號；worktree 比對只收 `/.claude/worktrees/` 底下的 cwd（`TRACKING.md`「綁定從哪來」、`c812d3c`）。
- **預設關**；關閉時輪詢執行緒只睡覺，連綁定都不算（`TRACKING.md`「怎麼開、怎麼關」、`67ca8e2`「預設關」）。
- 偵測用「快照＋比對」：正規化樹、Merkle 雜湊、淺抓／深抓；第一次只建基準線不補列（`TRACKING.md`「偵測方式」、`98f6ef2`）。
- 只讀：ClickUp 只 GET、`gh` 只 `gh api -i`；單一寫者鎖（`tracking/.lock`），拿不到鎖的面板唯讀（`1204ae3`）。

## 理由
- 提示進面板而不進 session，是為了不把追蹤變成燒 token 的功能（同 [0007](0007-notes-never-touch-claude.md) 的判準）。
- transcript 提到的單號是「順帶提過」不是「在做這張」：`ed1cf4c4` 被綁錯單、自己的單反而沒追，Leon 在留言面板沒抓到（`TRACKING.md`「派工單號優先」）。
- 錯的訊號或靜默失敗比沒有訊號更糟：每個來源寫最後成功、錯誤原文（`TRACKING.md`「面板原則怎麼落實」）。

## 後果與代價
- 沒綁定的串看不到——09-15 portal-api #140 就是這樣漏掉，促成 [0016](0016-github-notifications-and-pins.md)。
- 綁定新鮮度跟著 `/api/board` 走（實測當下快照 62 小時前，`TRACKING.md`）。
- 09-14 錯誤分級、未讀／已讀 tab（`2e7d250`）是這條決定下的調整，不是新決定：頂端只放未恢復或需要人處理的錯誤。

## 相關
- [0016](0016-github-notifications-and-pins.md)、[0018](0018-task-progress-ticket-centric.md)
