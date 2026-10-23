# REPORT — 把 `--wake` 改派與 askguard 補進 `feat/phase1-sync`（2026-10-14）

session `c6332309`（接手 `0b0e45c5`）。worktree `/Users/lileon/project/chill-work/.claude/worktrees/phase1`，
分支 `feat/phase1-sync`，**沒有 push**。

## Commits

| SHA | 內容 |
|---|---|
| `afb79d6` | feat(dispatch): `--wake` 分岔時改派 + F1–F7 測試 + 4 個新突變 |
| `b8d12fa` | feat(orchestrator): askguard（路徑改成相對）+ install.sh 渲染 hook + CI |

## 1. `--wake` 🟢

- `dispatch/dispatch.sh`：`git apply --directory=dispatch ~/dispatch-wake-settings.patch`，4 個 hunk 都套上（只有行號位移 2–3）。
  唯一手改：註解裡的 `cts-member-server` 換成 `<repo>`（公司識別碼不進 chill-work）。
- `dispatch/test_wake_stuck.py`：`~/dispatch-wake-settings-test.patch` 套不上（chill-work 的 deny 路徑已 scrub 成 `/Users/me`）。
  `jobs/82221177/tmp/test_wake_fork.py` 跟「已套 patch 的 live 測試」逐行比對後只差那 3 行路徑，所以直接拿它來用，再把那 3 行 scrub 回去。
  `SKILL_HERE`／`NEW_DISPATCH` 這兩個 env 掛鉤保留：沒設時就讀檔案旁邊的 `dispatch.sh`，也就是 chill-work 那份。
- 結果：**30/30 案例、18/18 突變被抓到**（新增的 F1–F7、4 個突變都在裡面）。

## 2. askguard 🟢

來源是 `~/orchestrator` `f10b8e9` 的 `askguard.py` 和 `test_askguard.py`；README 那段也搬了，搬進 `orchestrator/README.md`。

寫死的路徑怎麼處理：

| live 寫法 | chill-work |
|---|---|
| `~/cat-cafe-panel/panel_decisions.py`（面板指令） | 改成本檔 **realpath** 旁邊的 `../panel/panel_decisions.py`，`ASKGUARD_PANEL_DIR` 可以覆寫 |
| block 訊息寫死 `~/cat-cafe-panel/...` | 改成上一列解析出來的路徑 |
| `settings.json` 寫死 `python3 /Users/lileon/orchestrator/askguard.py` | 新增 `askguard.py --print-hook`，用本檔 realpath 印出 `hooks.Stop` 要加的那一段；`install.sh` 把它渲染到 `orchestrator/askguard.hook.json`（gitignore），**不碰 `~/.claude`** |

**為什麼用 realpath 而不是 abspath**：cutover 方案 A 會把 `~/orchestrator` 換成指向 chill-work 的 symlink。
abspath 解出來是 `~/panel`，那個目錄不存在，面板 list 就會失敗；askguard 失敗時是 fail-open，所以會**靜默失效**。
新增 `PathTest` 5 個案例來守這件事。突變驗證：把 realpath 改回 abspath，symlink 那個案例**確實會失敗**（實跑過，跑完已改回）。

測試結果：**31/31**（原本 26 個 + 新增 5 個）。CI 的 orchestrator 步驟也加上了 `test_askguard.py`。

`.registry`（`~/.claude/dispatch-orchestrators`）沿用 live 行為：只管 work 實例，personal 實例的 orchestrator 不受管。這部分沒有擴大範圍。

## 3. live `~/.claude/settings.json` 要怎麼改（**沒有改**，只附 patch）

- **cutover 方案 A**（`~/orchestrator` → symlink 到 chill-work）：**不用改**。
  第 3569 行的 `python3 /Users/lileon/orchestrator/askguard.py` 會經過 symlink 跑到 chill-work 的那份，
  面板路徑則由 realpath 解成 chill-work 的 `panel/`。
