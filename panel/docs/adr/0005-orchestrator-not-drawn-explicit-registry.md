# 0005：orchestrator 不畫在板上；判準用明寫的登記檔

- 狀態：Accepted（**「入口」那一條 Superseded，2026-09-16**；「不畫在板上」與登記檔判準不變）
- 日期：2026-09-08
- 決策者：Leon（「我目前會在上面看到你這個 session，但你是 orchestrator，不應該出現在上面」）
- 出處：commit `be16b38` 訊息；`README.md`「orchestrator 入口」

## 背景
面板畫的是 worker。orchestrator 自己也是 background session、登記在 `~/.claude/jobs/`，不排掉就會把自己畫成一隻貓（`be16b38`）。

## 決定
- 用明寫的登記檔 `~/.claude/dispatch-orchestrators` 排除（一行一個 `<8碼id>  # 註解`，可多行）。
- 檔案不存在＝不排除任何東西，回到原本行為——**壞掉的方向是多畫一隻，不是少畫一隻**（`be16b38`）。
- 2026-09-14 起頂列另有「orchestrator」入口，只有三件事：開終端機、跟牠說話、看狀態；停止／`claude rm`／叫回／喚醒／全部復原在伺服器端拒絕 orchestrator id（`README.md`「orchestrator 入口」、`b77537f`）。
  - ⚠️ **2026-09-16 Superseded：那個入口（右欄頂部的 `#rt-orch`）已移除。** 右欄第一格預設就是
    orchestrator 的嵌入式終端（`b4a20de`），卡片是同一件事的第二個入口。Leon：「目前 orchestrator
    已經 default 使用 terminal，所以原本有一個他的專屬面板可以移除。」
    **原決定沒有被改寫**：orchestrator 仍然不畫在板上、仍然用明寫的登記檔判斷、
    停止／rm／叫回／喚醒／全部復原／結案仍然在伺服器端拒絕——變的只是「有沒有一塊 UI 把它畫出來」。
    看狀態與說話改在右欄第一格的終端裡做；沒有終端時（遠端層／`PANEL_TERMINAL=0`）
    右欄仍有一個只寫 inbox 的說話框（`POST /api/orch/tell`）。
    原委與「原本能做、移除後改用什麼做」見 `ORCH-ENTRY.md` 開頭的移除註記。

## 理由（試過但不採用的三種，`be16b38` 原文摘要）
- 「意向書裡沒這筆」→ 手動起的 session 也沒有，會連真工作一起藏掉。
- 「cwd 等於 orchestrator home」→ 派去修 orchestrator 自己的 worker 也會中。
- 「名字含 orchestrator」→ 字串比對，改個名字就失效且不出聲。
- 貓數要跟容量數字對得起來（`README.md`「orchestrator 入口」）。

## 後果與代價
- 登記檔要人維護；登記錯了會少畫一支 worker。
- 入口讓面板 origin 的 XSS 能「用 Leon 的口吻對 orchestrator 下指令」（`TERMINAL.md` §2.5「結論（誠實版）」）；Leon 09-14 裁示維持預設開（`ORCH-ENTRY.md` §7、`b77537f`）。

## 相關
- [0012](0012-embedded-terminal-separate-origin.md)、[0013](0013-local-vs-remote-layer.md)
