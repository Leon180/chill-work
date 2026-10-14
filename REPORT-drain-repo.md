# REPORT — `dispatch.sh --drain` 遺失 `--repo`

## TL;DR
- 根因：排隊時 `dispatch.sh` 沒把 `$REPO` 傳給 `capacity.enqueue`（`cwd` 被補成預設 repo），drain 也從不讀回 repo，`_launch` 一律 `cd` 進預設 repo。`--add-dir` 本來就有保存與還原，沒壞。
- 修法：排隊時明示存 `repo`（＋`prompt_file`），drain 讀回並用 `_set_repo` 重驗、還原；沒有 `repo` 欄位的舊佇列項**拒派並列出、不刪**（跟 K-2 對缺 `--expect` 的處理同形）。
- 測試：`dispatch/test_drain_repo.py` 5/5 綠，4/4 負對照符合預期；拿修正前的 `1a20e98` 跑會重現事故（R1：drain 開在預設 repo）。已加進 ci.yml。全套只有 `tools/scrub_scan.py` 紅（main 上原有的 3 筆，外加 graft 工具快取 4 筆，見「副作用」）。
- live 那份（`~/.claude/skills/dispatch/dispatch.sh`）**有同樣的 bug**（只讀比對，沒改）。
- 分支 `fix/drain-keeps-repo`（從本機 `main` 1a20e98 開），沒有 push。

## 根因 🟢

行號是修正前的 `1a20e98:dispatch/dispatch.sh`／`capacity.py`。

| 位置 | 內容 | 後果 |
|---|---|---|
| `dispatch/dispatch.sh:601-603` | `capacity.enqueue(slug, name, prompt, add_dirs=…, intent=…)`：**沒傳 `cwd`**；`--repo` 只在 `_set_repo`（:71）改了 shell 變數 `REPO` | 佇列項不帶 repo |
| `dispatch/capacity.py:419` | `"cwd": cwd or config.get("repo.root", "")` | 沒傳 cwd 就被補成預設 repo，所以舊佇列項「有帶 --repo」與「沒帶」**長得一模一樣** |
| `dispatch/dispatch.sh:480-505`（`--drain`） | 讀回 intent／slug／name／prompt／add_dirs，**沒有讀 repo、沒呼叫 `_set_repo`** | `REPO` 停在 :50 從 config 讀的預設值 |
| `dispatch/dispatch.sh:127` | `_launch` 的 `where="$REPO"`，之後 `cd "$where" && claude --bg … -w "$slug"` | worktree 開在預設 repo 底下——就是事故裡的 `cts-member-server/.claude/worktrees/cf-explainer-mvp` |

兩個缺口都要補：只修 drain 讀不到東西（佇列裡沒有），只修 enqueue 沒人讀。

### 怎麼確認的
1. 讀碼：上表四處。
2. 實測重現：`python3 dispatch/test_drain_repo.py --baseline 1a20e98`（把修正前的 `dispatch.sh`／`capacity.py` 放進暫存 HOME 跑）：
   ```
   ❌ R1 排隊 → drain：…：drain 開在 /private/var/…/k2-o41k1j9y/wt，應為 /private/var/…/k2-o41k1j9y/content-farm（預設 repo 是 /private/var/…/k2-o41k1j9y/wt）
   ❌ R2 排隊時佇列項完整保存派發參數…：(None, '/var/…/k2-gvqabj5c/wt')
   ```
   同一版本的 R0（直接派、不排隊）是綠的——跟事故「同一天直接派發的 `--repo` 都正確」一致。

## 修法

