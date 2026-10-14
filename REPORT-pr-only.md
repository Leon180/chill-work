# REPORT：面板只能走 PR 進 main（J6）＋私有設定草稿套用 J1–J9

分支 `fix/panel-repo-pr-only`，基準本機 `main` `1a20e98`（開分支前 `git log --oneline -1` 確認）。未 push。

## TL;DR

- 新增設定鍵 `panel.merge_mode`（`"pr"`／`"local"`，**沒設或其他值＝`"pr"`**）。`"pr"` 時 A4 `panel_merge_restart` 一律 blocked（`A4.merge_mode`，提示改交 push＋open_pr base main），只在本機合併的豁免（`verify_rules.LOCAL_MERGE_REPOS`）也一併關掉。
- 範本 `config.example.json` 填 `"pr"`；草稿 `dispatch.config.json` 填 `"pr"`。
- 測試：pr／local／未設／其他值各一條（e2e＋unit），對照組＝把檢查拿掉（＝修正前）時 pr 情境必須失敗，已確認會失敗。新檔 `dispatch/test_panel_merge_mode.py` 加進 ci.yml。
- 全套測試只剩 `tools/scrub_scan.py` 失敗（main 既有 3 筆＋1 筆未追蹤的 graft 快取，不會 commit）。草稿重跑驗證 25/25 PASS；不帶 `ORCH_V1_LIB` 時 `render_worker_settings()` 正常。
- 剩下一條**沒擋**的路：hook `block-dangerous-git.sh` 不擋本機 `git merge`／`update-ref refs/heads/main`／`branch -f main`（見 §C-5），需要 Leon 決定要不要另開任務。

證據等級：🟢 本機實測可重跑／🟡 只讀了程式碼／🔴 未驗。

## A. 草稿改動（`~/.config/chill-work/drafts/`，只寫欄位名）

| 項目 | 檔案 | 改動 |
|---|---|---|
| J1 | `tracking.personal.config.json` | 未改，`enabled` 維持 false（🟢 驗證腳本印 `enabled=False`） |
| J2 | `orchestrator.config.json` | 刪 `v1.lib_dir`；`v1` 區塊只留 `_comment` 與 `_comment_draft` |
| J3 | `orchestrator.config.json` | 新增 `projects.chill-work`：`root`、`slug`、`main_branch`(main)、`dev_branch`(null)、`branch_owner`、`gh_account`（origin owner）、`wiki`、`wiki_workflow_doc`、`reserved_branch_prefixes`、`hotfix_line`、`outside_root`、`ci.{pr_gate_targets(["main"]),swagger_drift_gate,archguard_ratchet}`、`notes`；`scan.roots` 加 chill 主 checkout；cat-cafe-panel 那筆保留；`_draft` 註記更新 |
| J4／J5／J7／J9 | — | 維持現狀 |
| J6 | `dispatch.config.json` | `panel.merge_mode = "pr"`，`panel._comment` 補說明 |
| J8 | `README.md` | 標「⏳ 待辦：另開任務補載入」 |
| README | `README.md` | §2 補一行套用紀錄；§3 加套用狀態表；§4 加 4.1 重跑結果；§5 改掉「先處理 J2」 |

驗證（§4.1 已寫進 README）：

- 🟢 `check_configured.py <worktree> tracking.work… tracking.personal…` → **25/25 PASS**。
- 🟢 `render_worker_settings()` 在 `ORCH_V1_LIB` 未設時：不丟例外，`V1_LIB` 解析到相鄰 `dispatch/`，local 疊加的 4 條 allow 全在（missing 0）。草稿原樣（有 `lib_dir`）時會丟 `FileNotFoundError` 是 README §4 前一輪的結果，🟡 這輪沒有重跑那個對照。
- 🟢 草稿 config 下 `next_action.PANEL_MERGE_MODE == "pr"`、`LOCAL_MERGE_REPOS == {}`。
- 🟢 複本跑完已 `mv` 到 `~/.claude/jobs/7f33f28a/tmp/moved-out/`（`rm` 在 deny）；`git status --porcelain --ignored` 只剩 `__pycache__/`、`graft/`。

## B. 程式碼：擋掉 J6

### 根因（🟢 讀碼＋測試）

`dispatch/next_action.py` 的 A4（`checks_panel`）只檢查 `repo == panel.repo` 且 `base == "main"`，再做 `merge-tree` 模擬。條件成立就回 ready，`_step` 給 orchestrator 的步驟是「合進面板 main → 重啟 8787」——沒有 PR、沒有 CI。`panel.repo` 一設成 chill-work，orchestrator 就能依常駐授權繞過 PR 把 chill-work 合進 main。沒有任何設定能關掉這條。

另一條相關的放行：`verify_rules._local_merge_repos()` 只要 `panel.repo`＋`panel.local_git_dir` 都設，加上 pushurl 停用，就讓 verify 的 `no_unpushed` 判「不適用」、`next_action.check_repo` 只收 `panel_merge_restart`。它本身不合併，但它是「不 push、不開 PR、直接本機合」這條流程的入口。

### 修法

