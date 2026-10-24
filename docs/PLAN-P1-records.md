# PLAN P1：id 與紀錄（影子模式）

> 狀態：**Leon 10/25 核可**（三題照建議：清理卡住的任務；成本在 Stop hook 算、超過 1 秒改用 sweep；PR-6 一起做）。依據 [`DESIGN-stage-dag.md`](DESIGN-stage-dag.md) §4.5、§5.4 P1 列。
> 證據標記同設計文件：🟢 讀過程式或在 live 量過、🟡 推論。量測都在 release 0.9.0、live 唯讀。

## 1. 目標與結束條件

§5.4 P1：task 去重；attempt id 進所有紀錄；每條結案路徑都寫結案事件；`stage_runs` 先只有一個 stage；成本寫進 bus。
**影子模式**：只多寫紀錄，派工行為一個字都不改；新加的寫入一律 fail-open（寫不進去只記 log，不擋派工）。

**結束條件（跑滿 7 天後量）**：
1. 這 7 天每個已結束的 attempt 都有 `usd`、`outcome`、`fail_reason`（還在跑的不算），覆蓋率 100%。
2. `eval/metrics.py` 的 success_rate 跟人工對帳一致：同一個分子、同一個分母，差異清單是空的。
3. 成本對得上：7 天內被派工的 session，`stage_runs` 的 usd 加總跟 `token_audit` 對同一批 session 的結果相差 ≤5%。

## 2. 現況（🟢 2026-10-25 量）

| 項目 | 現況 | 依據 |
|---|---|---|
| task 重複 | work 的 bus 有 1265 筆 `task.created`，只有 44 筆接到 `task.attempt`；1221 個任務卡在 `created`，其實只有 7 種標題，其中 1069 筆同一個標題（10/22–23） | `tasks` 投影 |
| 重複的原因 | `task.created` 在入場檢查**之前**寫（`dispatch.sh:596-605`）；滿載時排隊（`:636-645`），同一個 slug 再派一次就再建一個新任務，佇列檔又以 slug 為名互相覆蓋（`capacity.py:430`）。外部某個迴圈重派同一件事 1069 次，每次都多一個 `created` | 程式＋投影 |
| attempt id | 沒有。`tasks.attempt` 只是計數器（`task.py:324`）；eval 的 `task_id` 其實是 session id | `task.py`、`eval/events.py` |
| 結案事件 | live 有 583 支 session 已結案（`dispatch-closed.json`），eval 只有 5 筆 `close`：只有 `orch.sh --close` 會寫（`orch.sh:202`）。`dispatch.sh --close`、面板「結案」、結案盤點、`--wake` 改派都只寫帳本 | `inbox.mark_closed` 的呼叫者 |
| success_rate | 0.0035（1/288）：分子只算「有 close 而且 verify 過」，close 幾乎都沒寫，所以結構性偏低 | `eval/metrics.py:92-125` |
| 成本 | 沒有按任務記。`token_audit.price_usd` 可以重用，但 `collect()` 一次掃全部 transcript、subagent 不併回父 session | `token_audit.py:188-311` |
| orch.sh | 完全不寫 task 事件（沒有 create／attempt） | `orch.sh:120-173` |
| 其他小洞 | `tasks.owner` 填成了 `writer`（`task.py:316-319`）；spool 是全機一份 `~/.claude/task-spool.jsonl`，不分實例；面板 `replies_view` 只看最近 20000 個 seq（`tracking_bus.py:142`），事件變多會把 ClickUp 回覆擠出視窗 | 程式 |

## 3. 做法（6 個 PR，依序；每個都可以單獨上線）

**PR-1 attempt id 串起所有紀錄**
- `attempt_id = <task_id>.<n>`（例 `t-20261025-ab12cd.1`）：讀得出屬於哪個任務、第幾次，不用另外查表 🟡。沒開 task 事件（旗標關）時用 `s-<session8>.1`。
- 在 `dispatch.sh _launch`（一般派工、`--drain`、`--wake` 改派都走這裡）與 `orch.sh _launch` 產生，`claude --bg` 拿到 session id 之後寫進：
  - eval `dispatch` 事件的 detail
  - `dispatch-intent.json` 那筆
  - `task.attempt` 的 payload，加 `attempt_id`、`launcher`
- `auto_verify` 用 jid 查 intent 拿到 attempt id，寫進 verify 紀錄與 eval 的 `claim`／`verify` 事件。
- `orch.sh` 補 `task.created`／`task.attempt`（跟 dispatch.sh 同一個旗標、同一個 fail-closed 規則）。
- 順手修 `tasks.owner`。
- `--wake` 的 resume（同一支 session 接回）**不是**新 attempt；改派（開新 session）才是。

**PR-2 task 去重**
- 建任務前先找：同一個實例裡，「slug＋prompt 雜湊」相同而且還沒到終態的任務 → 重用它的 task id，不另建（`task.create --dedup`）。滿載排隊、重派同一件事都只會有一個任務。
- spool 改成每個實例一份（跟 bus 一樣跟著 `bus_path` 走）。
- **一次性清理**（要 Leon 同意，見 §5 第 1 題）：`task.py cleanup --dry-run` 列出「重複而且從沒接到 attempt」的任務。同標題只留最新一筆，其他寫 `task.closed{end: abandoned, reason: "dedup-cleanup"}`。只寫 bus 事件，不刪任何東西；投影可以從事件重建。

