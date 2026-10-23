# DESIGN：release 式部署（chill-work → live）

> c6332309，2026-10-15。**只有研究與設計，沒有實作、沒碰 live**。Leon 確認 §9 後才動手。
> 證據等級：🟢 本機實測、可重跑／🟡 讀了程式碼或文件、沒實跑／🔴 二手或未證實。研究底稿：job tmp `research-release.md`（盤點、來源、引文）。
> 跟 docs/CUTOVER-PLAN.md（main 1a20e98）的關係：CUTOVER-PLAN 的 B3 是「把 live 路徑 symlink 到 chill **checkout**」。本設計把 symlink 目標換成**不可變的 release**，其餘分階段順序（B0–B6）沿用。

## 0. TL;DR

**最上層目標（Leon，2026-10-15）**：「把 chill-work 設計成可以遷移的，每個 chill-work 換個電腦還是可以繼續用」。
這份管程式碼（release），狀態那一半（實例根目錄、記憶、匯出入、演練）在 **DESIGN-instance-root.md**。

- **為什麼要做**：live 現在直接跑在會動的 git checkout 上。🟢 2026-10-15 11:40：
  - 8790（personal，launchd）跑的是**主 checkout** `~/project/chill-work/panel/panel.py`，主 checkout 停在 `main`；
  - chill-guards plugin 的 marketplace 也指向主 checkout 的 `mods/`；
  - 所以主 checkout 一 `git checkout`／`pull`，下次重啟或下個 session 就換了 live 的程式碼，沒有任何閘門。
  - 8787（work）還在 `~/cat-cafe-panel`；8799 試跑跑的是**我的 worktree**（phase1）。
- **怎麼做**：
  - `~/.chill-work/releases/<semver>+<sha12>/`：從乾淨 commit `git archive` 出來，`chmod -R a-w`，帶 MANIFEST；
  - `~/.chill-work/current` 用 symlink 指過去，live 路徑（`~/.claude/skills/dispatch`、`~/.claude/hooks/*`、`~/orchestrator`、兩個面板 plist、marketplace）都經由 `current`；
  - 切換是一次 `rename(2)`（🟢 實測 `ln -s … tmp && mv -fh tmp current`）；
  - 切完跑自我測試，失敗自動切回。
- **設定與資料永遠不進 release**：放 `~/.chill-work/shared/`，加上原本就在 `~/.claude` 的狀態。§3 有清單。
- **實例**：一份共用 release，`current-<實例>` 只拿來 canary（先 personal、再 work）。理由在 §5。
- **面板偵測新版**：只提示、一鍵切換。**控制平面（dispatch／orchestrator／hooks／mods）的變更絕不默默切**；只動 UI 的可以自動。§7。
- **第一個 release**：從 main（F1–F7 已在上面）加上 feat/phase1-sync 合進去之後的 commit 建；用「零非預期差異」比對證明它等於 live。§8。
- **要先改的程式碼**（§4）：
  - config／worker-settings 不能寫進 release 目錄；
  - ctxguard 會把 realpath 燒進設定；
  - term_pty 子程序版本錯開；
  - worker deny 要加 `~/.chill-work/**`。

## 1. 現況（🟢 2026-10-15 讀取，未改動）

| 元件 | 跑在哪 | 怎麼起 | 問題 |
|---|---|---|---|
| 面板 work 8787 | `~/cat-cafe-panel/panel.py`（另一個 repo） | launchd `com.leon.cat-panel.work`（pid 13643，11:23 起） | 跟 chill 分家 |
| 面板 personal 8790 | **主 checkout** `chill-work/panel/panel.py` | launchd `com.leon.cat-panel.personal`（pid 37104） | 主 checkout 換分支＝換 live |
| 面板試跑 8799 | `chill-work/.claude/worktrees/phase1/panel/panel.py` | orch-work 手動起（pid 51456） | worktree 會被清 |
| dispatch | `~/.claude/skills/dispatch`：獨立 git checkout（b67f3a8，11 M，約 50 個未追蹤） | 每次派工 exec | live 漂移 |
| orchestrator v2 | `~/orchestrator`：獨立 checkout（f10b8e9，8 M，約 20 個未追蹤），`state/hwmon` 在裡面 | hwmon launchd（KeepAlive）＋watchdog（每 600 秒） | 程式碼跟狀態混在一起 |
| hooks | `~/.claude/hooks/*.sh`：symlink 指到 `skills/dispatch/hooks/`；`.py` hooks 用絕對路徑 | settings.json | — |
| chill-guards | marketplace `directory`＝主 checkout `mods/`；installed 紀錄指 cache `0.2.0`，原始碼是 `0.2.1` | Claude Code | **實際載入哪份 🔴 未證實**（用 `/plugin` 看） |

