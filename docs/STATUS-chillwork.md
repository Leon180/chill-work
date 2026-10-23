# STATUS — 為何 live work 面板還不是 chill-work（2026-10-14 實查）

**TL;DR**
1. 原因不是技術卡關，是**決策 C 刻意延後**：MULTI-ORCH-DESIGN §10 寫「之後併進 chill-work，這次不改」；cutover 列為「Leon 另跑」，至今沒執行。🟢
2. 同步其實已做了一大半：chill-work 本機分支 `feat/phase1-sync`（`4e317e3`，2026-10-07，12 commits）已把 live 截至 10-07 13:00 的引擎改進搬進來，45/45 suites 綠（該分支自報）。但它**沒 push、沒併進 `p1-panel`**（origin 只有 `062410b`，10-01）。🟢
3. 10-07 之後 live 真正的新程式只有兩件：**dispatch.sh `--wake` 改派**（10-13，未 commit，約 +95 行）與 **orchestrator askguard**（10-12，已 commit 且已裝成 Stop hook）。panel main 自 10-05 起沒動。🟢
4. 另有 4 條 live 分支**連 live 自己都還沒併**（idlestop、eventflow、review-poll、panel feat/filers）——它們不算 drift，是「兩邊都還沒有」。🟢
5. 建議順序：補兩件 drift 進 phase1-sync → Leon review 合併/push → 建私有層 → 在**沒有 worker 的窗口**做 symlink 方案 A 切換 → 重產 personal plist、手動重起 8787 → 驗收；回滾＝把 symlink 換回 `*.live-*`。

---

## 1. 現況：live 跑的是什麼

| 元件 | live 位置 | 行程／launchd | 版本 |
|---|---|---|---|
| work 面板 8787/8788 | `~/cat-cafe-panel/panel.py` | PID 99925，**非 launchd**，10-05 13:37 起 | panel main `564931a`（10-05 merge multi-orch） |
| personal 面板 8790/8791 | 同上 | PID 68116，`com.leon.cat-panel.personal`，10-05 13:28 起 | 同上 |
| 派工引擎 | `~/.claude/skills/dispatch/` | （被呼叫） | 巢狀 git，main ahead 2／behind 3，**9 個已追蹤檔未 commit、大量未追蹤** |
| orchestrator CLI／watchdog | `~/orchestrator/` | `com.leon.orch-watchdog[.personal]`（StartInterval 600） | main `f10b8e9`（ahead origin 7），另有 5 檔未 commit |
| hwmon | `~/orchestrator/hwmon.py run` | PID 42415，`com.leon.hwmon`，10-05 19:04 起 | 隨 orchestrator main |
| hooks | `~/.claude/hooks/*` → symlink 到 `skills/dispatch/hooks/` | — | — |
| askguard | `~/.claude/settings.json:3569` 寫死 `python3 /Users/lileon/orchestrator/askguard.py` | Stop hook | 10-12 |

chill-work：`/Users/lileon/project/chill-work`，主 checkout 在 `p1-panel`＝`origin/p1-panel`＝`062410b`（10-01）；worktree `.claude/worktrees/phase1` 在 `feat/phase1-sync`＝`4e317e3`，乾淨、無遠端分支。🟢

## 2. 為什麼還不是 chill-work

- 🟢 `MULTI-ORCH-DESIGN.md §10`（`~/orchestrator/.claude/worktrees/multiorch/`）：「之後併進 chill-work（決策 C，這次不改）」；§10.5「Phase 1 開工時，先把這套併進去，再刪掉 `~/.claude/skills/dispatch` 與 `~/orchestrator` 的對應碼。不要在兩邊同時維護實例邏輯。」
- 🟢 `docs/PHASE1-SYNC.md §5`（phase1 worktree）：cutover 是「Leon 另跑；本次未執行」，前提是「沒有 worker 在跑、面板與 watchdog 可短暫停」——這個窗口一直沒有出現（面板從 10-05 連續跑到現在）。
- 🟢 結果：live 三處繼續長，phase1-sync 從 10-07 起又開始落後（見 §3）。

## 3. 分岔量化

### 3a. 10-01 → 10-07（已由 phase1-sync 吸收）

`git log --since=2026-10-01`：
- panel：`4431453`、`225679b`（10-03，multi-orch 實例過濾、default pick）、merge `564931a`（10-05）。
- orchestrator：hwmon 三個 commit（10-05）＋`349113b` snapshot＋未 commit 的 multi-orch 改動。
- dispatch：無 commit，全部是未 commit／未追蹤（instances、capacity 硬體閘門、wake_stuck、verify repo…）。