- `dispatch/capacity.py` `enqueue`：新增 `repo` 欄位，**只有呼叫端明示 `cwd` 時才有值**（`cwd or None`）；新增 `prompt_file` 欄位（原始 prompt 檔路徑，追溯用；drain 用的是已存的 prompt 內容，不依賴這個檔還在）。`cwd` 欄位照舊，orch.sh（v2）的 drain 讀它，現在也會拿到正確值。
- `dispatch/dispatch.sh` 排隊：`capacity.enqueue(…, cwd="$REPO", prompt_file="$PROMPT_FILE", add_dirs=…, intent=…)`。
- `dispatch/dispatch.sh --drain`：
  - 篩選器多一條：沒有 `repo` 的項目跳過，stderr 列出 slug 與原因，不刪。
  - 取出項目後 `_set_repo "<item.repo>"`：重驗目錄存在且是 git repo（排隊到 drain 之間可能被搬走），不合格就退出、項目保留；跨 repo 時照舊印 agent view 提示。
- 佇列項現在保存的派發參數：`slug`、`name`、`prompt`（含必備宣稱段落）、`prompt_file`、`repo`／`cwd`、`add_dirs`、`intent.expect`、`intent.require`、`intent.why／ticket／after`（`--force` 不排隊，不需要存）。

### 舊佇列相容：選「拒派並列出」，不選「警告後照派」
- 舊項目的 `cwd` 一律是預設 repo，原本有沒有帶 `--repo` **已經無從得知**。照派＋警告＝worker 已經起來、已經在錯的 repo 開了 worktree、已經燒了額度，警告只是事後通知。拒派沒有副作用。
- 跟 K-2 ① 對缺 `--expect` 的處理同形（跳過、列出、不刪、不卡住後面的），orchestrator 只要學一種行為。
- 拒派訊息會印出預設 repo，讓人判斷要不要帶 `--repo` 重派：
  `跳過（沒有 repo 欄位（修正前排的，原 --repo 已遺失；預設 repo 是 …），拒絕派發；請帶 --repo 重派）：<slug>`

### `--wake` 改派路徑：沒有同類問題 🟡（讀碼，未另寫測試）
`_wake_relaunch`（`dispatch/dispatch.sh:253-277`）用 `LAUNCH_CWD="$wt" _launch …`，`_launch` 在 `LAUNCH_CWD` 有值時 `where="$LAUNCH_CWD"`、不帶 `-w`（:129）。`$wt` 取自原 session 的 `jobs/<id>/state.json` 的 `worktreePath`（`_wake_origin`，:193-206），本身就在原 repo 的 `.claude/worktrees/` 底下，所以 repo 是由「原 worktree 的位置」決定的，不經過 `REPO`。`--add-dir` 從 `respawnFlags` 讀回並重過 `_canon_dir`。沒改。

## 測試 🟢

`dispatch/test_drain_repo.py`（沿用 `test_k2.World`：暫存 HOME、stub `claude`，不起真的 session）。claude stub 每次 `--bg` 在 `bg.log` 記一行 JSON：`os.getcwd()`、`--add-dir` 的值、`-w` 的值——repo 只能從 cwd 看出來，argv 裡沒有它。

| 案例 | 內容 |
|---|---|
| R0 | 對照：不排隊直接派 `--repo X --add-dir D` → cwd＝X、add-dir＝D（證明 stub 量得到 cwd） |
| R1 | 滿載排隊 → 放空 → `--drain` → cwd＝X（不是預設 repo）、add-dir＝D、`-w <slug>` |
| R2 | 佇列項保存 repo、add_dirs、expect、require、prompt（含必備宣稱段落）、prompt_file、slug、name |
| R3 | 手寫一筆沒有 `repo` 的舊佇列項 → drain 拒派、訊息含「沒有 repo 欄位」與 slug、claude 從未被叫、檔案還在 |
| R4 | 排隊後把 repo 目錄搬走 → drain 拒派（`--repo 目錄不存在`）、項目保留 |

結果：
```
$ python3 dispatch/test_drain_repo.py --mutate
5/5 通過
  ✅ 拿掉「排隊不傳 repo（回到修正前的 enqueue 呼叫）」→ 紅：['R1', 'R2']
  ✅ 拿掉「drain 不還原 repo」→ 紅：['R1', 'R4']
  ✅ 拿掉「drain 不擋缺 repo 的舊項（且不還原）」→ 紅：['R3']
  ✅ 拿掉「capacity 不寫 repo 欄位」→ 紅：['R1', 'R2']
4/4 負對照符合預期
```

