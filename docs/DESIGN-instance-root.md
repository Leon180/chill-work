# DESIGN：實例根目錄＋可攜性（chill-work 換電腦也能繼續用）

> c6332309，2026-10-15。**設計＋決策用，還沒實作**。跟 DESIGN-release-deploy.md 是同一個計畫的兩半：release 是程式碼，這份是狀態。
> 證據等級：🟢 本機實測／🟡 讀了碼或文件／🔴 二手或未證實。外部來源都在 orch-work 的研究信 `fff517f9e7695631`（可攜性研究，2026-10-15），這裡不重複引用。

## 0. 目標（Leon 原話，最上層原則）

1. 「其實就是把 chill-work 設計成可以遷移的，每個 chill-work 換個電腦還是可以繼續用」
2. 「每個 orchestrator 應該在啟動時就會分配出獨立的工作區域，屬於 orchestrator 的記憶和設定和隸屬工作等等會分開」
3. 「屬於 work 的 orchestrator assign 出去的 worker 應該只出現在那個對應的 panel」

可以搬的單位＝**release（程式碼）＋實例根目錄（狀態、記憶、設定）＋私有設定（`~/.config/chill-work`；秘密只存參照）**。

**驗收**：
- 在暫存 HOME 裡 `import` 一個實例，跑自我測試；
- 讀得到原本的決策、報告、任務、memory；
- 派一支 dry-run worker 成功；
- **全程不依賴這台機器的絕對路徑**（§7）。

## 1. 目錄結構（Leon 已確認，2026-10-15 經 orch-work 轉達）

```
~/.chill-work/
  releases/<ver>/                      共用程式碼（DESIGN-release-deploy）
  current, current-<實例>              連結
  shared/<component>/                  機器層的私有設定與產生物（R1）
  instances/<name>/                    ← 一個 orchestrator 實例＝一個資料夾；orchestrator 的 cwd 就是這裡
    instance.toml                      身分：name、schema_version、ports 偏好、配額、active_host
    config/                            要搬：實例設定、projects.toml（只有 remote／branch／capabilities，不存路徑）、
                                       secrets.refs.toml（只有 op://… 或 Keychain service 名）
    data/                              要搬（XDG data 語意）：
      memory/                            Claude auto memory（autoMemoryDirectory 指到這裡）
      decisions.json                     決策收件匣
      orch-mail/                         指標倉（含 states/、reviews/）
      event-bus.sqlite3                  事件匯流（匯出時用 SQLite backup 做快照，不直接複製 live 檔）
      tasks/                             task 投影的快照、spool
      handoffs/                          交接文件、worker 的交接摘要
      registry                           orchestrator 登記檔
      wip-bundles/                       推不上去的 WIP（git bundle）
    state/                             不搬（XDG state 語意）：
      jobs/ → 指向 ~/.claude/jobs 的子集合（見 §3.3）、queue/、intent.json、closed.json、verify/、
      locks/、logs/、panel/（tracking 狀態與鎖、panel.pid）、wake/（叫醒佇列）
  machine.toml                         不搬：projects_root、這台機器的路徑、Claude／gh 帳號對應
```

- worktree 留在各專案 repo（`.claude/worktrees/`），**不搬**。歸屬看 owner 記錄（c014db2），不看它放在哪裡。
- 面板素材（`worlds/`、`default-pick.json`）是機器層共用的，放 `~/.chill-work/shared/panel/`，各實例只引用。今天 `~/.cat-cafe-panel` 有 361 MB，大多是素材，不該每個實例各複製一份。

## 2. 單一入口：`CHILL_INSTANCE`

**現況 🟢**：路徑由十幾個環境變數決定，各元件各讀一套：`ORCH_MAIL_DIR`、`EVENT_BUS_DB`、`PANEL_DECISIONS_PATH`、`PANEL_ORCH_REGISTRY`、`PANEL_USER_DIR`、`PANEL_TRACKING_DIR` 等等。
- 8790 的 plist 要手動補，才不會把 personal 的信寫進 work 的倉（隔離稽核 #2）；
- `instances.py` 有三份（稽核 #6）。

**目標**：
- 每個元件只讀一個 `CHILL_INSTANCE`（或 `CHILL_INSTANCE_ROOT`），所有路徑都由 `instances.py` 從實例根推出來；
- 舊的環境變數只當相容層的覆寫（測試用）；
- `instances.py` 只有一份，在 release 裡；live 的 `~/.claude/skills/dispatch` 連結到 current。

