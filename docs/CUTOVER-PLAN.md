# Cutover plan: live → chill-work（2026-10-14，唯讀盤點）

> 只讀 live、未動任何正式運作中的程序或檔案。證據等級：🟢 本機指令實測可重跑／🟡 只驗到存在或只讀了程式碼、沒實跑／🔴 二手。
> 比對方法：`diff -rq` → 每個差異檔再 `diff`；chill 端用 `git diff 4e317e3 e9cd873`（Phase 1 同步點 → 現在）判斷是哪一邊動的；live 端看 git log 與 mtime（10-07 13:00 之後動過＝live 在同步後又改）。panel、dispatch、orchestrator 三元件由 subagent 逐檔分類，關鍵結論由本人重跑複核（下文標 ✔）。

## TL;DR

- **現在不建議切。** 功能面已經沒問題：三個核心元件都**沒有**「live 有、chill 沒有」的引擎程式碼（沒有 (a) 類程式碼），也沒有兩邊各改的分歧（沒有 (c)）。chill 是 live 的超集。
- **最大阻礙是 P2 scrub 留下的寫死值。** 切過去以後，**每一次派工都會被拒**：`dispatch/dispatch.sh:36-38` 與 `orchestrator/orch.sh:38-40` 的驗證器寫死 `/Users/me`，但樣板渲染出來是 Leon 的 `$HOME`（✔🟢 程式碼；🟡 沒實跑）。另外還有一串**常數**（不是設定）被換成 `example-org`，會讓 next_action、verify、進度頁、pins 靜悄悄地做錯事。
- **第二個阻礙：兩份 hooks 目錄已經分岔。** live 的 `~/.claude/hooks/*` 是 symlink，指向 `skills/dispatch/hooks/`。chill 的 `dispatch/hooks/deliver-inbox.sh` 卻是**舊版**，少了 orch-mail 指標投遞（✔🟢）。照 PHASE1-SYNC §5 方案 A 換 symlink，live 的功能會倒退。
- **私有設定層一個都還沒建。** 沒有 `*.local.*`，也沒有 `~/.config/chill-work/`，`state.prefix` 也沒設（✔🟢）。照現狀切過去會掉 4 條 allow、公司的 review 規則、DDD 交易規則，看板歷史也會從零開始。
- **chill-work 沒有 `main` 分支。** 本機與遠端都只有 `p1-panel`（遠端 HEAD 也指向它，✔🟢）。PHASE1-SYNC §5.3 說的「併入主分支」沒有對象。
- 補完 §6 的 B0 那些項目（約 1–2 個 worker 工作天，🟡 估計），就可以依 §5 先平行試跑、再逐實例切換。**不需要停掉正在跑的 worker。**

## 0. 比對當下的快照（2026-10-14 18:16 CST）

| 位置 | ref／SHA | 狀態 |
|---|---|---|
| chill-work | `p1-panel` = `e9cd873`（origin 同 SHA，`git ls-remote`）；`feat/phase1-sync` 也指向 `e9cd873` | **沒有 main**。Phase 1 同步點是 `4e317e3`（10-07 13:48），之後 10-14 又有 27 個 commit |
| live panel `~/cat-cafe-panel` | `main` = `564931a`（10-05 13:28），比 origin 超前 175 | 乾淨，只有 3 個未追蹤檔 |
| live dispatch `~/.claude/skills/dispatch` | `main` = `b67f3a8`（09-11），超前 2／落後 3 | 11 個 M、約 50 個未追蹤（多為 `.bak-*`）。dispatch.sh 10-13、deliver-inbox.sh／worker-contract.md／token_audit.py 10-14 還有改 |
| live orchestrator `~/orchestrator` | `main` = `f10b8e9`（10-12 askguard），超前 7 | 7 個 M；未追蹤的有 `orch_mail.py`、`ctxguard.py`、`hwmon_digest.py`、`orch_instance.py`、`orch-instance`、`templates/` |
| live eval `~/lab/orch-tools/eval` | 由 lab repo 追蹤 | 最後修改 10-01 |
| live radar `~/lab/orch-tools/radar` | 由 lab repo 追蹤 | 4 個差異檔最後修改 10-05 |

執行中的程序（`lsof -iTCP -sTCP:LISTEN` 加 `ps eww`，✔🟢）：

