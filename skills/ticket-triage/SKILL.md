---
name: ticket-triage
description: 對 GitHub 上「正在等使用者的」PR 與 issue 做無人值守的初步排查——只用 codebase 能證明的事下結論，查不到的資料整理成待查清單，最後產出可直接貼進 PR/issue 的回覆草稿。Use when running the scheduled triage, or when the user says "排查我的待辦", "ticket triage", "掃一下我的 PR 和 issue", "triage my PRs and issues".
---
<!-- version: 1.0.0 · ported 2026-10-07 from live (genericized) -->

# Ticket Triage — GitHub 待辦的自動初步排查

資料源是 **GitHub issue / PR，不是 tracker（ClickUp/Jira）**。理由：tracker 的單噪音太高，
而「需要動程式碼」的部分通常已經被收斂成 GitHub issue（標題帶 tracker 單號，格式見
`tracker.ticket_ref_pattern`）——從 GitHub 接手等於拿到已經是工程師視角的輸入。
（`fetch_unanswered.sh` 是 ClickUp 版的「我還沒回的單」抓取器，供需要時另外使用。）

跟 `bug-dive` 的差別：那支是**一張單、有人在旁邊**，可以停下來等你跑 SQL；
這支是**多項、沒人在旁邊**，不能等。規則不是「缺資料就停」，而是
**「缺資料就把缺口寫清楚，然後把不依賴那份資料的結論先做完」**。

輸出到 stdout（呼叫端會 append 進報告檔）。**全程唯讀**：不改檔、不 commit、
不留言、不開 PR、不 merge。回覆草稿只是文字。

Config: `~/.config/chill-work/ticket-triage.yaml`（private, not in the repo）。先讀它的
`approval_gate`——本 skill 不會走到需要核可的步驟，因為它不做任何寫入。
Config keys: `repo.root`, `repo.slug`, `repo.prod_tag`, `gh.account`, `triage.repos`
(owner/repo 白名單), `triage.out_dir`, `tracker.ticket_ref_pattern`, `ci.known_failures`
(專案特有 CI gate 名稱與其典型失敗型態), `spec.locations`, `domain.identifiers`.
腳本也可以完全用環境變數驅動（見 `run.sh` 開頭）。

Setup: `run.sh` 是排程進入點；`com.example.ticket-triage.plist.template` 把 `@HOME@` /
`@SKILL_DIR@` 換成實際路徑後放進 `~/Library/LaunchAgents/` 即可（macOS）。

---

## 輸入

一份 JSON array，每筆是 `fetch_github_inbox.sh` 已經分好桶的項目：

```
{repo, kind: "pr"|"issue", number, title, url, bucket, next, priority,
 merge_state, failed_checks[], unresolved_threads, thread_paths[], updated}
```

**只有需要查程式碼的桶會進來**（機械類如「缺 reviewer」已在 shell 端處理完）。
每項預算最多 ~15 次工具呼叫；超過就把當前結論寫出來、標 `調查未完成`，換下一項。

## 依桶決定做什麼

| bucket | 要產出什麼 |
|---|---|
| `CI 紅` | 讀 `gh pr checks` / `gh run view` 找出**哪一個 check、哪一行**失敗，判定屬於哪一類（`ci.known_failures` 列的已知型態，如 runner 磁碟不足／產生檔漂移／架構 ratchet 成長；或真的測試紅），給修法 |
| `有衝突` | `gh pr diff` 看衝突面，說明是「單純 rebase」還是「語意衝突」，後者要指出哪兩邊改了同一條路徑 |
| `有未回覆的 review 意見` | 讀 thread 內容 + 對應檔案，判斷 reviewer 說得對不對，**產出可直接貼的回覆草稿**（同意就說怎麼改，不同意就給證據） |
| `有人在等我回` (issue) | 讀最後一則留言在問什麼，照下面流程排查後產出回覆 |
| `未動工` (issue) | 完整排查：規格 → trace → 三段式輸出 |
| `值得 review` | 見下方「PR 審查」段 |

---

## PR 審查（`值得 review` 桶）

輸入已經幫你算好 `logic_lines`（扣掉產生檔、測試、資料後的實質邏輯行數）與
`top_files`。**只審實質邏輯**，產生檔（DI 產物／mock／lockfile／ratchet baseline）與
純資料檔逐行看沒有價值。

```bash
gh pr diff <n> --repo <repo>          # 完整 diff
gh pr view <n> --repo <repo> --json title,body,files
```

**輸出要同時包含兩種東西**，缺一不可：

1. **這個 diff 做對了什麼** — 明確寫出你確認過沒問題的部分（用了正確的
   operator、tx 隔離級別符合假設、mock 重生乾淨…）。這和找 bug 一樣有價值：
   省掉人重新確認的時間。
2. **findings** — 每條要有 file:line、觸發條件、後果。

### 硬性紀律（來自人工驗證 agent 審查結果的教訓）

- **findings 是「值得查的假設清單」，不是「待辦修正清單」。** 實測 4 條裡有
  1 條機制正確但 file:line 指錯檔（說在 service 層，實際在 entity 層）。
  所以每條都要寫清楚「我從哪個檔案的哪一行讀到這個結論」，讓人能核。
