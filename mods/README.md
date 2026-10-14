# mods — chill-guards（Claude Code mod）

把 askguard、ctxguard（context 水位）、`/token-audit`、hwmon 待摘要收成一個 mod，取代手動 patch `settings.json`。
（決策 1bc8d6c623ff。原型：261c2659 的 dev mod `chill-guards` 0.1。）

| 部分 | 做什麼 | fail-open |
|---|---|---|
| Stop：askguard | 現任 work orchestrator 提問沒附存在的決策 id → block | 任何錯誤回 `below`（不擋）；mod hook 沒有結束碼，不會有 rc=2 |
| Stop：ctxguard | 每個實例（`orch-instances.json`）的現任 orchestrator：50／60% toast、≥70% 每 5 點擋一次要求交接 | 同上；instances 壞了退回 work |
| 狀態列 | `ctx N%`（orchestrator）＋ `hwmon 待摘要 sleep_wake×4`（hwmon 的 state.json `digest`） | 讀不到就不顯示 |
| `/token-audit` | 包 `~/.claude/skills/dispatch/token_audit.py`（`CHILL_TOKEN_AUDIT` 可改），參數白名單，預設 `--no-log` | 找不到檔 → 說明文字 |

hwmon 本體留在 launchd；mod 只讀它的 `state.json`。用**狀態列**不用 toast：待摘要的數字變化慢、被動顯示就夠，
toast 會重演 hwmon 逐則灌通知的問題。

## 安裝／移除（冪等，絕對路徑）

```
bash <chill-work>/mods/install.sh     # mod 裝好後才讓 settings.json 的 askguard／ctxguard 退場
bash <chill-work>/mods/uninstall.sh   # 先加回 askguard settings hook，再移除 mod
python3 <chill-work>/mods/settings_hooks.py status   # 看 settings.json 現在有哪些 guard 條目
```
（`<chill-work>` 換成主 checkout 的絕對路徑。）

- 必須從**主 checkout** 跑（腳本拒絕 agent worktree：worktree 刪掉 mod 會消失）。
- `settings_hooks.py` 依內容判斷、不依行號（patch 重跑會反向套回）；改檔前備份 `settings.json.bak-chill-guards-<UTC>`，原子替換。

## 測試

- `python3 mods/test_settings_hooks.py`（CI 跑）
- `claude plugin test mods/chill-guards`（TS：askguard／watermark／狀態列／token-audit，需 claude CLI）
- 型別：`tsc -p`（tsconfig 見 plugin-authoring types 檔頭）
