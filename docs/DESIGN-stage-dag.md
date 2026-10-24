# DESIGN：任務的管理與自主完成

> 狀態：**設計草稿 v3，待 Leon 審**（2026-10-24）。沒有改任何程式或 live 設定。
> 證據標記：🟢 讀過檔案或實測過、🟡 推論、🔴 猜測。
> 依據 2026-10-23 的四份唯讀盤點，對象是：
> - phase1 worktree（v0.4.0）
> - live 的 `~/orchestrator`、`~/.claude/skills/dispatch`、`~/cat-cafe-panel`、`~/lab`
>
> 本文延伸 [`DESIGN-worker-task-model.md`](DESIGN-worker-task-model.md)（以下稱 **TM**；10/24 從 phase1 worktree 收進 `docs/`），沿用它的任務契約、狀態機和 event bus。

---

## 1. 核心、角色、目標

### 1.1 核心

這個設計只處理兩件事：
1. **任務的管理**：任務拆成什麼、跑到哪裡、卡在哪裡、花了多少。
2. **任務的自主完成**：從規劃到交付，不需要人推。

### 1.2 角色

| 角色 | 是什麼 | 負責 | 不負責 |
|---|---|---|---|
| **硬約束框架** | 寫好的程式（§3） | 任務和 stage 的生命週期、接圖、排程和資源、guard、verify、紀錄 | 判斷「該做什麼」 |
| **orchestrator** | AI，**任務的派工者**；**註冊到 chill-work 的一筆紀錄**（見下） | 接新任務；翻譯成框架的輸入 `GraphInput`；處理框架退回來的事（validate 不過、需要重新規劃） | 寫程式；排程；等人回覆 |
| **decision inbox** | orchestrator 的分身 | 需要人決定的事：整理選項和依據、等人回覆、把回覆轉回框架 | 派工 |
| **worker** | AI session | 做一個 stage | 決定下一步；判定自己有沒有通過 |

**orchestrator 是註冊進來的，不是寫死的**（Leon 10/24）：
- 每個 orchestrator 是一筆登記紀錄。存的是 `id`、`kind`、`instance`、`name`、`session_uuid`、`host_session_id`、`registered_at`、`registered_by`、`retired_at`（`orchestrators.py:6`）。
  - 綁哪個面板、inbox 在哪、能不能 respawn、是不是活著，都是**推導出來的**，不存：由 `kind`（`KINDS`，`:44-47`）、實例登記檔的最後一行、`_alive()` 決定。
- `kind` 目前有 `bg`（背景 job，可以 respawn）和 `interactive`（桌面 app 的 session，沒有 job 目錄、不能 respawn）。之後要加別種，也是多一個 kind。
- 只有一個入口 register／unregister。沒有紀錄就當成 `kind=bg`，所以既有的 orch-work／personal／app 不用遷移；`orchestrators.py backfill` 會把它們寫成明確的 bg 紀錄，行為不變。
- 一個 orchestrator 對一個面板。綁定方式沒變：實例登記檔的最後一行就是目前的 orchestrator，面板綁的就是它。登記紀錄另外存在 `~/.claude/orch-registrations.json`。
- `kind=interactive`：
  - 一律不 respawn（watchdog 會先問 `can-respawn`）。
  - 面板沒有終端，改成一個開啟 app 的連結。
  - 信件放在 `~/.claude/chill-inbox/<id>/`，在下一輪結束時投遞。
  - v1 沒有閒置時喚醒。
- 實作在 0.7.0（desktop-orchestrator 那條線的 PR #23 引擎、#24 面板，10/24 已合併並上線）：`dispatch/orchestrators.py`、`~/.claude/orch-registrations.json`。
- 對本設計的影響：
  - 框架只認登記紀錄，不認 session 的種類。投遞決策單、打斷、liveness 都經過登記紀錄去查該怎麼做（§5.1 第 5 項的 interrupt 投遞也走這條路）。
  - `stage_runs` 的 `plan`／`task` 記的是派工的 orchestrator 的登記 id（§4.5），不是 session id。
  - `kind=interactive` 的 orchestrator 不能被 respawn，v1 也沒有閒置喚醒，所以 decision inbox 的回覆只能投遞，等它下一輪結束時才會讀到，不能喚醒它。

**decision inbox 為什麼要獨立出來**：
- 邏輯上它是 orchestrator 的一部分，兩者讀寫同一份任務狀態（event bus），做的都是「這個任務接下來怎麼走」。
- 但它的性質不同：
  - 要彙整證據、寫出選項，很吃 token。
  - 要等人回覆，一等可能好幾個小時。
- 放在 orchestrator 裡，這些內容和等待會一直佔著派工者的 context。
- 所以拆成兩個角色，共用同一份狀態：
  - orchestrator 的 context 只留給派工。
  - decision inbox 等人回覆時不佔任何 session，要整理選項時才呼叫一次 AI 函式。
  - 決策單和回覆都寫在 bus 裡。

### 1.3 目標：只在兩種情況停下來

1. **危險**：動作落在一份封閉的危險清單裡（§4.4）。
2. **分類器沒信心**：判斷「下一步往哪走」的信心低於門檻。這時 decision inbox 開一張**附選項和依據的決策單**，人只要點選項。

重試、退回重做、資源不夠時排隊、等外部 CI，一律自己處理。

### 1.4 什麼交給模型，什麼交給程式

**交給模型**：拆解任務、寫出合理的計畫、判斷 review 結果、分類下一步、讀 log 找原因。這些能力現在的模型本身就有，框架不重做：
- 不寫特別的規劃 prompt 技巧。
- 不做 prompt 最佳化。
- 不做多樣本投票。

**交給程式**：模型給不了的東西：
- **保證**：§2.3 的證據顯示，只寫成文字的規則一旦跟「把任務做完」衝突，模型就不遵守。
- **跨 session 的狀態**：任務在哪一步、失敗過幾次、花了多少。
- **這台機器的資源**：剩多少記憶體、哪個鎖被誰拿著。
- **用自己的紀錄做校準**：門檻、估計值。

---

## 2. 現況與約束

### 2.1 落差

