---
name: dispatch
description: One board for all in-flight work — reconcile ClickUp, GitHub issues/PRs, git, deploy evidence and live Claude sessions into a single ranked table, detect where platforms lie about state, then dispatch background worker sessions on Leon's confirmation. Use when the user says "調度", "dispatch", "看一下我的板子", "board", "現在有哪些 session 在跑", "哪些單沒人做", "派一個 session 給這張單", "有沒有票跟程式碼對不上", or asks what everything is working on.
---

# Dispatch — 單一面板調度

回答一個問題：**每一件在途的工作，現在卡在誰身上，下一步是什麼？**

Config：`~/.config/chill-work/dispatch.yaml`（私有、不進 repo；範本 `dispatch.example.yaml`）。**讀不到就停下回報，不要用範本值代替。** **先讀它的 `approval_gate`**——盤點與報告是唯讀不需確認，**派發 session、寫回平台、開 issue 一律先報告再等確認**。

## 核心模型：事實來源會遷移

| 階段 | master | replica |
|---|---|---|
| 尚未開 GitHub issue | **ClickUp** | — |
| 已開 issue | **GitHub** | ClickUp（只收回寫） |

交接事件 = issue 建立。GitHub 內部再分層：**部署證據 > PR merge > issue 狀態 > ClickUp 狀態**。

落差因此是機械比對，**不需要人裁決「誰對」**；人只核可「要不要寫回去」。

## 怎麼跑

```python
import sys; sys.path.insert(0, "~/.claude/skills/dispatch")
import board, clickup

tickets  = [...]                     # 從 branch 名與 issue 標題抽出的 CU 單號
statuses = clickup.statuses_for(tickets)
b = board.build(clickup_status_by_ticket=statuses,
                keywords_by_ticket={"86zz00010": ["ArchivedRecipient", "use_status"]})
```

`board.build()` 回傳 `items / sessions / contention / relations / deploy / branch_violations / issues_without_ticket`，並自動把本次成本寫進 `~/.claude/<state.prefix>-board-cost.jsonl`（見 `config.state_path`）。

`build()` 零參數即可跑：不給單號就自己從分支名與 issue 標題蒐集後去查，不給關鍵字就用 `config.json` 的迴歸案例。

模組分工：`config.py`（讀 `config.json`，所有公司識別字集中在那）、`state.py`（狀態與落差，純函式）、`branch_rules.py`（分支 base 與守門）、`evidence.py`（四項檢查）、`clickup.py`（REST 取數）、`reconcile.py`（session/branch 本機事實）、`board.py`（接起來）、`hooks/`（4 支 hook）。

## 排程

`run.sh` 是排程 runner：跑盤點 → 落檔 `~/reports/dispatch/<stamp>-{board.json,report.md}` → **只有 P0 或有 session 卡住才發桌面通知**，其餘無聲。

`com.leon.dispatch.plist` 排平日 09:00（ticket-triage 在 10:00，錯開）。啟用：

```sh
launchctl bootstrap gui/$(id -u) ~/.claude/skills/dispatch/com.leon.dispatch.plist
```

排程**只偵測與通知，不開啟卡住等回答的 session**——通知是 pull 的起點，由 Leon 手機接進常駐 orchestrator 才開始問答。

## 操作迴圈（Leon 定義，三步是序列不是平行）

```
① 對齊來源狀態 ── 整理 ClickUp／GitHub／git／部署的紀錄，把程式沒把握的攤開
                  → Leon 逐筆確認 → 同步回平台
                  ⏸ 沒對齊完不進第 2 步

② 挑任務 ────── Leon 從**一致版本**的清單回覆單號（可多筆）

③ 派發與問答 ── orchestrator 派 session；遇到需要 Leon 判斷的就問，一次一題
```

**為什麼第 1 步是閘門**：拿沒對齊的清單去挑任務，等於在錯誤的前提上做決定。
`board["gate"]` 會告訴你現在在哪一步、下一個動作是什麼；`run.sh` 依階段決定
要印哪份清單——第 1 步沒過就不呈現可挑選的清單，避免誤導。

判定：有 `needs_confirmation` → 第 1 步；有 live session → 第 3 步；否則第 2 步。