**PR-3 每條結案路徑都寫結案事件**
- 結案的共同出口是 `inbox.mark_closed`（`dispatch.sh --close`、`--watch`、`--wake`、面板 `/api/close`、結案盤點、`orch.sh --close` 都經過它）。在這裡統一寫：
  - eval `close`（帶 attempt id 與理由）
  - 有 task id 而且還沒終態時，寫 `task.closed{end: abandoned|done, reason}`：verify 過的算 done，其他算 abandoned
- 拿掉 `orch.sh` 自己那筆 eval close，避免重複。
- `--reopen` 寫一筆 `reopen`（eval 加這個 phase）：metrics 看最後一筆。
- `claude stop`／`claude rm` 不是結案，不寫。

**PR-4 `stage_runs` 與成本**
- 新的投影表 `stage_runs`，從 bus 事件重建。一個 attempt 一列，P1 只有一個 stage（`task`）。欄位是 §4.5 的子集：
  - 身分：`attempt_id`、`task`、`instance`、`session_id`
  - 時間：`started_at`、`stopped_at`、`verified_at`、`ended_at`
  - 成本：`tokens_in/out/cache_*`、`usd`
  - 結果：`outcome`、`fail_reason`、`guards`（verify 的 T/F/U 摘要）
  - 其餘欄位（資源峰值、分類器）留到 P2／P4。
- **成本**：新 `dispatch/attempt_cost.py`
  - 讀這個 attempt 的 transcript 加上它的 subagent 檔，以 `message.id` 去重，只算 attempt 期間的那段（fork 會複製舊歷史）。
  - 用 `token_audit.price_usd` 計價。框架自己從 transcript 算，不讓 worker 自報。
- **寫進 bus 的時機**：Stop hook（`auto_verify`，本來就在每次停下時跑）寫 `attempt.stopped{attempt_id, tokens, usd, verify_status}`，累積到當下。
  - 不新增常駐行程（§5.5 第 5 項）。
  - 漏寫的由 `attempt_cost.py sweep` 補（watchdog 每 600 秒順便跑一次，或手動跑）。
- **outcome／fail_reason**：P1 先用現有的訊號對應到 §4.5 的封閉 enum。

  | 現有訊號 | outcome | fail_reason |
  |---|---|---|
  | verify pass | passed | — |
  | verify fail | failed | `guard_F:verify` |
  | no_claims | failed | `guard_F:no_claims` |
  | unverifiable | failed | `unknown` |
  | 人工結案而且沒 pass | abandoned | `human_abandon` |
  | session 消失、沒有 Stop | abandoned | `lease_expired` |

  其他 enum 值（`api_error`、`session_limit`、`context_exhausted`…）要讀 transcript 判斷，P1 先記 `unknown`，P2 再細分。
- 先修 `replies_view`：改成在 SQL 裡先依 kind 過濾再取最近的，不受 seq 視窗影響。

**PR-5 指標與對帳**
- `eval/metrics.py` 加 `--by attempt|task`，預設不變。
- 新 `eval/reconcile.py`：同一個時間窗，把四份來源逐支對起來，列出不一致：
  - `dispatch-closed.json`（人工結案的真相）
  - `dispatch-verify/<id>.json` 的最後狀態與 `log.jsonl`
  - `tasks`／`stage_runs` 投影
  - eval 事件
- 現有的 `task.py check`（投影 vs verify 紀錄）併進來。

**PR-6（建議，可跳過）把 bus-maintenance 收進 converge**
- P1 之後 bus 是主要紀錄。每日備份從 10/14 起沒跑過（§2.4 第 3 項），而且它的預設 DB 不是各實例的 `bus_path`。
- 做法：改成逐實例備份，`converge` 加 plist 列，`apply` 會自動裝上。

## 4. 上線與量測

1. PR-1 到 PR-5（加上 PR-6）各自合併、出 release、`switch --target all`、selftest、`converge apply --dry-run` 0 個動作。
2. **影子期第 0 天**＝PR-5 上線那天。旗標 `~/.claude/dispatch-tasks.on` 現在就是開的（🟢），各實例的 bus 都在寫。
3. 每天一次（掛在 watchdog 或手動）：`python3 eval/reconcile.py --since 1d`，結果寫進 shared notes 的 P1 報告檔。看到一次不一致就修，修完重算。
4. 第 7 天量結束條件，三項各給數字：
   - 覆蓋率（attempt 數，有 usd／outcome／fail_reason 的各幾支）
   - success_rate（metrics 對 reconcile，兩邊的分子、分母）
   - 成本差異（%）
5. 另外隨機抽 10 個 attempt 給 Leon 人工看（transcript、verify 紀錄、結案理由），確認 outcome 標得對。

**不變的東西**（每個 PR 都要守）：
- 派工、入場、佇列、verify 的判定一律不改。
- 新寫入一律 fail-open，原本 fail-closed 的 `task.created` 維持原樣。
- 面板不讀新的表，只有 `replies_view` 那個修正例外。

## 5. 決定（Leon 10/25：三題都照建議）

1. **1221 個卡住的任務要不要清**？做法是同標題只留最新一筆，其他寫 `abandoned`／`dedup-cleanup`：只加事件、不刪。不清的話，`tasks` 投影的 `created` 數字會一直是雜訊，但不影響 P1 的量測（P1 只看第 0 天之後的 attempt）。
2. **成本在哪裡算**？
   - 建議：Stop hook 每次停下時算一次（反應最快）。每次多花的時間要實測，超過 1 秒就改成只寫事件、由 sweep 算。
   - 另一個選項：只用 watchdog 的 sweep 算（最多晚 10 分鐘，Stop hook 不變重）。
3. **PR-6 要不要一起做**。