| 面向 | 現況 | 依據 |
|---|---|---|
| 任務單位 | 一個任務＝一個 session、一次派工；沒有 stage | `dispatch.sh`、`orch.sh` |
| 依賴 | `--after` 只記錄；佇列看不懂依賴；`parent` 寫死是 `None`；`split` 的 children 沒人排程 | 🟢 `task.py:79-88,210-213` |
| 資源 | 派工那一刻做一次**全機二元**檢查（worker 數、load、hwmon、等人數）；沒有監控磁碟；佇列要人手動 drain | 🟢 `capacity.py:339-410`（`admit`） |
| 驗證 | Stop hook 跑 verify，**只記錄加隔離，不擋 worker** | 🟢 `auto_verify.py:304-305` |
| 成本 | 沒有按任務記；`token_audit` 要手動跑、按時間窗算 | 🟢 `token_audit.py:484-506` |
| 失敗原因 | 大多是自由文字；`error`/`rework` 事件從未寫過 | 🟢 `eval/events.py` |
| id | eval 用 session id、bus 用 `t-…`、verify 用 jid，三者沒串起來 | 🟢 |
| 指標 | live 派工 270 次、結案 5 次，其中 verify 通過而結案的只有 1 次（`success_rate` 只算這種，`eval/metrics.py:110-114,125`）：0.0037；10/24 是 1/282＝0.0035；work 的 bus 有 1221 個任務卡在 `created`，其中 1069 個標題相同 | 🟢 實測 |

### 2.2 硬約束、軟約束、漏洞

- **硬約束**（由程式擋下）🟢：
  - git 危險指令 hook、`cd` hook
  - worker 的 deny 清單
  - 派工必須帶 `--expect`、有 Stop hook、有 contract
  - 容量閘門
  - verify 的 8 種封閉 predicate
  - NEXT_ACTION 檢核
  - ctxguard／askguard（`chill-guards` plugin）
- **重要但只是軟約束**🟢：
  - 只能 push 自己的 `fix|feat/LeonLi/*`、不能用 `hotfix/**` 命名、不能 merge
  - 不能寫到 worktree 外、不能自己開其他 session、不能跨實例
  - 轉述前要先 verify、push 前要先跑 `next_action check`
- **漏洞** 🟢：
  - worker 允許 `Bash(python3:*)`、`node *`。
  - 使用者層級設定允許 `gh api *`、`git -C:*`、`rtk curl *`（3448 條 allow、0 條 deny），而且會合併進每個 worker。
  - 結果是 `rm`、`curl`、寫 `~/.claude`、`gh pr merge` 的 deny 都能繞過。
  - live 在 10/23 為夜間任務開了 `DISPATCH_PERMISSION_MODE=auto`，設定檔註解記錄這個模式在測試中 0/7 擋下危險指令。

### 2.3 軟規則確實被違反過 🟢

- `cd` 在一次 session 裡違規 4 次以上，才改成 hook。
- 有 worker 開了 5 個同層 session。
- `hotfix/**` 命名觸發了假的 Release PR #7155。
- askguard 上線前，有一整天在聊天裡問問題、編造決策 id。

**結論**：安全不能靠 prompt。規則要嘛由框架在 stage 邊界執行，要嘛至少被量測（§3.4）。

### 2.4 live 和 repo 已經分岔

盤點出 50 項 live 上的腳本、patch、設定調校、實驗（處理方式見 §5.2）。最大的風險有這幾項：

1. ~~release 的 shared 設定和 8790、8802 讀的 dispatch 設定，全是範例檔~~ **10/24 已處理**：`~/.chill-work/shared/{dispatch,orchestrator}/config.json` 已填真值（load 1.2、max 4、`approval_envs [stg,prod]`）。
2. ~~公司專屬的 overlay 只在主 checkout~~ **10/24 已處理**：4 條 allow 在 `shared/orchestrator/worker-settings.local.json`，`review-common.local.md` 在 shared。
3. **bus-maintenance 一直沒裝**：spool 重播、每日備份從 10/14 起都沒跑過。
4. **interrupt 投遞在 live 沒套用到 orchestrator**：使用者層的 Stop hooks 沒有 `deliver-interrupt`（worker 的 settings 有）。attribution 的程式已在 release，剩 backfill（§5.2）。
5. ~~`dispatch.sh` 會 `cd` 到 live 的目錄~~ 0.6.1 已修。**`chill-guards` 還是從主 checkout 的 WIP 工作目錄載入**（§5.2）。

> 這一節是 10/23 對 v0.4.0 與切換前的 live 的盤點；10/24 起 live 跑 release（現在 0.7.0），`~/.claude/skills/dispatch` 與 `~/.claude/hooks/*` 都是指進 release 的連結。

依 10/23 的決定，面板的 ClickUp 已經關掉，之後也不搬它的設定。

---

## 3. 框架：兩個固定介面 `Graph` 與 `Stage`

### 3.1 流程

```
新任務
 └─▶ orchestrator（AI 翻譯）：從 STAGE_KINDS 挑 stage、填好註冊項目 ──▶ GraphInput（純資料，沒有邊）
      └─▶ 框架（寫好的程式）
           ├─ wire()      依 consumes／produces／writes 和 stage 類型規則接成圖
           ├─ validate()  不通過就把錯誤清單退回給 orchestrator（最多 2 次）
           ├─ register()  每個 stage 註冊成框架裡的物件
           └─ 排程迴圈     guard → expect_resource() 檢核 → run → verify → next（§4）
```

- **框架只認 `Graph`、`Stage` 這兩個介面**：介面只能透過 PR 修改，worker 的 deny 也擋住框架的路徑。
- **AI 只能寫名稱加參數**：`GraphInput` 只能引用登記庫裡的名稱加上參數，不能帶程式碼或 shell 指令。
- **AI 不畫邊**：所以畫不出不合架構的圖。

### 3.2 介面

標【框架】的欄位和所有方法都由程式計算，AI 不能填。