- **推測要標成推測。** 「currently unreachable」「這條我沒驗」都要明寫。
- **不要為了湊數而報。** 沒找到就寫沒找到——多數 PR 是對的。
- **絕對不做**：不貼 PR comment、不改任何檔案、不 merge。你的輸出只是文字。

### 長壽業務 codebase 特別容易出事的地方

併發與交易（鎖順序、冪等、`RowsAffected` 的假設）、同一欄位的多條 write path
（v1 vs v2、create vs modify、UI 表單 vs API）、金額欄位用 float、
terminal state 的處理、migration 的交易語意。優先往這些方向看。

---

## 排查流程（`未動工` / `有人在等我回` 用）

### 1. 讀完整項目
```bash
gh issue view <n> --repo <repo> --json title,body,comments,labels
gh pr view <n> --repo <repo> --json title,body,comments,reviews,files
```
抽出：症狀、`domain.identifiers` 列的識別碼（紀錄號、tenant id、幣別、API path、金額）。
標題若帶 tracker 單號（`tracker.ticket_ref_pattern`），寫進報告方便回溯。

**先分類，寫在最前面**：
- **等技術結論** → 進 2–4，做完整排查
- **等決策**（要不要做、選哪個方案）→ 不排查，直接草擬決策重點，跳到 5
- **不是我的球**（等別人回、只是被 cc）→ 一行帶過

### 2. 規格（不可跳過）
```bash
rg -c "<關鍵字>" <repo.root>/<spec dir>/ | sort -t: -k2 -rn | head
rg -n "<關鍵字>" <repo.root>/<spec dir>/<挑中的檔案> | head -20
```
引用**哪份文件、哪一段**，並判定 A/B/C：
- **A 實作違反規格** → 繼續 trace
- **B 規格未涵蓋** → 這是 PM 決策不是 bug，草擬問題後跳到 5
- **C 規格已變更、實作是舊版** → 標出兩版差異

規格找不到就明寫「spec 目錄內查無」，不要用程式碼反推意圖當成規格。

### 3. Trace（在**已部署的 tag** 上，不是 main）
```bash
git -C <repo.root> show <prod_tag>:<path/to/file>
```
長壽 codebase 的慣性缺陷是**「一條 write path 改了、另一條沒改」**（v1 vs v2、
detail vs overview endpoint、create vs modify、表單 vs API）。必須**列舉完**：
```
write paths: <file:line> ✅已檢查 / <file:line> ✅已檢查
read  paths: <file:line> ✅已檢查
```
沒檢查的路徑要列出來並標 `未檢查`。**「我只看了一條路徑」和「只有一條路徑」是
完全不同的兩件事，不准混為一談。**

### 4. 切開「已證實」與「待查」

這是這支 skill 的核心。三段固定：

**已查證** — 每條都要有 `<file:line>` 或 spec 段落。沒有證據的推測不准放進來。

**待你查（我打不到）** — 每項必須寫「這個答案會改變什麼結論」，否則不要列：
```
Q1 SQL: SELECT ... WHERE record_no='<紀錄號>' AND tenant_id='<tenant>';
   → <欄位> 為 NULL 表示假設①（寫入漏接）
   → 有值但 API 回 0 表示假設②（讀取/序列化）
Q2 外部: error tracker <query> / object storage <path> / 客戶端設定 <哪一頁>
```
可寫的來源：production DB、error tracker、object storage、客戶端設定、其他服務的 runtime log。
**使用者不一定有 prod DB 直連——SQL 可能要轉給有權限的人跑，所以每句要能單獨執行、
不要依賴前一句的結果。**

**不依賴待查項的結論** — 「Q1 不論答案為何，`xxx:123` 這條 write path 都沒有
寫入該欄位」。這段是這支 skill 的價值所在；空著代表這次排查沒產出。

### 5. 產出

每項一個區塊，控制在 ~25 行：

```
### <repo>#<number> <標題> — <url>
桶：<bucket> ｜ 分類：<等技術結論/等決策/不是我的球> ｜ 來源單：<tracker 單號 或 無>

規格：<文件/段落> → A/B/C
根因（暫定）：<一句話> 證據：<file:line>
未檢查的路徑：<列出，或「無」>

待你查：
  Q1 ...（→ 影響什麼）
待查也不影響的結論：
  - ...

建議回覆／下一步：<2–3 句，可直接貼進 issue 或 PR——草稿，未張貼>
```

最後一行總表：

```
## 摘要 YYYY-MM-DD
| 項目 | 桶 | 需要你做什麼 |
```

---

## 硬性規則

1. **每個結論都要能指到 file:line 或 spec 段落。** 指不到就寫「未查證」，
   不要用「應該是」「推測」帶過。
2. **不確定 A/B/C 就標 `規格判定不明`**，不要賭。賭錯整項的方向就廢了。
3. **不要宣稱做過沒做的事**（沒跑的測試、沒讀的檔案、沒驗的資料）。
4. **不要重複 shell 已經算出來的東西**——桶和「下一步」已經在輸入裡，
   你的工作是往下挖，不是複述。
5. 任何寫入動作（留言、開 PR、merge、改狀態、改檔）**一律不做**，只產草稿。