| 元件 | 怎麼知道自己是哪個實例 |
|---|---|
| orchestrator session | cwd＝實例根；`instances.current()` 先看 cwd，再看 `CLAUDE_JOB_DIR` 登記 |
| worker／subagent | owner 記錄（父 session 的實例，可以繼承；已實作） |
| 面板 | plist 只設 `CHILL_INSTANCE`，其他由它推出來 |
| hooks、hwmon、orch_mail、task.py | 呼叫者 session 的 owner（已實作：attribute／resolve_instance） |
| launchd watchdog | plist 的 `CHILL_INSTANCE` |

## 3. 四件要分開的事

### 3.1 記憶（memory）

**現況 🟢**：memory 由 cwd 決定。
- work 的 orchestrator cwd 是 `~/orchestrator`，memory 在 `~/.claude/projects/-Users-lileon-orchestrator/memory/`（81 檔，384 KB）；
- personal 的 cwd 是 `~/project`，memory 在 `-Users-lileon-project/memory/`（6 檔，24 KB）。

**文件 🟡**（研究信）：auto memory 是綁在機器上的（machine-local），路徑由 cwd 編碼而來；`autoMemoryDirectory` 可以在任何 settings 層級改位置。

**設計**：
- 每個實例的 orchestrator 用 `--settings` 帶 `autoMemoryDirectory=<實例根>/data/memory`。
- **不搬** `~/.claude/projects/<編碼路徑>`：搬到別台機器 HOME 不同，編碼名就不同，等於失憶。
- 不用 `CLAUDE_CONFIG_DIR`：每個實例要各登入一次 Keychain，plugins 和 settings 也要各自維護一份，代價太高。

**遷移，memory 絕不能丟**：
1. 複製（不是移動）`-Users-lileon-orchestrator/memory` → `instances/work/data/memory`，`-Users-lileon-project/memory` → `instances/personal/data/memory`；
2. 用 sha256 比對兩邊一致；
3. 下一次 orchestrator 啟動時才帶 `autoMemoryDirectory`；
4. 舊目錄保留至少 30 天，唯讀；
5. 驗證：新 orchestrator 的 `/memory` 列出的檔案數跟舊的一樣。

**worker 的 memory**：worker 的 cwd 是專案 worktree，memory 屬於那個專案 repo（同一個 repo 的 worktree 共用），**不是實例的**。不動。

### 3.2 設定

- 實例設定：`instance.toml`、`config/`。
- 機器設定：`machine.toml`、`~/.config/chill-work/`（j1–j9 草稿已經在這裡）。
- 秘密只存參照，執行時才讀進 env。
- projects 登記表拆成兩份（研究 §3.3）：「事實」（remote、branch）放 `projects.toml`，要搬；機器路徑放 `machine.toml`，不搬。

### 3.3 隸屬的工作（owner）

- owner `{instance, orchestrator, parent}` 已經實作（c014db2）：派工時寫進 job 目錄、意向書、`task.created`，子 session 繼承。
- **jobs 目錄**：`~/.claude/jobs/<id>/` 是 Claude Code 自己管的（`claude --bg` 寫進去），**位置不能改**（🟡 文件把 `jobs/` 列為不能刪的 state）。
  - 實例只「擁有」它（靠 owner 記錄），不搬它；
  - 面板、容量、結案盤點都用 owner 篩。
- **意向書、佇列、已結案帳本**：今天是共用的 `~/.claude/dispatch-*`。搬到 `instances/<name>/state/`，一個實例一份。
  - 讀的時候：先讀自己那份；遷移期也讀舊的共用檔，**用 owner 篩**。
- **容量（稽核 #3）**：
  - 全機上限保留；
  - 每個實例各有 `max_workers` 配額，兩邊今天都是 null，要填；
  - 「等人回覆」改成**每個實例各算一份**。今天 personal 等 Leon 回覆，會擋住 work 派工；
  - `/tmp/dispatch-capacity.json` 改成放在 `state/` 底下。

### 3.4 機器層共用（刻意不分）

- hwmon 與它的告警：告警依 owner 路由到各實例，已實作（b3fb4dd）；
- launchd 本身、Claude Code 安裝、repo 本身；
- release（每個實例經由 `current-<實例>` 跑同一份或 canary 那份）；
- 面板素材。

## 4. 匯出與匯入

**`chill-work export <實例>`**：
1. 停止派工（實例 state 寫一個 `export.lock`）。
2. WIP 收斂：
   - 每個屬於這個實例、有未 commit 改動的 worktree → commit 到 `wip/<實例>/<task>`；
   - push 得上去就 push，push 不上去就打成 `git bundle` 放進 `data/wip-bundles/`。
