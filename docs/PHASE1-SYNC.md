# Phase 1 sync — 把 chill-work 補到 live 現況（2026-10-07）

- 基準：chill-work `062410b`（2026-10-01）→ 分支 `feat/phase1-sync`；live 快照時間 2026-10-07 13:00 前後（含各 live 目錄**未 commit** 的改動）。
- 範圍：只讀 live、只改本 repo。**cutover 不在本次**——§5 是給人執行的步驟。
- ⚠️ **2026-10-14：§5 已由 [`CUTOVER-PLAN.md`](CUTOVER-PLAN.md) 取代**（分階段 B0–B6、不必清空 worker）。
  主分支是 **`main`**（從 `p1-panel` 的 tip `e9cd873` 開出）；`p1-panel` 之後的工作走 PR 進 `main`。
  下文標「見 CUTOVER-PLAN.md」的段落是切換計畫判定為過時或不完整的地方。
- 盤點方法：逐檔比對 live 與本 repo（扣掉 P2 scrub 的已知替換），每個差異歸成三類：
  **引擎改進 → 同步**／**公司專屬 → 不同步、改成私有設定層**／**live 權宜之計 → 不同步並說明**。

## 1. 同步了什麼（引擎改進）

| 元件 | 內容 | 來源（live） |
|---|---|---|
| dispatch | `instances.py`（多 orchestrator 實例：登記檔／配額／標記）；`capacity.py` 實例配額＋**硬體閘門**（hwmon，fail-closed）；`dispatch.sh` 派工標記實例、佇列分實例；`--resume` 不可帶旗標的警語（10-01 wakefix 撤回後的狀態） | 10-03～10-05 |
| dispatch | `verify.py` PR 類 claim 依 claim 或 worktree origin 判 repo（提案①，10-05 以 `--skip-merge` 套到 live） | 10-05 |
| dispatch | `wake_stuck.py`：「有未完成的 tool_use 且無 shell 子行程」判為卡在權限提示 | 10-01 |
| dispatch | `worker-contract.md`：pr claim 帶 `repo`；**新增函式照專案規範**（通用版） | 10-02／10-05 |
| dispatch | `clickup_watch/`（ClickUp 異動鏡像；P2 漏搬，fixture 的真實 id 已換合成） | 09-07 |
| orchestrator | `orch_instance.py`／`orch-instance`／`templates/orchestrator-prompt.md`（建實例：設定、登記檔、plist、預設主題）；`orch.sh` 分實例；`watchdog.sh` 分實例 skip-state／停用檔／log 標籤 | 10-03～10-05 |
| orchestrator | `prompts/review-common.md`（review 任務共通規矩，通用版；本 repo 原本沒有） | 10-02 |
| orchestrator | hwmon：`hwmon*.py`、`hwmon-config.json`、`install-hwmon.sh`、launchd 範本、fixtures、`HWMON-DESIGN.md` | 10-05 |
| panel | `panel_instance.py`（只畫本實例的 worker、保護名單併所有實例）、`panel_default_pick.py`＋`panel.html` meta（伺服端預設角色組合）、`PANEL_WORLDS_DIR` | 10-03～10-05 |
| events/metrics | task id 剝 ANSI（寫入與讀取同一個 `clean_id`） | 10-01 |
| radar | 外部技術雷達整包（排除 `trial/`、`out/` 執行產物） | 10-05 |
| skills | bug-dive、pr-unblock、sprint-spec-check、ticket-triage、daily-work-report 的**通用版**（§3） | — |

本次另外做的引擎改進（live 沒有，cutover 需要）：

- `config.state_path()`：`~/.claude/<prefix>-board-events.jsonl` 等狀態檔前綴集中成 `state.prefix`
  （P2 scrub 把各檔名各自改掉了；不集中的話 cutover 後事件／成本／佇列歷史從零開始）。
- `settings_overlay.py`：`worker-settings.local.json` 私有疊加層，**只能加 allow**、不能動 deny。
- `worker-contract.local.md`／`review-common.local.md`：派工時附在通用契約之後的私有段落。
- 預設主題：沒有 `default-pick.json` 時，吉伊卡娃三人素材已匯入就預設吉伊卡娃（每個實例一致）；
  素材是使用者匯入的第三方角色，**不隨 repo 附**。
- `tools/scrub_scan.py`：公司識別資料掃描（公司名等私有規則放 repo 外，見 §4）。
- `skills/VERSIONS.json`＋`skills/test_skills.py`：每支 skill 的版本、歷史、eval 狀態。

## 2. 刻意沒同步（與理由）