```python
@dataclass(frozen=True)
class Graph:
    id: str                        # t-YYYYMMDD-xxxxxx@p<N>
    goal: str
    inputs: tuple[Ref, ...]        # 一開始就有的輸入：票、repo、分支、需求文件
    deliverables: tuple[Ref, ...]  # 完成的定義：這些產物都已 verify 通過
    stages: tuple["Stage", ...]
    max_loops: int                 # 整個任務的回頭預算，所有回頭邊共用（預設 2）
    budget: Budget                 # 整個任務的 wall_min、usd
    priority: int
    edges: tuple[Edge, ...]        # 【框架】

    def wire(self) -> "Graph": ...
    def validate(self) -> list[Error]: ...
    def ready_set(self, state) -> list["Stage"]: ...
    def expand(self, stage, transition) -> "Graph": ...  # 走回頭邊時展開新的 attempt
    def done(self, state) -> bool: ...


@dataclass(frozen=True)
class Stage:
    id: str                        # <task>.<key>
    goal: str
    kind: str                      # 必須是 STAGE_KINDS 裡的類型
    consumes: tuple[Ref, ...]      # 要用的輸入
    produces: tuple[Ref, ...]      # 會交出的產物（沿用 --expect）
    writes: tuple[Ref, ...]        # 會寫入的共用狀態：分支、worktree、檔案
    guard: tuple[Pred, ...]        # 進入條件；kind 有預設值，AI 可以再加
    verify: tuple[Pred, ...]       # 離開條件（DoD）
    resources: ResourceDecl        # 可以留空交給估計器
    budget: Budget
    retry: Retry
    risk: str                      # none | danger:<類別>
    soft: tuple[str, ...]          # 額外套用的軟約束 id
    executor: str                  # 【框架】由 kind 決定：worker | orchestrator | wait
    prev: tuple[Edge, ...]         # 【框架】依賴邊
    next: Next                     # 【框架】控制流

    def expect_resource(self, ctx) -> Resources: ...      # 宣告值和歷史 p75 取大的
    def check_guard(self, ctx) -> Verdict: ...            # T/F/U＋依據
    def check_guard_falsifiable(self, ctx) -> Verdict: ...  # guard 自我驗證（§4.2）
    def run(self, ctx) -> Attempt: ...
    def check_verify(self, ctx) -> Verdict: ...
    def decide_next(self, ctx, verdict) -> Transition: ...  # 規則優先，判不了才交給 classify_next
    def record(self, attempt) -> None: ...
```

| 物件 | id | 說明 |
|---|---|---|
| task | `t-YYYYMMDD-xxxxxx` | **用 `(instance, slug)` 去重**：重派同一件事，算同一個任務的新 attempt |
| plan | `<task>@p<N>` | 一定版就不能改；要改結構就產生新版本 |
| stage | `<task>.<key>` | `key` 跨 plan 版本保持不變，同一種 stage 的指標才能累計 |
| attempt | `<stage>#<N>` | 每跑一次加一；**唯一會對到 session id 的 id**，所有紀錄都帶它 |

### 3.3 登記庫

`GraphInput` 只能引用登記庫裡的名稱。要新增任何一項，都走 PR。

| 登記庫 | 內容 | 例子 |
|---|---|---|
| `STAGE_KINDS` | **工作流架構**：允許的 stage 類型；每種類型的 executor、預設 guard/verify/軟約束、要交出的產物種類、允許的 next 轉移、預設 risk、分類器門檻 `theta`。另外收**任務樣板**：一種任務的固定 stage 骨架，orchestrator 先挑樣板，再填細節（Leon 10/24 決定） | 類型：`analyze`、`code`、`test`、`review`、`deliver`、`wait_external`、`deploy`（預設危險）。樣板：`bugfix`（重現 → 修 → 測 → review → PR）、`feature`（spec → 實作 → 測 → review → PR）、`investigation`（只有 analyze，交出報告） |
| `PREDICATES` | 確定性的檢查（**硬**：結果決定能不能往下走） | 既有 8 種（`pr_state`、`blob_equal`、`no_unpushed`、`clean_worktree`、`checks_green`、`file_exists`、`commit_on_remote`、`grep_absent`）；新增 `exit_code`（只能跑登記過的 check）、`json_path`、`no_new_files_outside`、`branch_match`、`writes_declared` |
| `SOFT_RULES` | 軟約束（**軟**：寫進 prompt，違反只記錄） | `one-cmd-per-call`、`verify-premise-first` |
| `ESTIMATORS` | `expect_resource()` 用的估計器 | `history_p75(kind, project)`、`fixed(...)` |
| `AI_FUNCTIONS` | AI 函式：`name`、`output_schema`、`prompt` 三樣 | `plan_task`、`classify_next`、`judge_review`、`extract_failure` |

### 3.4 軟約束也註冊

```python
@dataclass(frozen=True)
class SoftRule:
    id: str
    text: str                      # 放進 prompt 的文字；唯一出處
    applies_to: tuple[str, ...]    # 套用到哪些 kind
    detector: str | None           # 事後判斷有沒有違反（不擋人）
    origin: str                    # 這條規則從哪裡來
    promote_at: float | None       # 違反率超過多少，就提議升級成硬約束
```

- **組 prompt**：worker 的 prompt 由框架組成：`goal`、產物，加上所有適用的軟約束。現在散在 `worker-contract.md`、`SKILL.md`、`review-common.md`、`*.local.md` 的文字都搬進來，同一條規則只有一個出處。
- **量測和升級**：attempt 結束時跑偵測器，結果寫進 `soft_violations`。違反率超過 `promote_at`，panel 就附上違反的例子，提議升級成 predicate 或 hook。
- **沒有偵測器的規則**：可以先登記，panel 會列出「沒辦法量測的規則」。

### 3.5 AI 函式

```python
@dataclass(frozen=True)
class AiFunction:
    name: str
    output_schema: dict            # 回來後驗證；不合格就重問一次，還是不合格就當成 U
    prompt: str
```

- **怎麼跑**：一律用 `claude -p --output-format json`，加上 `--max-budget-usd`（TM §12）。model 用實例設定裡 `models.ai_functions` 的值。orchestrator、worker 也各有一項 `models.orchestrator`、`models.worker`。沒指定時，才退回使用者層級的預設（目前是 sonnet）。
- **需要信心的函式**：在 `output_schema` 裡規定必須有 `confidence` 和 `options`。
- **worker 不是 AI 函式**：它是 `STAGE_KINDS` 指定的 executor，用現在的派工方式（`--bg` session、worktree、deny、Stop hook）。
- **在哪裡可以呼叫**：
  - `run()` 開始前（例如先摘要上游產物）。
  - `decide_next()`。
  - `verify`：只有確定性 predicate 判不了時才能用，信心不夠當成 U，而且每個 stage 至少要有一條確定性的 verify。
- **`guard` 不能呼叫**：進入條件一律是確定性的。
- **紀錄**：每次呼叫都寫進 `ai_calls`，成本加總到所屬的 attempt。

### 3.6 `wire()` 與 `validate()`

**`wire()` 接邊的規則：**
1. **資料依賴 → `prev`**：A `produces` X、B `consumes` X，就接 A → B。跟 Make、Bazel、Dagster 依宣告推出依賴是同一種做法。
2. **寫入衝突 → 順序邊**：兩個 stage 寫同一份共用狀態、又沒有資料依賴，就依清單順序補一條順序邊。
3. **類型規則 → `next`**：依 `STAGE_KINDS` 補上控制流。例如 `test` 失敗回到產出受測分支的 `code`；`review` 依結果分到 `deliver` 或回到 `code`。
4. **硬體資源不接邊**：交給排程器逐 stage 檢核，資源夠的時候才能平行跑。
5. **例外 `after`**：沒有資料流、但要有順序時才寫。同一種 `after` 常出現，就代表 `STAGE_KINDS` 少了一條規則。

