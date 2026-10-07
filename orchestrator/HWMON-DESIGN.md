# hwmon：本機硬體監控（設計）

分支 `feat/hw-monitor`。Leon 10-05 核可。**只交 patch 與 install 腳本，本 worktree 沒有安裝任何東西、沒有改任何正在運作的檔案。**

## 0. 前提（2026-10-05 15:03 本機實測，🟢）

| 項目 | 值 | 來源 |
|---|---|---|
| 核心 | 10 | `sysctl hw.ncpu` |
| load | 9.48 / 9.69 / 9.95 | `sysctl vm.loadavg`（派工時 orchestrator 量到 13.5） |
| swap | 11395.94M / 12288.00M（92.7%） | `sysctl vm.swapusage` |
| memory pressure level | 1（normal） | `sysctl kern.memorystatus_vm_pressure_level` |
| 熱 | 沒有任何 warning 記錄 | `pmset -g therm` |
| caffeinate | 4 支，每支 `asserting for 300 secs`，都不是 hwmon 開的 | `pmset -g assertions` |
| 上次睡眠／喚醒 | 10:21:22 → 10:35:47 | `kern.sleeptime`／`kern.waketime` |
| `pmset -g log` 大小 | **7.7 MB／31,055 行** | 實跑 |

⚠️ **swap 92.7% 已超過預設門檻 85%**：dispatch patch 一裝上，**現況下所有派工都會進佇列**。這是規格要的行為，但裝之前要知道。

## 1. 元件

```
hwmon.py run            常駐迴圈（launchd KeepAlive），每 interval_s 取樣一次
hwmon.py once           取樣一次、印 JSON（除錯；不通知、不動 caffeinate）
hwmon.py gate           入場判定（dispatch patch 呼叫的同一個函式），印 JSON
hwmon-config.json       門檻與參數；hwmon 與 capacity patch 共用（HWMON_CONFIG 可覆寫）
patches/dispatch-hwgate.patch   capacity.py 的入場加條件
launchd/com.leon.hwmon.plist.template
install-hwmon.sh        --dry-run／--rollback，可重複執行
test_hwmon.py           fixture 測試（不碰真系統）
```

不花 token：純 Python 標準庫＋`sysctl`／`memory_pressure`／`pmset`／`claude agents`，沒有任何模型呼叫。

## 2. 取樣（每分鐘）

| 欄位 | 指令 | 為何這樣取 |
|---|---|---|
| load1/5/15 | `os.getloadavg()` | 與 capacity 同源 |
| swap | `sysctl -n vm.swapusage` | 解析 `total = …M used = …M`；total 0 ⇒ 0% |
| pressure | `sysctl -n kern.memorystatus_vm_pressure_level`（1 normal／2 warn／4 critical） | 便宜、機器可讀；`memory_pressure` 的輸出是給人看的 |
| free % | `memory_pressure -Q` | 只記錄，不判定 |
| 熱 | `pmset -g therm` | 解析 `CPU_Speed_Limit`、thermal／performance warning level；沒記錄 ⇒ null |
| assertions | `pmset -g assertions` | 列出 caffeinate pid、標記哪支是 hwmon 自己的 |
| 睡眠／喚醒 | `sysctl kern.sleeptime kern.waketime` | **變了才**去讀 `pmset -g log` 的增量 |

**為什麼不每分鐘讀 `pmset -g log`**：實測 7.7 MB，每分鐘讀等於 hwmon 自己就是負載。`kern.waketime` 改變是便宜的觸發器（含 DarkWake），觸發後才讀一次 log，用持久化的游標（最後一筆事件時間）只取新行，只收第 4 欄是 `Sleep`／`Wake`／`DarkWake` 的列。

另一個備援訊號：兩次取樣的牆鐘間隔 > 3×interval（daemon 自己被暫停）也記成 `gap` 事件。

## 3. 記錄與輪替

`~/orchestrator/state/hwmon/`（`state/` 已加進 `.gitignore`）：

- `samples.jsonl`：一行一筆取樣。超過 `log_max_bytes`（預設 5 MB）就輪替成 `.1`…`.N`（`log_keep` 預設 5）。上限 ≈ 30 MB。
- `events.jsonl`：睡眠／喚醒事件與送出的通知，同樣輪替。
- `state.json`：游標、load 連續計數、去抖動時間、自己的 caffeinate pid。原子寫入（tmp＋`os.replace`）。

## 4. 門檻與通知

預設（`hwmon-config.json`）：

| 類別 | 條件 | 去抖動 |
|---|---|---|
| `swap` | 使用率 > 85% | 30 分鐘 |
| `load` | load1 > 1.5×核心，**連續 5 次取樣**（=5 分鐘） | 30 分鐘 |
| `pressure` | level == critical（4） | 30 分鐘 |
| `sleep_wake` | `kern.sleeptime`／`waketime` 變了、或牆鐘缺口 | 30 分鐘 |