| 項目 | 類別 | 理由／去處 |
|---|---|---|
| live 樣板多出的 `make wire`、`make swagger`、`CONFIGOR_ENV=… go -C integration_test …` allow | 公司專屬 | 專案指令 → `orchestrator/worker-settings.local.json` |
| worker-contract 的「某後端 repo 的交易寫法」段 | 公司專屬 | → `dispatch/worker-contract.local.md`（通用規則留在契約裡） |
| review-common 的 teammate PR／CI gate 名／規範檔行號 | 公司專屬 | → `orchestrator/prompts/review-common.local.md` |
| live `dispatch/config.example.json`（較長的公司版範本） | 公司專屬 | 本 repo 保留 P2 的精簡範本 |
| `HANDOFF-static.md`、`HANDOFF-addendum-*.md`、`prompts/` 其餘 70 支、`backups/`、board 快照 | 公司專屬 | 本機私有；`.gitignore` 已涵蓋（cutover 後放在旁邊也不會被 commit） |
| `com.leon.dispatch.plist`、各 `.bak-*`／`.pre-*` | 本機產物 | 不進 repo |
| `patches/dispatch-hwgate.patch` | live 權宜之計 | 本 repo 的閘門已內建在 `capacity.py`；`install-hwmon.sh` 偵測到 integrated 就跳過 patch |
| metrics 的 `__import__("re")` 行內寫法 | live 權宜之計 | 改成重用 `events.clean_id` |
| live 的 `config.py` V1_LIB／panel `DISPATCH` 指向安裝位置、`test_v2.py` 非封閉版 | 本 repo 較新 | 保留本 repo 的 sibling 預設與封閉測試 |
| skill：`bug-inbox` | 公司專屬 | 價值在「誰的單算我的」規則本身；通用的單據比對已在 `dispatch/record.py` |
| skill：`synced` | 非本 repo | claude.ai 管理的同步 skill |
| skill：`dispatch`（skill 形式） | 已存在 | `dispatch/` 目錄本身就是 skill（`dispatch/SKILL.md`），安裝＝symlink |
| 提案①的 stage A（lab 合併 `worktree-evalversioning`） | 未在 live 發生 | live 只跑了 stage B；不搬 |

live 本身有、但**在 live 也是壞的**測試（本 repo 已修，live 不動）：

- `hooks/block-dangerous-git.test.sh`：仍期待「推 main」放行，但 hook 09-20 起刻意擋 → 1 例失敗。
- `panel/tests/test_panel_orch.py`：實例聯集讀到真的 `~/.claude` 登記檔，在跑著 orchestrator 的機器上必紅。
- `orchestrator/test_hwmon_gate.py`：把 patch 套在 live 已套過的 `capacity.py` 上。
- `dispatch/test_k2*.py`、`orchestrator/test_k2_orch.py`：硬體閘門在暫存 HOME 下 fail-closed → 本 repo 以 `HWMON_PY` stub 隔離。
  （2026-10-14 補：這兩支當時把 `{home}` 渲染成 `/Users/me` 去配合寫死的驗證器，蓋掉了「每次派工都被拒」的 bug；
  已由 F1 修掉並加真實 `$HOME` 測試。見 CUTOVER-PLAN.md §2、§4。）

## 3. 私有設定層（介面；值不進 repo）

| 檔案 | 內容 |
|---|---|
| `dispatch/config.json`、`orchestrator/config.json` | 既有（repo、專案登記表、ClickUp…）。**新增 `state.prefix`**：cutover 時設成既有安裝的前綴。2026-10-14 起 dispatch 另需 `next_action.*`、`panel.*`、`backup.*`、`clickup.cs_creators`、`scope.me_clickup_id`（見 `config.example.json`；沒設＝對應規則一律擋） |
| `<PANEL_USER_DIR>/tracking/config.json` | 面板追蹤設定：`github_orgs`、`progress.{slug,clickup_team,clickup_user,pod_prefix}`（範本 `panel/config.example.json`；沒設＝不收 pin、progress 不跑）。見 CUTOVER-PLAN.md |
| `~/.config/chill-work/dispatch.yaml` | dispatch skill 的工作規則與身分（範本 `dispatch/dispatch.example.yaml`） |
| `dispatch/worker-contract.local.md` | 專案專屬寫碼規則（附在通用契約後） |
| `orchestrator/worker-settings.local.json` | `{"permissions": {"allow": [...]}}`，只能加 allow |
| `orchestrator/prompts/review-common.local.md` | review 的專案專屬條目 |
| `~/.claude/orch-instances.json` | 實例清單（`name`、`root_cwd`、`panel_port`、`term_port`、選填 `max_workers`…） |
| `~/.cat-cafe-panel/default-pick.json` | 伺服端預設角色組合（沒有就依 §1 規則） |
| `~/.config/chill-work/<skill>.yaml` | 各 skill 的設定，key 見下 |
| `~/.config/chill-work/scrub-patterns.txt` | 掃描器的私有規則（公司名、repo 名、同事名…一行一個 regex） |
| `~/.config/tech-radar/env` | radar 的 API key |