## 最高原則：不確定就問，不要斷言

**板子的職責是把事情攤開，不是下結論。** 每一列都帶 `confidence`：

| level | 意義 |
|---|---|
| `confirmed` | 直接觀測到的事實，可以當結論輸出 |
| `needs_confirmation` | 有跡象但推論不了 → 進 `board["needs_confirmation"]`，由 `questions.py` 問 Leon |

三種一律降級為 `needs_confirmation`：

1. **已有合併的 PR** —— 只證明「這張單有進行」，**不證明已完成**。進行中 vs 已完成只有 Leon 判得出來
2. **缺少可證明的證據來源** —— 例如 `ready on test` 沒有可靠來源
3. **認不出平台狀態的對應** —— 見下方詞彙規則

## 落差怎麼判

`divergence(claim, evidence, provable_envs)` 回 `AHEAD` / `BEHIND` / `NONE` / `UNKNOWN`。

**證明不了的環境一律回 `UNKNOWN`，不宣告落差。** `provable_envs` 是這次盤點實際
拿到證據的環境（目前只有 `stg` / `prod`，來自核准 issue）。

**`ready on test` 沒有可靠證據來源**：cd.yml 以 tag 部署，run 的 `head_sha` 是 dispatch
當下 main 的 HEAD 而非實際部署的 commit（2026-08-31 實測）。所以宣稱 `ready on test`
的單一律 `UNKNOWN`——不能因為證明不了就當成落差，那是系統性假警報。

**`AHEAD` 不等於 P0。** 必須跑 `evidence.assess()` 的四項不依賴命名的檢查，全部指向「行為不存在」才可標 P0；否則標 `needs_human` 並附上證據**讓 Leon 判斷，不自行升級**。

理由：「我的分支沒進 main」是弱訊號。別人可能用不同命名實作、修在別處、或用設定/資料解掉。

**最重要的一條（2026-08-31 實測踩到）：先查這張單有沒有已合併的 PR。**
板子以單號為主鍵、證據卻只取自 worktree 裡的分支——已合併 PR 的 worktree 早就刪了，
所以「主修正已上線、額外加固被放棄」的票，會只看到被放棄的那條而被誤判成「票在說謊」。

實測：CF1009 / CF1014 / CF1017 三張全被誤標，實際上主修正分別由 #6798 / #6810 /
#6830+#6848 合併上線。CF1009 的守門甚至就是被放棄分支的同一個功能，只是改在
`vccService.go` 用不同命名——正是「別人用不同命名實作」的教科書案例。

`board.merged_prs_for(ticket)` 現在會先查；**只要有任何已合併的 PR，就一律不宣告
P0**，改標 `needs_human` 交人判斷。config 的三個迴歸案例是**負面案例**（`expect_not: p0`），
防止這類假警報復發。

**關鍵字要描述「這個修正新增的行為」，不能用既有型別名。** 實測：`ArchivedRecipient` → `p0`（正確）；`CardIssuanceRecipient` → `not_p0`（它是既有型別，main 上本來就有 11 處）。給錯關鍵字會系統性誤判。

## 兩個不假裝知道的盲區

1. **feature flag** —— 程式在 main 也部署了，但藏在沒開的旗標後（`config.Settings.Feature` 是部署期設定）
2. **非程式解法** —— 靠改設定或補資料解掉的單，程式面查不到痕跡

一律標記提問，不宣告狀態。

## 派發

**一律走 `dispatch.sh`，不要直接呼叫 `claude --bg`**——它會先過入場管制，滿載就排隊而不是硬派。

```sh
./dispatch.sh <slug> <name> <prompt-file> [--add-dir <path>]...   # 派發（滿載自動排隊）
./dispatch.sh --drain                        # 收工後釋放佇列裡等最久的一筆
./dispatch.sh --status                       # 只看容量
```

