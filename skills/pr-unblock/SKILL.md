---
name: pr-unblock
description: Diagnose why a PR is blocked — merge conflicts, or CI red classified against the repo's known failure classes (e.g. infra/runner guard, generated-file drift, architecture ratchet growth-vs-convergence) — then report root cause and fix options and WAIT for the user's go-ahead before changing anything (a rerun counts as a change). Only executes the fix, push, and watch-to-green after approval; never merges. Use when the user pastes a PR URL with "解衝突", "resolve conflict", "處理 ci", "ci failed", "ci 有問題", "盯 ci", "幫我看這個 PR 為什麼紅", "why is this PR red", or asks why a PR can't merge.
---
<!-- version: 1.0.0 · ported 2026-10-07 from live (genericized) -->

# PR Unblock — 讓卡住的 PR 變綠

Covers the two things that block PRs: **merge conflicts** and **CI red**.

Config: `~/.config/chill-work/pr-unblock.yaml`（private, not in the repo）。**先讀它的
`approval_gate`：任何涉及改動的步驟都要先回報、等使用者確認。** 其餘會用到的 key：

| key | 內容 |
|---|---|
| `repo.root` | 本機 clone 路徑 |
| `repo.slug` | `owner/name`，給 `gh` 用 |
| `ci.base_branches` | PR 合法的 base 分支（通常一個） |
| `ci.known_failures` | 已知 CI 失敗類別清單：`{name, signature, class, fix, needs_approval}`（見 Step 2） |
| `verify.commands` | push 前必跑的本機驗證指令（依序） |
| `gh.account`（選用） | 多帳號時要先 `gh auth switch` 的帳號 |

---

## 最重要的一條：先分析，改動一律要先取得同意

**工作流中任何涉及改動的步驟，一律先分析、回報、等使用者確認後才執行。**
本文寫的流程是「建議做什麼」，不是「可以直接做」。

**預設動作是「診斷 + 回報 + 停下」，不是修好。** 等使用者說要修才修。

這包含所有看起來無害的動作：
- **`gh run rerun` 也算修。** 它消耗 runner、而且會遮蔽「這個問題是不是會再犯」——
  基礎設施故障若正在復發，重跑成功反而讓人以為沒事。
- **重生 baseline / 產生檔也算修。** 那會產生 commit。
- **改任何一行 code，一定要先問。**

例外：使用者在同一句話裡明確要求修（「幫我解衝突」「處理掉」「修好推上去」）。
「看一下這個 PR 為什麼紅」「ci failed」「盯 ci」都**不是**授權修復。
「解衝突然後合併」只授權解衝突——**合併永遠不自己做**，綠了回報再問。

分析完要給的是：**哪一類、根因、影響範圍、修法選項與建議**，然後問要不要動手。
資料確認前不修。

---

## Step 0 — 前置檢查

Run these before doing any work. Each has burned a real session.

```bash
gh auth switch --user <gh.account>     # 只有設定了 gh.account 才需要

# 1) PR 是不是已經被 merge 了？——做完才發現是白工
gh pr view <n> -R <repo.slug> --json state,mergedAt,mergeable,mergeStateStatus,headRefName,baseRefName \
  -q '"state=\(.state) merged=\(.mergedAt // "-") \(.mergeable)/\(.mergeStateStatus) head=\(.headRefName) base=\(.baseRefName)"'

# 2) clone 是不是 shallow？——shallow 會讓 merge-base 直接失敗
git -C <repo.root> rev-parse --is-shallow-repository

# 3) 只看沒過的 check（skipping/pass 不必進 context）
gh pr checks <n> -R <repo.slug> | grep -viE '\bskipping\b|\bpass\b'

# 4) 紅燈是不是舊的／全站性的？——只要一行結論，不要 15 筆明細
gh run list -R <repo.slug> --limit 15 --json conclusion -q '[.[]|.conclusion]|group_by(.)|map("\(.[0]//"running")×\(length)")|join(" ")'
```

**輸出過濾是原則，不是可選項。** 每個指令都在源頭砍掉不需要的部分——不是先全抓再用 `tail`。
理由：進了 context 的東西每一輪都會被重新傳送，一筆 2500 tokens 的 log 實際成本是
2500 × 後續輪數。實測一個 session 200 個工具結果共 55k tokens，前 15 筆就佔了 24k，
而那 24k 裡九成是樣板。

- **already merged** → STOP，回報使用者，不要動分支。
- **shallow == true** → `git fetch --unshallow origin` 先做完。否則 `git merge-base` 回
  `no merge base`，`rev-list --left-right` 會給出「領先兩萬多個 commit」這種假數字，
  衝突根本解不對。這會永久改變使用者的 clone（體積變大），**先告知再做**。