各 skill 的 key（值的**種類**，非實際值）：

- 共通：`approval_gate`、`repo.root`（路徑）、`repo.slug`（owner/name）、`gh.account`（選填）、`tracker.kind`（clickup/github/jira/none）、`tracker.workspace_id`。
- bug-dive：`repo.prod_tag`、`repo.pr_base`、`tracker.url_pattern`、`spec.locations`／`spec.domains`、`domain.identifiers`、`verify.commands`、`verify.integration_note`、`commit.ticket_tag_format`、`people.reporters`。
- pr-unblock：`ci.base_branches`、`ci.known_failures`（`{name, signature, class, fix, needs_approval}`）、`verify.commands`。
- sprint-spec-check：`tracker.sprint_list_ids`、`tracker.ticket_ref_pattern`、`people.me`、`domain.record_types`、`domain.roles`、`spec.readiness_checklist_extra`。
- ticket-triage：`triage.repos`、`triage.out_dir`、`ci.known_failures`、`tracker.ticket_ref_pattern`、`domain.identifiers`、`spec.locations`；腳本另吃 `TRIAGE_*`、`CLICKUP_TEAM_ID`、`CLICKUP_TOKEN_FILE` 環境變數。
- daily-work-report：`report.recipient`／`report.cc`／`report.language`／`report.mail_account`（選填 `report.from_name`、`report.timezone`）、`repos.roots`、`git.author_emails`、`tracker.id_pattern`。
- codebase-sweep：`~/.config/chill-work/sweep.yaml`（live 用的是另一個路徑的 yaml，cutover 要搬）。

## 4. 待移植（這次刻意不搬）

| 項目 | 狀態 | 備註 |
|---|---|---|
| eventflow（task 生命週期事件化） | 另一支 worker 在 live orchestrator 的 `feat/eventflow` 建中 | 完成並併入 live 後再同步；它會讀 `review-common.md`。**過時：已被 event bus（`594a7a7`）取代，見 CUTOVER-PLAN.md** |
| 架構 review rubric（某後端 repo 專用） | 公司專屬內容層 | 只進私有層；引擎可提供「rubric 檔路徑」介面 |
| supervisor（小主管監督器） | 建中 | 設計定案後評估 |
| plan／execute／code-review skill | 尚未建 | §F3 |
| 面板 model (c)、決策 inbox 取代回覆 | 未最終拍板 | |
| skill 行為 eval 實跑 | 6 支有 `evals.json`、11 支 `todo` | 需要模型執行（skill-creator 的 eval 流程）；`VERSIONS.json` 記狀態 |
| `codebase-sweep` 仍含業務領域詞與人名稱呼 | P3 遺留 | 下一輪通用化 |
| `hooks/` 與 `dispatch/hooks/` 重複兩份 | P2 遺留 | settings 指向的是 `dispatch/hooks/`；之後收斂成一份。**10-14 已分岔成阻斷，F3 已同步並以測試守住兩份一致，見 CUTOVER-PLAN.md** |
| 安裝路徑可設定（`CHILL_HOME`） | 未做 | 現在仍假設 `~/.claude/skills/dispatch`、`~/orchestrator`、`~/lab/orch-tools/…/events.py` |
| demo 的貓清單 | 觀察 | 來自 `claude agents --all`（真實艦隊）；demo-data 只隔離檔案類資料 |
| 裸 PR／issue 號（`#6xxx`／`#7xxx`） | 掃描命中 73 筆，保留 | 只剩數字、不帶任何 org／repo；多在 fixture，改了得連動斷言 |

## 5. Cutover（Leon 另跑；本次未執行）

> **本節已由 [`CUTOVER-PLAN.md`](CUTOVER-PLAN.md) §5 取代**，下面保留作為歷史紀錄；以 CUTOVER-PLAN 為準。

**前提**：沒有 worker 在跑（`orch.sh --inbox` 清空或全部 `--close`），面板與 watchdog 可短暫停。（過時：symlink 交換是原子的，不必清空 worker，見 CUTOVER-PLAN.md §5 B3）