**`--add-dir` 是這筆派工的 capability boundary。** `worker-settings.json` 是全體共用的一份，
只描述「能用哪些工具」，描述不了「這個 task 能碰哪些目錄」。2026-09-04 兩支 Measurer 停擺就是
這個缺口：它們要寫 `~/lab`，而那不在 worker 的工作區內，`acceptEdits` 於是退化成權限提示。
路徑會先過守門——不存在就當場失敗，`/`、`$HOME`、`$HOME/.claude` 一律拒絕（否則 worker
就能改自己的 deny 規則）。排隊的項目 `add_dirs` 會跟著佇列走，drain 時不會掉。

prompt 走**檔案**不走 argv：prompt 動輒數 KB，argv 有長度上限且引號容易爆。

### 為什麼併發度歸 orchestrator，不另開 session

決定「現在能不能再派」和決定「要派什麼」是同一個決策。拆給另一個 agent，就變成兩個東西在決定派發——正是 Cognition 那條「行動隱含決策，衝突的決策產生壞結果」。而且監控不需要 LLM：`uptime` 加數 session 是兩行 shell，開一個 session 去讀一個數字，它自己就是多出來的那個負載。

### 兩層防線（2026-09-01 實測後加）

實測 5 個 worker 同時 `go build`/`go test`：**load average 15.46 / 10 核**。根因不是 session 數，是**每個 worker 的 `go -p` 預設等於 `NumCPU`**——5 × 10 = 50 路搶 10 核。

| 層 | 機制 | 位置 |
|---|---|---|
| 治本：壓每個 worker 的並行度 | `GOFLAGS=-p=2`、`GOMAXPROCS=3` | `worker-settings.json` 的 `env` |
| 治標：擋總量 | `max_active_workers`（預設 3）、`load_ratio_ceiling`（預設 1.2×） | `config.json` 的 `capacity` |

只算 `state=working/busy` 的 background session——**閒置等 Leon 回答的不算**，它們吃記憶體不吃 CPU。數不到 active worker（`claude agents` 沒回）時**拒絕派發**，寧可不派也不要盲派。

### orchestrator 永遠有資源（三重保證）

1. **閘門不擋自己。** `admit()` 只擋 worker 派發。orchestrator 是決策者，被自己的閘門擋住就沒人能決定要不要放行了。
2. **算術保證。** `max_active_workers × worker_gomaxprocs ≤ cores − reserved_cores_for_orchestrator`。10 核：`3 × 2 = 6 ≤ 10 − 2 = 8`。`budget_ok()` 會驗，設定超賣時 `admit()` 直接拒派並要求先修 config。改 `worker-settings` 的 `GOMAXPROCS` 就要同步改 `config.capacity.worker_gomaxprocs`，否則驗算會失真。
3. **排程優先序。** 實測 background worker 由 runtime 起在 **nice 5**、orchestrator（interactive）在 **nice 0**，本來就優先。但有少數 bg 行程漏在 nice 0，`protect()` 每次派發後把 `bg-spare`/`bg-pty-host` 補到 nice 5（正值 renice 免 root，已實測）。

nice 與核心預算**兩者都要**：nice 只在 CPU 競爭時調整優先序，不會阻止 worker 把核心佔滿；預算限制總量，但不管誰先跑。

⚠️ ~~background session 的 `claude agents` 沒有 `pid` 欄位（只有 interactive 有）~~ **已過期**：
2026-09-04 實測 78 筆 background 記錄中 **16 筆帶 `pid`**（活著的那些全部都有）。所以
`protect()` **可以**針對個別 worker renice，不必再只能整批處理 `bg-spare`/`bg-pty-host`。
（`protect()` 本身還沒改，仍是整批。）

實測依據：`settings.env` 對 Bash 工具生效（含 `GOFLAGS`/`GOMAXPROCS`）；`-p=2` 對 `go vet`/`build`/`test` 三者行為零差異、只影響速度；`.golangci.yaml` 沒有 concurrency 設定所以吃 `GOMAXPROCS`。

⚠️ 探測這件事本身踩過坑：第一次用單一 agent 自報「`GOFLAGS` 沒設定」是**假陰性**，第二次直接看 `env` 原始輸出才發現有設。**不信 agent 自報，看實際產物。**

```sh
claude --bg --settings ~/.claude/skills/dispatch/worker-settings.json \
  -w <slug> -n "<單號> <10字內標題>" "<prompt>"
```