- 去抖動是**每個類別一個時鐘**，存在 `state.json`；重啟不會重發。
- 收件人：`~/.claude/orch-instances.json` 的每個實例（含隱含的 `work`）→ 該實例登記檔的**最後一行非註解 id**（現任；與 watchdog／面板同一規則）→ 寫 `~/.claude/jobs/<id>/inbox/hwmon-<UTC>-<類別>.md`。inbox 目錄不存在就建（`725326cf` 目前沒有）。實例設定讀不懂：照樣通知 `work` 的現任，訊息裡附錯誤原文——不能因為設定壞了就整個沉默。
- 這是 `deliver-inbox.sh`（Stop hook）讀的同一個 inbox，orchestrator 也可以用 Monitor 盯。

### 喚醒時列出被打斷的 worker

掃 `~/.claude/jobs/*/timeline.jsonl`（與 `inbox.errors()` 同一來源；不讀 `state.json`，理由見 inbox.py：它會被覆蓋）：

- 條件：`at` ≥ 睡眠開始前 5 分鐘、`detail` 以 `API Error` 開頭且含 `went to sleep`（樣式可設）。
- **一定要看開頭是 `API Error`**：fixture 取自真實 timeline，orchestrator 叫回 worker 的訊息本身也含「went to sleep」字樣，只比對子字串會把叫回的那支也列進去。
- 每支標「仍停在錯誤」或「之後已有進展」。orchestrator 自己也會被打斷，標成 `(orchestrator)`。
- **不自動 wake**：只列出，`dispatch.sh --wake` 由 orchestrator 決定。

## 5. 防睡眠

- 每 `worker_check_every_s`（預設 60）跑一次 `claude agents --json --all`，數 `kind=background` 且 state/status ∈ {working, busy}、扣掉所有實例登記檔裡的 orchestrator（與 capacity 同一判準）。
- busy > 0 且沒持有 → `caffeinate -i -w <hwmon pid>`，pid 寫進 `state.json`。`-w` 讓 hwmon 一死它就跟著結束，不會漏一個永久的 assertion。
- busy == 0 → 只終止**自己記下的那支**，終止前用 `ps -o args= -p <pid>` 驗證它真的是 `caffeinate -i -w <本行程 pid>`；對不上（pid 重用）就只清紀錄不殺。
- **數不到（claude agents 失敗）⇒ 維持現狀**，不抓也不放。
- 不碰別人開的 caffeinate（assertions 只記錄、標 `mine`）。
- 限制（🟢 記憶 session-death-causes 已記）：`caffeinate -i` 擋不住**蓋螢幕**與 **Thermal Emergency Sleep**。

## 6. 派工入場（patch）

`capacity.admit()` 在 load 判定之後加一道 `hwmon.admission_gate()`：

- swap > `swap_pct`，或 pressure ≥ `pressure_level_block`（預設 4=critical）⇒ **即使 load 正常也拒派**，原因寫進 reason，於是 `dispatch.sh` 原本的「已排隊，未派發：<reason>」就帶上它。
- 共用設定：patch 讀同一份 `hwmon-config.json`（路徑 `HWMON_CONFIG` → 預設 `~/orchestrator/hwmon-config.json`），hwmon 模組路徑 `HWMON_PY` → 預設 `~/orchestrator/hwmon.py`。
- 取樣失敗的單一指標：**不擋，但寫進放行原因**（「swap 讀不到」）——新加的閘門不該因為一個 sysctl 失敗就凍結全部派工；這與 capacity「數不到 worker 就拒派」不同，那個數字是上限本身。
- **hwmon 模組載入失敗 ⇒ 拒派**，原因寫明（安裝壞了要看得見）。
- snapshot 多一欄 `hw`，面板／`capacity.py` CLI 輸出看得到。

## 7. 安裝（不在本 worktree 執行）

`install-hwmon.sh [--dry-run|--rollback]`，每步先判定現況再動作，可重複執行：

1. 前置：`~/orchestrator/hwmon.py`、`hwmon-config.json` 存在（＝分支已合進 main）。
2. 產生 plist（換掉 `__PYTHON__`、`__HWMON__`、`__STATE__`）；內容與現有相同就跳過，不同就先備份。
3. `launchctl bootout`（若已載入）→ `bootstrap gui/$UID`。
4. dispatch patch：`patch -R --dry-run` 過 ⇒ 已套用、跳過；`patch --dry-run` 過 ⇒ 先備份 `capacity.py.bak-hwgate-<ts>` 再套；兩者都不過 ⇒ 停下（上游已改，要重做 patch）。
5. `--rollback`：bootout、移除 plist、反向套 patch（反向失敗就從最新備份還原）、終止 hwmon 自己的 caffeinate（只看 `state.json` 記的 pid 且驗過命令列）。

## 8. 沒做的、已知限制

- 熱的門檻預設不通知（`thermal_speed_limit_below: null`），只記錄：現況沒有任何熱記錄，沒有資料可以定門檻。🟡
- 只認 `went to sleep`；`ENOTFOUND` 那類「字面不像睡眠」的中斷（記憶 10-01 771bba8d）可在 `interrupt_patterns` 加。🟡
- launchd 下 `claude` 不一定在 PATH：plist 帶了 PATH，`install-hwmon.sh` 用安裝當下的 `command -v claude` 目錄。🔴 未在 launchd 實跑。
- 測試全用 fixture／暫存目錄；**沒有在真系統上跑過常駐迴圈**。