`prev` 必須無環。`next` 可以有環，但受 `max_loops` 限制。所以 **plan 是流程圖，執行紀錄是 DAG**：每繞一次迴圈，就展開成一個新的 attempt 節點。

**`validate()` 的 8 條檢核：**
1. schema 正確，`key` 唯一而且合法。
2. 所有名稱都在登記庫裡；`kind` 要求的產物都有出現在 `produces`。
3. 每個 `consumes` 剛好有一個生產者；`prev` 無環；`next` 只用 kind 允許的轉移。
4. 每一條回頭邊都受 `max_loops` 限制。
5. 至少有一條路徑能走到 `deliver`。
6. `expect_resource()` 不超過整機上限。
7. 危險動作都標了 `risk`。
8. 每個 stage 至少有一條確定性的 `verify`。

### 3.7 例子

orchestrator 把「member-server：新增對帳單匯出 API，PR 到 develop」翻譯成下面這份 `GraphInput`。**裡面沒有任何一條邊**：

```yaml
graph:
  goal: "member-server：新增對帳單匯出 API，PR 到 develop"
  inputs: [ticket:CF1079, repo:cts-member-server, branch:develop]
  deliverables: [pr:export-api, ci:export-api]
  max_loops: 2
  budget: {wall_min: 480, usd: 15}
stages:
  - {key: spec,   kind: analyze,       goal: "讀票、寫驗收條件",
     consumes: [ticket:CF1079], produces: [file:docs/spec.md]}
  - {key: impl,   kind: code,          goal: "實作 handler 與 repository",
     consumes: [file:docs/spec.md, branch:develop], produces: [branch:feat/LeonLi/export-api],
     writes: [branch:feat/LeonLi/export-api], resources: {cpu_cores: 2, mem_gb: 4}}
  - {key: test,   kind: test,          goal: "跑單元與整合測試",
     consumes: [branch:feat/LeonLi/export-api], produces: [report:test-export-api],
     verify: [{pred: exit_code, check: make-test}],
     resources: {estimator: history_p75, lock: [go-build-cache]}}
  - {key: review, kind: review,        goal: "對照 spec 審查 diff",
     consumes: [file:docs/spec.md, branch:feat/LeonLi/export-api, report:test-export-api],
     produces: [verdict:review-export-api]}
  - {key: pr,     kind: deliver,       goal: "開 PR 到 develop",
     consumes: [branch:feat/LeonLi/export-api, verdict:review-export-api], produces: [pr:export-api],
     resources: {external: {github_api: 1}}}
  - {key: ci,     kind: wait_external, goal: "等遠端 CI 綠燈",
     consumes: [pr:export-api], produces: [ci:export-api], budget: {wall_min: 90}}
```

框架接出來的圖：

```
prev：spec ─▶ impl ─▶ test ─▶ review ─▶ pr ─▶ ci
      spec ─────────────────▶ review；impl ─▶ review、pr
next：test 失敗 ─▶ impl；review needs_changes ─▶ impl（共用 max_loops=2）
資源：impl、test 的 cpu、mem、lock 不接邊，由排程器在執行時檢核
```

---

## 4. 執行與紀錄

### 4.1 stage 狀態機（延伸 TM §4.2）

```
planned ─▶ waiting_deps ─▶ ready ─▶ waiting_resource ─▶ running ─▶ verifying ─┬▶ passed
                              ▲                                              ├▶ failed ─▶ retry｜回頭展開新 attempt｜blocked
                              └──────────── 租約到期／session 消失 ◀─────────┘
              任何狀態 ──(§4.4 停止條件)──▶ waiting_human ──(decision inbox 回覆)──▶ 依選項走
終態：passed｜skipped（分支沒走到）｜abandoned
```

新增的狀態是 `waiting_resource`，帶 `{resource, since}`。TM 的 `blocked.reason` 也要加上 `resource`。

### 4.2 guard：三種檢查，都在 worker 外面跑

| 檢查 | 何時 | 內容 | 失敗時 |
|---|---|---|---|
| entry guard | 進 running 之前 | 上游產物存在而且新鮮、工作目錄乾淨、分支命名合法 | 不派工；`blocked(precondition)` → 分類器 |
| guard 自我驗證 | 規劃時，以及每次 attempt 開始前 | verify 的每個 predicate 都綁得到參數，而且**現在是 F 或 U**。開始前就是 T，表示這個 guard 驗不到這次的工作。`code`/`test` 類的預設做法：先產生重現測試，只保留在原始碼上會失敗的（Agentless 的做法） | 規劃時退回重畫；執行時 `blocked(vacuous_guard)` |
| exit guard | worker 停下時 | `check_verify()`；另外比對實際的 `git diff` 和宣告的 `writes`，沒宣告的寫入就判失敗（`writes_declared`）。結果綁定 tree hash，tree 變了就標成 STALE | F → 分類器。**會擋住往下走** |

### 4.3 逐 stage 檢核資源

**資源帳本：**

| 資源 | 種類 | 容量 |
|---|---|---|
| `worker_slot` | 可數，兩層 | 全域 `max_active_workers`（live 4），每個實例的 `max_workers` 是子池 |
| `cpu_cores` | 可數 | 核心數扣掉保留給系統的 |
| `mem_gb` | 可數，動態 | 實體記憶體扣掉保留量；hwmon 回報壓力 ≥ 2 時降到 0 |
| `disk_gb` | 可數，動態 | `statvfs` 剩餘量扣掉水位（新增） |
| `lock:<name>` | 獨佔 | 設定檔登記，例如 `simulator`、`go-build-cache` |
| `external:<name>` | 速率型 | 例如 `github_api`、`ci_runner` |

**排程迴圈**：由事件觸發，取代手動 drain。觸發時機和各自掛在哪裡（§5.5 第 5 項選 A：不新增常駐行程）🟡：

| 觸發 | 掛在哪裡 | 最慢多久反應 |
|---|---|---|
| stage 結束 | worker 的 Stop hook | 立刻 |
| 新 plan 寫入 | 寫入 plan 的那次呼叫結束前，順手跑一輪 | 立刻 |
| decision inbox 回覆 | 收回覆的那個處理程式（面板端點）結束前跑一輪 | 立刻 |
| 資源釋放、租約到期 | hwmon 每次取樣（60 秒）順便掃一次租約；watchdog（600 秒）當備援 | 60 秒 |