`worker-settings.json` 用 `acceptEdits` + 精簡 allow + **deny 規則**。**不要繼承全域 settings.json**（3437 條 allow、0 條 deny，其中 `Bash(python3:*)` 等於預先核可任意程式執行）。

實測攔截率：`auto` 0/7、`acceptEdits` 4/7、`default` 5/6。`acceptEdits` 擋 `.git/` 寫入、`git push`、寫新檔，但**放行 `rm -rf` 與 `curl`**，全靠 deny 補。

⚙️ **這些契約現在由 `dispatch.sh` 自動附加，不要再手寫進 prompt。**
`worker-contract.md`（3,819 bytes，約 1.3K tokens）會被 append 到每一份 prompt
（`_compose_prompt`）；排隊的項目在 drain 時才組裝，所以只會有一份。
**契約檔不存在就拒絕派發**（fail-closed，與 settings 驗證同一個理由）。

理由是實測：prompt 層規則在「遵守規則」與「完成任務」衝突時遵守率歸零（一支 worker 派了
5 支 peer session、一支開了 PR），而「orchestrator 每次記得手寫」本身就是失敗來源——
漏寫一次「每完成一項就寫檔」，就賠掉一支 session 的 **12,792 tokens 零產出**。

prompt 五條契約（角色契約全文與每條的故障出處見 `~/lab/ORCHESTRATION.md`）：
- 第一件事呼叫 `EnterPlanMode`，計畫核可前不寫檔
- **只向 `main` 回報，不對 peer 送 `SendMessage`**（決策集中）
- **前提失效就停下回報**，不自行擴大範圍
- **不派 peer session**（開 subagent 可以，開 session 不可以）。需要人手就回報 —— 2026-09-04 實測：一支 worker 自行派了 5 支平級 session，形成第二個 control plane
- **不輪詢任何人的狀態**。`jobs/*/state.json` 只有 orchestrator 讀，而且只信 `claude agents --json --all`

orchestrator 這側對應多一條：**worker 卡在權限提示，下一次輪詢就升級給 Leon**，不等
`notify_when_idle` 的 12 小時。2026-09-04 有一支卡了 2.5 小時、手上握著 22,840 tokens 的
量測成果，而 blocked 不算進 `busy_count`——從容量看它像「不在了」。

**控制平面本身是 principal-only**：`~/.claude/skills/`、`settings.json`、`hooks/` 的修改
只有 Leon 能套用。worker 被 `worker-settings.json` 的 deny 擋住（不能改自己的束縛），
orchestrator 也不該有。要改就擬好 patch 交給 Leon。

**worker 的能力範圍（Leon 定義）：開 worktree 後直到發 PR 之前都可以。**
自主＝開 worktree／改碼／跑測試／commit；閘門＝`git push`／開 PR／動部署。
**例外：base 不是 `origin/main` 就要先問** —— 挑 base 是 semantic 決定。2026-09-04 的 `-4020`
就是這個形狀：勞務線整條不在 main 上（`docServiceRemunerationService.go` 對 main 是 `495/0`），
只能疊在 `feature/202608/dev-servicesFeeTypeLeon`。

對應的派工自主權：**唯讀調查與改碼類直接派、事後告知；會 push／開 PR／選非 main base／
碰部署的先問。**

**跑實驗／產生數字的派工，一律要配一支獨立的對抗式驗證**（Leon 2026-09-05 定，適用所有實驗）。
派實驗時就把驗證算進成本，不要等結果出來才決定要不要驗——等結果才決定，就只會驗看起來可疑的那些。
🟢 證據：Adversary-1 作廢了 4 條結論，二審發現**其中 2 條的作廢站不住**。驗證者自己也會錯，
而且方向不可預測（可能漏放，也可能過度作廢）。詳見 `~/lab/ORCHESTRATION.md`。

### 指令寫法（2026-09-05 量測後定案，派工 prompt 要帶）

322 筆 `permission_request` 的實測分佈（08-31→09-05、50 個 session）顯示，摩擦的來源
**不是「缺工具」而是「寫法」**：