| 檔案 | 改動 |
|---|---|
| `dispatch/verify_rules.py` | 新增 `panel_merge_mode()`：只有 `panel.merge_mode == "local"` 回 `"local"`，其餘（沒設、其他值、config 讀不到）回 `"pr"`。`_local_merge_repos()` 在非 local 時回 `{}`——verify `no_unpushed` 豁免與 `check_repo` 的「只收 panel_merge_restart」因此一起遵守同一個設定 |
| `dispatch/next_action.py` | `PANEL_MERGE_MODE = verify_rules.panel_merge_mode()`；新規則 `A4.merge_mode`（`check_panel_merge_mode`）。`checks_panel` 先跑 target＋merge_mode，任一 False 就不做模擬合併 |
| `dispatch/config.example.json` | `panel.merge_mode: "pr"`，`_comment` 說明兩個值與預設 |
| `dispatch/next_action.schema.md`、`dispatch/worker-contract.md` | A4 前提多一條 merge_mode；契約說明預設 pr 時面板改交 push＋open_pr |

### 測試（🟢 全部本機跑過）

| 情境 | 測試 |
|---|---|
| `"pr"` | e2e `test_next_action` **21e**（blocked `A4.merge_mode`、沒跑模擬合併）；`test_k2b` **R15**（面板形狀＋pr：`no_unpushed` 不再豁免、A4 擋）；unit `test_panel_merge_mode` |
| `"local"` | e2e **21**（ready、`A4.merge_mode` ok）、**21b**（衝突仍由 merge_sim 擋）；`test_k2b` K3/K4/R12/R13（fixture 明確切 local）；unit |
| 未設 | e2e **21f**（blocked，證據含「沒設也是 pr」）；unit（含 config 讀不到） |
| 其他值 | e2e **21g**（`"yes"` → pr）；unit（`"LOCAL"`、`True`、`1`） |
| 對照組（修正前） | `test_next_action --mutate` 新增突變「面板不看 merge_mode（修正前）」→ 21e/21f/21g 失敗（🟢 37/37 突變被抓到）；`test_panel_merge_mode.test_control_pre_fix_lets_pr_through` 以拿掉檢查的原始碼載入模組，確認 pr 情境一路 ready |

既有測試的配合改動：`test_config_constants` 的豁免案例補 `merge_mode=local`；`test_k2b.panel()` fixture 預設切 local（K-2b 測的就是本機合併豁免）。

`ci.yml`：dispatch 迴圈加 `test_panel_merge_mode.py`；更新 k2b 計數註解（28/28）。

全套：`python3 run_all.py <worktree> pr-only-7f33f28a` → 只有 `tools/scrub_scan.py` 失敗，4 筆＝main 既有 3 筆（`open-items-browser.cjs:158`、`test_tracking_bus.py:50`、`CoreTests.swift:27`）＋`graft/.cache/session/*.json`（未追蹤、gitignored 的工具快取，不在 commit 內）。

## C. 其他可能繞過 PR 進 main 的路徑

（subagent 全 repo 搜尋＋我抽查；🟡 除標明者外為讀碼）

1. **A4 `panel_merge_restart`**（`next_action.py` `checks_panel`／`_step`）——✅ 已改，遵守 `panel.merge_mode`。
2. **本機合併豁免**（`verify_rules.local_merge_repo`、`verify.py` `c_no_unpushed` 的 N/A、`next_action.origin_repos`／`check_repo`）——✅ 已改，非 local 時登記表為空（🟢 R15、unit）。
3. **面板 UI／端點**——不需改。`panel/panel_next_action.py` 只跑 `next_action.py check` 並顯示 verdict，docstring 明說面板沒有執行 NEXT_ACTION 的端點；`panel.html` 標「只標，面板不執行」。verdict 來自 next_action，所以自動遵守新設定。`panel/progress_git.py` 的 git 指令是唯讀白名單。**沒有合併按鈕。**
4. **orchestrator／dispatch.sh／SKILL.md**——沒有任何本機合併到 main 的指令或步驟；worker-settings 樣板只 allow `git merge-base`（唯讀）。
5. **⚠️ 沒擋：hook `block-dangerous-git.sh`**（`hooks/` 與 `dispatch/hooks/` 兩份相同）擋 `push … main`／`:main`、`update-ref -d`、`branch -D`，但**不擋**本機 `git merge`（含 `--ff-only`）進 main、`git update-ref refs/heads/main <sha>`、`git branch -f main <sha>`。worker 沒有 `git merge` 的 allow（會跳權限提示），orchestrator 則沒有程式層的阻擋，只靠契約。這次沒改：hook 不讀 dispatch config，而且擋 `git merge` 會影響所有 repo，屬於要 Leon 取捨的範圍。建議另開任務決定。
6. **`dispatch/backup.sh`**——對備份 repo `push origin HEAD`，不是合進 chill-work main；但若 B3 後某個備份目標解析到 chill-work 的 checkout，就會變成推 HEAD。🟡 與 J7 一起在 B3 後確認。

## 衝突提示

另一個 worker（`fix/drain-keeps-repo`）改 `dispatch.sh` 的佇列邏輯。**這個分支沒有改 `dispatch.sh`**，不衝突。

## 清理

- worktree：私有設定複本已 `mv` 到 `~/.claude/jobs/7f33f28a/tmp/moved-out/`（`dispatch/config.json`、`orchestrator/{config.json,worker-settings.local.json,worker-settings.json}`）。這些在 job tmp，會隨 job 消失。
- 沒有建立其他分支或暫存目錄。
- 全套測試的 log 寫在 `~/.claude/jobs/be08929d/tmp/pr-only-7f33f28a.log`（run_all.py 固定寫自己的目錄）。

## 下一步

- push＋開 PR（base `main`）——照 J6 本身，這個分支也只能走 PR 進 main。
- J8 另開任務；§C-5 的 hook 缺口要 Leon 決定。