```
ready = 所有任務中，依賴滿足而且 guard 通過的 stage
       排序：priority（把下游的權重一起算進來）、已等待時間
for s in ready:
    if fits(s.expect_resource(), 帳本 − 已預留):
        reserve(s, lease)；launch(s)
    else:
        標成 waiting_resource(s, 缺哪一項)，接著看下一個   # 不讓排頭堵住後面
        if s 等太久: 先替 s 預留資源，只放行預估在 s 開始前就會跑完的小 stage（backfill）
```

- **預留帶租約**：worker 當掉時，租約到期就自動釋放資源。`reserve` 和 `launch` 在同一個 SQLite transaction 裡寫 `stage.admitted`，用 `UNIQUE(stage, attempt)` 防止重複放行。這也補上跨實例「先檢查、後派工」之間的空窗（TOCTOU）：現在兩個實例可能同時看到有名額、同時派出去。（`/tmp/dispatch-capacity.json` 互相覆蓋的問題已經修了，現在是每次派工各自一份 `dispatch-capacity.$$.json`，`dispatch.sh:86`。）
- **backfill 的時間上限**：用 §4.6 的歷史耗時估計。
- **不佔 worker 的 stage**：review、等 CI 需要的資源是空集合，一律放行。「等 CI 的任務佔掉一個 worker 名額」這個現況會消失。
- **例子**：記憶體壓力 2 級時，A.test（需要 8 GB）進 `waiting_resource`；B.spec、C.review、C.pr 照樣放行；A.review 依賴 A.test，所以跟著等。

### 4.4 停止條件

**危險清單**（封閉、由程式判定，在動作**之前**停）：

| 類別 | 例子 |
|---|---|
| 部署 | 部署到 `deploy.approval_envs` 列的環境（live 是 stg、prod） |
| 不可逆的 git 操作 | merge 到受保護分支、force push、刪遠端分支、`hotfix/**` |
| 刪資料 | `rm -r`、`DROP`、刪 bucket |
| 對外發訊息（要停的） | 別人看得到、會打擾別人或收不回來的：寫 Slack、在別人的 PR 或 issue 留言、寄信、提 review 請求。**可以自動的**另外列出來，不停：自己 PR 的標題和描述、commit message、在自己 PR 裡回覆 review（Leon 10/24 決定要分兩類；兩類各包含哪些，清單是 🟡 提案） |
| 改權限或設定 | `~/.claude/settings*`、hooks、launchd、`orch-instances.json`（`converge.py apply` 的收斂動作例外，照 §5.2 的信心規則） |
| 超出預算 | attempt 或任務的 `usd`、`wall_min` 用完 |

危險判定分兩層：規劃時標 `risk`，執行時用 hook 和 NEXT_ACTION 再攔一次，兩層取較嚴的。worker 那一層直接用 Claude Code 本身的 hooks：`PreToolUse` 攔下動作後，結束這一輪、開決策單（要用目前版本實測）。

**分類器沒信心**：
1. **規則優先**（信心 1.0）：全 T 就往下走；F 而且還有重試額度就 retry；F 而且有回頭邊就回頭。重試依 `fail_reason` 決定次數和間隔；不可重試的類別（例如 `permission_block`）直接走回頭邊。
   - **god-shadow 實驗的教訓**（9/16 的 19 題實測，🟢 `~/lab/god-session/GOD-SHADOW-P0.md:12`）：讓分類器讀自由文字的問句，19 題全部回 escalate，對自動化沒有貢獻；用關鍵字掃描也分不開「可以自動」和「要找人」。所以能結構化的判斷，一律走規則：verify 的 T/F/U、`fail_reason` enum、NEXT_ACTION。分類器只處理規則真的判不了的少數情況。
2. **規則判不了才交給 `classify_next`**：回傳 `{choice, confidence, options[{id, why, evidence}]}`。
   - `confidence ≥ θ` 就自動照 `choice` 走。**θ 按 stage 類型分**（Leon 10/24 決定），寫在 `STAGE_KINDS` 的 `theta`。還沒有校準資料之前，一律先用 0.8 🟡。
   - 低於 θ 就由 decision inbox 開決策單。
3. **用完也算沒信心**：預算用完、回頭次數用完、U 超過 6 小時（TM 的 `T_unknown`）。
4. **校準**：記下模型的選擇和人實際選的，按 stage 類型累計命中率，用來調整 θ。

### 4.5 `stage_runs`：每個 attempt 一筆，存在 bus、可重建

| 欄位 | 說明 |
|---|---|
| `attempt_id`、`stage_id`、`task`、`plan`、`instance`、`kind`、`session_id` | 身分 |
| `ready_at`、`admitted_at`、`started_at`、`stopped_at`、`verified_at`、`ended_at` | 用來算各段耗時 |
| `wait_resource_s` | 依資源分類的等待秒數 |
| `requested` / `peak` | 宣告的資源量和實際峰值（`hwmon_attrib.py`） |
| `tokens_*`、`usd` | worker session 加上 `ai_calls` 的總和；由框架從 transcript 計算，不讓 worker 自己報 |
| `outcome` | `passed｜failed｜abandoned｜lease_expired` |
| `fail_reason` | 封閉 enum：`guard_F:<kind>`、`vacuous_guard`、`precondition`、`api_error`、`session_limit`、`permission_block`、`context_exhausted`、`budget`、`ci_red`、`ci_stale`、`timeout`、`human_abandon`、`unknown`；每個值都標明可不可重試 |
| `guards` | entry 和 exit 每個 predicate 的 T/F/U、依據、tree hash |
| `soft_violations` | `{rule_id: violated｜ok｜unmeasured}` |
| `classifier` | 選擇、信心、選項；有決策單的話記決策 id 和人選了哪個 |
| `ai_calls` | 每次 AI 函式呼叫：函式名稱、輸出是否符合 schema、confidence、tokens、usd、耗時 |
| `loop_index`、`retry_index` | 第幾次回頭、第幾次重試 |

**跟現在紀錄的差異：**
- eval、verify、成本紀錄都改成帶 attempt id。
- 佇列檔改成 bus 裡 `waiting_resource` 的投影。
- 每條結案路徑都寫結案事件。
- 成本跟成功率指標分開存（延續 SCHEMA.md:41 的考量）。

### 4.6 回饋迴圈