| 工具 | n | | Bash 第一個 token | n |
|---|---:|---|---|---:|
| Bash | 175 | | `cd` | **31** |
| **ExitPlanMode** | **75** | | `rtk`（hook 改寫出來的） | 26 |
| **AskUserQuestion** | **42** | | `/usr/bin/git`（裸 `git` 只有 2） | 15 |
| 其他 | 30 | | `/bin/ls` | 6 |

⚠️ **`ExitPlanMode` + `AskUserQuestion` = 117 筆（36%）本來就該問人**，放寬 allow 一條也減不掉。
把「一直被打斷」整包當成權限問題會改錯地方。

**兩條硬規則**：

1. **禁止 `cd X && ...`。** 機制（2026-09-05 對照組實測，每項 ×2）：**`cd` 成功切換目錄卻回
   `rc=1`**（shell profile 的 `ERROR: GVM_ROOT not set`），於是 `&&` **短路**，後面的指令
   **從未執行且無任何訊息**。對照：`echo A && echo B` 正常（`&&` 本身沒問題）、
   `cd /tmp` 單獨也是 rc=1、`cd X; pwd` 顯示目錄真的換了。
   要換目錄用工具自己的參數（`git -C`、`go test ./pkg`、絕對路徑當**參數**不是當**指令**）。

   ✅ **根因已修（2026-09-05）**：`~/.zshrc` 改成只在互動 shell 載入 gvm —— gvm 用 shell
   function 覆寫 `cd`，非互動 shell 裡 `GVM_ROOT` 是空的，`~/.gvm/scripts/env/cd:57` 就印錯誤
   並 return 非零。Claude Code 的 shell 快照抓得到那個函式、抓不到變數，所以每支 session 都中招。
   驗證：新的 non-interactive zsh 下 `cd` 已是 builtin、`cd /tmp` rc=0。新開的 worker 實測
   `cdrc=0`（2026-09-05，兩支獨立探針）—— 快照修正確實對新 session 生效。

   🚨 **但禁令不解除，因為修好之後 `cd` 換了一種方式咬人**（🟢 探針 `p3-cwd` 實測）：

   ```
   cd /tmp; echo $?   → 0     （harness 另發環境更新，cwd 變 /private/tmp）
   git status         → rc=128  fatal: not a git repository
   ```

   **一次 `cd` 會把整支 session 永久搬離 repo，之後每一條指令都在錯的目錄跑。**
   修正前的病徵是「後面的指令從未執行、沒訊息」；修正後變成「在錯的地方執行、
   錯誤訊息看起來像 repo 壞掉」—— **後者更難發現。**
   所以 `cd` 一律不用，跟 rc 是 0 還是 1 無關。
2. **指令一律裸命令名。** 白名單比對命令名，`/usr/bin/git` / `/bin/ls` 一律跳提示。

📌 2026-09-04 曾把 `cd X && git add` 的失敗誤記成「裸 `git add` 壞掉」，因而改用 `/usr/bin/git`，
反而製造了 15 筆權限提示，還把「用絕對路徑」寫進 worker prompt。**裸 git 本來就是好的。**

派發後把項目寫進 board 的 `dispatched_intent`。

## 存活偵測（三層）

| 層 | 訊號 |
|---|---|
| 1 | `Notification` hook，matcher `permission_prompt` / `agent_needs_input`（後者只在狀態轉換時發） |
| 2 | `claude agents --json --all` 的 `state:"blocked"` + `status:"waiting"` + `waitingFor` |
| 3 | `notify_when_idle` 訂閱 12 小時到期未回報 = 可能真的掛了 |

## 分工（Leon 2026-09-05 定，當日修訂）

```
dispatch      →  派工 + 面板（一個入口，內部依階段）
claude agents →  view + reply（實測後 Leon 判定雞肋，仍用 CLI + App 為主）
```

**一個入口、階段感知，不拆成 panel／dispatch 兩支程式。** 理由是這套原本就有閘門
（見下方「操作迴圈」），拆兩支等於把閘門拆掉；而且 Leon 拒絕桌面通知的理由就是
「統一在一個介面」，拆兩支會讓他每次先決定看哪個。

⚠️ **閘門分線（2026-09-05 定，修正原設計的一個缺陷）**：
「⏸ 沒對齊完不進第 2 步」**只適用 ticket 線**。

