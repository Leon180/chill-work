# orchestrator v2

由上而下的編排層控制平面。與 **v1**（`~/.claude/skills/dispatch/`）**並存**，不取代它。

規格來源：`TOPDOWN-ORCHESTRATOR.md` 的 ①②③⑤⑥（2026-09-08 的唯讀設計研究）。

## 為什麼 home 在 `~/orchestrator`

**控制平面的 home 不該是任何專案的祖先目錄。** 它與 `~/example` 平行，不包含它。
形狀取自這台機器上已經在跑的另一套控制平面（`~/HarnessAgents/hive`，
它自己是一個 git repo，`harnessHome` 與工作 repo 平行）。

專案靠**登記**（`config.json` 的 `projects`）進來，不靠**目錄包含**。

## 三分鐘上手

```sh
bash ~/orchestrator/orch.sh --doctor            # 我是誰、借了 v1 什麼、共用了什麼
bash ~/orchestrator/orch.sh --projects          # 登記表：每個專案的 base / slug / CI
bash ~/orchestrator/orch.sh --projects --scan   # 漂移偵測（只印不寫）
bash ~/orchestrator/orch.sh --inbox             # 唯讀，與 v1 輸出應完全相同
bash ~/orchestrator/orch.sh --control           # 控制迴路 dry-run
bash ~/orchestrator/orch.sh --active            # 誰在當班
python3 ~/orchestrator/test_v2.py               # 56 個檢查（含偵測器射程對照組）
```

## v2 相對 v1 的四個改動

| # | 改動 | 研究對應 |
|---|---|---|
| 1 | `projects` 登記表取代單數 `repo`；`repo.*` 保留為 `projects[default]` 的別名 | §②、§⑤階段 1 |
| 2 | `branch_rules.py` 去單例化——**修掉一個真 bug** | §⑤階段 2 |
| 3 | `projects --scan` 當漂移偵測器，**只印不寫** | §②、§⑥7 |
| 4 | controller/actuator：`steer`（+ spawn-requests，預設 OFF） | §⑤階段 4、§④ |

加上一個研究沒寫、並存才需要的東西：**ACTIVE 當班標記**（見下）。

### 改動 2 的具體代價（這是 v2 最實際的價值）

v1 的 `base_for("fix")` 對**所有** repo 一律回 `origin/main`。實測 `origin/HEAD`：

| 專案 | 實際 default branch | v1 會回 |
|---|---|---|
| example-portal-api | `dev` | ~~origin/main~~ ❌ |
| example-fork | `example` | ~~origin/main~~ ❌ |
| example-tool | `master` | ~~origin/main~~ ❌ |

7 個登記專案裡 3 個會拿到錯的 base，而且**不報錯**——`dispatch.sh --repo` 覆寫的是
shell 變數，覆寫不到 `branch_rules.py` 的 module-level `REPO`。

## ACTIVE 當班標記

`~/.claude/dispatch-active`，內容 `v1` 或 `v2`。**檔案不存在 = v1 當班。**

- 不當班 → v2 **拒絕派工**，印出誰在當班與怎麼切換。
- **唯讀指令不受限制**（`--inbox` / `--handoff` / `--report` / `--verify` /
  `--projects` / `--status` / `--doctor`）——兩邊都能看，那正是要比較的東西。
- 切換是一個指令：`orch.sh --active v2`

⚠️ **這道閘門是單邊的。** v1 不讀這個檔（v1 是服役中的控制平面，v2 從不寫入它），
所以 `ACTIVE=v2` 時 v1 仍然派得動。它保護的是 v1 的當班權，不是 v2 的。

## 隔離到哪裡為止

| | 誰擁有 | 隔離了嗎 |
|---|---|---|
| 20 支 py/sh、`config.json`、`worker-settings.json` | 我們 | ✅ v2 有自己的 |
| `~/.claude/jobs/`、`~/.claude/sessions/`、`claude agents` | **runtime** | ❌ 不可能，兩邊看到同一個 fleet |
| `dispatch-intent.json` / `-closed.json` / `dispatch-queue/` | 我們 | ⚠️ **刻意共用** |

意向書共用的理由：分家的話兩邊的 `--inbox` 都會看到對方派的 session 卻沒有 `why`
——那是資訊倒退，不是隔離。

> **「隔離環境」= 隔離程式碼與設定，不是隔離 fleet。**