PHASE1-SYNC §1 逐項列了搬了什麼，§2 列了刻意不搬的（公司專屬→私有層、live 權宜之計）。

### 3b. 10-07 13:00 之後（**尚未**進 chill-work）

用 `find <dir> -type f -newermt "2026-10-07 13:00" -not -path "*/.git/*"`（排除 worktrees／graft／state）與 `git log --since=2026-10-07 --all`：

| live | 變更 | 性質 | 要不要搬 |
|---|---|---|---|
| `skills/dispatch/dispatch.sh`（mtime 10-13 17:46，未 commit） | `--wake` 分岔時：停 resume 複本 → 在原 worktree 用 `_launch` 同一套旗標（`--settings`、acceptEdits、原 `--add-dir`）改派；新增 `_wake_origin`／`_wake_has_settings`／`_wake_stop_fork`／`_wake_takeover_prompt`／`_wake_relaunch`，`_launch` 支援 `LAUNCH_CWD`；resume 改在原 worktree 跑 | 引擎改進 | **要**（本 session 就是它產生的接手 worker） |
| `skills/dispatch/worker-settings.json` | 渲染產物（10-14） | 本機產物 | 不搬 |
| orchestrator main `f10b8e9`（10-12） | `askguard.py`（270 行）＋`test_askguard.py`＋`install-askguard.patch`＋README；已裝進 `~/.claude/settings.json` | 引擎改進（但 hook 路徑寫死） | **要**，並處理 settings.json 的寫死路徑 |
| `~/lab/orch-tools` | 只有 state／log／pyc 與 `successor-prompt-2026-10-08.md` | 執行產物 | 不搬 |
| panel main | 無變更 | — | — |

`diff -rq`（live vs phase1，排除 .git／bak／graft／state／prompts／backups）其餘差異：dispatch 36 檔 differ、orchestrator 16、panel 25——依 PHASE1-SYNC §2 屬 P2 scrub 替換（`/Users/me`、`example-repo`）、私有層拆分、或 chill-work 較新（sibling 預設、封閉測試）。上表 dispatch.sh 的 diff 已逐行看過，除 scrub 替換外**只有** `--wake` 那一塊和 `--panel` 預設路徑（chill-work 改成 `$SKILL_DIR/../panel`，是刻意的）。🟢 其餘 differ 檔沒有逐行重看，信 PHASE1-SYNC 的歸類 🟡。

### 3c. 兩邊都還沒有的（live 未合併分支）

| repo | 分支 | 日期 | 備註 |
|---|---|---|---|
| orchestrator | `feat/idlestop` `ff0ec80` | 10-07 | 附 watchdog／respawn／panel 三份 patch，未套 |
| orchestrator | `feat/eventflow` `e1e220e` | — | PHASE1-SYNC §4「完成後再同步」 |
| orchestrator | `worktree-review-poll` `8640ba7` | — | 已 push |
| panel | `feat/filers` `c74afab` | 10-12 | decisions filer 登記檔＋RELAY 文案，ADR-0022 |

建議：之後這些**直接在 chill-work 落地**，不要再先進 live（否則每輪 cutover 都要重新盤點）。

## 4. 切換步驟（以 PHASE1-SYNC §5 為底，補 10-07 後的差異）

1. **補 drift**（可由本 session 在 chill-work worktree 做，不碰 live）：把 dispatch.sh `--wake` 改派、askguard 搬進 `feat/phase1-sync`（或其上的新分支），補對應測試（`test_askguard.py` 已有；`--wake` 改派目前 live 沒測試）。
2. **Leon review → 併進 chill-work 主分支並 push**（push 需 Leon 核可）。cutover 指向主 checkout，不指向 agent worktree。
3. **存 live 快照**：`~/orchestrator`、`~/.claude/skills/dispatch`、`~/lab/orch-tools/eval` 各自 commit 到 `snapshot/pre-cutover` 或整包 tar（dispatch 大多未追蹤，tar 較穩）。
4. **建私有層**（PHASE1-SYNC §3）：`state.prefix` 設成既有前綴、`worker-settings.local.json`、`worker-contract.local.md`、`review-common.local.md`、各 skill yaml。
5. **等窗口**：`orch.sh --inbox` 清空或全部 `--close`；兩個 orchestrator 實例都不在派工中。
6. **切換（方案 A）**：`~/.claude/skills/dispatch`、`~/orchestrator` 改名為 `*.live-YYYYMMDD`，換成指向 chill-work `dispatch/`、`orchestrator/` 的 symlink；私有檔（config.json、prompts/、HANDOFF*、state/hwmon、backups/）搬進去。`~/.claude/hooks/*` 經由 `skills/dispatch/hooks/` 自動跟著換；`settings.json` 的 askguard 路徑在 A 方案下不變。
7. **面板**：
   - personal：`orchestrator/orch-instance new personal … --force` 重產 plist（`ProgramArguments`／`WorkingDirectory` 改指 chill-work `panel/`），`launchctl bootout`＋`bootstrap`。
   - work 8787：非 launchd，從 chill-work `panel/` 以相同環境變數手動重起（**建議順便做成 launchd**，否則下次重開機又是手動）。
   - watchdog／hwmon plist：A 方案路徑不變，重載即可。