| 線 | 判準 | 受哪個閘門 |
|---|---|---|
| **ticket 線** | 分支名或派工 intent 帶 CU 單號 | 對齊閘門 + 容量閘門 |
| **研究／工具線** | 沒有單號（Measurer／Adversary／Synthesizer…） | **只受容量閘門** |

實測：13 支在跑／卡住的 session **只有 1 支抽得到 CU 單號**。
拿 ClickUp 的落差去擋跟 ClickUp 無關的研究派工，是把錯的閘門套在錯的東西上。

**agent view 實測後的定位**（Leon 使用後回報）：資訊不夠（狀態三態太廣、看不出
priority、**Completed 判定太廣**）、動作不夠（**權限提示不能直接核可**，與 claude UI 相同）、
找不到（沒有 priority、**沒有任務相關性**）。**最後一項是結構性的——agent view 不知道
session 為什麼存在**，那是派工者才有的資料，因此 `--expect` / `--after` / `--why` 記在派工當下。

**看與回答一律用官方的 agent view**，不要再自建。它有 Haiku 生成的一行摘要、
`Space` peek panel（**直接打字回答，選擇題按數字鍵**）、needs-input／failed 通知、
以及對話中的 `← N agents` 提示。2026-09-05 曾自建一個更差的版本，那是白工。

**派工一律走 `dispatch.sh`**，因為 agent view 派出去的 session：
**沒有容量閘門、沒有佇列、沒有通用契約、沒有 per-task `--add-dir`**，
而且**繼承全域設定（3,437 allow / 0 deny / auto mode）**——正是 worker 自己開 PR、
自己派 5 支 peer session 的那個環境。

想讓 agent view 的派工至少吃到 deny：`claude agents --settings <worker-settings.json>`
（⚠️ 會同時套到 view 本身，未實測副作用；容量與契約仍繞不過）。

⚙️ **`./dispatch.sh --inbox` —— 官方看不到的那三件事。**
列出所有 blocked 的 background session、它們留下的問題（`needs`）、停滯時數、以及
**手上有多少未提交／未推的工作會遺失**。R-3（卡住就升級）2026-09-05 失效過至少兩次，
不是規則錯是**沒有人輪詢**——把它變成一個指令才有機會被執行。

⚠️ **`needs` 是唯一分得出「在等人」與「路過」的欄位。** 實測：一支剛派的 session 在 CLI
顯示 `blocked`，同時 `state.json` 是 `working` 且 tokens 正在增加——它只是路過那個狀態。
**CLI 說 blocked 但沒有 `needs`＝多半不是在等人。**

**只信 `claude agents --json --all`，不要讀 `~/.claude/jobs/*/state.json`**——實測兩者矛盾：CLI 說 `state:blocked`，檔案卻說 `state:working`（檔案裡代表卡住的是 `tempo`）。且只有 CLI 的 `waitingFor` 會說出卡住原因。

**interactive session 完全沒有狀態欄位**（設計如此），只能靠 hook。
**卡住不會自己超時**——`dialogExpiry` 只適用轉發給 remote client 的對話框。

## 驗收：不信 `state`

**`state:"done"` 不代表工作完成。** 實測 probe 顯示 `done`，但目標檔案內容完全沒變（被 worktree 隔離守衛擋下仍回報完成）。

**更強的實例（2026-09-05，`ccea6efd`「重構閘門三決定」）**：`state: done`、**34,398 tokens**、
worktree **完全乾淨零 commit**、最後一則訊息停在「Premises verified. Now checking a few
implementation details.」之後**閒置五小時才終止**。它在 agent view 上是**綠色的 Completed**。

官方對 Completed 的定義是「The task finished successfully」，但實際判定的是
**agent loop 有沒有正常結束**（`firstTerminalAt` 有值），**不是任務有沒有達成**。
本機 76 支 `done` 裡有 1 支沒有 `output`——就是它。

→ 這就是 `--expect` 存在的理由：**派工當下宣告預期產物，結束時比對它在不在**。
`--inbox` 會把「宣稱完成但產物不存在」標紅，那是官方狀態機給不出來的判斷。