chill-work 的 `main`（1a20e98）已經有 F1–F7。feat/phase1-sync 有 5 個 commit **還沒進 main**（0355457…5fdd5f9：實例隔離與 A-1）。🟢 `git rev-list --left-right`：main 領先 10、phase1 領先 5。

## 2. 目錄結構

```
~/.chill-work/
  releases/
    0.3.0+1a20e98c4f2b/        # 不可變：git archive 的 dispatch/ orchestrator/ panel/ hooks/ mods/ skills/
      BUILD.json               # {version, sha, built_at, built_from, dirty:false, kind:{control,ui}}
      MANIFEST.sha256          # 每個檔一行；切換前驗證
  current            -> releases/X     # 共用：hooks、skills、orchestrator、marketplace 都經由它
  current-work       -> releases/X     # 面板 work（canary 期間可以跟 current 不同，見 §5）
  current-personal   -> releases/Y
  shared/
    config/dispatch.config.json        # 原本 skills/dispatch/config.json
    config/orchestrator.config.json    # 原本 ~/orchestrator/config.json
    config/hwmon-config.local.json     # 本機覆寫（repo 內 hwmon-config.json 只放預設值）
    rendered/{dispatch,orchestrator}/worker-settings.json   # 由 release＋config 渲染，不在 release 裡
  state/hwmon/                          # 從 ~/orchestrator/state/hwmon 搬來
  revisions.log                         # 每次切換、回退一行 JSON（Capistrano revisions.log 的作法）
  legacy/{dispatch,orchestrator}/       # 第一次切換時把舊 checkout 整個移進來（含 .git，保留歷史）
```

- **版本名稱**：`<semver>+<sha12>`。semver 只是給人看的；身分是 sha。同一 sha 重建必須位元組一致（git archive 是決定性的；🟡 時間戳記用 `--mtime` 固定）。
- **不可變**：建完 `chmod -R a-w`，MANIFEST 寫在最後。切換前驗 MANIFEST，有任何不符就拒絕切換。
- **保留**：最近 **5** 份（Capistrano `keep_releases` 預設 5 🟡 capistranorb.com），**current、所有 current-*、上一份一律不刪**。刪除先 dry-run，比照 worktree sweep 的作法。

## 3. 永遠不進 release 的東西（清單）

**設定**（`shared/config`，第一次從 live 原樣複製）：
- dispatch `config.json`，要**加 `state.prefix: "commeet"`**：repo 預設前綴是 `chill`，不加的話狀態會靜悄悄分叉到 `~/.claude/chill-*`，🟡 讀碼；live 目前只有 8790 的 plist 設了 `CHILL_STATE_PREFIX`；
- orchestrator `config.json`（23 KB）、`hwmon-config.json` 的本機覆寫；
- `~/.claude/orch-instances.json`、`settings.json`、`settings.local.json`、各 `.claude/settings.local.json`。

**秘密**：`~/.claude/.clickup_token`、`~/.cat-cafe-panel/clickup-token`。

**狀態與資料**（都留在原位，不搬）：

| 類別 | 檔案 |
|---|---|
| 派工 | `dispatch-intent.json`、`-closed.json`、`dispatch-queue/`、`dispatch-verify/`、`dispatch-active`、`dispatch-tasks.on`、`dispatch-orchestrators*` |
| 郵件與匯流 | `orch-mail*/`、`orchestrator-spawn-requests/`、`event-bus*.sqlite3`、`task-spool.jsonl` |
| 看板 | `commeet-board-*.jsonl`、`commeet-pool.json` |
| 決策與筆記 | `panel-decisions*.json`、`panel-notes.json` |
| session | `jobs/`、`sessions/`、`logs/`、`plans/` |
| 面板使用者目錄 | `~/.cat-cafe-panel*/`（tracking、worlds、default-pick） |
| 備份 | `~/lab/backups/` |