8. **驗收**：chill-work 全套測試、`orch.sh --doctor`、`python3 dispatch/capacity.py`（看 `hw`／`instance`）、兩個面板 `/api/state`、dry-run 派一支看標記與 verify。
9. **回滾**：移 symlink、`*.live-*` 移回、重載原 plist、用原指令重起 8787。

## 5. 風險

| 風險 | 後果 | 緩解 |
|---|---|---|
| launchd plist 寫死 `~/cat-cafe-panel/panel.py`、`~/orchestrator/*.sh` | personal 面板仍跑舊碼 | 方案 A 保留 `~/orchestrator` 路徑；panel plist 必須重產 |
| `~/.claude/settings.json` askguard 寫死 `~/orchestrator/askguard.py` | 方案 B（不用 symlink）時 hook 找不到檔 → fail-open（askguard 設計如此），等於靜默失效 | 方案 A 下無事；B 要一起改 |
| 8787 不是 launchd 起的 | 重起時環境變數要自己帶齊（PANEL_ORCH_INSTANCE 等）；漏帶＝不分實例 | 先從 `ps eww 99925` 抓環境再停（本次未查，🔴） |
| `state.prefix` 沒設 | 看板事件／成本／佇列歷史從零開始 | 私有層第一項 |
| 硬體閘門 fail-closed | `hwmon.py` 路徑錯 → **所有派工被拒** | A 方案 sibling 路徑對得上；`HWMON_PY` 可覆寫 |
| `worker-settings.local.json` 格式錯 | 渲染錯被導到 /dev/null，沿用舊 settings | 切完檢查 `worker-settings.json` 是否含疊加的 allow |
| 正在跑的 worker／面板 | 中途換引擎，`--wake`／verify 行為不一致 | 只在窗口切；**本 session 未停任何東西** |
| `~/lab/orch-tools/eval/events.py` 仍寫死 | 事件寫到 lab 那份，兩份分岔 | 等「安裝路徑可設定（CHILL_HOME）」 |
| live 未合併分支（§3c）在 cutover 後才合 | 又產生新 drift | 改在 chill-work 落地 |
| cat-cafe-panel main ahead origin 175、dispatch 大量未追蹤 | 歷史只存在本機 | cutover 前 tar；`*.live-*` 別刪 |

## 6. 建議順序（一句話）

先把 `--wake`、askguard 補進 phase1-sync（低風險、只動 chill-work）→ Leon review/push → 私有層 → 挑一個沒有 worker 的時段一次切兩個面板 → 之後新功能只進 chill-work。

## 7. 本次方法與限制

- 只讀 live；沒有停止、重啟、修改任何 live 面板／watchdog／worker 或 live 檔案。
- 寫檔只有本檔與 `CLAIMS.jsonl`，放在 chill-work phase1 worktree 根目錄（未追蹤、未 commit）。接手時先誤寫一份到 cts-member-server worktree `chillwork`（gitignored，內容相同），orchestrator 更正後才搬過來。
- 前一支 session `fb4e0af4` 在 `find … -exec ls` 卡權限提示、零產出；本檔由接手 session `d6646c64` 寫成。
- 2026-10-14 優化 session 複查（只讀）：PID 99925／68116 仍在；orchestrator 自 10-12 只有 `f10b8e9`、panel 只有未合併的 `c74afab`；dispatch 最新 mtime 仍是 dispatch.sh 10-13 17:46（另 worker-settings.json 10-14 渲染產物）——§3b 結論不變。🟢
- 🔴 未驗：8787 行程的環境變數；phase1-sync 現在跑測試是否仍綠（只引用其 10-07 自報）；dispatch／orchestrator／panel 除 dispatch.sh 以外 differ 檔的逐行歸類。