- **規劃估計**：按 stage 類型和專案，累計耗時 p50/p90、資源峰值 p75、失敗率、`fail_reason` 分布、平均回頭次數。orchestrator 規劃時拿來填預設值；排程器拿來算 backfill。
- **guard 品質**：「verify 是 T、下游卻很快打回來」的比例，以及 `vacuous_guard` 的次數。
- **分類器**：按 stage 類型的命中率，用來調 θ。
- **軟約束**：違反率，用來提議升級。
- **AI 函式**：成本和 schema 通過率。只有命中率確實不夠時，才考慮換 model 或改 prompt。
- **報表**：`eval/metrics.py` 改成按 stage 類型計算；panel 加一頁「stage 統計」。

---

## 5. 落地

### 5.1 全自動之前要先補成硬約束的

1. worker 不再允許 `python3:*`、`node *`，改成只允許登記過的腳本，或在 sandbox 裡跑（TM §6.4）。
2. 使用者層級的大範圍 allow（`gh api *`、`git -C:*`、`rtk curl *`）不能帶進 worker。做法是 `PROPOSAL-user-allow-cleanup.md`，加上在 worker 模板 deny `gh api * -X *`。
3. push 範圍和「不能 merge」改成 `branch_match` guard，加上用 hook 擋 `gh api …/merge`。
4. orchestrator 也要有 deny 清單：至少擋跨實例寫入和危險類別。
5. 安裝 interrupt 投遞：decision inbox 的回覆要能打斷正在工作的 orchestrator。
6. **auto 權限模式做成開關，預設開**（Leon 10/24 決定：預設接受目前的風險）。
   - 0.6.1 已做：`worker.permission_mode`（預設 `auto`，`dispatch/config.py:69,83-89`）。目前放在 shared 設定，**還不是每個實例各一份**；環境變數 `CHILL_PERMISSION_MODE`／`DISPATCH_PERMISSION_MODE` 仍然**優先於**設定。
   - 1 到 3 項還沒補好時，panel 要顯示一條提醒：「auto 模式開著，`gh api` 還能繞過禁止 merge」，讓這個風險一直看得到。

### 5.2 live 腳本收進系統：`converge.py apply`

| 歸屬 | 項目 | 做法 |
|---|---|---|
| 已經在引擎裡 | K-2、K-2b、wake、next_action、hwgate、token-audit、askguard/ctxguard、phase1a、instance-isolation、orch-mail | 對過一次後，刪掉 `.bak-*`、`.orig`、`*.patch` |
| 要補進 repo | eval 路徑（寫死 `~/lab`：`dispatch.sh:165`、`orch.sh:136,193`、`auto_verify.py:113`、`inbox.py:670`、`bus-maintenance.sh:4`、`worktree_sweep.py:15`）、interrupt 投遞（orchestrator 那側）、**通用的機密檔 guard**（從 content-farm 的 `.env` guard 一般化，各專案在設定列出要保護的檔案）、**按角色設定 model**（`models.orchestrator/worker/ai_functions`） | 一般 PR |
| 設定預設值 | `load_ratio_ceiling 1.2`、`steer.cooldown 60`、`constrain/stop false`、`approval_envs [stg,prod]` | **已處理**（0.6.1）：example 已經跟 `DEFAULTS` 一致，`test_example_matches_defaults.py` 守著 |
| 每個實例的私有設定 | 4 條公司 allow、DDD 規則、`model: sonnet`、projects 登記表、dispatch 的公司值、`orch-instances.json` | 放在 `~/.chill-work/` |
| 安裝／收斂步驟 | P0 已收進 `converge.py apply`：多實例的面板與 watchdog plist、hwmon、release 連結、`~/.claude/hooks` 連結、`skills/dispatch` 連結、chill-guards（PR #26、#27）。**還沒收**：bus-maintenance、PostToolUse、user allow 清理、deny 規則的檢查 | 還沒收的在 §5.1 第 1–3 項時一起做 |
| `tools/` | shell 變數 lint、radar、PR/CI 監看、`wait_any.sh`、merge/rerun 包裝、worktree-sweep | 搬進 repo，路徑改由設定提供 |
| 已處理 | broken_promises 偵測（`dispatch/inbox.py:636-694`）、eval 程式（repo 版比 live 新）、實例 attribution（`instances.attribute()`）都已經在 repo 🟢 10/24；剩下 `~/lab` 路徑（上面）和 live 約 147 個 job 要跑 `instance_backfill.py --apply`。god-shadow：10/24 已卸下 launchd，結論收進 §4.4。content-farm 的 `.env` guard：改成通用機密檔 guard（見上一列）。**注意**：現在這支 guard 會誤擋——10/24 它擋下了一個只是在設計文件裡搜尋「`.env` guard」字樣的 grep，一般化時要一起修 | — |
| 刪除 | 一次性腳本、沒採用的實驗 | 在 NOTEBOOK 留一行紀錄 |

**`release/converge.py apply [--instance X] [--dry-run]`**（Leon 10/24 決定：不叫 `reconcile`，因為 `dispatch/reconcile.py` 已經是看板；接在既有的 `converge.py check` 旁邊）：
- 讀 repo 定義的期望狀態：plist、settings 的 hooks 與 chill-guards plugin、私有設定的必填 key、release 指向哪個版本。deny 規則還不檢查（見上表）。
- **自動跑，信心不到 50% 才問人**（Leon 10/24：「Auto, only ask human if confidence not reach to 50%」，§5.5 第 11 項）：
  - agent 與人都可以直接跑 `apply`，不用每次核可。動手前一律先備份（不變）。
  - 每個動作帶信心值，低於 0.5 的不做，改成「要人決定」列出來（寫明原本要做什麼）。
  - 10/24 的值 🟡（之後用實際失敗率校準）：

    | 動作 | 信心 | 依據 |
    |---|---|---|
    | 換連結（release、hooks、`skills/dispatch`，目標存在才做） | 0.9 | 原子替換、有備份、可重跑 |
    | 沒載入就 bootstrap | 0.9 | 不改檔 |
    | 重寫 plist 並重新載入 | 0.85 | 會重啟服務 |
    | marketplace 改指 `current/mods`、plugin update | 0.8 | 10/24 在拋棄式 HOME 用真的 `claude` CLI 驗過；CLI 行為可能隨版本變 |
    | plugin install／enable | 0.7 | 同上 |
    | 私有值、settings 的 hooks 清單、實體目錄、只有一邊登記的 marketplace、壞掉的 JSON | 0 | 程式不知道正確值，或可能弄丟東西 |
  - 跟 §4.4 的關係：§4.4 管的是 worker／orchestrator 在任務裡的動作；`apply` 是收斂指令，改 launchd、settings 也照上面的信心規則走，不另外停。