**要搬的只有一個**：`~/orchestrator/state/hwmon` → `~/.chill-work/state/hwmon`（`HWMON_STATE` 環境變數；chill-guards 的狀態列讀 `~/orchestrator/state/hwmon/state.json`，也要一起改或留相容 symlink）。

**`~/orchestrator/prompts/*.md`**：68 份裡有 67 份是單張票的 prompt，算資料，移到 `shared/prompts`；`review-common.md` 是程式碼的一部分。

**產生物**：`worker-settings.json`、`__pycache__`。用 `PYTHONDONTWRITEBYTECODE=1`，或建置時先編好，因為唯讀目錄寫不了 pyc，雖然不會壞，🟡。

## 4. 實作前要先改的程式碼（都在 chill repo）

| # | 問題 | 位置 | 改法 |
|---|---|---|---|
| R1 | config 讀寫都在 `__file__` 旁邊 → 在 release 裡讀不到 config、寫 worker-settings 會失敗（唯讀） | dispatch/config.py、orchestrator/config.py（`dirname(abspath(__file__))`） | `CHILL_CONFIG_DIR`（預設 `~/.chill-work/shared/config`，找不到再退回 `__file__` 旁＝現行行為）；worker-settings 渲染到 `shared/rendered/`；dispatch.sh／orch.sh 讀渲染後的路徑 |
| R2 | ctxguard／install.sh 用 `realpath` → 把 `releases/<ver>` 燒進 settings.json，切換後指到舊版 | orchestrator/ctxguard.py `HERE` | 印 hook 指令時用**連結路徑**（`~/.chill-work/current/...`）；加測試：輸出裡不准出現 `releases/` |
| R3 | 面板終端機子程序 re-exec `abspath(__file__)` → 切換後新開的終端跑新碼、面板本體跑舊碼 | panel/term_pty.py | 面板啟動時記下 `realpath(release)`，子程序用那個路徑；切換一律重啟面板（§6） |
| R4 | 常駐程序晚 import 會拿到新 release 的模組（同一程序新舊混跑） | hwmon、panel | plist 的 `ProgramArguments` 用 `current` 路徑，但程式第一行把 `sys.path` 釘到 `realpath`（🟡 Python import 快取語意 docs.python.org/3/library/importlib） |
| R5 | worker 能寫 `~/.chill-work/**`（deny 只擋 `~/.claude/skills/**`、`hooks/**`） | worker-settings 兩份樣板 | 加 `Write/Edit({home}/.chill-work/**)` deny＋release 唯讀。**Claude Code 比對 deny 規則時會不會解析 symlink：🔴 未證實**，所以兩層都要 |
| R6 | 面板沒有版本資訊 | panel.py | `GET /api/version` → `{release, sha, kind, started_at}`（§7） |
| R7 | `orch_instance.py` 用 `abspath` 產生 plist | orchestrator/orch_instance.py | 一律經由 `current` 路徑產生（F5 已改成 realpath 找面板目錄，要再對一次） |

每一項都要先寫測試（TDD），R1／R2／R5 是阻斷項。

## 5. 每個實例一份 release？——建議：共用一份，per-instance 只用來 canary

- **選項 A：完全共用**（只有 `current`）。最簡單，但 work 跟 personal 同時換，沒有 canary。
- **選項 B：每個實例各自的 release 樹**。看起來隔離，但做不到：
  - hooks、skills、`~/orchestrator`、chill-guards 都是**整台機器一份**；
  - `~/.claude/settings.json` 只有一份，兩個實例的 worker 都吃同一份 hook。
  - 真正能分開的只有面板程序。
- **選項 C（建議）**：`current` 給共用元件；`current-work`／`current-personal` 給面板。
  - 平常三個指向同一份；
  - 部署順序是：`current-personal` →（自我測試＋觀察）→ `current` ＋ `current-work` 一起。
  - 規則：**`current` 永遠等於 `current-work`**，因為 work 的 worker 吃的是共用 hooks，面板和 hooks 版本不能錯開。
  - 只動 UI 的 release 可以單獨推 personal 面板試。
- 實例差異今天已經全是環境變數加 `orch-instances.json`：`ORCH_INSTANCE`、`PANEL_PORT`、`bus_path`、`mail_dir`、`decisions_path`。所以 release 本身不需要分實例，🟢 對照 0355457、043ec8b。

