# REPORT — decision-inbox mod (決策 361757281e0c) — 進度交接（未完成）

## TL;DR
- 🟢 後端（方案 A）完成：`panel/decision_wiring.py` 抽出共用投遞接線，`panel.py` 改為薄包裝（mock 名稱不變），`panel_decisions.py` 新增 `answer <id> --choice --text [--also-session] [--json]`。不需任何 port／TOKEN。
- 🟢 panel 38 個測試檔改前、改後各跑一次，全綠（改後中途抓到一個回歸——實例 spec 缺 key 的 fallback——已修）。
- 🔴 **mod 本體（mods/decision-inbox/）尚未寫**；answer 子命令的專屬單元測試、eval、README、CHANGELOG、PR 都還沒做。session 用量到上限。
- 🔴 這個 session 的 `claude` CLI 被權限拒絕（`Permission to use Bash with command claude plugin test mods/chill-guards has been denied.`），`plugin validate/test` 需由 Leon 或有權限的 session 跑。

## 做了什麼
| 檔案 | 改動 |
|---|---|
| `panel/decision_wiring.py`（新） | `write_new`、`tell`（原 do_tell 本體，含 -int 叫醒佇列）、`deliver(tell_fn,…)`（OSError→False）、`current_orchestrator(agents_fn, registry)`、`orchestrator_ids()` |
| `panel/panel.py` | `_write_new = decision_wiring.write_new`；`do_tell` 呼叫 `tell` 後只多做面板自己的 `_cache["at"]=0`；`_current_orchestrator`／`_deliver`／`_orchestrator_ids` 改呼叫共用函式。安全檢查（Host、TOKEN、CSP、ORCH_ENTRY_ENABLED）一行都沒動。 |
| `panel/panel_decisions.py` | `_instance_spec()` 抽出；`_default_registry()`（PANEL_ORCH_REGISTRY → 實例 registry，避免 personal 的回覆送到 work）；`answer_cli()` 呼叫同一個 `answer()`；`_answer_guard()`：在 job 裡（CLAUDE_JOB_DIR）跑就拒絕，除非 `DECISION_INBOX_UI=1`（防呆，不是安全邊界）。`list`／`add` 不多 import 投遞模組（延後 import）。 |

## 設計決定
- 讀取：mod 預計呼叫 `list` 子命令（與 askguard 同一套路徑解析與 `_shape` 過濾），每 10s 用 `$.clock.every` 刷新；不自己算 decisions.json 路徑。
- 實例：userConfig `instance`（空＝沿用 CHILL_INSTANCE／ORCH_INSTANCE／cwd／caller 的既有解析），mod 以 `PANEL_ORCH_INSTANCE`＋`ORCH_INSTANCE` 傳給子行程；script 預設 `~/.chill-work/current-<instance>/panel/panel_decisions.py`。
- 回寫：`$.process.run(["python3", script, "answer", id, "--choice", k, "--text", t, "--json"], { env: { DECISION_INBOX_UI: "1", … }, timeoutMs: 20000 })`。

## 剩下的（依序）
1. `mods/decision-inbox/`：`.claude-plugin/plugin.json`（userConfig instance/script）、`hooks/hooks.json`、`hooks/register.tsx`（band／`/inbox` pane／Select＋Input 送出／toast）、純函式模組（解析 list JSON、壞 JSON 不崩）、`types/index.d.ts`；marketplace.json 加一筆。
2. `tests/*.test.ts`：band 有／無、pane 列表、送出呼叫 process.run（argv 斷言）、壞 JSON。
3. `panel/tests/test_panel_decisions.py` 加 CLI answer 測試（mock `decision_wiring.tell`，斷言與面板同一路徑、guard）。
4. eval regression、README、CHANGELOG 0.1.0、ci.yml mod-tests 加這個 mod。
5. 型別檢查：`npx --yes -p typescript@5.6.3 tsc -p <tsconfig 指向 bundled claude-code.d.ts>`（本機 npx 可用，已驗）。

## 副作用
- 建了 `dispatch/config.json`、`orchestrator/config.json`（從 example 複製，gitignored，CI 也這樣做）——留在 worktree，未 commit。