### 對照組（沒有修正時必須失敗）
- 修正前版本：`python3 dispatch/test_drain_repo.py --baseline 1a20e98` → `1/5 通過`，R1/R2/R3/R4 紅，R0 綠（全文節錄見「怎麼確認的」）。exit 0 表示「預期的 R1/R2 確實紅了」。這需要 git 歷史，CI 的淺 clone 跑不了，所以 CI 跑的是下一條。
- 負對照：`--mutate` 逐一拿掉修正的四處，每處都有對應案例變紅、R0 保持綠（證明不是測試本身壞了）。**CI 跑的就是 `--mutate`**。

### CI
`.github/workflows/ci.yml` engine-tests 新增一步 `python3 test_drain_repo.py --mutate`（`working-directory: dispatch`）。CI 上未實跑（沒 push）。

### 全套
`python3 …/run_all.py <worktree> drain-repo-after` → `1 failing: ['tools/scrub_scan.py']`；其餘含 `test_k2.py 26/26`、`test_k2b.py 27/27`、`test_next_action.py 55/55`、`test_wake_stuck.py 30/30`、`test_k2_orch.py 6/6` 全綠。scrub_scan 命中 7 筆：main 原有的 3 筆（`panel/tests/open-items-browser.cjs:158`、`panel/tests/test_tracking_bus.py:50`、`pets/…/CoreTests.swift:27`），另 4 筆是 `graft/.cache/session/<本 session id>.json`——graft MCP 工具在本 session 自動寫的快取（untracked，未 commit），不是本修正的內容。

## live 那份有沒有同樣的 bug 🟢（只讀比對，沒改）
**有。** `~/.claude/skills/dispatch/dispatch.sh`：
- `:595` `capacity.enqueue(sys.argv[1], sys.argv[2], open(sys.argv[3]).read(), add_dirs=sys.argv[5:],` —— 沒傳 cwd；
- `:474-499` `--drain` 沒有任何 `_set_repo`／repo 讀回（全檔 `_set_repo "` 只出現在 `:520` 的 `--repo` 參數解析）；
- `:122` `_launch` 的 `where="$REPO"`。
- live `capacity.py:415` 同樣 `"cwd": cwd or config.get("repo.root", "")`。

這正是 10-14 事故的路徑。修正合進 main 並同步到 live 之前，**live 上排隊的 `--repo` 派工仍會開在預設 repo**；同步後，同步前排進去的項目會被新 drain 拒派並列出（要帶 `--repo` 重派）。

## 範圍外但同類的殘留 🟡
- `orchestrator/orch.sh --drain`（v2，跟 v1 共用佇列目錄）讀 `cwd` 欄位。v2 自己排隊會傳 cwd，沒問題；但它若 drain 到**修正前 v1 排進來的**項目，`cwd` 是被補上的預設 repo，會重蹈覆轍。本修正後 v1 排的新項目 `cwd` 正確，這個洞只剩舊項目。任務範圍是 dispatch.sh，沒動 orch.sh；要補就是在它的篩選器加同一條 `repo` 檢查。
- drain 在 `_launch` 失敗時仍會 `dequeue`（既有行為，非本 bug），項目會遺失。沒動。

## 副作用與清理
- 為了讓測試能 import config：從 `config.example.json` 複製出 `dispatch/config.json`、`orchestrator/config.json`（gitignored，同 CI 的 seed 步驟），留在 worktree，未 commit。
- `graft/.cache/session/…json`：graft 工具自動產生，未 commit。
- 測試暫存目錄（`$TMPDIR/k2-*`）由 `World.close()` 刪除。
- 沒碰 `~/.claude` 任何狀態、沒派 worker、沒 push、沒動 main、沒切主 checkout 的分支。