## 6. 切換、自我測試、回退

**指令**：`chill-release`（新檔，放在 release 的 `bin/`；本身也跟著版本走）。

```
chill-release build <commit>            # git archive → releases/<ver>，唯讀，MANIFEST；拒絕 dirty／不在 main 上的 commit
chill-release diff  <ver> [--against live|current]   # 零非預期差異比對（§8）
chill-release switch <ver> --target personal|work|all [--dry-run]
chill-release rollback [--target …]     # 切回 revisions.log 的上一筆
chill-release prune [--keep 5] [--apply]
chill-release status                    # 各 current-* 指向、各常駐程序實際跑的 release
```

**switch 的步驟**（每一步都寫 revisions.log）：
1. 驗證 MANIFEST，並確認 `BUILD.json.sha` 在 main 上。
2. 前置檢查：
   - `orch.sh --inbox` 沒有卡在半途的派工；
   - 沒有正在跑的 `dispatch.sh`（看鎖檔）。
   - 正在跑的 worker **不用停**：hook 每次都是新 exec，下一次就讀到新碼。
3. 原子交換：`ln -s releases/<ver> .current.tmp.<pid> && mv -fh .current.tmp.<pid> current`。
   - 🟢 本機實測：連結被換掉，沒有被搬進舊目錄。
   - `ln -sfh` 是先 unlink 再建，中間有一段時間連結不存在，**不用它**（🟡 macOS `man ln`）。
4. 重啟常駐程序：`launchctl kickstart -k gui/$UID/<label>`，對象是該 target 的面板和 hwmon（只在 `current` 換時）。watchdog 不用重啟，下一個週期會重讀腳本（🟡 `man launchctl`）。
5. 自我測試，全部有逾時：

   | # | 檢查 | 過關條件 |
   |---|---|---|
   | T1 | 匯入與狀態前綴 | `python3 -c 'import config, instances'` 在 release 的 dispatch／orchestrator 下 exit 0；`state_path('board-events.jsonl')` 等於 `~/.claude/commeet-board-events.jsonl`（抓前綴分叉） |
   | T2 | hooks | 經由連結路徑跑 `block-cd.test.sh`、`block-dangerous-git.test.sh`、`deliver-inbox.test.sh`；每支 `.py` hook 餵範例 JSON，exit 0 |
   | T3 | 派工器 | `dispatch.sh --help`、`orch.sh --doctor` exit 0；渲染出來的 worker-settings 是合法 JSON、deny 含 `.chill-work/**`、hook 路徑不含 `releases/` |
   | T4 | 匯流與郵件 | 每個實例：`event_bus.py stats`、`orch_mail.py list` exit 0 |
   | T5 | 面板 | 20 秒內 `GET /api/version` 回新 sha；`GET /` 是 200 |
   | T6 | hwmon | `launchctl print` 看到新 pid；一個週期內 `state.json` mtime 有前進 |
   | T7 | plugin | 只能人看：`/plugin` 的版本＝release（沒有 CLI 可以從腳本查，🔴） |

6. 任一項失敗就**自動回退**：把連結換回 revisions.log 的上一筆，再 kickstart 一次，再跑一次自我測試，然後：
   - 通知 orchestrator（orch-mail＋`--wake`；走 DESIGN-worker-task-model §5.7 的 interrupt 規則）；
   - 印出失敗項的原始輸出；
   - 新 release 標成 `bad`，拒絕再切，除非帶 `--force-retry`。
7. 回退後自我測試也失敗：**停下來、什麼都不再動**，印出手動回退指令（把連結指回 `legacy/` 舊 checkout）讓 Leon 處理。

**誰可以跑 switch**：
- Leon；
- 或 orchestrator 經 Leon 逐次同意（決策收件匣一題一個 release）。
- worker 一律不行：R5 deny 擋寫入；`chill-release switch` 加進 worker 的 Bash deny。

## 7. 面板的新版偵測與一鍵切換

- **偵測**：面板每 5 分鐘（加上啟動時）讀：
  - `~/.chill-work/releases/` 裡比自己新的 release；
  - 或 main 的 tip 比 current 新、可以 build。
- **顯示**：A-1 一列「新版 0.3.1+abcd 可用」，展開是：
  - 變更摘要：`git log --oneline` 加上按元件分組的檔案清單；
  - `kind`；
  - 要重啟哪些程序。
