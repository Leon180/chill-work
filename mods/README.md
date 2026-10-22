# mods — chill-guards（Claude Code mod）

把 askguard、ctxguard（context 水位）、`/token-audit`、hwmon 待摘要收成一個 mod，取代手動 patch `settings.json`。
（決策 1bc8d6c623ff。原型：261c2659 的 dev mod `chill-guards` 0.1。）

此目錄收錄有獨立安裝、啟用或升級生命週期的可重用擴充。版本來源是各 mod 的 manifest；行為變更記在該 mod 的 `CHANGELOG.md`，並以 `<mod-name>--vX.Y.Z` tag 作回復錨點。分類規則及本機設定邊界見 [MODULES-AND-LOCAL-PROFILES.md](../docs/MODULES-AND-LOCAL-PROFILES.md)。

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

- `python3 mods/test_settings_hooks.py`（CI 跑）。
- `claude plugin test mods/chill-guards`，需要 claude CLI：
  - `unit-*.test.ts`：純函式，不碰 `$`；
  - `engine-*.test.ts`：經由 `$` 跑完整條鏈。每個 guard 涵蓋 7 種情況：block、allow、讀檔失敗、process 失敗、逾時、stop_hook_active、下層已擋；
  - `tests/fixtures/stop-cases.ts`：從線上真實回合整理的 golden 案例。
- 型別檢查：`tsc -p`（tsconfig 的寫法在 plugin-authoring types 檔的開頭）。
- CI（`.github/workflows/ci.yml` 的 `mod-tests`）：釘死 Claude Code 版本，跑 mod 與 marketplace validate，再跑行為測試。Validate 的相容性警告會留在 log；strict 會把 personal-install 等建議也升成錯誤，而行為測試才是阻擋 gate。版本會印在 log，避免 CC 升級造成的紅燈被誤判成 mod 回歸。

## 改動前後的回歸流程（Leon 的「改前改後跑 regression」）

1. 改動前，在主分支跑 `claude plugin test mods/chill-guards`，記下通過數。
2. 改動。
3. 再跑同一組測試，比對通過數和 golden 結果。有差異就寫進 `chill-guards/CHANGELOG.md`（寫「行為差異＋對應的測試」）。
4. 跑 `claude plugin validate mods/chill-guards` 和 `claude plugin validate mods`，檢查並記錄相容性警告。
5. 行為有變就升 `version`，並打 tag `chill-guards--vX.Y.Z`（之後要回滾：`git checkout <tag> -- mods/chill-guards`）。

線上誤擋或漏擋時，把那個回合的最後一則 assistant 文字去識別化，加進 `stop-cases.ts`，**先讓測試變紅**再修。