- `--dry-run` 列出要做的動作；不帶 `--dry-run` 時只做差異裡的動作，而且每個動作都可以重跑，重跑結果一樣。
- 動手前先備份到 `~/.chill-work/backups/<ts>/`。
- 私有值只檢查有沒有，缺的列出要從 live 哪裡抄（REPORT-cutover-prereqs §3）。
- **升版的方式**：把 release 指向新版本，再跑一次 `apply`。
- 要先修：`chill-guards` 從主 checkout 的 WIP 工作目錄載入（cache 是 0.2.0、repo 是 0.2.1）；改成指向 `~/.chill-work/current/mods` 的邏輯路徑（不能用 `pwd -P`，prune 會刪掉 realpath）。
- 已修：`dispatch.sh` 的 `cd`，0.6.1 已改成 `cd` 到腳本自己所在的目錄（`dispatch.sh:25-26`）🟢。

### 5.3 實作路線：直接接上，或先重構

原則是 **strangler fig**：新框架放在新的 `engine/` 套件，現有模組直接用、包一層，或先重構。

| 模組（0.7.0 的行數） | 角色 | 做法 |
|---|---|---|
| `task.py`（544）＋`event_bus.py`（393） | 存放 Graph、Stage、attempt | **直接用**，加上新的事件和投影 |
| `verify.py`（396）的 `CHECKS` 表 | `PREDICATES` | **包一層** |
| `next_action.py`（816） | 交付類 stage 的 verify、危險判定 | **直接當函式庫用** |
| `instances.py`（565） | 實例子池的設定 | **直接用** |
| `orchestrators.py`（398，0.7.0） | orchestrator 的登記紀錄（§1.2） | **直接用**：派工者的身分、投遞方式、能不能 respawn 都從這裡查 |
| `dispatch.sh`（634）＋`orch.sh`（379） | worker executor | **先重構（R1）**：v1、v2 各有一份 `_admit`、`_compose_prompt`、`_launch`。先寫特性測試鎖住現在的行為，再收斂成一份 Python launcher；bash 只剩一層薄的 CLI |
| `capacity.py`（506） | 資源量測 | **先重構（R2）**：這個檔案混了量測、全域准入、佇列檔、renice 四件事。拆出 `resources.measure()`；准入和佇列交給排程器。用 `test_k2*`、`test_regression` 證明行為不變 |
| `auto_verify.py`（353） | worker 停下的觸發點 | **小改**：只寫 `stage.stopped` 事件，判斷交給框架 |
| `inbox.py`（1291）、`control.py`（233） | 不在關鍵路徑上 | 先不動；`control.py` 之後會被排程器取代 |

### 5.4 分期（每期都有實測的結束條件）

| 期 | 內容 | 結束條件 |
|---|---|---|
| **P0 收斂** | `converge.py apply`；補齊私有設定；所有實例升到同一個 release | `converge.py apply --dry-run` 對每個實例（10/24 是 work、personal、app、desktop 四個）都沒有要做的動作，manual 也算動作；所有面板跑同一個 commit；不再出現範例值 |
| **P0.5 API 效能** | 版本同步之後再做。實測四個面板的 `/api/state`，第一次呼叫都要 23 到 26 秒，第二次走快取不到 0.003 秒。先評估 PR #10 | 冷啟動有前後對照的數字 |
| **P1 id 與紀錄**（影子模式） | task 去重；attempt id 進所有紀錄；每條路徑都寫結案事件；`stage_runs` 先只有一個 stage；成本寫進 bus | 跑 1 週：每個 attempt 都有 usd、outcome、fail_reason；success_rate 跟人工對帳一致 |
| **P1.5 重構** | R1、R2 | 特性測試和既有測試全綠；派工行為跟重構前一樣 |
| **P2 逐 stage 資源** | 資源帳本、租約、排程迴圈、`waiting_resource`、自動 drain、監控磁碟 | 記憶體壓力下，不需要記憶體的 stage 照樣放行；佇列檔消失；用「佇列頭阻塞」當反例寫測試 |
| **P3 框架** | `Graph`/`Stage`、登記庫、`wire()`、`validate()`、軟約束搬進 `SOFT_RULES`、orchestrator 翻譯成 `GraphInput`、guard 三種檢查、§5.1 的硬約束 | 一個真實任務跑完 spec→impl→test→review→pr→ci，中間沒人介入；故意弄壞測試，確認會自動回頭、次數用完會停 |
| **P4 自動化邊界** | 危險兩層判定、`classify_next`、decision inbox 決策單、θ 校準、規劃估計回饋、panel 的 stage 統計頁 | 連續 10 個任務：停下來的次數全部屬於 §1.3 的兩類；分類器命中率有數字可看 |

每一期都可以單獨停在那裡。P1 只寫紀錄，不改變派工行為。

### 5.5 決定紀錄與待決

**已決定（Leon 10/24）：**
1. θ 按 stage 類型分（§3.3、§4.4）。
2. 「對外發訊息」分成要停的和可以自動的兩類（§4.4）。
3. `STAGE_KINDS` 加上任務樣板：`bugfix`、`feature`、`investigation`（§3.3）。
4. auto 權限模式做成開關，預設開（§5.1 第 6 項）。
5. **排程器掛在既有的觸發點上**（下表的 A）：不新增常駐行程（§4.3）。
6. **god-shadow 停掉**，結論收進 §4.4。10/24 已卸下 `com.leon.god-shadow.scan`，plist 保留，要恢復可以重新載入。
7. **`.env` guard 改成通用的機密檔 guard**：chill-work 提供 hook，各專案在設定裡列出要保護的檔案；content-farm 是第一個使用者（§5.2）。
8. **model 由 chill-work 按角色設定**：實例設定裡分別指定 orchestrator、worker、AI 函式的 model。使用者層級的 `model: sonnet` 只當沒指定時的預設（§3.5、§5.2）。

9. **TM 和 phase1 裡另外 13 份未追蹤的文件，一起收進 `docs/`**：包括設計、提案、報告、狀態，以及 worktree-sweep 的 dry-run 和核准紀錄。原檔還留在 phase1 worktree，之後清理那個 worktree 時，這些文件不會跟著消失。
10. **收斂指令叫 `converge.py apply`**，不叫 `chill-work reconcile`（§5.2）。
11. **`converge.py apply` 自動跑，只有信心不到 50% 才問人**（§5.2）。

**待決：** 目前沒有。

**排程器的資源比較**（決定採用 A）（🟢 2026-10-24 量測）：