| port | PID | 程式 | 啟動時間 | 起法／環境 |
|---|---|---|---|---|
| 8790/8791 | 68116 | `~/cat-cafe-panel/panel.py`（personal） | 10-05 13:28 | launchd `com.leon.cat-panel.personal`，環境變數照任務敘述 |
| 8787/8788 | 99925 | `~/cat-cafe-panel/panel.py`（work） | 10-05 13:37 | 由前任 work orchestrator 的 shell 起（job `23ba5310`），cwd=`~/cat-cafe-panel`，**除 `PANEL_HEADLESS=1` 外沒有 PANEL_* 變數＝全用預設**，不是 launchd 起的 |
| 8799/8800 | 14697 | **chill 主 checkout** `~/project/chill-work/panel/panel.py` | 10-14 18:14 | 現任 work orchestrator `03985da7` 起的平行試跑，帶 `PANEL_TRACKING_DIR=~/.cat-cafe-panel/tracking-8799`、`PANEL_TRACKING_NOTIFY=1` |
| — | 58010 | `~/orchestrator/hwmon.py run` | 10-14 13:25 | launchd `com.leon.hwmon` |

實例：work 的現任 orchestrator 是 `03985da7`（`~/.claude/dispatch-orchestrators` 最後一行），personal 的是 `725326cf`。`~/.claude/orch-instances.json` **只登記了 personal**，work 走預設登記檔。

## 1. 元件對照表

分類：**(a)** live 有、chill 沒有，切換會遺失 · **(b)** chill 有、live 沒有，是切換的收益 · **(c)** 兩邊都改，要合併 · **(d)** scrub 或刻意的差異（PHASE1-SYNC §2）。**(d!)** 表示這個 scrub 改的是執行期常數或預設值，切過去行為會變，必須補設定或改程式碼。

### 1.1 panel（`~/cat-cafe-panel` ↔ `panel/`）

live `564931a` 的程式碼都已經包含在 `4e317e3` 裡（blob hash 比對，🟢）。**沒有 (a) 類程式碼，也沒有 (c)。**

