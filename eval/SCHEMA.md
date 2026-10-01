# dispatch_events.jsonl — 事件流 schema（ADR 0022 步驟 2 ①）

Append-only、一行一個 JSON 物件、**只加不改**（immutable）。這是 success rate / latency /
false-done / rework 等指標的唯一原始資料；指標由 `metrics.py` 從這裡「重算」，不預先聚合。

預設路徑：`~/lab/orch-tools/state/dispatch_events.jsonl`（環境變數 `DISPATCH_EVENTS_PATH` 可覆寫）。

## 一筆事件的欄位

| 欄位 | 型別 | 必填 | 說明 |
|---|---|---|---|
| `ts` | string | ✅ | ISO-8601 UTC，寫入當下由 logger 自動補（呼叫端不用給） |
| `task_id` | string | ✅ | 派工 slug／worker session id（跨階段串同一任務的 key） |
| `phase` | string | ✅ | 見下方階段列舉 |
| `actor` | string | ✅ | `orchestrator` / `worker` / `watchdog` / `human` |
| `project` | string | — | 例 `example-repo` |
| `ticket` | string | — | 例 `CU-86eyxvwfp` |
| `pr` | int | — | PR 編號 |
| `verdict` | string | — | `verify` 階段用：`pass` / `fail` |
| `detail` | object | — | 自由欄位（原因、檔案、錯誤碼、runner 名…） |

## phase 列舉（一個任務的生命週期）

| phase | 何時寫 | 用來算什麼 |
|---|---|---|
| `dispatch` | 派工當下 | 分母（dispatched 數）、latency 起點 |
| `first_action` | worker 第一個實質動作 | time-to-first-action |
| `claim` | worker 宣稱完成（CLAIMS.jsonl 產出） | false-done 分母 |
| `verify` | orchestrator `--verify` 出結果 | success rate（verdict=pass）、false-done（claim 後 verify=fail） |
| `rework` | CI 紅 / 衝突 / revert / 重派 | rework rate |
| `merge` | PR 合併 | 交付確認 |
| `close` | 任務結案 | latency 終點 |
| `error` | 任何非預期中止（safety stop、crash…） | 失敗歸因 |

## 由事件流可重算的指標（metrics.py）

- **success_rate** = `close`（有對應 `verify` verdict=pass）÷ `dispatch`
- **false_done_rate** = 「`claim` 後同 task 的 `verify` verdict=fail」÷ `claim`
- **rework_rate** = 出現過 `rework` 的 task ÷ `dispatch`
- **latency**：`verify(pass).ts − dispatch.ts`（p50/p90）、`first_action.ts − dispatch.ts`
- **cost**：與 `token_audit.py` 併看（不進事件流，避免自報值污染成功率）

## 不變式（違反就是資料壞了）
1. 每個 `task_id` 至多一筆 `dispatch`、至多一筆 `close`。
2. `close`/`merge` 前必有 `dispatch`。
3. 檔案只 append；任何「修正」用一筆新事件（例如 `verify` 再判一次）表達，不回頭改舊行。