- **kind 分類**：建置時由檔案路徑決定，不靠人寫。
  - `ui`：只動 `panel/static/**`、`panel/*.html`，或只被面板 import、不影響 API 契約的模組（清單寫在 `release-kinds.json`，有測試守）；
  - `control`：其他一律算，包括 dispatch／orchestrator／hooks／mods／skills、worker-settings 樣板、面板的 API 與寫入路徑。
- **行為**：
  - `ui`：
    - 只有在設定 `auto_ui: true`（預設**關**）時，才自動切**該實例的面板**；
    - 切完照樣跑 T5；
    - A-1 留一列「已自動更新到 X（回退）」。
  - `control`：
    - **只提示、不自動**；
    - 按鈕是「切換」：
      - 先跑 `diff` 和 dry-run，把結果顯示出來；
      - 第二次確認才真的切；
    - 一律要 Leon 本人在面板上按。
- **端點**：

  | 端點 | 用途 | 防護 |
  |---|---|---|
  | `GET /api/version` | 目前這個面板跑的 release | 唯讀 |
  | `GET /api/releases` | 可用的 release 與摘要 | 唯讀 |
  | `POST /api/releases/switch` | body `{release, target, confirm_token}`；`confirm_token` 由 dry-run 回傳、5 分鐘內有效、只能用一次 | `X-Panel-Token`、`Origin`、same-site（🟢 panel.py:1195、:1430 已有）；每分鐘 1 次 |

  - 面板本身**不直接換連結**：它在背景起 `chill-release switch`（argv 陣列，不經 shell），把輸出串流回頁面。
  - 切到自己這個面板時，面板會被 kickstart。頁面靠既有的 stale-tab token 自動換新（e9cd873）再接回，顯示自我測試結果。

## 8. 遷移：第一個 release＝live 現狀

**前提**：
1. feat/phase1-sync 的 5 個 commit 進 main（Leon review），之後 main 全部測試綠。
2. live 漂移已經收斂進 repo：
   - REPORT-phase1-drift.md 和 CUTOVER-PLAN §1 的 (a)／(c) 類是 0，🟢 CUTOVER-PLAN 寫的；
   - **但** live 10-14 以後還有改（`dispatch.sh`、`deliver-inbox.sh`、`worker-contract.md`、`token_audit.py`），建之前要再比一次；
   - Leon 已經套了 instance-isolation，slug-followup 和 a1-strict 還沒套，所以 live 有些部分比 main 還舊、有些比 main 還新。

**步驟**（全部有 `--dry-run`，指令可以直接貼）：
1. `chill-release build <main sha>` → `releases/0.3.0+<sha>`。
2. 零非預期差異：
   - (i) release 跟 `git archive <sha>` 位元組一致（MANIFEST）；
   - (ii) release 跟 live 做**正規化 diff**：
     - 先套 scrub 對照表（`/Users/me`、`{home}` → `/Users/lileon`、假票號、`state_path()` → `commeet-*`）；
     - 剩下每一段都要出現在 `release-1-expected-diff.txt`，由 Leon 逐段審過；
     - 清單外有任何一段 → 不切；
   - (iii) 行為等價：
     - 兩邊各渲染 worker-settings.json 再 diff，只准多出 `.chill-work` deny 和已知的 F 系列修正；
     - 兩邊 config 解析結果 dump 出來 diff；
     - 兩邊測試都跑；
   - (iv) 兩邊獨有的檔案只能是垃圾（`.bak`、`.orig`）或清單上的新增。
3. 建 `shared/`：
   - 從 live 原樣複製兩份 `config.json`，加 `state.prefix: commeet`；
   - hwmon 覆寫；
   - prompts。