1. **再比一次 drift**：live 在 2026-10-07 之後若又有改動，先同步進來（重跑盤點；本次腳本思路見 commit 訊息）。
2. **把 live 的未 commit 改動存檔**（回滾用）：`~/orchestrator`（orch.sh、watchdog.sh、worker-settings 樣板、review-common…未 commit）、`~/.claude/skills/dispatch`（大多未追蹤）、`~/lab/orch-tools/eval`（events/metrics 未 commit）各自 commit 到一條 `snapshot/pre-cutover` 分支，或整包 tar。
3. **合併**：`feat/phase1-sync` 由 Leon review 後併入 chill-work 的 `main`；cutover 指向那個 checkout（不要指向 agent worktree）。（見 CUTOVER-PLAN.md §4 F7：`main` 已於 2026-10-14 從 `p1-panel` 開出）
4. **建私有層**（§3）：`state.prefix` 設成既有前綴；`worker-settings.local.json` 放 §2 那 4 條 allow；`worker-contract.local.md`、`review-common.local.md` 放 live 版的專案段落；各 skill yaml；codebase-sweep 的 yaml 搬到新路徑。
5. **切換**（擇一）：
   - A（建議）：把 `~/.claude/skills/dispatch`、`~/orchestrator` 移到 `*.live-20261007`，改成指向 repo 內 `dispatch/`、`orchestrator/` 的 symlink；
     私有檔（`config.json`、`prompts/`、`HANDOFF*`、`state/hwmon`、`backups/`）搬進對應目錄——`.gitignore` 已涵蓋。
     `~/.claude/hooks/*` 原本就指向 `skills/dispatch/hooks/`，會自動跟著換。（機制正確，但前提是 `dispatch/hooks/` 是完整版，見 CUTOVER-PLAN.md §2、F3）
   - B：等「安裝路徑可設定」做完再切（§4），不用 symlink。
6. **launchd**（2026-10-07 實查）：
   - `com.leon.orch-watchdog`、`com.leon.orch-watchdog.personal`、`com.leon.hwmon` 指向 `~/orchestrator/...` → A 方案下路徑不變，`bootout`／`bootstrap` 重載即可。
   - `com.leon.cat-panel.personal` 指向 `~/cat-cafe-panel/panel.py` → 用 `orchestrator/orch-instance new personal … --force` 重產（面板路徑改指 repo 的 `panel/`），再重載。
   - work 面板（8787）不是 launchd 起的 → 從 repo 的 `panel/` 以相同環境變數重起。
   - `com.leon.tech-radar` 指向 `~/lab/orch-tools/radar/run_radar.sh` → 保留 lab 那份，或用 repo 的 `radar/install-radar.sh` 重裝。
7. **驗收**：本 repo 全套測試；`orch.sh --doctor`；`python3 dispatch/capacity.py`（看 `hw` 與 `instance` 欄）；兩個面板 `/api/state`；派一支 dry-run worker 看標記與 verify。（不完整：還要派一支**真的**worker 確認沒被驗證器擋下，見 CUTOVER-PLAN.md §5 B2）
8. **回滾**：移除 symlink、把 `*.live-20261007` 移回、重載原 plist。

**風險**

- `state.prefix` 沒設 → 看板事件／成本／佇列／問題佇列從零開始（不會壞，但歷史斷掉）。
- 硬體閘門 fail-closed：`hwmon.py` 路徑錯（或被刪）→ **所有派工被拒**。A 方案下 sibling 路徑會自動對上；`HWMON_PY` 可覆寫。
- `worker-settings.local.json` 格式錯 → 渲染丟例外；派工腳本把渲染錯誤導到 `/dev/null`，會沿用舊的 `worker-settings.json`（既有行為）——切完要看一次 `worker-settings.json` 是否含疊加的 allow。
- `~/lab/orch-tools/eval` 由 lab repo 追蹤：引擎仍寫死那個 `events.py` 路徑，A 方案下事件繼續寫到 lab 那份（兩份會分岔）；要統一得先做「安裝路徑可設定」。
- live dispatch 目錄是巢狀 git repo 且大多未追蹤：切走後那份歷史停在 `*.live-*`，別刪。

## 6. 驗證紀錄（本分支）

- 測試：45/45 suites 綠（panel 22、dispatch 9、orchestrator 7、events/metrics、hooks 3、radar、skills、scrub scanner）。
  基準（062410b）是 31/32：唯一紅的是上面那支過期的 hook 測試。
- `./demo.sh`：起得來；`GET /` 200（預設主題 meta 已注入）、`/api/state` 200（實例過濾開啟）。
- `python3 build.py` → `dist/chill-work.pyz`（400 檔、5.2 MiB）；執行後 `/`、`/api/state` 皆 200。
- 公司識別資料掃描（內建＋私有規則）：除 §4 的裸 PR／issue 號（73 筆）外 0 筆；CI 只跑內建規則，0 筆。
- `install-hwmon.sh --dry-run`（暫存 LaunchAgents 目錄）：偵測到內建閘門、跳過 patch。
- 未驗：Linux 上的 `test_watchdog.sh` 與 hook 測試（首次進 CI）；hwmon 測試只在 macOS job 跑。