| 檔案 | 類 | 差異 |
|---|---|---|
| panel.py | b | 新增 `/api/open-items`、`/api/mail`（含 review、state）、`/api/token` 加 `no-store`、pets、答覆加 review 一次送出、`_write_new`、`PANEL_VERIFY_DIR`。**`DISPATCH` 預設改成相鄰的 `<repo>/dispatch`**（live 是 `~/.claude/skills/dispatch`） |
| panel_decisions.py／panel_inbox.py／progress_deploys.py／tracking_watch.py／js/decisions.js | b | 報告併入決策收件匣、閒置判定擴到所有在跑的 worker、`unresolved_failures`、`decision`／`assigned` 來源、`PANEL_TRACKING_NOTIFY` |
| tracking.py | b | event bus（`~/.claude/event-bus.sqlite3`）、`assigned` 狀態鍵 |
| panel.html | b（UX 會變） | 收到 403 時自動換 token（stale tab 修正）、支援 `?view=` 連結。**首頁改成「open items」**，原本的 focus 改用 `?view=focus` |
| panel_default_pick.py | b | 沒有 default-pick.json 時預設吉伊卡娃。live 有這個檔，所以不受影響 |
| **progress.py** | **d!** | `DEFAULTS` 被換成 `example-org/example-repo`、ClickUp team／user `00000000`、`example-server-ap-`（✔🟢 `progress.py:35`）。live 的 tracking `config.json` 沒有覆寫這些值，**8799 試跑已經產出指向 example-org 的 PR 連結**（✔🟢 `tracking-8799/progress.json`） |
| **tracking_pins.py** | **d!** | `DEFAULT_ORGS=("example-org",)`（✔🟢 `:17`），不設 `github_orgs` 就收不到 TripressoCTS 的 pin 與通知 |
| tracking_{poll,tasks,tree,bind,notify}.py、progress_stages.py、js/tracking.js、docs/adr/* | d | 只動到註解、docstring、placeholder |
| panel_mail.py、open_items.py、tracking_bus.py、js/{mail,open-items,pets}.js、pets.*、8 支新測試 | b | 新功能 |
| live 根目錄文件（PANEL-*.md 11 份、TRACKING.md、TERMINAL.md、README、docs/shots 63 張…）、graft/ | a（文件） | 不是程式碼，在 `~/cat-cafe-panel` 留存就好（🟡） |

### 1.2 dispatch（`~/.claude/skills/dispatch` ↔ `dispatch/`）

live 在 10-07 之後的改動（dispatch.sh 的 `--wake` relaunch、orch-mail 契約段、`token_audit --session`、deliver-inbox 指標投遞）**chill 都已經有了**（🟢）。沒有 (c)。

| 檔案 | 類 | 差異 |
|---|---|---|
| **dispatch.sh** | **d! 阻斷** | `:36-38` 驗證器要求 deny 裡有 `Write(/Users/me/...)`（✔🟢），但樣板渲染的是 `{home}`＝執行期的 `$HOME` → 缺規則，exit 2，**每一次派工都會被拒**。test_k2 把 `{home}` 渲染成 `/Users/me`，所以測試蓋過了這個問題。另外附加 `worker-contract.local.md`、面板預設改成相鄰目錄（b） |
| **verify.py** | **d!** | `REPO="/Users/me/example/example-repo"`（✔🟢 `:40`），claim 沒有 `_cwd` 時會用到 |
| **next_action.py** | **d!** | `REPO_OWNERS`／`PANEL_REPO`／`PR_AUTHOR` 都是 `example-org`（✔🟢 `:53-55`），而且是常數，不讀設定 → 真實 repo 的完工出口會被擋在 A0／A3／A4 |
| **verify_rules.py** | **d!** | `LOCAL_MERGE_REPOS={"example-org/chill-work": ...}`（✔🟢 `:124`） |
| record.py、SKILL.md（yaml 路徑 `example-work.yaml`）、backup.sh（GH 帳號、clone URL） | d! | live 的值是 `commeet-work.yaml`、live 的 GH 帳號。backup.sh 切過去後一跑就會推錯地方 |
| capacity.py | b | hwmon 先找相鄰的 `../orchestrator/hwmon.py`，找不到才退回 `~/orchestrator` |
| config.py | b | `state_path()`（`CHILL_STATE_PREFIX` → `state.prefix` → 預設 `chill`）、settings overlay |
| board/pool/questions/reconcile.py、hooks/_common.py、token_audit.py | d | `commeet-*` 改成 `state_path()` → 要靠 prefix 才接得回歷史（見 §3.2） |
| worker-settings.template.json | b | worker 層 PreToolUse git guard（`CHILL_GUARD_STRICT=1`、fail-closed）、路徑用 `{home}` |
| worker-contract.md | d＋b | DDD／交易段落改通用版（要搬到 `.local.md`）；多了 3 行 decision-report |
| test_wake_stuck.py、hooks/block-dangerous-git.test.sh | b | 新測試、修好過期的期待值 |
| **hooks/deliver-inbox.sh（`dispatch/hooks/` 這份）** | **a** | 是舊版，少了 orch-mail 指標投遞（✔🟢：orch_mail 出現 0 次 vs 頂層 `hooks/` 6 次；live＝頂層那份） |
| settings_overlay.py、worktree_sweep.py 與 4 支測試 | b | chill 獨有 |
| config.json、HANDOFF-static.md、com.leon.dispatch.plist、fixtures/board-2026-08-31.json、`.claude/` | d（私有） | 切換時要搬過去；worker-settings.json 每次派工都會重新渲染 |

### 1.3 orchestrator（`~/orchestrator` ↔ `orchestrator/`）

沒有 (c)。ctxguard.py、hwmon.py、hwmon_digest.py、watchdog.sh 兩邊**完全相同**（🟢）。

| 檔案 | 類 | 差異 |
|---|---|---|
| **orch.sh** | **d! 阻斷** | `:38-40` 也寫死 `/Users/me`（✔🟢），和 dispatch.sh 同一個 bug，v2 派發會被拒 |
| **worker-settings.template.json** | **d! 阻斷** | `:188` 的 Stop hook 寫死 `/Users/me/.claude/hooks/deliver-inbox.sh`（✔🟢）→ v2 worker 收不到 inbox。另外少了 4 條公司 allow（`make wire`、`make swagger`、兩條 `CONFIGOR_ENV=local go -C integration_test …`）。`5a1bdea` 只修了 dispatch 那份樣板 |
| **orch_instance.py／orch-instance** | **b，但在 symlink 下有風險** | `PANEL_DIR` 用 `abspath`（✔🟢 `:34-36`）→ `~/orchestrator` 是 symlink 時會解析成 `~/panel`（不存在）。askguard 用的是 realpath，所以沒問題 |
| orch_mail.py＋test | b | 報告生命週期（`state` 子命令、`states/<id>.jsonl`）。live 沒有 state |
| askguard.py＋test | b | 面板路徑改成相鄰目錄（realpath）、`--print-hook`、hook 檔不存在時 rc=0 |
| templates/orchestrator-prompt.md | b | 報告先於決策、報告生命週期（**需要 chill 版的 orch_mail**） |
| config.py | b | `V1_LIB` 預設改成相鄰的 `../dispatch`、settings overlay |
| install-hwmon.sh、test_hwmon_gate.py、test_k2_orch.py、test_v2.py | b／d | 內建閘門，不再需要 patch；測試是封閉的 |
| prompts/review-common.md | d! | 公司專屬條目被抽走，要放進 `review-common.local.md`，**但這個檔還不存在** |
| projects.py、branch_rules.py、README、HWMON-DESIGN.md | d | 註解 scrub |
| event_bus.py、test_event_bus.py、test_orch_instance.py | b | chill 獨有 |
| config.json、約 70 支 `prompts/*.md`、HANDOFF-*.md、patches/、graft/、state/ | d（私有／資料） | gitignore 已涵蓋，要搬或保留 |

### 1.4 其他元件

| 元件 | 類 | 結論 |
|---|---|---|
| hooks | **c（chill 內部分岔）** | chill 的兩份都不完整（✔🟢）：`dispatch/hooks/` 有 .py hooks 與 `_common.py`，但 deliver-inbox 是舊版、block-dangerous-git 沒有 strict 模式；頂層 `hooks/` 的 shell 腳本是新的，卻沒有 .py hooks。live 的 deliver-inbox.sh 與頂層那份完全相同 |
| eval（`~/lab/orch-tools/eval`） | b／d | events.py 只差 scrub；metrics.py 改成共用 `clean_id`；test 多一例（🟢）。chill 是超集 |
| radar | b | chill 多了 claude-cli 後端（`b6374ff`）、README。live 4 檔是 10-05 的版本（🟢）。live 的 `com.leon.tech-radar` 上次 exit 5（🟢 `launchctl list`，原因未查） |
| skills | d | live 的 6 支差異檔都是 08-10～09-01 的版本（P3 通用化之前），chill 是通用版，公司內容要靠 `~/.config/chill-work/*.yaml`，**而這些 yaml 還沒建**。live 另有 `bug-inbox`（公司專屬，刻意不搬）、`synced`（claude.ai 管理），以及 `ticket-triage/com.leon.ticket-triage.plist`（不在 LaunchAgents，沒有載入） |
| mods（chill-guards） | **b，已部分上線** | `~/.claude/settings.json` 的 `enabledPlugins` 已經啟用 `chill-guards@chill-work`，marketplace 指向 **chill 主 checkout 的 `mods/`**；10-14 13:57 安裝時已從 settings.json 移除 askguard／ctxguard 的 hook（有 `settings.json.bak-chill-guards-…`）。也就是說，**live 的 askguard 已經靠 chill-work 在跑** |
| worker settings 樣板 | 見 1.2、1.3 | dispatch 那份是 b（多 fail-closed guard）；orchestrator 那份有 `/Users/me` bug |

## 2. 核對 docs/PHASE1-SYNC.md

| 段落 | 現況 | 判定 |
|---|---|---|
| 頂部「與 live 同步至 2026-10-07」、§1 同步清單 | 10-07 之後 live 又改了 dispatch.sh（10-13）、deliver-inbox／worker-contract／token_audit（10-14）、orchestrator 的 orch_mail／ctxguard／hwmon_digest／askguard。**這些都已經反向收進 chill 的 10-14 commit**（🟢）。清單本身沒寫到它們 | 過時，要補一段「10-14 增量」 |
| §2 刻意不同步 | 理由仍然成立，但漏了一類：**被 scrub 成常數的執行期預設值**（progress DEFAULTS、tracking_pins、next_action、verify、verify_rules、record、backup.sh）。這些不是「公司專屬不同步」，而是**沒有設定入口**，切過去行為就會錯 | 不完整 |
| §2「live 也是壞的測試」 | chill 的 test_k2／test_k2_orch 把 `{home}` 渲染成 `/Users/me` 來配合 scrub 過的驗證器，**反而把一個真 bug 蓋掉了** | 要補 |
| §3 私有設定層 | 介面還在，但**一個檔都沒建**（🟢）。另外漏了 panel tracking 的 `config.json` 要加 `progress.*`、`github_orgs`。`panel/config.example.json` 把 `slug` 放在頂層，但 `progress.settings()` 讀的是 `config["progress"]`，範例是錯的 | 過時、有錯 |
| §4「hooks／dispatch/hooks 重複兩份」 | 已經從「重複」惡化成「分岔」，§5 方案 A 會因此倒退 | **升級成阻斷** |
| §4 eventflow | 已被 event bus（`594a7a7`）取代 | 過時 |
| §4「安裝路徑可設定（CHILL_HOME）」 | 還沒做。寫死的路徑仍有：`~/.claude/skills/dispatch`（dispatch.sh:21、run.sh、worker 樣板的 auto_verify hook、hwmon-config、ctxguard 後備、panel_restore_run.py、tracking_measure.py）、`~/orchestrator`（orch.sh V2_DIR、hwmon state_dir、instances.py、deliver-inbox 後備、worker-contract 的 orch_mail 指令）、`~/lab/orch-tools/eval/events.py`（dispatch.sh:133、auto_verify.py:113、orch.sh:116/161） | 仍然成立，讓方案 A 成為唯一可行的方案 |
| §5 前提「沒有 worker 在跑」 | 與「不中斷 worker」的要求衝突。實際上 symlink 交換是原子的，worker 下一次呼叫 hook 就會用到新碼；只要新碼相容，就不需要清空（見 §5 B3） | 改寫 |
| §5.3「併入主分支」 | chill **沒有 main**，`feat/phase1-sync` 已經等於 `p1-panel` | 過時 |
| §5.5 A「hooks 會自動跟著換」 | 對：live 的 `~/.claude/hooks/*` 確實是 symlink（🟢）。但換過去拿到的是**舊版 deliver-inbox**，而且 settings.json 直接寫死了 `skills/dispatch/hooks/*.py` 的路徑，同樣會跟著換 | 機制正確，結果會倒退 |
| §5.6 launchd 清單 | 仍然正確（5 支都還在、路徑相同）。work 面板仍不是 launchd 起的 | 正確 |
| §5.7 驗收 | `orch.sh --doctor` 存在（🟢）。少了「派一支**真的**（非 dry-run）worker 確認沒有被驗證器擋下」，這正是本次發現的 bug 類型 | 要補 |
| §5 風險：`state.prefix` | 仍然成立，而且**已經發生**：`~/.claude/chill-pool.json`（10-14 18:28）出現了，代表 chill 程式已經在用 `chill` 前綴寫真實的 `~/.claude` | 已發生 |
| §5 風險：events 寫到 lab 那份 | 仍然成立 | 正確 |

## 3. 相依與狀態遷移

### 3.1 指向舊路徑的地方

| 位置 | 指向 | 切換時要做的事 |
|---|---|---|
| `~/Library/LaunchAgents/com.leon.cat-panel.personal.plist` | `~/cat-cafe-panel/panel.py`，WorkingDirectory 也是 | 重產或手改成 chill 的 `panel/panel.py`，**另加 `DISPATCH_DIR`** |
| `com.leon.orch-watchdog.plist`、`.personal.plist` | `~/orchestrator/watchdog.sh` | 方案 A 下路徑不變；watchdog.sh 兩邊相同 |
| `com.leon.hwmon.plist` | `~/orchestrator/hwmon.py`，log 寫在 `~/orchestrator/state/hwmon/` | 方案 A 下路徑不變；state 要跟著搬（§3.2） |
| `com.leon.tech-radar.plist` | `~/lab/orch-tools/radar/run_radar.sh` | 可以先不動；要用 claude-cli 後端再用 `radar/install-radar.sh` 重裝 |
| work 面板 8787 | 手動起的 `~/cat-cafe-panel` | 用 chill 的 `panel/` 重新起（建議改成 launchd，見 §6 問題） |
| `~/.claude/settings.json` hooks | `~/.claude/hooks/{block-dangerous-git,block-cd,deliver-inbox}.sh`（symlink → `skills/dispatch/hooks`）、`python3 ~/.claude/skills/dispatch/hooks/{notification,permission_request,stop,user_prompt}.py` | 方案 A 下路徑不變，**但前提是 chill 的 `dispatch/hooks/` 先收斂成完整版** |
| `~/.claude/settings.json` `enabledPlugins` | `chill-guards@chill-work` → `~/project/chill-work/mods`（主 checkout） | 已經指向 chill。**切換前要確認主 checkout 停在哪個分支**，因為 plugin 讀的是主 checkout 的工作樹 |
| `~/.claude/skills/dispatch/worker-contract.md`、`SKILL.md` | `~/orchestrator/orch_mail.py`、`skills/dispatch` | 方案 A 下仍然有效 |
| `~/orchestrator/config.json` | `v1.lib_dir=~/.claude/skills/dispatch` | 方案 A 下仍然有效 |
| crontab、`.zshrc`、`.zprofile`、`~/.local/bin`、`~/.claude/CLAUDE.md`、rules | 沒有舊路徑（🟢 grep 0 命中，對照組：同一支 grep 在 worker-contract.md 有命中） | 不用處理 |

### 3.2 執行期狀態檔

| 狀態 | 位置 | 新架構 | 相容性與動作 |
|---|---|---|---|
| 看板事件／成本／pool／question-queue | `~/.claude/commeet-{board-events.jsonl,board-cost.jsonl,pool.json}` | `config.state_path()`，預設前綴 `chill` | 格式相同。**設 `"state": {"prefix": "commeet"}`**（或 `CHILL_STATE_PREFIX=commeet`）。切換後刪掉空的 `chill-pool.json`（目前內容是空骨架） |
| jobs／queue／intent／closed／verify | `~/.claude/jobs/`、`dispatch-queue/`（目前是空的）、`dispatch-intent.json`、`dispatch-closed.json`、`dispatch-verify/` | 同一條路徑（不經過 prefix） | 不需要遷移 |
| 決策檔 | `~/.claude/panel-decisions.json`（work，134KB）；personal 指定 `panel-decisions-personal.json`，**目前不存在**（從沒寫過） | 同一條路徑 | schema 不變（🟢）。注意：chill 的 GET `/api/decisions` 會**寫入** orch-mail（link_decisions）。8799 試跑目前和 8787 **共用** `panel-decisions.json`，算不上唯讀 |
| orch-mail | `~/.claude/orch-mail/`（約 200 封、`acks/`、`states/` 24 檔） | 同一條路徑 | **完全相容**（🟢）：live 不認識 `states/` 也沒關係，chill 讀沒有 state 的信會當成 delivered。`states/` 已被 chill 回填過 |
| event bus | `~/.claude/event-bus.sqlite3`（10-14 18:26，由 chill 寫） | chill 獨有 | 新增檔，不需遷移 |
| hwmon | `~/orchestrator/state/hwmon/`（samples.jsonl 2.7MB、state.json 含 caffeinate_pid） | 方案 A 下 `~/orchestrator` 指向 chill `orchestrator/` → `state/` 在 repo 內（gitignored） | **要搬**：先停 hwmon（這是唯一需要停機的常駐程式），把整個目錄搬過去再起 |
| 實例登記 | `~/.claude/orch-instances.json`（只有 personal）、`dispatch-orchestrators`、`dispatch-orchestrators-personal` | 同一條路徑、同一份 schema（🟢） | 不需遷移 |
| panel user dir | `~/.cat-cafe-panel/`（clickup-token、default-pick、worlds、`tracking/`、`tracking-8799/`）、`~/.cat-cafe-panel-personal/`（tracking 只有 `.lock`） | 同一份目錄結構 | `tracking/config.json` **要加** `"progress": {"slug":"TripressoCTS/cts-member-server","clickup_team":…,"clickup_user":…,"pod_prefix":"member-server-ap-"}` 與 `"github_orgs": ["TripressoCTS"]`（實際值照 live 的 `progress.py` DEFAULTS 抄）。state.json 新增的 `assigned` 鍵舊版讀得進來；**用 chill 寫過的 state.json 回退到 live 還沒測過**（🟡） |
| eval events | `~/lab/orch-tools/eval/…`（dispatch.sh、orch.sh 寫死） | 一樣寫死 lab 那份 | 暫不處理，兩份程式碼不同但 schema 相同 |
| 私有設定 | dispatch／orchestrator 的 `config.json`、`prompts/`、`HANDOFF*`、`backups/` | repo 內 gitignored | 方案 A 下要從 `*.live-*` 複製過去 |

## 4. 先決修正（切換前必做，全部在 chill-work repo 裡做）

| # | 修正 | 理由 |
|---|---|---|
| F1 | `dispatch/dispatch.sh:36-38`、`orchestrator/orch.sh:38-40` 的 deny 驗證改用執行期的 `$HOME`；test_k2／test_k2_orch 改用真實 `$HOME` 渲染 | 阻斷：每次派工都會被拒 |
| F2 | `orchestrator/worker-settings.template.json:188` 改成 `{home}` | v2 worker 收不到 inbox |
| F3 | 把 `hooks/` 與 `dispatch/hooks/` 收斂成一份完整版（新的 deliver-inbox＋strict git guard＋.py hooks），並加一支測試，斷言「settings.json 會引用到的每支 hook 都存在而且是最新版」 | 方案 A 會讓 live 倒退 |
| F4 | scrub 成常數的值改從設定讀：`verify.REPO`、`next_action.{REPO_OWNERS,PANEL_REPO,PR_AUTHOR}`、`verify_rules.LOCAL_MERGE_REPOS`、`record.{CS_CREATORS,me_id}`、SKILL.md 的 yaml 路徑、backup.sh；panel 的 `progress.DEFAULTS`、`tracking_pins.DEFAULT_ORGS` 維持從 tracking config 讀，並修正 `panel/config.example.json` 的巢狀結構 | 會靜悄悄做錯事 |
| F5 | `orch_instance.py` 的 `PANEL_DIR` 改用 `realpath`；`orch-instance` 改用 `pwd -P` | 方案 A 的 symlink 下會解析錯 |
| F6 | `panel_restore_run.py`、`tracking_measure.py` 的 DISPATCH 預設，改成和 panel.py 一致（相鄰目錄） | chill 內部不一致 |
| F7 | 開 `main`（從 `p1-panel` 的 tip），之後 cutover 指向 main 的 checkout（**2026-10-14 已開，`e9cd873`；文件已改指 main**）。**目前 `mods/` plugin 讀的是主 checkout 的工作樹**，換分支會連帶改到 live 的 guard | 版本錨點 |

## 5. 分階段切換計畫

原則：**先在別的 port 平行跑起來驗證 → 再一個實例一個實例切換。** 程式碼的切換點是 symlink 交換（PHASE1-SYNC 的方案 A），每一步都可以單獨回退。

### B0：補齊（不碰 live）

- **前置檢查**：F1–F7 合進 chill 的 `main`；`main` 上全部測試套件都綠。
- **動作**：在 chill 主 checkout 建私有層：兩份 `config.json`（從 live 複製，並加 `state.prefix=commeet`）、`worker-settings.local.json`（4 條 allow）、`worker-contract.local.md`（live 版的 DDD 段）、`orchestrator/prompts/review-common.local.md`、`~/.config/chill-work/*.yaml`（各 skill 的設定）。
- **驗證**：`python3 dispatch/settings_overlay.py`（或做一次渲染），確認渲染結果的 allow 包含那 4 條、deny 與 live 渲染出來的 `worker-settings.json` 是超集關係；`tools/scrub_scan.py` 確認私有檔沒有被 git 追蹤。
- **回退**：只動到 repo 與 `~/.config`，刪掉即可。

### B1：平行唯讀試跑（不影響正式運作的 port）

- **前置檢查**：8790、8787 正常；挑沒人用的 port，例如 8910。**不要沿用 8799 的做法**：它和 live 共用 `panel-decisions.json`，而且會寫 orch-mail。
- **動作**：從 chill 的 `main` 起面板：`PANEL_PORT=8910`、`PANEL_TERM_PORT=8911`、`PANEL_USER_DIR=<暫存複本>`（從 `~/.cat-cafe-panel` 複製，含已補好 progress 的 tracking config）、`PANEL_DECISIONS_PATH=<決策檔的複本>`、`ORCH_MAIL_DIR=<orch-mail 的複本>`、`EVENT_BUS_DB=<暫存>`、`DISPATCH_DIR=<chill>/dispatch`、`CHILL_STATE_PREFIX=commeet`（只讀）。
- **驗證**：`/api/state` 列出的 worker 和 8787 一致；progress 頁的 PR 連結是 TripressoCTS；pins 有出現；決策收件匣能讀到真實決策；`/api/mail` 能讀到真實報告；personal 實例用 `PANEL_ORCH_INSTANCE=personal` 再跑一次，確認只顯示 personal 的 worker。另外跑 `python3 dispatch/capacity.py`，看 `hw` 與 `instance` 欄位。
- **回退**：停掉 8910、刪暫存目錄。

### B2：派工路徑演練（不換 symlink）

- **前置檢查**：B1 通過。
- **動作**：用 `DISPATCH_DIR=<chill>/dispatch`，從 chill 的 `dispatch.sh` 派**一支真的**、無害的唯讀 worker（例如「讀 README 回一行」），用 `--instance` 指定 work。
- **驗證**：沒有被驗證器擋下（F1）；`worker-settings.json` 有 fail-closed guard 與 4 條 allow；worker 的 Stop hook 能收到 inbox；`--verify` 讀得到 CLAIMS；事件寫進 `commeet-board-events.jsonl`；orch-mail 指標正常。
- **回退**：`--close` 掉那支 worker，不留其他東西。

### B3：引擎切換：dispatch 與 orchestrator（兩個實例共用，只需要切一次）

- **前置檢查**：B2 通過；`orch.sh --inbox` 沒有卡在半途的派工動作（**正在跑的 worker 可以不停**）；先把 live 存檔：`~/.claude/skills/dispatch` 與 `~/orchestrator` 各自整包 tar（PHASE1-SYNC §5.2，含未追蹤檔）。
- **動作**（**要 Leon 手動做，或明示授權**）：
  1. `launchctl bootout` `com.leon.hwmon`（**唯一的停機點**：停機期間硬體閘門 fail-closed，派工會被拒，約 1 分鐘）。
  2. `mv ~/.claude/skills/dispatch ~/.claude/skills/dispatch.live-20261014`，再 `ln -s <chill>/dispatch ~/.claude/skills/dispatch`；`~/orchestrator` 照樣換。
  3. 把私有檔（config.json、prompts/、HANDOFF*、backups/）和 `state/hwmon/` 複製進 chill 的對應目錄。
  4. `launchctl bootstrap` hwmon；兩支 watchdog 不用重載（路徑不變），下一個 600 秒週期就會讀到新碼。
- **驗證**：`orch.sh --doctor`；`python3 ~/.claude/skills/dispatch/capacity.py` 的 `hw` 欄位不是 fail；`~/.claude/hooks/deliver-inbox.sh` 解析到的是新版（`grep -c orch_mail` ≥ 1）；跑一次 `bash ~/.claude/hooks/block-dangerous-git.test.sh`；正在跑的 worker 下一次 Stop 不報錯（看 `/tmp/orch-watchdog*.log` 與 worker transcript）；再派一支真的 worker。
- **回退**：`rm` 兩個 symlink，把 `*.live-20261014` 移回來，bootout／bootstrap hwmon。正在跑的 worker 會在下一次 hook 呼叫時自動回到舊碼。
- **風險（全計畫最高）**：settings.json 的 hook 對**所有** Claude session 生效，包括 Leon 自己的互動 session。新 hook 一旦壞掉（例如 fail-closed git guard 誤擋），會同時卡住所有 session。所以 F3 的測試和 B2 的演練不能省，回退指令也要事先打在另一個 terminal 裡備用。

### B4：personal 面板切換（launchd）

- **前置檢查**：B3 已穩定 ≥ 1 小時；personal 實例沒有等待中的決策答覆（確認 `panel-decisions-personal.json` 不存在或沒有未答項）。
- **動作**（Leon 手動）：備份 plist，改成 `ProgramArguments=<chill>/panel/panel.py`、`WorkingDirectory=<chill>/panel`、加上 `DISPATCH_DIR=<chill>/dispatch`，其他環境變數照舊。或者用 `orchestrator/orch-instance new personal … --force` 重產（需要 F5），再 `launchctl bootout` 加 `bootstrap`。**8790 會斷線幾秒**；有 stale tab 修正在，開著的分頁會自動換 token。
- **驗證**：`curl 127.0.0.1:8790/api/state`；首頁是 open items；決策收件匣、終端機 8791 可以連；`lsof` 看到 8790 是 chill 的 panel.py。
- **回退**：還原 plist，bootout／bootstrap。

### B5：work 面板切換（8787，非 launchd）

- **前置檢查**：B4 通過；確認現任 work orchestrator（`03985da7`）知道要換，因為它可能會自己去重啟面板。
- **動作**（Leon 或 orchestrator 依授權）：停掉 PID 99925，用 chill 的 `panel/` 以相同的預設環境變數加 `DISPATCH_DIR` 重新起。建議同時讓 work 也用 launchd 管理（`orch-instance new work`，也會順便把 work 補進 `orch-instances.json`）。順手停掉 8799 試跑。
- **驗證**：同 B4，port 換成 8787／8788；確認 `PANEL_ORCH_INSTANCE` 的行為與現在一致（work 用的是預設登記檔）。
- **回退**：重新在 `~/cat-cafe-panel` 用原指令起 `python3 panel.py`。

### B6：收尾

- radar：決定要不要改用 chill 的 `radar/install-radar.sh`（claude-cli 後端），順便查上次 exit 5 的原因。
- skills：live 的 6 支要不要換成通用版加 yaml，可以晚點再決定，和引擎切換無關。
- `~/cat-cafe-panel` 保留成唯讀歸檔（文件、截圖）；`*.live-20261014` 至少留兩週。
- 在 PHASE1-SYNC 加註「已由 CUTOVER-PLAN 取代 §5」。

## 6. 待 Leon 決定的問題

1. **F1–F7 要不要現在派 worker 做？** 我的建議是要，因為它們是切換的唯一阻礙，而且都在 chill repo 內，不碰 live。
2. **chill 要不要開 `main`？** 開的話，`p1-panel` 之後的工作改走 PR 進 main；主 checkout 要停在哪個分支？這會影響 chill-guards plugin 實際讀到的程式碼。
3. **work 面板要不要改成 launchd 管理？** 目前它掛在一支已經交班的 orchestrator session 下面，前任 `23ba5310` 的 shell 一關，面板就會跟著消失。
4. **8799 試跑要不要現在停掉，改用 B1 的隔離方式？** 它目前和 live 共用決策檔，會寫 orch-mail，也會寫 `~/.claude/event-bus.sqlite3`，而且 progress 頁的 PR 連結是錯的（example-org）。
5. **skills 要不要跟引擎同一批換？** 建議分開：引擎先換，skills 等 yaml 建好再換。
6. **eval events 要不要統一？** 這需要先做「安裝路徑可設定」（`CHILL_HOME`）。不做的話，事件會繼續寫到 lab 那份。
7. **B3 的 symlink 交換由誰動手？** 可以是 Leon 自己，或明確授權 orchestrator 依本計畫執行（會碰到 `~/.claude/skills`、`~/orchestrator`、launchd）。

## 附：本次沒驗的部分

- 「派工會被拒」是讀程式碼推出來的（🟡）：驗證器的字面值與樣板的渲染結果確實不一致（🟢），但沒有實際派工重現。B2 會證實。
- 用 chill 寫過的 tracking state.json 回退到 live 面板的行為（🟡）。
- tech-radar 上次 exit 5 的原因（只看到 `launchctl list` 的狀態值）。
- skills 的 chill 通用版加上 yaml 之後，行為是否等於 live 版（沒有跑 eval）。