## 9. 驗證（2026-10-05，本 worktree）

| 項目 | 結果 | 等級 |
|---|---|---|
| `python3 -m unittest test_hwmon test_hwmon_gate` | 36 tests OK | 🟢 |
| `patch --dry-run` 對**現行** `~/.claude/skills/dispatch/capacity.py` | `patching file capacity.py`（乾淨套上，未寫入） | 🟢 |
| `install-hwmon.sh` 在沙盒（`HWMON_SKIP_LAUNCHCTL=1`、暫存 dispatch／LaunchAgents）：`--dry-run` → 安裝 → 再裝一次（全部「跳過」）→ `--rollback` | rollback 後 capacity.py 與原檔 `cmp` 相同 | 🟢 |
| `python3 hwmon.py gate`（真 sysctl，唯讀） | `admit:false`、swap 93.4% > 85% | 🟢 |
| `python3 hwmon.py once`（真系統，唯讀） | 各欄位都取得；熱欄位 null（本機沒有熱記錄） | 🟢 |
| launchctl bootstrap／常駐迴圈／caffeinate 真的開關 | 沒跑（不安裝是任務限制） | 🔴 |

## 10. 安裝驗證（由 orchestrator 代跑）

⚠️ 上表的沙盒安裝列，是 worker 在 orchestrator 10-05 07:17Z 的指示送達**之前**跑的（每個 `env …` 提示都有人核可，跑完了）。收到指示後 worker 沒有再跑任何安裝指令。要獨立重現就照下面跑，一次一條，全部只寫進暫存目錄。

```bash
# 0. 沙盒：dispatch 的複本＋假的 LaunchAgents（只寫 /tmp）
python3 -c "import os,shutil;b='/tmp/hwmon-inst';os.makedirs(b+'/dispatch',exist_ok=True);os.makedirs(b+'/agents',exist_ok=True);shutil.copy(os.path.expanduser('~/.claude/skills/dispatch/capacity.py'),b+'/dispatch/capacity.py')"

# 1. dry-run：只印會做什麼
env ORCH_HOME=/Users/me/orchestrator/.claude/worktrees/hwmon DISPATCH_DIR=/tmp/hwmon-inst/dispatch LAUNCH_AGENTS_DIR=/tmp/hwmon-inst/agents HWMON_SKIP_LAUNCHCTL=1 bash /Users/me/orchestrator/.claude/worktrees/hwmon/install-hwmon.sh --dry-run

# 2. 安裝到沙盒；3. 再跑一次 → 每一步都要印「跳過」（可重複執行）
env ORCH_HOME=/Users/me/orchestrator/.claude/worktrees/hwmon DISPATCH_DIR=/tmp/hwmon-inst/dispatch LAUNCH_AGENTS_DIR=/tmp/hwmon-inst/agents HWMON_SKIP_LAUNCHCTL=1 bash /Users/me/orchestrator/.claude/worktrees/hwmon/install-hwmon.sh

# 4. rollback；5. 與原檔逐位元相同 → cmp 沒有輸出、rc 0
env ORCH_HOME=/Users/me/orchestrator/.claude/worktrees/hwmon DISPATCH_DIR=/tmp/hwmon-inst/dispatch LAUNCH_AGENTS_DIR=/tmp/hwmon-inst/agents HWMON_SKIP_LAUNCHCTL=1 bash /Users/me/orchestrator/.claude/worktrees/hwmon/install-hwmon.sh --rollback
cmp /Users/me/.claude/skills/dispatch/capacity.py /tmp/hwmon-inst/dispatch/capacity.py

# 6. 單元測試（worktree 內）
python3 -m unittest test_hwmon test_hwmon_gate
```

副作用：`ORCH_HOME` 指向 worktree 時，第 2 步會在 worktree 建一個空的 `state/hwmon/`（已 gitignore；worker 的 `rmdir` 被拒，仍在）。

真正安裝（分支合進 main 之後，由 Leon／orchestrator 決定時機；**現況 swap 93% 會讓所有派工排隊**）：
`bash ~/orchestrator/install-hwmon.sh --dry-run`，然後 `bash ~/orchestrator/install-hwmon.sh`。

測試抓到、已修的 bug：

1. `pmset -g log` 的 `Wake Requests` 列被當成 `Wake`（欄名以 Wake 開頭）。改成「事件名＋空白補齊＋tab」。
2. 去抖動把「從沒送過」當成 epoch 0；`now` 小於視窗時第一則會被吞掉。改成 key 不存在就送。
3. `deliver(now=0)` 被 `now or time.time()` 當成沒給。
4. `install-hwmon.sh`：bash 把緊接在 `$STAMP` 後面的全形 `）` 當成變數名的一部分，在 `set -u` 下中止（`STAMP�: unbound variable`）。全形字旁的變數一律加大括號。