- **方案 B**（不用 symlink），或想直接指向 chill-work：用 `askguard-live-settings.patch`（放在 worktree 根目錄，沒有 commit）：
  ```
  patch -p1 -d ~ -i /Users/lileon/project/chill-work/.claude/worktrees/phase1/askguard-live-settings.patch
  ```
  它把指令換成 `python3 /Users/lileon/project/chill-work/orchestrator/askguard.py`，指向**主 checkout**，不是 agent worktree，
  所以前提是 `feat/phase1-sync` 已經併進主 checkout 的分支。`patch --dry-run` 已經在 live 上驗過、可以套用 🟢；live 檔案沒有被寫入。
  另一種做法是在主 checkout 跑 `./install.sh`，把產生的 `askguard.hook.json` 換掉 Stop 陣列裡原本那一段。

## 4. 全部測試（本次實跑，不沿用 10-07 的 45/45）🟢

跑法：`python3 ~/.claude/jobs/c6332309/tmp/run_all.py <worktree>`，列出 `ci.yml` 裡每一個 suite，外加 `test_wake_stuck.py --mutate`。

**47/47 suites 通過。** 比 10-07 多兩個：`test_askguard.py`、`--mutate`。內容：
- panel 22 個檔
- eval
- dispatch 9 個（k2 23/23、k2b 27/27、next_action 51/51、wake_stuck 30/30、regression 13/13，另外 4 個是 unittest OK）＋ mutate 18/18
- orchestrator 8 個（k2_orch 6/6、v2、orch_instance、askguard、hwmon ×3、watchdog 23/0）
- hooks 3 個（18、42、10，全部 0 失敗）
- radar、skills、test_scrub_scan

限制：
- 本機用的是既有的 `config.json`；CI 是從 `config.example.json` 複製一份來跑。
- hwmon 在本機 macOS 有跑。
- `scrub_scan.py` 本機有 8 筆命中，**全部在沒追蹤或 gitignore 的檔案**：`CLAIMS.jsonl`、`STATUS-chillwork.md`、`graft/.cache`、`askguard.hook.json`。CI 是乾淨的 checkout，不會有這些檔。已 commit 的檔案沒有命中 🟡（是看命中清單推出來的，沒有在乾淨 checkout 上實跑）。

## 5. 順手發現（沒修，超出這次範圍）🟢

`orchestrator/orch_instance.py:35` 的 `PANEL_DIR` 用 abspath。實測在 symlink 下會解成 `<symlink 父目錄>/panel`，而且 `isdir=False`。
影響：cutover 方案 A 之後跑 `orch-instance new personal … --force` 重產 plist 時，`ProgramArguments`／`WorkingDirectory` 會指向 `~/panel`，而這個目錄不存在。
處理方式二選一：重產時帶 `ORCH_PANEL_DIR=<chill-work>/panel`，或是比照 askguard 改成 realpath（一行，要不要改由 Leon 決定）。

## 6. 副作用與清理

- `orchestrator/askguard.hook.json`：`install.sh` 驗證時產生的，gitignore，留著無害。
- `askguard-live-settings.patch`、本報告、`CLAIMS.jsonl`：放在 worktree 根目錄，沒有 commit。
- `~/.claude/jobs/c6332309/tmp/run_all.py`：在 job 目錄裡，job 刪除時會一起清掉。
- 我驗 symlink 時用 `tempfile.mkdtemp()` 在 `/var/folders/.../T/` 留了一個 `tmpmcr6oqvg/`（裡面只有一個 symlink），沒有清掉，因為 `rm` 在 deny 清單裡。
- 沒有停止、重啟或修改任何 live 檔案、面板或 worker。
- worktree 裡有一個 `RESEARCH-INVENTORY-20261014.md`，不是我寫的，我沒有動它。

## 8. 量測補強（決策 490e402f1589；Leon 10-14 在本 session 確認）— 進度