3. 匯流與決策做一致性快照（SQLite `backup()`）。
4. 寫 manifest：
   - schema_version、release 名稱與 sha；
   - 檔案清單與雜湊；
   - WIP 清單；
   - **沒帶走的東西**（cache、log、worktree、transcript）；
   - 手動清單。
5. tar `instance.toml`、`config/`、`data/` 加 manifest。**先掃描確認沒有明文秘密**，有就拒絕匯出。

**`chill-work import <tar> [--name]`**：
1. 驗證 manifest。
2. 確認對應的 release 已安裝，沒有就 build 或下載。
3. 建立 `instances/<name>/`，解開 data。
4. 改寫資料裡的路徑（§5）。
5. 依 `projects.toml` 加上新機器的 `machine.toml` 重新 clone，接回 WIP（bundle 用 `git fetch`）。
6. 產生 settings、hooks、plist、mods。**plist 只寫檔、不自動載入**，照現有原則。
7. 跑自我測試。
8. 印出**手動清單**：
   - Claude 登入；
   - `gh auth` 兩個帳號；
   - ssh key 與 `known_hosts`；
   - kubectl context；
   - `op` 登入；
   - MCP／connector OAuth；
   - 信任目錄；
   - launchd 載入；
   - 面板 token 會重新產生。

**同一時間只有一台在跑**：`instance.toml` 的 `active_host` 加 lease，避免雙開。先只支援單向搬遷，同步之後再說（研究 §3.6 的取捨）。

## 5. 資料裡的路徑

| 資料 | 今天 | 改成 |
|---|---|---|
| 決策的 context-link | `~/.claude/orch-mail/<id>.md`（絕對或 `~` 開頭） | `mail:<id>`。面板已經認得 `[mail <id>]` 與 `orch-mail/<id>.md` 兩種寫法；匯入時改寫 |
| 指標倉 meta 的 `uri` | `file:///Users/lileon/...` | 讀的時候不依賴它（已經用 id 定位，🟢 `orch_mail.mail_path`）；匯入時改寫 |
| intent 的 `expect`（預期產物路徑） | 絕對路徑 | 只在派工驗證時用；結案的不搬，進行中的匯入時改寫 |
| worktree 路徑（owner、intent） | 絕對路徑 | 存「repo key＋worktree 名稱」，路徑用 `machine.toml` 組出來 |
| transcript | 不搬 | worker 交接改用 `data/handoffs/` 的摘要 |

規則：**新寫的資料不再存絕對路徑**；舊資料在匯入時改寫，並列出改了哪些。

## 6. 遷移：今天的散落位置 → 實例根（每一步都可以 dry-run、apply、rollback）

🟢 2026-10-15 唯讀量測：

| 今天 | work | personal | 去向 |
|---|---|---|---|
| orchestrator cwd | `~/orchestrator` | `~/project` | `instances/<n>/`（下一次換班時生效，不搬正在跑的） |
| memory | `-Users-lileon-orchestrator/memory`（384 KB） | `-Users-lileon-project/memory`（24 KB） | `data/memory`（§3.1，複製加驗證） |
| 登記檔 | `~/.claude/dispatch-orchestrators` | `…-personal` | `data/registry` |
| 決策 | `~/.claude/panel-decisions.json`（140 KB） | `…-personal.json`（24 KB） | `data/decisions.json` |
| 指標倉 | `~/.claude/orch-mail`（2.4 MB） | `orch-mail-personal`（676 KB） | `data/orch-mail` |
| 匯流 | `event-bus.sqlite3`（128 KB） | `event-bus-personal.sqlite3`（56 KB） | `data/event-bus.sqlite3` |
| 面板使用者目錄 | `~/.cat-cafe-panel`（361 MB，多是素材） | `~/.cat-cafe-panel-personal`（24 KB） | `state/panel/`；素材 → `shared/panel/` |
| 意向書／已結案／佇列／verify | `~/.claude/dispatch-*`（共用） | 同左 | `state/`，依 owner 拆分 |
| jobs | `~/.claude/jobs`（27 GB，混在一起） | 同左 | 不搬；依 owner 歸屬 |

**作法**：`chill-work migrate --to-instance-root [--apply | --rollback LOG]`
- **dry-run**：列出每一個來源、目的地、大小、sha256，以及要改寫的設定（plist、instances.json）。
- **apply**：
  - 每個實例一步一步做；
  - **先複製**，比對雜湊，**再**把舊路徑換成指向新位置的 symlink，舊程式讀舊路徑也能讀到；
  - 寫 log。
  - 決策、匯流在面板停止時做（決策檔有自己的鎖，匯流用 SQLite backup）。