| 做法 | 常駐記憶體 | 反應時間 | 要多維護的 |
|---|---|---|---|
| A. 掛在既有觸發點：Stop hook（stage 結束）、hwmon 每 60 秒、watchdog 每 600 秒 | **0**：每次觸發才起一個短命的 Python，跑完就結束 | stage 結束後立刻反應；資源釋放後最多等 60 秒 | 無 |
| B. 併進已經常駐的 hwmon 行程 | **0 新增**：hwmon 現在常駐約 10.6 MB | 同 A；hwmon 本來就在讀記憶體壓力 | hwmon 從「只監控」變成「也排程」，責任變大 |
| C. 獨立的 launchd 常駐服務 | 約 10 MB（參考 hwmon 的常駐大小） | 可以即時反應 | 多一個要保持存活的行程 |

**最省資源的是 A**：不新增常駐行程。三種的差距其實很小，大約 10 MB，所以實際的取捨是反應時間和維護成本。

---

## 6. 跟類似專案的比較

> 2026-10-24 由研究 agent 讀一手來源整理，我沒有逐條重讀，整體算 🟡。

### 6.1 任務單位對照

**我們的場景**：
- 任務是一張票到 PR、再到 CI 綠燈，要跑好幾個小時。
- 節點是一次 agent session：跑幾分鐘到幾小時、每次花幾美元、結果不確定、會留下分支和 PR 這些副作用。
- 每個任務的圖都不一樣。
- 一台 Mac、4 個 worker 名額。

| 類別 | 專案 | 它們的節點 | 跟我們比 |
|---|---|---|---|
| LLM 規劃 DAG | LLMCompiler、ReWOO | 一次函式呼叫，幾秒，唯讀 | 小上千倍；邊由 LLM 自己寫。規劃能力現在的模型本身就有 |
| Agent graph | LangGraph、CrewAI、Microsoft Agent Framework | 開發者寫的函式 | 圖是為一個應用寫死的；我們是每個任務一張新圖 |
| Guardrail／權限 | Claude Agent SDK、OpenAI Agents SDK、OpenHands | 一次工具呼叫 | 層級不同，管的是 stage 裡面。我們在 worker 層直接用 Claude Code 的 hooks |
| 型別化 AI 函式 | DSPy、BAML、Pydantic AI | 一次 LLM 呼叫 | 對應 §3.5，我們只留 schema 驗證，其他交給模型 |
| Workflow 引擎 | Temporal、Airflow、Dagster、Prefect、Argo、Step Functions | 寫好的確定性程式 | 節點長度接近，但圖是人寫好、重複執行的，而且假設節點可以安全重跑；需要常駐服務 |
| **批次排程器** | **Slurm** | 批次 job，分鐘到幾天，宣告資源和時間上限 | **資源模型最像** |
| **coding pipeline** | **Agentless**、Kiro、Spec Kit、Devin、OpenHands | issue → patch；功能 → 子任務 | **任務單位最像**，但要嘛沒拆 stage，要嘛由人驅動，沒有排程和資源管理 |
| Build | Bazel、Make | build action，確定性、可以快取 | 只借「依宣告推出依賴」和「沒宣告的寫入算錯」 |

**結論**：我們落在三者的交集：
- coding agent 的任務單位
- 批次排程器的資源模型
- workflow 引擎的執行語意

再加上圖由 AI 依每個任務產生，所以網路上找不到現成的對應。

**我們比較少見的組合**（研究 agent 找過，沒找到已上線的同類做法）：
1. 由 consumes/produces 自動推出 AI 產生的計畫的依賴邊。
2. guard 自我驗證做成通用欄位。
3. 依違規率把軟約束升級成硬約束。
4. 在 agent 這一層逐 stage 做資源准入。
5. 危險清單加上用自己的紀錄校準過的信心門檻。

### 6.2 借了什麼（都是框架那一側，已經寫進正文）

| 借什麼 | 從哪裡 | 在哪一節 |
|---|---|---|
| 重現測試當 guard 自我驗證的預設做法 | Agentless | §4.2 |
| 沒宣告的寫入算錯；驗證結果綁定 tree hash | Bazel sandbox、gstack | §4.2、§4.5 |
| 依 `fail_reason` 決定重試；有不可重試的類別 | Step Functions、Temporal | §4.4、§4.5 |
| 預留帶租約、worker 當掉自動釋放 | Prefect | §4.3 |
| backfill 用歷史耗時；優先序把下游一起算進來；以佇列頭阻塞為反例 | Slurm、Airflow、Argo | §4.3、§5.4 |
| 計畫定版，改結構就產生新版本 | Graph Harness | §3.2 |
| worker 層的危險攔截用 Claude Code hooks | Claude Agent SDK | §4.4 |

**不借的**：
- 規劃 prompt 技巧（LLMCompiler、ReWOO）。
- prompt 最佳化和多樣本投票（DSPy）。
- 型別化 AI 函式的 DSL（BAML）。
- 需要常駐服務的系統本體。
- 由開發者畫邊的做法。

不借的理由：前三項是模型本身就有的能力，後兩項跟單機、AI 產生的圖這兩個前提不合。

### 6.3 主要來源

- Agentless https://arxiv.org/html/2407.01489 ；Graph Harness https://arxiv.org/html/2604.11378v1 ；LLMCompiler https://arxiv.org/html/2312.04511v3
- LangGraph https://docs.langchain.com/oss/python/langgraph/interrupts ；Microsoft Agent Framework https://learn.microsoft.com/en-us/agent-framework/workflows/
- Claude Agent SDK https://code.claude.com/docs/en/agent-sdk/hooks 、https://code.claude.com/docs/en/permission-modes ；OpenAI Agents SDK https://openai.github.io/openai-agents-python/guardrails/ ；OpenHands https://docs.openhands.dev/sdk/guides/security
- Step Functions https://docs.aws.amazon.com/step-functions/latest/dg/concepts-error-handling.html ；Temporal https://docs.temporal.io/encyclopedia/retry-policies ；Prefect https://docs.prefect.io/v3/concepts/global-concurrency-limits ；Airflow https://airflow.apache.org/docs/apache-airflow/stable/administration-and-deployment/pools.html ；Argo https://argo-workflows.readthedocs.io/en/latest/synchronization/ ；Slurm https://slurm.schedmd.com/sched_config.html ；Dagster https://dagster.io/docs/guides/test/asset-checks ；Bazel https://bazel.build/basics/artifact-based-builds
- Kiro https://kiro.dev/docs/specs/ ；Spec Kit https://github.com/github/spec-kit ；gstack https://github.com/garrytan/gstack ；Devin 2.1 https://cognition.com/blog/devin-2-1