## 借用而非複製

v2 只 fork 它真的要改的東西（`config` / `projects` / `branch_rules` / `active` /
`control` / `spawn_requests` / `orch.sh`）。其餘（`inbox.py` 50KB、`capacity.py`、
`verify.py`、`board.py`…）**以 `sys.path` 借用 v1 的檔案，唯讀，永不修改**。

理由：整包複製的話 v1 vs v2 的輸出 diff **恆等於零**，證明不了任何事。
借用之後 diff 隔離的變因剛好是 v2 真正改動的那一層。

代價：v1 改了 v2 會跟著變，而且沒有 v2 這邊的 commit 記錄它。
所以 `--doctor` 印出每個模組實際解析到哪個檔案的絕對路徑——**共用必須是看得見的**。

## memory namespace 是空的

`~/orchestrator` 是獨立 git repo，memory key 是 `-Users-<you>-orchestrator`，
今天不存在。example-repo 的 138 則**不會**跟過來。

**那是預期行為，不是缺陷。** 這一輪刻意沒動任何 `memory/`。
細節與理由在 `HANDOFF-static.md` 第零節。

## 硬規則

- **從不寫入 `~/.claude/skills/dispatch/`。** v1 正在服役。
- **從不動任何 `~/.claude/projects/*/memory/`。**
- `--add-dir` 拒絕 `~`、`~/.claude`、以及 `~/orchestrator` 自己。

## askguard：對話提問沒附決策 id 就擋（Stop hook）

`askguard.py` 讓「要 Leon 決定的事先 `panel_decisions.py add`、拿到 id 才在回覆裡引用」
（memory `decisions-in-orchestrator-window`）在回合結束時被檢查，而不是靠記得。

- **只對現任 orchestrator**（`~/.claude/dispatch-orchestrators` 最後一支非註解行）生效；worker 連 transcript 都不讀。
- 取本回合最後一則 assistant 文字，剝掉程式碼、行內 code、引用行、表格列、引號內文字後比對 `RULES`
  （中英提問句型，可用 `ASKGUARD_RULES` 指向 JSON 換掉）。命中但本回合沒有出現
  `panel_decisions.py list` 裡存在的 12 碼 id → 回 `{"decision":"block"}` 要求先 add。
- 面板路徑預設是本檔 **realpath** 的 sibling `../panel/panel_decisions.py`（`ASKGUARD_PANEL_DIR` 可改）；
  `~/orchestrator` 是指向 chill-work 的 symlink 時也解得到。
- **fail-open**：stdin／transcript／登記檔讀不到、面板 list 失敗或逾時（5s）、`stop_hook_active` 續跑 →
  放行並寫 `~/.claude/logs/askguard.log`。它是提醒，不是安全邊界。
- 測試：`python3 -m unittest discover -s orchestrator -p test_askguard.py`（全離線）。
- 安裝（**principal-only**）：`./install.sh` 渲染 `orchestrator/askguard.hook.json`（指令＝本機 realpath，gitignore），
  把它當成一個元素加進 `~/.claude/settings.json` 的 `hooks.Stop` 陣列。移除＝刪掉那一段。

## ctxguard：orchestrator context 水位（Stop hook）

取代 chill-guards mod 的 watermark（mod 只對熱載入它的 session 生效）。對**每個實例**（`orch-instances.json`，
讀不到就只看 work）登記檔最後一支 orchestrator 生效：

- 水位＝transcript 最後一則 assistant usage（input＋cache）÷ window（`CTXGUARD_WINDOW`；opus-5／fable-5 預設 1M）。
- 50／60%：`systemMessage` 提醒各一次。≥70%：每 5 點一段，每段 `decision: block` 一次，要求寫交接文件
  （work：`~/orchestrator-HANDOVER-YYYY-MM-DD.md`；其他實例：`~/orchestrator-HANDOVER-<實例>-YYYY-MM-DD.md`）。
  交接文件 2 小時內更新過 → 只提醒。掉回 50% 以下記號歸零；`stop_hook_active` 放行；讀取失敗 fail-open。
- 記號：`~/.claude/logs/ctxguard-state.json`；log：`~/.claude/logs/ctxguard.log`。
- 測試：`python3 -m unittest discover -s orchestrator -p test_ctxguard.py`。安裝同 askguard（`ctxguard.hook.json`）。