- [x] ②ctxguard（commit 見 git log）：14/14 測試。live 唯讀試算：03985da7 → work、11%。
  live patch：`ctxguard-live-settings.patch`（dry-run 可套，未套）。
- [x] tech radar 改 claude CLI headless（orch-work 插隊，決策 2272db91073a）：chill-work commit、29/29。
  live 已備份到 `~/lab/orch-tools/radar/.bak-20261014-claude-cli/`，但 **cp 進 live 被 auto mode 擋（Irreversible Local Destruction）**，
  未重試；手動觸發未做（claude CLI 在本 session 是 deny）。已回報 orch-work。
- [x] ①token_audit `--session`（`dispatch/context_sources.py`）：9/9。82221177 實跑：Bash 結果 18.2%、助理回覆 13.6%、
  Bash 指令 10.6%、/context 6.4%、subagent 6.0%、貼上 5.7%、hwmon 1.2%（字元，整份；無 compact）。
  順帶發現：`token_audit.py --verify` 在 live 與 chill-work **都** 0 records 失敗——凍結視窗 08-18→08-24 的 transcript
  已不存在（保留期），不是演算法變了；它的訊息「演算法變了」在這種情況是誤導。未修。
- [x] ③hwmon 批次摘要（`orchestrator/hwmon_digest.py`）：live events.jsonl 實查 10-14 01:25→10:31 12 則 sleep_wake
  全部 interrupted=0、pressure 每 30 分一則。規則：同類 quiet_s（6h）內第一則即時、其餘進 pending，
  最早一筆滿 flush_s（6h）或安靜 quiet_s 後合成一則；sleep_wake 且有 worker 仍卡錯 → 即時。
  重播那晚：11 → ≤3 則。10/10 測試；突變（關掉 digest）有被抓到。
  live patch：`hwmon-digest-live.patch`（`git -C ~/orchestrator apply -p2`，--check 通過，未套；套了要重啟 com.leon.hwmon）。
- token_audit live patch：`token-audit-session-live.patch`（`git -C ~/.claude/skills/dispatch apply -p2`，--check 通過，未套）。
- 全套：**50/50 suites**（新增 test_ctxguard、test_context_sources、test_hwmon_digest）。

### 事故與修正：ctxguard live patch 讓 Stop hook rc=2（10-14 13:xx，Leon 已從 .orig 還原）
- 原因（我的錯）：patch 指向 `~/project/chill-work/orchestrator/ctxguard.py`，主 checkout（p1-panel）沒有這支；
  `python3 <不存在的檔>` rc=2，Stop hook rc=2 擋下每一支 session 的結束。報告只寫了「前提是合併」，沒做到「不合併也不會壞」。
- 修正（兩個 fix commit）：
  - hook 指令一律 `test -f F && python3 F; exit 0`（askguard、ctxguard 的 `--print-hook` 都改）；ctxguard `main()` 任何例外 → log＋rc 0。
  - ctxguard 裝在 live 既有的 `~/orchestrator`：`ctxguard-install-orchestrator.patch`（`git -C ~/orchestrator apply -p2`，新增 ctxguard.py＋test）。
    instances.py 先找 sibling `../dispatch`、再找 `~/.claude/skills/dispatch`，所以裝在 live 也看得到 work＋personal。
  - `ctxguard-live-settings.patch` 改指 `~/orchestrator/ctxguard.py`（包過）；`askguard-live-settings.patch` 改成把現有 askguard 條目包起來。
- 驗證（不碰 live）：兩份 settings patch、install patch 都 dry-run 可套。用 `/bin/sh -c` 真的跑 patch 裡的指令：
  - live 現況（ctxguard.py 不存在）× 4 種 payload → 全 rc=0、無輸出；
  - staged 安裝（live askguard.py＋新 ctxguard.py，真的登記檔／instances／transcript，log/state 導到 job tmp）× 4 → 全 rc=0，03985da7 判成 work 19%；
  - askguard 包過的指令對 live `~/orchestrator/askguard.py` × 3 → 全 rc=0。
