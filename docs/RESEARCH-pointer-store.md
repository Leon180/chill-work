# 研究：orchestrator 訊息指標倉（pointer store）——動工前查證（2026-10-14）

> 任務規格：`~/.claude/jobs/03985da7/tmp/task-pointer-store.md`（Leon 置頂）。
> Leon 的附加條件：只用一手來源；**如果找到比指標倉更好的做法，就停在研究、不動工**。
> 研究細節：`proposal-panel-progress-evidence/pointer-patterns.md`（模式與框架），本檔 §1（Claude Code 官方文件）。
> 標記：🟢 有引用；🟡 推論。

## 結論

**沒有明顯更好的做法，照規格做，加 8 項調整（§4）。**
- 指標倉就是業界的 **Claim Check 模式**（EIP、Azure、AWS）🟢：大內容放進倉庫，訊息裡只帶一張「取件憑證」。
- 也符合 Anthropic 自己的建議 🟢：子代理「把工作存到外部系統，只回傳輕量的引用」；context 裡只放「輕量識別碼（例如檔案路徑）」，需要時才載入（just-in-time）。
- Claude Code 在本機 session 之間**沒有內建**按需讀取的機制 🟢，所以要自己做：倉庫＋`Read`／`get`。

## 1. Claude Code 本身提供了什麼（官方文件）

| 機制 | 行為 | 對指標倉的意義 |
|---|---|---|
| SendMessage（跨 session） | 只能傳純文字；同機上限約 100 萬字元；接收端畫面只顯示一行預覽，但「不論是否展開，Claude 都會讀完整訊息」；`@path` 不會附檔 🟢 code.claude.com/docs/en/cross-session-messaging | 寄出的每個字都進對方 context → 要改成只寄指標 |
| `FetchInboxMessage`（`file_id`） | 通知只帶 `file_id`，內容要另外抓——這正是原生的指標模式。但它**只用在 Remote Control 的聊天串轉送**，本機 session 用不到；官方文件也查不到這個工具 🟢（本 session 的工具定義）／🟡（未載入文件） | 證明「指標＋按需讀取」是 Claude Code 自己也採用的形狀 |
| Hook 輸出 | `additionalContext`／`systemMessage`／stdout 上限 1 萬字元；超過的會存成檔案，只換成「路徑＋前 2,000 字元預覽」，**但不會叫 Claude 去讀**；注入的文字會存進 transcript，resume 時重播 🟢 code.claude.com/docs/en/hooks | deliver-inbox 只投遞指標行，就能避開這個上限，也不會重播大段內容 |
| Bash 輸出 | 約 3 萬字元以上存檔，只回路徑＋前 2,000 字元預覽 🟢 tools-reference#output-limits | 同一種「大內容落檔、只回路徑」的形狀 |
| Channels（研究預覽） | MCP 通知 `{content, meta}`，單向、設計給聊天／webhook，沒有附檔機制 🟢 channels-reference | 不適合拿來傳大量資料 |
| 清掉舊的 tool result | 只有 API 端有文件（`clear_tool_uses_20250919`），而且清掉會讓 prompt cache 失效 🟢；Claude Code 內部有沒有用沒有寫 | 不能指望「之後再清掉」，要一開始就不放進來 |

## 2. 量測：值不值得做（本機實測，用今天做的 `token_audit --session`）🟢

- **現任 orchestrator 03985da7**：與其他 session 之間的訊息流量約佔 context 的 **12%**：
  - inbox／決策投遞 4.0%
  - 寄出的 SendMessage 2.8%，SendMessage 回傳 1.3%
  - subagent 回報 2.7%
  - task 通知 1.0%

  相比之下，Bash 的結果加指令佔 29%。
- **本 session**：收到的 peer 訊息是以 `queued_command` 附件的形式進來的（48k 字元，5.1%）。這是今天 `--session` 分類器的漏網之魚，之後要補。
- 🟡 解讀：指標倉能省下其中大部分（只留指標行和 tldr）。效果明確，但**不是最大的一塊**。最大的一塊是 Bash 輸出，那是另一題。

## 3. 外部做法比較（最多 3 個，每個一行）

| 方案 | 優點 | 缺點 | 工作量 |
|---|---|---|---|
| **A 照規格做的指標倉**（Claim Check＋tldr 分層＋ack／gc） | 標準模式；摘要分層正好對準「context 只放必要的」這個痛點 | 寫一支 CLI 加測試；要大家都改用它（第 b、c 步） | 低–中 |
| B 同一套機制，但欄位名稱改用 MCP `resource_link`／A2A 的名字（`uri`、`name`、`description`、`mimeType`） | 之後要接 MCP 或 A2A 時可以直接對應 | 這兩個規格都沒有 tldr、ack、TTL，這幾個還是要自己定 | 低（只是改名）→ **併入 A** |
| C 只約定格式「tldr＋路徑」，不寫 CLI | 零成本 | 沒有 id、ack、gc、完整性檢查，也沒有信任標記 | 最低，只當備案 |

**沒有比 A 更好的做法**，所以照 Leon 的條件繼續動工，並把 B 的欄位命名併進來。

## 4. 對規格的 8 項調整

1. **id 用內容的 sha256**：同一份報告重送就是同一個 id，等於什麼都沒做（不會重複投遞）🟢 Claim Check 冪等。
2. 先用 tmp＋link 原子寫入，**寫好才回傳指標**；已經存在就不覆寫（只寫一次）。
3. 加 `expires_at`；`gc` 依規格只**歸檔、不刪除**。
4. 小於約 2 KB 的內容直接放進訊息（inline）；指標行要標明是 `inline` 還是 `→ path`。
5. 存的內容一律標 `trust: untrusted-model-output`；`get` 輸出時包成「資料」而不是「指令」🟢 Anthropic memory tool 的安全建議。
6. id 要比對格式、解出來的路徑必須還在倉庫目錄內（防路徑穿越）。
7. tldr 上限約 120 字；`get` 支援 `--section`、`--lines`，可以只讀一段。
8. 指標行裡不放任何秘密；欄位命名對應 MCP：`uri`、`description`（＝summary）、`mimeType`。