驗收一律看**實際產物**：檔案內容、commit、PR、CI 結果。且**驗收必須與施工分離**（自評 coding agent 假成功率 75.8%）。

## 分支規則（依團隊 wiki）

`branch_rules.base_for(kind, hotfix_line=, stack_on=)`：

| 類型 | base |
|---|---|
| 一般 `fix/**` | `origin/main` |
| hotfix 線的 `fix/**` | 現行 `hotfix/vX.X.X` 主分支；**必須用 `fix/**` 命名**，用 `hotfix/**` 會觸發 CI/CD |
| `hotfix/vX.X.X` 主分支 | 最近一張核准通過的 `deploy prod` approval issue 的 tag |
| `feat/**` | `origin/main`；要疊在未合併 PR 上需 Leon 核可 |

**hotfix base 不能用最新 tag**：實測 main 在 `v2.39.0`、prod 跑 `2.31.8`、`v2.31.7` 不在 main 上——這個 repo 有兩條並行版本線。`hotfix_base()` 會自動標出「不在 main 上」的警告。

hotfix fix 合併順序：**develop（測試）→ hotfix（釋出）→ main（同步）**，三處都要。

分支規則違規**只報 Leon 自己的**，別人的不點名。

## 呈現與提問

板子欄位：`單號 | 標題 | master | 觀測狀態 | 票面狀態 | 落差 | session | 分支 | PR | 下一步`。

排序：`P0`（四項全過的 AHEAD）→ CS 回報的 bug → 擋住別人的 PR → 卡住的 session → 孤兒分支 → 未開工。

**孤兒分支與沒有 CU 單號的 issue 要獨立列一段**——後者不是漏綁，是 master 從一開始就在 GitHub 的 RD 自主工作。

問 Leon 問題時（手機 Remote Control 場景）：
- **一律用 `AskUserQuestion` 的選項，不要開放式問答**
- 每輪最多 4 題，依「後面卡了多少工作」排序
- 問題本文要短，脈絡放進選項 `description`，並保留「展開完整脈絡」逃生口
- 選項描述要寫**後果**不是名稱
- **一次只准一個 session 的問題在途**（序列化讓答案送錯 session 的問題消失）

## 同步回平台（絕不自動）

`sync.py`。方向永遠 master → replica。三類草稿：

| 函式 | 產什麼 | 範圍 |
|---|---|---|
| `build_drafts()` | 改狀態 + 留言說明依據 | `divergence == AHEAD` 的單 |
| `handoff_drafts()` | 代擬 GitHub issue | claim 是 `pending rd` / `developing` **且無對應 issue**。已 `ready on *` 的單不在此列——它們早就過了交接點 |
| `blindspot_drafts()` | **只提問，不提議狀態** | 程式已上 `ready on test` 以上但無法證明對使用者生效（feature flag / 非程式解法） |

**`build_drafts()` / `handoff_drafts()` / `blindspot_drafts()` 都是唯讀。**
寫入只有 `apply(draft)`，且必須由呼叫端在取得 Leon **逐項核可**後才呼叫——它不會自己被觸發。

留言冪等：內嵌 `<!-- dispatch-sync:<ticket>:<state>:<evidence-hash> -->`，hash 取自
observed／claim／branches／envs／verdict。同一份證據不重複留言，證據變了才產新的。

`already_posted` 有三態：`True` 已留過、`False` 未留、**`None` 查不到既有留言**。
`None` 不可當成「可以留言」——`apply()` 會照樣執行，所以呼叫端要自己判斷。

草稿標 `P0` 或 `需人工確認`：後者的留言內文會自帶「這則是待確認而非結論」的警語，
因為四項檢查未全數指向「行為不存在」時，可能有人用不同命名實作或用設定解掉。

## 不做的事

- 不自動關 session、不自動 resume、不改 ClickUp 任何狀態
- 不在主 checkout 派發會寫檔的 session，一律開 worktree
- 不把 `AHEAD` 自行升級為 `P0`
- **`claude logs` 不要用**（吐 TUI 的 ANSI 重繪）；要程式化讀輸出就讀 `~/.claude/projects/<encoded-cwd>/<session-id>.jsonl`