- **base 不在 `ci.base_branches`** → 回報，別照錯的 base 解衝突。

---

## Step 1 — 解衝突

一律在 worktree 做，不在主 checkout（主 checkout 常有別的未 commit 改動，會被一起掃進去）：

```bash
git -C <repo.root> worktree add .claude/worktrees/<slug> -b wt/<slug> origin/<headRefName>
cd <repo.root>/.claude/worktrees/<slug>
git fetch origin <base>
git merge origin/<base> --no-commit
git diff --name-only --diff-filter=U
```

### 已知的衝突型態

**產生檔／ratchet baseline**（例如架構 ratchet 的 baseline、DI 產生檔、lock 檔）——
**不要純手工合。** 兩邊常各自收斂了不同項目而在相鄰行撞車。取兩邊的意圖，然後**用它自己的
產生指令重生，再用驗證模式回頭驗**（baseline 與實際狀態相符才算合對）。

合完檢查 `git diff origin/<base> -- <baseline 檔>`：ratchet 類 baseline **只能有刪除或數字變小**。
出現新增或數字變大代表合錯了（ratchet 會擋）。

**import 區塊** — 常見於兩邊各加了不同的 import。注意衝突區塊外面可能已經有同名 import，
盲目取兩邊會產生重複。解完跑格式化再 build。

---

## Step 2 — CI 紅：分類 → 回報 → 等確認

**這一步只做診斷。** 分類完寫成下面的格式回報，然後**停下等使用者確認**才執行 Step 3 的修復。

```
## PR #<n> CI 分析

失敗項：<check 名稱>（耗時 <t>，run <id>，<日期>）

分類：<ci.known_failures 的 name / class，或「未知」>
根因：<一句話 + 佐證：log 的關鍵行 / file:line>
是否舊 run：<是/否——今天其他分支的 run 狀態>

影響範圍：
- 需要改 code 嗎：<要/不要>
- 會產生 commit 嗎：<會/不會>
- 其他 PR 是否同樣受影響：<有/無>

建議修法：
A. <最小修> — 風險 <低>，<改幾檔 / 只重跑>
B. <替代> — <差異>
建議 A，理由 <...>

要我執行嗎？
```

### 分類程序：用 `ci.known_failures` 的 signature 一次比對，不要下載整份 log

失敗 job 的 log 九成是樣板（cache 腳本 echo、套件下載）。**只抓判定依據**：

```bash
# 取得失敗 job 的 run-id / job-id
gh pr checks <n> -R <repo.slug> --json name,bucket,link -q '.[]|select(.bucket=="fail")|"\(.name) \(.link)"'

# 把所有 known_failures[].signature 用 | 串成一個 pattern，一次比對（輸出通常 1–3 行）
gh run view <run-id> -R <repo.slug> --job <job-id> --log-failed 2>&1 \
  | grep -oE '<sig1>|<sig2>|<sig3>|--- FAIL: [A-Za-z_]+|##\[error\].*' \
  | sort -u
```

命中哪個 signature 就是哪一類，處置照該條目的 `fix`；`needs_approval: true` 的（實務上應該是
全部）一律先回報。除了 signature，**失敗的步驟名稱與耗時**也是強訊號——同一個 job 秒級掛在
準備步驟，和跑了一分半才掛在測試步驟，幾乎一定是不同類。

認不出來時**不要猜**：把 log 存檔再看局部，並在回報中說明無法自動分類（並建議把新的
signature 補進 `ci.known_failures`）。

```bash
gh run view <run-id> -R <repo.slug> --job <job-id> --log-failed > /tmp/ci.log 2>&1
grep -nE '^(FAIL|--- FAIL|##\[error\])' /tmp/ci.log | head -20   # 只看錯誤行
```

### class 與處置方向

各類的處置**常常完全相反**——重跑對 infra 是對的、對 drift 是浪費、對 ratchet 成長是無效。

| class | 典型徵兆（示例） | 處置方向 |
|---|---|---|
| `infra` | 例如 runner 磁碟空間守門：秒級掛在準備步驟，訊息含可用空間低於水位 | **不改 code**，`gh run rerun <run-id> --failed`（仍要先問） |
| `generated-drift` | 例如合 main 後 DI 產生檔漂移：測試步驟很快掛、其他 check 全過 | 合 base → 跑產生指令 → commit |
| `ratchet` | 例如架構 ratchet 的 baseline 成長或收斂 | 見下 |
| `test` | `--- FAIL: TestXxx` | 本地 `-run` 單一測試重現，當一般 bug 處理 |
| `freshness` | 分支落後 base 太多／太久 | 合 base 後重推 |