4. 切換順序（每一步自我測試、每一步都可以單獨回退）：
   1. hooks symlink 改指 `current/hooks/*`；settings.json 不用改。
   2. `mv ~/.claude/skills/dispatch ~/.chill-work/legacy/dispatch && ln -s ~/.chill-work/current/dispatch ~/.claude/skills/dispatch`。
   3. 停 hwmon，**這是唯一的停機點**，約 1 分鐘：hwmon 停掉時硬體閘門 fail-closed、派工會被拒。然後：
      - 搬 `state/hwmon`；
      - `~/orchestrator` → legacy；
      - `ln -s ~/.chill-work/current/orchestrator ~/orchestrator`；
      - 用新路徑 bootstrap hwmon。
   4. personal 面板（8790）plist 改成 `~/.chill-work/current-personal/panel/panel.py`：備份 plist → bootout → bootstrap。8790 會斷線幾秒。
   5. work 面板（8787）plist 從 `~/cat-cafe-panel` 改到 `current-work`。**8787 什麼時候重啟要 Leon 給時間和 PID**，照之前的約定。8799 試跑同時停掉。
   6. marketplace 重新加，指向 `~/.chill-work/current/mods`，再 `/reload-plugins`、`/plugin` 確認版本。
      - 🔴 marketplace 路徑本身是 symlink 的時候，它記錄的是連結路徑還是解析後的路徑，沒有證實。
      - 如果記的是解析後的路徑，每次切換都要重新加，`chill-release switch` 就要把這步列成手動提示。
5. 回退到 release 之前的狀態：
   - 每一步的反向操作就是把 `legacy/` 移回原路徑、還原 plist 備份；
   - `legacy/` 至少保留 2 週。

**8787／8790 cutover 的指令稿**放在 `live-patches/release-1/INSTALL.md`，**實作階段才寫**，因為它依賴 R1–R7 的實際路徑。

## 9. 要 Leon 決定

1. **方向**：照 §2 的 `~/.chill-work/releases` 加 `current` 做嗎？（建議：做。今天主 checkout 等於 live，是實際風險，§0。）
2. **實例**：選項 C（共用加面板 canary）？（建議：C。）
3. **保留份數**：5 份？（建議：5。）
4. **UI 自動更新**：預設關，你要開再開？（建議：關。）
5. **誰能切換**：只有你在面板上按，或 CLI；orchestrator 要逐次經決策收件匣同意？（建議：是。）
6. **第一個 release 的基準**：等 feat/phase1-sync 進 main 之後的 main tip？（建議：是，否則實例隔離的程式碼不在 release 裡。）
7. **cat-cafe-panel**：work 面板切到 chill 之後，`~/cat-cafe-panel` 改成唯讀歸檔？（建議：是，CUTOVER-PLAN B6 也這樣寫。）

## 10. 實作排程（Leon 確認後）

1. R1、R2、R5 加測試（阻斷項）。
2. R3、R4、R6、R7。
3. `chill-release` build／diff／switch／rollback／prune／status 加測試，在暫存的假 HOME 裡完整演練切換和回退，**不碰 live**。
4. 面板 `/api/version`、`/api/releases`、切換 UI，跑瀏覽器測試。
5. 寫 `live-patches/release-1/INSTALL.md`，在 live 上跑 `build` 和 `diff --against live`（唯讀），產生 `release-1-expected-diff.txt` 給你審。
6. 你審過之後，照 §8 第 4 步由你動手，或明確授權由我執行。

估計：1–3 約 1 個 worker 工作天，4–5 約半天 🟡。

## 附錄：來源（研究 agent 親自開過、我抽查了 🟢 的部分）

- POSIX rename()：pubs.opengroup.org/onlinepubs/9799919799/functions/rename.html，原文：「a directory entry named new shall remain visible … throughout the renaming operation」。
- macOS `man ln`：`-f` 是先 unlink（所以不是原子的）。`man mv -h`：不跟隨 symlink 目標。🟢 我在 job tmp 實測過 `mv -fh` 交換連結。
- Capistrano 的 structure 與 configuration：`current`、`shared`、`keep_releases` 預設 5、`revisions.log`。
- docs.python.org/3/library/importlib：`sys.modules` 快取；`reload` 之後舊物件還留著。
- `man launchd.plist`、`man launchctl`：`kickstart -k`；改 plist 要先 bootout 再 bootstrap。
- code.claude.com/docs/en/skills：skill 目錄可以是指向別處的 symlink。
- code.claude.com/docs/en/plugins/loading：本機目錄 marketplace 的相對路徑 plugin「loads in place」。跟觀察到的 cache 副本矛盾，🔴，要用 `/plugin` 確認。
- 🟢 本機：`lsof` 和 `ps` 看三個面板程序；`git rev-list` 看 main 和 phase1 的差距；panel.py:1195、:1430 的 Origin 與 token 檢查。