- 套用順序：**先** install patch（`~/orchestrator`），**再** settings patch；反過來也不會擋（test -f 跳過），只是不生效。

### mod（決策 1bc8d6c623ff）— **已 commit（`mods/`），待實際載入驗收**
- 型別檢查：TypeScript 5.6.3（tsconfig 依 plugin-authoring 檔頭）0 錯；對照組（刻意的型別錯誤）會報錯 🟢。
- `mods/test_settings_hooks.py` 5/5，已加進 CI；全套 50/50。用 live settings.json 在記憶體裡乾跑 retire：會移除 Stop[3] askguard 和 Stop[4] ctxguard，其餘不變 🟢。
- **沒驗到**：`claude plugin validate`／`claude plugin test` 在本 session 是 deny；熱載入要等 Leon 回答 hot-reload 提問。TS 行為測試（tests/*.test.ts）已寫，尚未執行 🔴。
- 給 Leon 照抄（合併進主 checkout 之後）：
  `claude plugin test /Users/lileon/project/chill-work/mods/chill-guards`
  `bash /Users/lileon/project/chill-work/mods/install.sh`（重跑安全；移除：`bash /Users/lileon/project/chill-work/mods/uninstall.sh`）
- 以下是暫停當時的紀錄：
- 位置：`~/.claude/dev-mods/c6332309-e62b-4ed4-b3bc-e50a8651115b/chill-guards/`（尚未寫 plugin.json，所以不會載入）。
- 已寫（純函式）：`hooks/askguard.ts`（原型照搬）、`hooks/watermark.ts`（handoverPath 加 instance）、
  `hooks/instances.ts`（orch-instances.json → 各實例登記檔，壞了退回 work）、`hooks/hwmon-view.ts`（讀 hwmon state.json 的 digest pending → 狀態列）、
  `hooks/token-audit.ts`（/token-audit 參數白名單 → argv）。
- 待做：register.tsx（Stop：askguard→watermark，全部 try/catch 回 below；session.measure 狀態列＝ctx%＋hwmon 待摘要；
  session.start 註冊 token-audit；command.run 跑 python3 token_audit.py）、types/index.d.ts、plugin.json、hooks.json、tests、
  chill-work `mods/`＋marketplace.json、冪等安裝／移除腳本（含 settings.json askguard 條目退場）、實際載入驗收。
- 決定：不帶原型的 block-cd／git-guard／decisions pane（不在需求內，前兩者與 settings hooks 重複觸發）。狀態列（不是 toast）顯示 hwmon：被動、不吵、不進 context。

### 對照研究盤點（RESEARCH-INVENTORY-20261014.md）
- 三件都不跟 evalversioning 分支（versions.jsonl、first_action_hook、iterate/eras）或 ADR 0022 的設計重疊：
  那邊是「控制平面版本登記＋事件流指標」，這三件是 context／通知量的即時控制與單 session 診斷。沒有重寫既有東西。
- 可以接上的下一步（未做）：把 evalversioning 合進 chill-work `eval/`（versions.jsonl 讓 ctxguard／hwmon digest 上線前後可按期比較）；
  `token_audit --session` 的分類結果可作為 events 的一個 metric。
- 盤點檔本身**不納入 docs/**：它是 10-14 的路徑快照（多半指向 live／未合分支），會很快過期；保留在 worktree 根目錄未 commit。

## 7. 舊 CLAIMS

`0b0e45c5` 的兩條 `grep_absent`（「`_wake_relaunch`／askguard 尚未進 chill-work」）在這次 commit 之後**刻意不再成立**。
`CLAIMS.jsonl` 已改寫成目前的狀態，STATUS 的 `file_exists` 保留。