### ratchet：成長 vs 收斂（處置相反）

- **收斂**（存量變少、baseline 過期）→ 重生 baseline 並 commit。
- **成長**（存量變多）→ **重生無效**，ratchet 工具通常拒絕被用來抬高天花板，且沒有授權機制。
  必須改 code 讓存量降回原值。

成長最常見的成因：新程式在上層又 inline 建構了一組下層依賴。有效修法是**收斂重複建構**：
若同檔已有一模一樣的 inline 建構，抽成共用 helper 讓多個呼叫點共用，建構數自然降回
baseline，且行為不變。（實例：#1234 某 service 檔 8→10，抽出共用入口後 4 處建構變 2 處。）

---

## Step 3 — 修復（只有在使用者確認後才執行）

回到 Step 2 回報的建議修法，照使用者選定的那個做。修的過程中若發現與回報內容不符
（根因判錯、影響範圍比預估大、要動到無關的檔案），**停下來重新回報**，不要自行擴大範圍。

---

## Step 4 — 本機驗證（這一組不能少）

在 worktree 依序跑 `verify.commands`。每條都在源頭過濾輸出：

```bash
<format check> -l <changed files>                    # 空輸出 = 乾淨
<build>        2>&1 | head -20                       # 成功時零輸出；失敗只看前 20 行
<test> <pkgs>  2>&1 | grep -E '^(FAIL|ok|--- FAIL)' | head -20
```

測試指令預設會把每個通過的套件、所有 log 都印出來（實測一次 40+ 行、大半是 ORM 的 SQL log）。
只留判定行；需要看某個失敗的細節時，再單獨 `-run` 那一個測試。

**ratchet／架構檢查一定要單獨跑。** 它通常不在改動檔案所屬的套件裡，只測「受影響套件」會
整個漏掉，然後在 CI 上才發現。合完 base 後必跑。

**預期會失敗、且不是回歸的**：需要 Docker／外部服務的測試（testcontainer 類），在沒有
Docker 的 agent 環境會以「docker not found」之類失敗，CI 上是綠的。**不要當成回歸去修**，
但也**不要宣稱驗過**——真要確認得請使用者自己跑整合測試。

---

## Step 5 — Push（別人的分支要多一道）

```bash
git branch --show-current          # 確認在 PR 的 head 分支，不在共用整合分支
git push origin HEAD:<headRefName>
```

推**別人的分支**前後都要確認沒有覆蓋他們的 commit：

```bash
# PR 原本的 head 必須是我的 commit 的祖先
gh pr view <n> -R <repo.slug> --json headRefOid -q .headRefOid
git merge-base --is-ancestor <那個 oid> HEAD && echo OK || echo "警告：會覆蓋別人的 commit"
```

不是祖先就 **STOP**，回報使用者，不要 force push。

---

## Step 6 — 盯到落定

用 Monitor 跑輪詢，每有 check 落定就判斷，全部非 pending 時收尾並判斷紅綠。
過濾條件要涵蓋**所有終態**（fail/cancel/timed_out），只 grep 成功會讓崩潰看起來像「還在跑」。

**只回報「失敗」與「最終結論」，不要每個 check 落定都發一則。** 通過的項目在收尾時一次
彙總成一行即可——中途逐項回報，每一則都是進 context 的訊息，而那些訊息不會改變任何決定。

```bash
prev=""
while true; do
  s=$(gh pr checks <n> -R <repo.slug> --json name,bucket 2>/dev/null)
  [ -z "$s" ] && { sleep 30; continue; }          # API 失敗不能看成「全過了」

  # 只有失敗才即時發（要馬上知道、值得中斷）
  cur=$(echo "$s" | jq -r '.[]|select(.bucket=="fail" or .bucket=="cancel")|"FAIL \(.name)"' | sort)
  comm -13 <(echo "$prev") <(echo "$cur")
  prev="$cur"

  if ! echo "$s" | jq -e 'any(.[]; .bucket=="pending")' >/dev/null 2>&1; then
    echo "$s" | jq -r '[.[]|.bucket]|group_by(.)|map("\(.[0])×\(length)")|join(" ")' \
      | sed 's/^/SETTLED /'                        # 例：SETTLED pass×6 skipping×7
    break
  fi
  sleep 30
done
```

---

## 界線

- **不要自行 merge PR。** 綠了就回報並問使用者。
- **不要為了讓 CI 過而改動與本次無關的邏輯。** ratchet 成長那類例外，但也要挑
  行為不變的收斂修法，並在 commit message 說明為什麼非改不可。
- 完成後回報：哪些是基礎設施問題（未改 code）、哪些真的改了 code、哪些沒能驗證。