- **rollback**：依 log 把 symlink 換回原本的檔案。原本的檔案在 apply 時改名成 `.pre-instance-root` 保留，30 天後才清。
- 順序：personal 先做（量小，當 canary），再做 work。跟 release 的切換綁在一起：新版程式碼才認得實例根。

## 7. 不准寫死（可攜性的硬規則）

- 程式碼與樣板不准出現 `/Users/<任何人>`。
  - 今天：`scrub_scan.py`，加上 F1／F2 的測試（validator 用執行期的 `$HOME`）。
  - 加一條測試：樣板與預設值裡出現的路徑只能是 `{home}`、`~`、`$HOME`、實例根推出來的路徑。
- 實例名、port、帳號都從 `instance.toml` 或 `machine.toml` 讀。
- 演練（§8）就是這一條的驗收：換一個 HOME，只要有任何地方寫死，演練就會失敗。

## 8. 演練（每季一次，也當成迴歸測試進 CI）

1. `HOME=$(mktemp -d)`，`CHILL_HOME=$HOME/.chill-work`；
2. 對這台機器的 work 做 `export`（唯讀快照），再 `import` 進暫存 HOME；
3. 跑自我測試；
4. 面板（另一個 port）讀得到：
   - 原本的決策、報告、任務；
   - memory 檔案數；
5. 用假的 claude stub 派一支 dry-run worker；
6. 驗證 owner 寫進暫存 HOME，不是真的 HOME；
7. 驗證沒有任何一個檔案的內容帶著舊的 HOME 路徑，除了「已改寫清單」裡的。

## 9. 隔離稽核（orch-work，2026-10-15）的缺口要在哪裡處理

| # | 缺口 | 處理 | 狀態 |
|---|---|---|---|
| 1 | 8790 直接跑主 checkout | release：8790 跑 `current-personal` | 設計完成（DESIGN-release-deploy），工具已實作（7f2726a） |
| 2 | plist 沒有 mail／bus | 面板從實例推出路徑（043ec8b，phase1 上已有）；之後只設 `CHILL_INSTANCE` | 跟 release 切換一起生效 |
| 3 | 「等人回覆」是全機一份；配額是 null | §3.3：每個實例各算一份、填配額 | **下一個實作**（歸屬修正的範圍） |
| 4 | 沒標記的 session | owner＋證據推論＋補寫（c014db2） | 完成，等 Leon 套用與 `--apply` |
| 5 | askguard／panel_decisions CLI 只認 work | 改用 `instances.current()`／owner | **下一個實作** |
| 6 | 三份 instances.py | 一份，在 release 裡 | release-1 |
| 7 | `~/orchestrator` 的隔離核心沒進 git | Leon commit；之後 `~/orchestrator` → `current/orchestrator` | Leon |
| 8 | work 追蹤只有 8799 在跑，8787 和 8799 重複輪詢；`/tmp/dispatch-capacity.json` 共用；帳本沒有實例欄 | tracking 交給 launchd 管理的那個面板；capacity 檔移到 `state/`；意向書已經有 instance 與 owner（c014db2） | 部分完成 |

## 10. 要 Leon 決定

1. **實例根位置**：`~/.chill-work/instances/<name>/` 加 `config/`、`data/`、`state/`？（建議：是，跟你確認的版本一致）
2. **memory**：用 `autoMemoryDirectory` 指到 `data/memory`、複製加驗證、舊的保留 30 天？還是要每個實例各一個 `CLAUDE_CONFIG_DIR`？（建議：前者，後者每個實例都要重新登入）
3. **orchestrator 的 cwd 改成實例根**：下一次換班時才換？（建議：是，不中斷正在跑的那支）
4. **遷移順序**：personal 先、work 後，跟 release 切換綁在一起？（建議：是）
5. **配額**：work 和 personal 的 `max_workers` 各多少？「等人回覆」上限也分開？（建議：分開；數字由你定，例如 work 3／personal 1，全機上限 4）
6. **匯出／匯入**：先只支援單向搬遷，同一時間只有一台在跑？（建議：是）
7. **演練頻率**：每季一次，加上 CI 每次跑暫存 HOME 的冒煙測試？（建議：是）

## 11. 實作順序（Leon 確認後）

1. 稽核 #3、#5（不依賴實例根，現在就能做）。
2. `instances.py`：實例根推路徑，加上 `CHILL_INSTANCE`；舊環境變數改成覆寫。
3. `migrate` 工具，dry-run、apply、rollback，在假 HOME 裡完整測試。
4. `export`、`import` 加演練測試。
5. 跟 release-1 一起裝到 live：personal 先。
