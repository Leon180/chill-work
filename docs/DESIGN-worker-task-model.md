# DESIGN：worker 任務模型（chill-work）

> 2026-10-14・c6332309・**只有設計、不實作**（Leon 決策 3024adbe7d16 選「設計」；決策 a8d05051217c 選 A「分期做」）。
> **修訂 2026-10-14（對抗式審查後）**：審查結論「需重新設計」（review-design.md）。重寫 §4.1–§4.5、§5.6（新）、§6、§9、§11、§12、§14–§16，新增〈審查與修訂〉與 §17〈延後／待量測〉；第 1 期改為**第 1a 期**（shadow）＋½ 天 spike。
> 證據等級：🟢 本 session 實測／讀過原始文件　🟡 推論、估算或**自訂的設計參數**　🔴 未查證（不作為建議依據）。引文標「近逐字」者為網頁擷取工具取得、公開引用前要再核。
> 來源規則（Leon：「要確認真實性」）：每個外部主張附**親自打開過**的一手來源；記不清、沒打開的標 🔴，不拿來推薦。
> 研究底稿：research-patterns.md（8 痛點＋階層）、research-cc-sessions.md（session／subagent／權限）、research-bus.md（事件匯流）、
> research-frontier.md（前沿設計）、research-mods.md（mod 能力）、inventory.md（現有元件盤點）。指標倉 id（`orch_mail.py get <id> --tldr`）：
> patterns `a08f037d1a5aab4f`、cc-sessions `2357cddc2b4e9724`、bus `d58c3ecd11b65fd7`、frontier `828e2827c59d69ba`、mods `84f5575752d204e0`、inventory `ab94b9ab9ffc6b04`。

## 0. TL;DR

1. **兩根主軸**（Leon 定）：(a) 用作業系統當骨架——worker＝CPU／process、規格與 repo＝disk、指標倉＝RAM、context＝暫存器、事件匯流＝channel、orchestrator＋dispatch＝排程器、角色＝特權環、決策＝中斷、對外動作＝syscall；(b) chill-work 拆成 **System**（狀態、排程、契約、權限、匯流、轉接器）與 **UI**（面板、寵物、收件匣、mod 顯示），UI 只讀 System 的投影、只打明確端點。
2. **單一真相＝本機事件日誌**（第 0 期已上線：`orchestrator/event_bus.py`，SQLite）。但今天的表**裝不下任務事件**（沒有 payload、沒有串流版本；event_bus.py:37-50、:100）→ 第一步是 **schema 遷移**：加 `payload`／`stream`／`stream_ver`／`writer`，`UNIQUE(stream, stream_ver)`＝預期版本 append（§4.3）。任務寫入不再 fail-open：派工前的寫入 fail-closed、派工後的寫入 spool＋重放（§5.6）。心跳**不進日誌**（lease 檔）。外部系統（ClickUp／GitHub）只當觀測來源，不雙向同步。
3. **任務契約**：DoD＝驗證器自己評估的條件（True／False／Unknown，**缺＝Unknown≠通過**），有版本；**述詞參數由驗證器從任務自己的 worktree／分支推出**，worker 只能建議、驗證器檢查歸屬（§4.1）。worker 可**縮小**範圍或**拆分**（留紀錄），**擴大**一律要決策 id。終態三種：done／split／abandoned；**blocked 是可停放的非終態**（§4.2）。
4. **session 血統（P2）**：**任務 id 才是身分，session 只是一次 attempt**。原設計的「`--session-id` 釘住＋不帶旗標 resume」打錯靶——dispatch.sh 早就不帶旗標 resume，仍因 stop／resume 競態分岔（dispatch.sh:371-388）；而且文件寫明從 transcript resume 要**重新傳** `--settings`／`--add-dir`（sessions.md）＝醒來可能跑在 user 層權限。⇒ 先做 ½ 天 spike，再定叫醒方法（§4.4）。
5. **安全模型（誠實版）**：worker 樣板允許 `python3`／`python`／`node`（worker-settings.template.json:44-45、:60），deny 規則只比對工具呼叫的文字 ⇒「worker 不能自己開 session」「只有寫入閘門能寫 task 事件」「push 只到 LeonLi 分支」今天**都不是強制**。user 層 3,443 條 allow（含 `Bash(git push *)`、`Bash(git push origin main)`；🟢 本 session 計數）跨層合併進每個 worker。選項：a 角色只當標籤＋稽核／b 窄角色**整個拿掉 Bash**／c Claude Code 的 OS 沙箱（文件已開；要 spike）。建議：a 立即、c 進 spike、reader 可用 b；analyst 在沒有沙箱前等同 coder 信任（§6.4）。
6. **階層＋pull 式進度**：pull 原則保留（進度寫日誌、讀者自己拉、只有例外往上推）；manager／監督樹／預算切分**不排期**，等 `token_audit.py --session` 量測過閘門才做（§9）。估算的邊際節省只有 ~5.6k tokens／天 🟡。
7. **session vs subagent**：短、唯讀或只要結果回父層 → subagent；長、要自己的 worktree／權限邊界、要被叫醒或獨立驗證 → 新 session。subagent **繼承**父層權限，只能再收窄。（不變）
8. **每個 session 內的 mod＝per-process agent**：感測寫 **lease 檔**（不直接寫 DB），入口、顯示；mod 的執行面**不是**安全邊界（mod 能覆寫 deny，§10.3）。
9. **前沿設計**：第 1a 期只借兩樣——預期版本 append、冪等消費者（Azure Event Sourcing [F]）。步驟日誌、OTP 重啟、快照、補償事件、委派子集檢查、常駐核心區塊延後到 §17／第 2 期，各附觸發條件。不採用：Temporal 伺服器、CQRS 分庫、全面事件溯源、AIOS 式 kernel、密碼學 token。
10. **成本上限** 🟡：契約保留 `budget` 欄位但**只記不擋**；今天沒有任何機制能擋 `--bg` worker 的花費（`--max-budget-usd` 只在 -p 模式）。enforcer 設計延後（§12）。
11. **遷移**：第 0 期已做；**第 1a 期**＝schema 遷移＋`task.py` 閘門＋dispatch／auto_verify 寫 task 事件＋**shadow 模式**（舊檔仍是權威，每天比對）；另做 ½ 天 spike。之後各期依 spike 與量測結果，延後項見 §17。

**要 Leon 確認的**（§16）：第 1a 期範圍與驗收、spike 開跑（會起拋棄式 claude session）、角色的安全選項（a／b／c）、user 層 allow 清理要不要做、bus 寫不進去時派工要拒派還是 spool。

---

## 審查與修訂（2026-10-14）

審查：`~/.claude/jobs/c6332309/tmp/review-design.md`（subagent，effort=high）。結論 **REDESIGN NEEDED**：方向對（本機日誌當系統紀錄、三值 DoD＋版本、外部＝觀測、pull 進度），但 §4.4、§6、§4.2／§4.3 三個地基錯，而第 1 期全部蓋在上面。本修訂逐條處理如下；「已查證」欄是本次修訂親自做的查核。

| # | 嚴重度 | § | 審查發現（摘要） | 處置 | 本次查證 |
|---|---|---|---|---|---|
| 1 | blocker | §6.3／§6.4 | `Bash(claude:*)` deny 只比對字面；樣板允許 python3／python／node → `python3 -c "subprocess.run(['claude',…])"` 繞過，Edit／Write 路徑 deny 同理；user 層 >3,400 allow 合併進每個 worker | **重寫 §6.4**：誠實列出不強制項；選項 a／b／c＋建議；角色不進 1a。**部分修正審查的選項 b**：黑名單直譯器是開放集合（`make`、`awk`、`git -c …` 都能執行任意程式），改成「窄角色整個拿掉 Bash」 | 🟢 user 層 `permissions.allow` 3,443 條（Bash 3,226、MCP 12）、deny 0、`defaultMode: auto`；含 `Bash(git push *)`、`Bash(git push origin main)`、`Bash(git commit:*)`、`Bash(git add -A)`、`Bash(python3:*)`。樣板 :44-45、:60 允許直譯器。🟡 「python3 能起 claude」是推論，列 spike Q7 |
| 2 | blocker | §4.4、§11 P2 | dispatch.sh 已不帶旗標 resume 仍分岔，自述原因是 stop／resume 競態；文件說從 transcript resume 要重傳 `--settings`／`--add-dir` → 叫醒可能變成 user 層權限 | **§4.4 換成 spike＋已知事實**；任務層血統不依賴 session id；`--session-id` 移出 1a | 🟢 dispatch.sh:371-378、:388、:168、:409-416；🟢 sessions.md「What a resumed session restores」與 agent-view.md「What carries over」「Resuming … from your shell」本次親自開（近逐字見 §4.4）——兩頁說法涵蓋不同路徑，哪個適用於 `stop`＋`--bg --resume` 未寫 → spike |
| 3 | blocker | §4.3／§5.1／§8.1 | events 表沒有 payload（summary ≤200、payload_ref ≤300），沒有串流版本 → 存不下契約、做不到預期版本 append | **§4.3 先做 schema 遷移**（payload／stream／stream_ver／writer，`UNIQUE(stream, stream_ver)`） | 🟢 event_bus.py:37-50、:100-101；🟢 本機 SQLite 3.51.2 試跑遷移：舊列 stream＝NULL 不衝突，同串流同版本第二筆被 UNIQUE 擋下 |
| 4 | blocker | §4.1 vs §4.2 | blocked-external 列為終態卻有出邊；缺 verifying→blocked、U 停留、waiting_human→abandoned、verifying→abandoned | **blocked 改非終態**；終態三種；補邊與逾時；不變式改寫（§4.1、§4.2） | — |
| 5 | major | §4.2 不變式 1 | mod 用 sqlite3 CLI 寫 task.*；worker 可 `python3 -c "import sqlite3…"` 偽造 task.verified／done | 每筆事件記 `writer`；投影只收驗證器路徑的 task.verified；mod 改寫 lease 檔；**殘餘風險明寫**（§4.3） | 🟢 `~/.claude/event-bus.sqlite3` 權限 `-rw-r--r--`、同 uid |
| 6 | major | §6.4 push 列 | hook 只擋 main／master／force／delete／mirror；LeonLi 規則只在 next_action.py；mod 的 tool.check 能核可被非 managed hook 擋下的呼叫 | 改 ⚠️ 部分；TCB 註記擴大到 hooks 與 worker 可寫的設定檔（§6.4、§10.3） | 🟢 把 hook 當黑盒餵輸入（`CHILL_GUARD_STRICT=1`）：`git push origin develop` rc=0、`git push` rc=0、`python3 -c "…['git','push','origin','main']"` rc=0；`git push origin HEAD:main`、`git -C /x push origin main` rc=2。規則在 block-dangerous-git.sh:102-117；分支規則 next_action.py:56 |
| 7 | major | §0.9／§12／§6.3 | 預算只宣稱沒設計：`--bg` 沒有 harness 上限；mod 讀得到 tokens 不是 USD | §12 標 🟡、**enforcer 明確延後**並寫出兩個候選設計與觸發條件 | 🟢 cli-reference `--max-budget-usd`「(print mode only)」本次重開 |
| 8 | major | §11 P1、§9.3 | Notification `permission_prompt` 對 `--bg` 會不會觸發未證實，卻當主要方案 | 改 🔴；主要＝輪詢 `claude agents --json` 的 `waitingFor` | 🟢 agent-view.md：Notification hook 以 `agent_needs_input` 觸發，但前提寫的是「While agent view is open」（近逐字）——關著時沒寫 → 仍 🔴 |
| 9 | major | §5、§15 | 系統紀錄刻意 fail-open；`synchronous=NORMAL` 斷電可能掉已 commit 的交易；backup.sh 沒備份它 | 新增 **§5.6**：task 寫入 fail-closed／spool＋重放、改 FULL、每日線上備份、復原程序 | 🟢 event_bus.py:26、:72；tracking_bus.py:9、:65-67；backup.sh:68-69 只同步 skills/dispatch 與 memory；🟢 sqlite.org/pragma.html（本次開）：WAL＋NORMAL「might roll back following a power loss or system crash」（近逐字） |
| 10 | major | §1.1 P3、§4.1 | 述詞參數來自 worker 的 claim；派工時沒有 PR → `pr_state` 填不出；低估了今天已有的 `--require`／`--expect` 與 `ok=None` 第三態 | §4.1 加**參數綁定**（驗證器自取定位、worker 建議要過歸屬檢查）；§1.1 改寫現況 | 🟢 verify.py:24-28、:212-246、:249-260、:307-315；dispatch.sh:143 |
| 11 | major | §14 第 1 期 | 隱藏相依：沒心跳的租約、要第 3 期視圖的「完整時間線」、決策／mail.state 進匯流卻沒雙寫、`--session-id` 未驗、步驟日誌 | **第 1 期換成審查提出的第 1a 期（原樣）**＋驗收＋spike；其餘移到後期或 §17 | — |
| 12 | major | §9／§9.5 | 階層理由弱（邊際 ~5.6k tokens／天 🟡），多 agent ~15× tokens | §9 整節**不排期**，閘門＝`token_audit.py --session` 量測 | 🟢 token_audit.py:613 有 `--session` |
| 13 | minor | §15 | 每次 PostToolUse 寫心跳＝每次開子行程；sqlite3 CLI 預設 busy timeout 可能是 0 | 心跳改 lease 檔（節流 ≥60 s 🟡），一個 ingester 只把**轉移**寫進日誌；mod 不再用 sqlite3 CLI | 🔴 sqlite3 CLI 預設 timeout 未查（設計已繞開，不依賴它） |
| 14 | minor | §3.2／§5.5 | `dispatch/events.py` 不存在 | 改成 `eval/events.py`，並註明 dispatch.sh 呼叫的是 `~/lab/orch-tools/eval/events.py` | 🟢 dispatch.sh:133；repo `eval/events.py` 存在 |
| 15 | minor | §10.1／§15 | repo 的 chill-guards 沒有 tool.call；「dev-mod」在哪不清楚 | 找到了：fail-open 的 Bash `tool.call` 只在另一個 session 的 dev-mod（`~/.claude/dev-mods/261c2659…/chill-guards`，v0.1.0）；已安裝 0.2.0 與 repo 0.2.1 都沒有。worker 層 git 守門是 **settings hook，5a1bdea 起 fail-closed**（§10.1、§10.3、§15 改寫） | 🟢 grep：只有 261c2659 的 register.tsx 有 tool.call；repo register.tsx 只註冊 classic.Stop／session.measure／session.start／command.run；樣板 :181-192 |
| 16 | minor | §5.3／附錄 A | Kreps 標 [F] 但讀的是鏡像 | §5.3 改引 Fowler [F]；Kreps 留在 🔴 清單 | — |
| 17 | minor | §8 表 | 「依據的原文」欄其實是工具擷取 | 欄名改「依據（近逐字；Azure、Capsicum 逐字）」 | — |
| 18 | minor | §6.1／§9.3／§4.5 | 自訂參數沒標 🟡（角色預算、重啟 2 次／60 分 vs OTP 預設 1 次／5 秒、3 個優先帶） | 全部標 🟡；優先帶移到 §17 | — |
| 19 | minor | §4.3 | 沒有 task 事件的 dedup_key 規則；心跳列無上限 | `task:<id>:<kind>:<stream_ver>`；**補一條**：stream_ver 在事件產生時決定一次、重試與 spool 原樣送出，否則「不知道上次有沒有寫進去」的重試會寫出重複事件；心跳出日誌 | — |
| — | cut | §2.2、§5.4、§9、§4.5、§8.1 | 單一使用者不需要：page table、routes.json router、階層、優先帶、步驟日誌、進階事件溯源 | 全部移到 **§17**，各附觸發條件 | — |

**不同意或修正審查的地方**（都只是細化，沒有推翻）：
- **#1 選項 b**：審查寫「窄角色移除直譯器＋deny」。黑名單擋不完——樣板允許的 `Bash(go test:*)`、`Bash(make lint)`（:15、:58）會執行 worker 自己能改的測試碼與 Makefile，等於任意程式；user 層還有 3,226 條 Bash allow。改成以**工具類別**收窄：reader 的 role settings `deny: ["Bash"]`（整個 Bash 不可用；deny 不能被任何層的 allow 覆寫 [F]——唯一例外是已安裝 mod 的 tool.check，§10.3），而需要 python 的 analyst 誠實承認「沒有沙箱前＝coder 信任」。
- **#19 dedup_key**：照用審查的格式，但補上「stream_ver 只決定一次」的規則（理由見表）。
- **第 1a 期第 4 點「缺必備 claim＝U」**：同意（k8s：absent＝Unknown [F]）。但今天的 verify.py 把漏列算**不符**（:307-315）、auto_verify 記 `fail`／`no_claims` 並隔離——shadow 期這是一類「已解釋的差異」，比對工具要認得，不能算進驗收 (5) 的「未解釋差異」。

---

## 1. 背景與範圍

### 1.1 八個痛點（orch-work 整理）＋今天的實況 🟢

| # | 痛點 | 今天的元件 | 實況（2026-10-14） |
|---|---|---|---|
| P1 | worker 卡在權限提示沒人發現 | wake_stuck.py（閒置 ≥900s＋CPU<1.0 的外部猜測）、面板 liveness | 靠猜；`claude agents --json` 已經直接給 `state: blocked`／`waitingFor: "permission prompt"`（research-patterns §1，[F]） |
| P2 | `--wake`／resume 分岔 session | dispatch.sh `--wake`：`claude stop` → 固定等 12 秒 → `--bg --resume <uuid>`（**已經不帶旗標**，:376-388）→ 分岔就停掉複本、回原 worktree 用同一套旗標改派（:393-406、`_wake_relaunch` :233） | 腳本自述分岔原因是 stop／resume 競態（:371-375）；複本跑在預設權限（:168）；接回後有沒有載入 worker settings 只有間接證據（:409-416）。沒有「一個任務一條血統」 |
| P3 | 驗證 worker 宣稱（CLAIMS 常缺） | verify.py 8 種斷言、auto_verify Stop hook、no_claims＝隔離 | 必備**種類**已由派工指定（`--require`／`--expect`，漏列＝不符，verify.py:249-260、:307-315），`ok=None`（驗不動）已是第三態（:311-313）；但述詞**參數**（PR 號、sha、path）取自 worker 的 claim（:24-28、:212-246），派工時也填不出 PR 號（dispatch.sh:143） |
| P4 | 佇列／容量 ad hoc | capacity.py：每任務一檔、整數 priority、--drain、hwmon 閘門 | 沒有租約（拿走的任務掛了不會回佇列）、沒有失敗上限 |
| P5 | 任務間沒有依賴圖 | intent 有 `after[]` 欄位但沒人用來排程 | --drain 不看依賴 |
| P6 | 任務狀態散落 | inventory.md 數到 **~12 處**（intent、queue、verify、closed、inbox、orch-mail＋states、決策檔、registry、instance tag、spawn requests、jobs/state.json、CLAIMS／NEXT_ACTION） | 沒有任何一處追蹤任務整個生命週期 |
| P7 | 報告 context 膨脹 | orch-mail 指標倉＋狀態（今天上線） | 今天 24 份報告，內文平均 8,089 bytes、TL;DR 780、指標 182 🟢——指標倉已解大半，剩「形狀」與「誰該讀」 |
| P8 | worktree 累積 | worktree_sweep.py（dry-run＋sha256 封存後 remove） | 一次清 105 個／38.3 GB 還卡在權限，Leon 要手動跑 |

### 1.2 workingbad 的結論（沿用評估，不重做）
workingbad 是「本機語意工作記憶」，不是 worker 編排框架；8 痛點 0 個完整解、3 個部分、5 個沒碰。**只借概念**：型別依賴邊＋ready-set、單一寫入閘門、append-only＋supersede 歷史、失敗記錄停在哪一步。本設計全部吸收在 §4。

### 1.3 不在範圍
不換語言（維持 Python stdlib＋shell）、不引入伺服器型元件（Kafka／Postgres／Temporal 叢集）、不改 Claude Code 本身。

---

## 2. 主軸一：作業系統對照（課本骨架）

| OS 概念 | chill-work 對應 | 現有元件 | 本設計補什麼 |
|---|---|---|---|
| 磁碟 | wiki／規格／memory／repo、orch-mail 冷資料 | 檔案系統、git | 索引層（page table）——**延後**（§2.2、§17） |
| RAM／heap | orch-mail（內容定址、只寫一次） | orch_mail.py | 狀態（delivered／relayed／attached／closed，今天上線） |
| 暫存器 | context window | ctxguard（只管 orchestrator） | 每個 worker 也有 context% 感測（§10 mod） |
| swap | handover 文件 | ctxguard 的 handover 規則 | handover 文件的指標放進下一個 `task.attempt` 的 payload（第 1b 期起；不另設事件） |
| page-in | `get <id> --tldr／--section` | orch_mail.py get | 分層讀：標頭 → 條件表 → 內文（§4.6） |
| process | worker session | dispatch.sh／orch.sh、`claude --bg` | 任務 id＝身分、session＝一次 attempt；叫醒方法待 spike（§4.4） |
| 位址空間 | worktree＋permission settings | `-w`、worker-settings.json、`--add-dir` | 由角色產生 settings（§6）；**今天不是隔離邊界**（直譯器＋user 層 allow，§6.4） |
| goroutine | subagent | Agent 工具 | 何時用 subagent vs session 的規則（§7） |
| channel | 事件匯流＋游標 | event_bus.py（今天上線） | 所有狀態變更走它（§5） |
| 排程器／kernel | orchestrator＋dispatch＋capacity | capacity.admit、--drain | 租約、依賴 ready-set（§4.5，第 2 期）；優先帶延後（§17） |
| 特權環 | 角色 | 單一 worker-settings | 角色＋只降不升（§6）；強制力取決於選項 a／b／c（§6.4） |
| 中斷 | 決策（要 Leon 拍板） | panel_decisions＋askguard | 擴大範圍要決策 id（§4.1）；升級規則（§9.2，延後） |
| syscall | 對外動作：push／PR／post／deploy | block-dangerous-git hook、NEXT_ACTION.json | 守門是文字比對、可繞（§6.4）；步驟日誌延後（§17） |
| supervisor | manager worker | （無） | 延後：量測過閘門才做（§9） |
| ECC | verify.py／auto_verify | 8 種斷言 | 契約條件三值化＋參數綁定（§4.1） |
| 驅動程式 | ClickUp／GitHub 轉接器 | panel tracking 引擎 | 轉接進匯流（第 0 期已上線） |
| 每個行程的 agent | session 內的 mod | chill-guards（askguard／ctxguard／statusline／token-audit） | 感測＋執行＋入口＋顯示（§10） |

### 2.1 類比在哪裡失效（設計時要記得）🟡
- **cache miss 很貴**：OS 的 page fault 是微秒；這裡一次 page-in 是幾百到幾千 tokens＋一回合延遲。⇒ 預設只給指標與標頭，內文按需；投影要預先算好（不要讓 orchestrator 自己翻日誌）。
- **CPU 不確定**：同樣輸入 LLM 會走不同路。⇒ 不能靠「重放」得到同一結果（Temporal 式 deterministic replay 不適用於 worker 本身，只適用於我們自己的控制邏輯）；驗證必須看**產物**，不看過程。
- **磁碟會過期**：wiki／規格／memory 被人改了、或描述的程式已經變了。⇒ 索引層要帶 `observed_at`＋來源雜湊、讀到時比對（索引層延後，§17）；memory 系統本身已規定「用前先查證」。
- **context switch 很貴**：換手＝重新載入上下文（幾萬 tokens；dispatch.sh:336-337 記的是 100–600K 前綴）。⇒ 少換手；叫醒盡量接回同一條 session（方法待 spike，§4.4）；讀者改讀投影，不輪詢。
- **沒有硬體保護**：deny 規則比對的是**工具呼叫的文字**；worker 能跑 `python3`／`node`／`go test` 時，同一個 uid 做得到的事都繞得過。OS 層的邊界只有 Claude Code 的 Bash 沙箱（macOS 用 Seatbelt，sandboxing.md [F]）或另一個 uid——§6.4。prompt 裡的規則只是慣例。

### 2.2 磁碟的索引層（page table）——延後
原構想：`knowledge-index`（key、位置、observed_at、sha256），dispatch 時給指標、來源雜湊變了標 dirty。單一使用者目前沒有「worker 依過期規格做錯」的實例，延後；觸發條件見 §17。

---

## 3. 主軸二：System／UI 拆分

### 3.1 原則
- **System 沒有 UI 也能跑**：所有狀態變更經由 System 的寫入閘門（CLI／函式）；面板關掉，orchestrator 與 worker 照樣運作。
- **UI 只讀投影、只打明確端點**：面板不直接讀 `~/.claude/jobs/*`、不自己拼狀態；寫入只透過 System 提供的命令（今天的 `/api/decisions/<id>/answer`、`/api/mail/<id>/state`、`/api/open-items/ack` 都已是這個形狀）。
- 符合「單一畫面做完所有動作」：UI 是一個，System 的投影可以有很多個讀者（面板、寵物、狀態列、orchestrator）。

### 3.2 目前的檔案歸屬（🟢 依 repo 現況）

| 歸屬 | 檔案（主要） |
|---|---|
| **System／狀態與匯流** | orchestrator/event_bus.py（新）、orchestrator/orch_mail.py、panel/panel_decisions.py（決策檔＋CLI）、dispatch/inbox.py（intent、closed）、eval/events.py（eval 事件流；⚠️ dispatch.sh:133 實際呼叫的是 `~/lab/orch-tools/eval/events.py`，不是 repo 這份） |
| **System／排程與派工** | dispatch/dispatch.sh、orchestrator/orch.sh、dispatch/capacity.py、dispatch/wake_stuck.py、dispatch/instances.py、orchestrator/orch_instance.py、spawn_requests.py、watchdog.sh |
| **System／契約與驗證** | dispatch/worker-contract.md、dispatch/verify.py、verify_rules.py、auto_verify.py、next_action.py |
| **System／權限** | dispatch/worker-settings.template.json、settings_overlay.py、hooks/block-dangerous-git.sh、hooks/block-cd.sh |
| **System／轉接器** | panel/tracking_sources.py、tracking_bind.py、tracking_notify.py、tracking_poll.py、tracking_tree.py、tracking.py（引擎）、tracking_bus.py（新）、dispatch/clickup_watch/、dispatch/clickup.py、panel/progress*.py |
| **System／資源** | orchestrator/hwmon*.py |
| **System／mod 執行面** | mods/chill-guards：askguard、ctxguard（Stop hook）；hooks/deliver-inbox.sh |
| **UI** | panel/panel.html、panel/js/*、panel/panel.py 的 HTTP 層、panel/open_items.py（投影→畫面列）、panel/panel_mail.py 的閱讀／評論層、pets/、mods 的 statusline／digest 顯示 |

⚠️ 混在一起的地方：panel/panel.py 同時是 HTTP 層與部分狀態邏輯（`_answer_with_review`、`do_tell`）；tracking 引擎（System）住在 panel/ 目錄、跑在面板行程裡——**面板關掉就不追 ClickUp**，違反 3.1 第一條。

### 3.3 介面
- **事件 schema**（System→所有讀者）：§5.1＋§4.3 遷移後的 `event_bus.events` 表。
- **投影 API**（System→UI）：`/api/open-items`（A-1）、`/api/tasks`（新：任務清單；樹與 rollup 隨階層延後）、`/api/decisions`、`/api/mail`。投影由 System 的純函式算（open_items.build 已是），HTTP 層只轉送。
- **命令**（UI→System）：`task.amend`、`decision.answer`、`mail.state`、`reply.ack`……一律「驗證 → 寫事件 → 回結果」，HTTP 與 CLI 共用同一個函式（workingbad 的「單一寫入閘門」）。

### 3.4 遷移（目錄層級）
1. 建 `system/`（或沿用 orchestrator/ 當 system 套件根），先搬**沒有 HTTP 依賴**的：event_bus、orch_mail、tracking_* 引擎＋轉接器、open_items（投影）。panel/ 只留 HTTP＋前端。
2. tracking 引擎從面板行程拆成獨立的 launchd 常駐（`system-poller`），面板改讀匯流投影。⚠️ 需 Leon 同意改 launchd。
3. panel.py 的狀態邏輯（do_tell、_answer_with_review）搬到 system 的命令層。
每步都是「搬檔＋改 import＋測試照跑」，可單獨回退。

---

## 4. System：任務模型

### 4.1 任務契約（task contract）

```yaml
task: t-20261014-0007          # 任務 id（不是 session id；一個任務可能換過幾條 session＝幾次 attempt）
contract_version: 3            # 每次修訂 +1；驗證結果帶 observed_version，落後＝過期（視同 U）
title: "86eyuzf78 預付單視角 Y 即時計算"
owner: orch-work               # 誰對結果負責
role: coder                    # §6；第 1a 期只記錄、不影響 settings
parent: null                   # 階層延後（§9）；1a 一律 null
goal: "…一段話…"
inputs: [mail:5db6f62123efd6e5]          # 指標，不是內容
repo: example-org/example-repo           # 驗證器的定位起點；派工時就知道
dod:                           # kind＋綁定式；值由驗證器從任務推出（下面「參數綁定」）
  - {id: pr,  kind: pr_state,     bind: {pr: $task.pr},   want: {state: OPEN}}
  - {id: ci,  kind: checks_green, bind: {pr: $task.pr}}
  - {id: rpt, kind: file_exists,  bind: {path: $task.worktree/REPORT-86eyuzf78.md}, want: {min_bytes: 1500}}
scope_out: ["不改 ERP 契約"]    # 明寫不做的（縮小範圍時往這裡加）
budget: {attempt_wall_min: 120, task_wall_min: 480}   # 🟡 自訂值；只記不擋（§12）
deps: [{on: t-…-0005, type: blocks}]                  # 第 2 期才拿來排程（§4.5）
```
第 1a 期的契約直接由今天的派工參數組成：`--require` → `dod` 的 kind、`--expect` → `file_exists`、`--after` → `deps`（只記錄）。

**條件三值**（借 k8s conditions，research-patterns §3 [F]）：每條 DoD 的結果是 True／False／Unknown；**沒有資料＝Unknown**（k8s：「an absent condition is treated the same as Unknown」）；`done` 要求**全部 True 且 observed_version == contract_version**。Unknown 在面板上顯示「未驗證」，永不顯示成通過。不採用 GitHub「skipped＝success」的語意（同節 [F]）。

**今天已經有的**（🟢，不要低估）：必備**種類**由派工指定、漏列算不符（verify.py:249-260、:307-315）；`ok=None`＝「驗不動」已經是第三態（:311-313）；auto_verify 再把「只有 CI 待跑」分成 `awaiting_ci`、超過 6 小時變 `ci_stale`（auto_verify.py:32-41、:63）。缺的是兩件事：(1) 結果沒有綁到任務與契約版本；(2) **述詞參數來自 worker 的 claim**——PR 號、sha、path 都是 worker 寫的（verify.py:24-28；load_claims :212-246 只注入 `_cwd`／`_expect`），所以 worker 可以拿別人的 PR 交差，而派工當下也填不出 PR 號（dispatch.sh:143：「剛派出去必然還沒有」）。

**參數綁定**（第 1b 期）：DoD 只寫 kind＋綁定式；驗證器每次驗證時從任務自己的定位推出值。worker 在 CLAIMS.jsonl 裡寫的值只是**建議**，驗證器先檢查它屬於這個任務，才拿來比對。

| 綁定 | 驗證器怎麼取 | worker 建議值的歸屬檢查 |
|---|---|---|
| `$task.worktree` | 該任務最新 attempt 的 worktree（今天 `inbox._job(jid)` 的 worktreePath） | — |
| `$task.branch` | `git -C <worktree> rev-parse --abbrev-ref HEAD`，第一次取到時寫 `task.bound{branch}` | 之後分支變了＝相關條件 U（列出待人判，不自動信新分支） |
| `$task.repo` | 契約的 `repo`；沒寫就問 worktree 的 origin（現行 `_pr_repo` verify.py:72-83） | 建議的 repo ≠ → 拒收 |
| `$task.pr` | `gh pr list --head <branch> --repo <repo> --state all`：0 筆＝U（還沒開）、>1 筆＝U（列出待人判） | 建議的 PR 的 headRefName 必須 == 任務分支、repo 相同；否則該建議記 `rejected`，條件仍用推出的值 |
| `$task.head` | worktree 的 HEAD | 建議的 sha 必須是任務分支的祖先或相等 |
| path | 相對 worktree 解析 | realpath 必須在 worktree 或該任務的 `--add-dir` 之內 |

**三值對照**（第 1a 期起，auto_verify 寫 `task.verified` 時）：`ok=True`→T；`ok=False`→F；`ok=None`→U；`checks_green` 只有待跑、沒有失敗→U（今天是 `ok=False`＋`awaiting_ci`）；`na`（本機合併 repo 的 `no_unpushed`，verify.py:161-162）→T 並註記；**漏列的必備項→U**（今天算不符——shadow 期這是已解釋的差異）。第 1a 期仍用 claim 給的參數，綁定在 1b。

**修訂規則**（append-only＋supersede）：
| 修訂 | 誰可以 | 怎麼記 |
|---|---|---|
| 縮小範圍（移掉 DoD 條件、加 scope_out） | worker 自己（`task.py amend --remove …`） | `task.amended{from_v, to_v, diff, by, reason}`；回報裡要列出 |
| 拆分（產生子任務，原任務變 split） | worker／orchestrator | `task.closed{end: split, children:[…]}`；子任務各自有契約；父任務進 **split 終態**，「目標達成沒」是子任務的投影，不是父任務的 DoD |
| 擴大範圍（加 DoD、加預算、升角色、對外動作） | **只有決策**（Leon） | `task.py amend --add … --decision <id>`；沒帶決策 id → 拒絕並寫 `task.rejected{op, reason}`（第 1a 期就做） |
| 修正錯字／說明 | 任何人 | 不加版本（只改 title／goal 文字的事件） |

⚠️ 「只有決策能擴大」今天是**閘門程式的檢查**，不是 harness 強制：worker 能跑 python3，就能繞過 task.py 直接寫 DB（§4.3 殘餘風險）。

**終態三種**（各留一份 orch-mail 報告，報告 ref＝task id；終態不可離開）：
| 終態 | 條件 | 報告必含 |
|---|---|---|
| done | DoD 全 True（當前版本） | 條件表、產物指標 |
| split | 已拆成子任務 | 子任務清單與各自契約 |
| abandoned | 前提不成立／被取代／Leon 撤回／重開（新任務 `supersedes` 指向它） | 為什麼、留下了什麼（分支、worktree）、要不要清 |

**blocked 是可停放的非終態**：`blocked{reason, since, ref}`，reason ∈ external｜human_timeout｜unverifiable｜retries｜budget｜upstream｜permission_denied。不寫終態報告，只在 A-1 開一行（卡在哪、要誰做什麼、證據）；解除後回 ready（新 attempt）或 running（原 session 被叫醒接續）；Leon 可以把它 abandon。

### 4.2 狀態機

```mermaid
stateDiagram-v2
    [*] --> queued: task.created
    queued --> ready: 依賴全滿足（第 2 期；1a 沒有依賴排程＝立即 ready）
    ready --> running: task.attempt(session)
    running --> running: amended(縮小) / 新 attempt（叫醒、改派）
    running --> waiting_human: task.waiting(permission / decision)
    waiting_human --> running: 回覆 / 核可
    waiting_human --> blocked: 逾時 T_human（human_timeout）
    running --> verifying: Stop → auto_verify
    verifying --> verifying: 有 U 且未逾時（awaiting_ci 等）/ 契約修訂後重驗
    verifying --> done: 全 T @當前版本
    verifying --> running: 有 F 且重試未達上限（退回重做，新 attempt）
    verifying --> blocked: U 超過 T_unknown（unverifiable）/ F 且達重試上限（retries）
    running --> blocked: 外部卡住 / 權限被拒 / 預算
    running --> queued: 租約過期且 session 不在（第 2 期）
    running --> split: task.closed(end=split)
    blocked --> ready: 解除（reconcile 或 Leon）→ 下一個 attempt
    blocked --> running: 原 session 被叫醒接續
    queued --> abandoned
    ready --> abandoned
    running --> abandoned
    waiting_human --> abandoned
    verifying --> abandoned
    blocked --> abandoned
    done --> [*]
    split --> [*]
    abandoned --> [*]
```
ASCII 版（給 terminal）：
```
queued → ready → running → verifying → done
running ⇄ waiting_human
verifying → running          （F，重試未達上限；新 attempt）
verifying ↺                  （U 未逾時；契約修訂後重驗）
running → blocked            （外部／權限被拒／預算）
waiting_human → blocked      （超過 T_human）
verifying → blocked          （U 超過 T_unknown；F 達重試上限）
blocked → ready | running    （解除：新 attempt｜原 session 接續）
running → split
running → queued             （租約過期且 session 不在，第 2 期）
任何非終態 → abandoned；終態只有 done／split／abandoned
```

**逾時**（全部 🟡 自訂值）：
| 名稱 | 管什麼 | 預設 | 依據 |
|---|---|---|---|
| T_unknown | verifying 停在 U 的上限 | 6 小時 | 沿用今天的 `CI_STALE_SECONDS`（auto_verify.py:63，🟢 現值） |
| T_human | waiting_human 的上限 | 24 小時 | 🟡；今天沒有逾時，只有 capacity 的 `max_awaiting_human` 名額 |
| 重試上限 | verifying→running 的次數 | 2 | 🟡 |
| blocked | 不自動 abandon，A-1 顯示停放天數 | — | 放棄要 Leon 決定 |

逾時在**讀取時**算（投影的 view），不寫進投影表——投影才能刪掉重建後位元組一致（第 1a 期驗收 2）。

**不變式**：
1. task 串流的事件只經由 `task.py` 函式庫寫（dispatch.sh、auto_verify、CLI 都呼叫它），每筆記 `writer`；投影只接受 writer 屬於驗證器路徑的 `task.verified`。⚠️ 這是**程式慣例＋稽核**，不是強制——同 uid 的 worker 能直接寫 DB（§4.3 殘餘風險）。
2. 終態（done／split／abandoned）不可離開；重開＝新任務、`supersedes` 指向舊的。
3. blocked 一定帶 reason 與 since，而且出現在 A-1（第 1b 期起；1a 只在 `task.py show`）；不是終態，不寫終態報告。
4. 非終態任務同時最多一個有效 attempt（1a：由 dispatch 的派工流程保證；第 2 期：租約）。
5. done ⇒ 每個條件 T，且 observed_version == contract_version；契約一修訂，舊版本的驗證結果全部視同 U。
6. running 的 session 必須在 `claude agents --json` 看得到，或有可解釋的等待（第 2 期 reconcile 檢查；1a 只在 shadow 比對時列出）。

**第 1a 期實作哪些**：事件只有 created、attempt、amended（縮小）、rejected、verified、closed{done｜split｜abandoned}；queued／ready／waiting_human／blocked 在 1a 只是投影由事件與時間推出來的顯示，**沒有自動轉移**（shadow：舊檔仍是權威）。

### 4.3 資料模型（事件匯流裡的事件；投影是表）

**先做 schema 遷移**（第 1a 期第一步）。今天的 `events` 表沒有放內容的欄位：`summary` 截到 200 字、`payload_ref` 截到 300 字（event_bus.py:37-50、:100-101），也沒有「同一個實體的第幾筆」——契約、diff、條件表都存不進去，預期版本 append 也做不到。

```sql
-- PRAGMA user_version 0 → 1（可重跑：先查 user_version）
ALTER TABLE events ADD COLUMN payload    TEXT NOT NULL DEFAULT '';  -- JSON；上限 16 KiB 🟡，超過改放 orch-mail、payload 只留 {"ref":"mail:<id>"}
ALTER TABLE events ADD COLUMN stream     TEXT;                      -- 'task:<id>'；外部觀測事件（clickup／github）維持 NULL
ALTER TABLE events ADD COLUMN stream_ver INTEGER;                   -- 串流內 1,2,3…
ALTER TABLE events ADD COLUMN writer     TEXT NOT NULL DEFAULT '';  -- dispatch.sh｜task.py｜auto_verify.hook｜tracking｜panel …
CREATE UNIQUE INDEX events_stream_ver ON events(stream, stream_ver) WHERE stream IS NOT NULL;
```
🟢 本機 SQLite 3.51.2 試跑：既有列的 stream＝NULL 不衝突；同一串流同一版本的第二筆被 UNIQUE 擋下。

**預期版本 append**（Azure Event Sourcing：「reject an append if the stream changed since it was read」[F，近逐字]）：
```
BEGIN IMMEDIATE
  dedup_key 已存在 → COMMIT，回「已寫過」                     # 重試／重放：上次其實成功了
  v = SELECT COALESCE(MAX(stream_ver), 0) FROM events WHERE stream = ?
  v ≠ 事件產生時記下的 expected → ROLLBACK，回 Conflict(v)    # 真的有人先寫：重讀、重驗、產生新事件
  INSERT … stream_ver = expected+1, dedup_key = 'task:<id>:<kind>:<expected+1>', writer = …, payload = …
COMMIT
```
- **dedup_key＝`task:<id>:<kind>:<stream_ver>`**，而且 **stream_ver 在事件產生時決定一次**（產生時讀串流、記下 expected），重試與 spool 重放都原樣送出。**先查 dedup_key、再查版本**：順序反過來的話，「上次其實 commit 了」的重試會被當成版本衝突；若每次重試都重算版本，則會寫出重複事件。
- 冪等消費者：投影每列帶 `updated_seq`，`seq <= updated_seq` 的事件略過（research-bus 規則 2，沿用）。

**task 串流的事件**（`source=task`、`entity=stream=task:<id>`）：
| 期 | 事件（payload 欄位） |
|---|---|
| 1a | `task.created{contract}`、`task.attempt{session, worktree, launcher}`、`task.amended{from_v, to_v, diff, by, decision?}`、`task.rejected{op, reason}`、`task.verified{contract_version, conditions:{id:{s: T\|F\|U, why}}, run}`、`task.closed{end: done\|split\|abandoned, report, children?}` |
| 1b | `task.bound{branch, repo}`、`task.session_superseded{old, new, note}` |
| 2 | `task.waiting{what, ref}`、`task.blocked{reason, ref}`／`task.unblocked`、`task.lease_expired{session}` |

**心跳不進日誌**：每個 session 一個 lease 檔 `~/.claude/task-leases/<task>.json {session, renew_at, step, context_pct}`（形狀照 k8s Lease 的 renewTime [F]），mod 整檔覆寫（`$.fs.write`，research-mods E），節流 ≥60 秒 🟡。一個 ingester（`task.py reconcile`，掛在既有的 watchdog 週期上）只把**轉移**寫進日誌（例如 lease 過期、開始等權限）。日誌的量跟「狀態變了幾次」成正比，不跟工具呼叫次數成正比；mod 也不必開 sqlite3 子行程。

**writer 與偽造（殘餘風險，明寫）**：
- 每筆事件記 `writer`。投影只接受 writer ∈ {`auto_verify.hook`, `task.py verify`} 的 `task.verified`；其他來源的同類事件不套用，列在 `task.py check` 的「可疑事件」。
- 但 **writer 是自我申報，不是認證**。DB 是 `-rw-r--r--`、同 uid（🟢 ls）；worker 樣板允許 python3（:44）→ worker 能 `import sqlite3` 寫任何事件、填任何 writer，包括 `task.verified`／`task.closed{done}`。
- 偵測（第 1a 期就做）：auto_verify 寫 `task.verified` 時，把同一個 dedup_key 與條件雜湊也記進 `dispatch-verify/<jid>.json`；`task.py check` 兩邊對不上就告警。這把**安靜的**偽造變成**大聲的**，但擋不住同時改兩處（`dispatch-verify/**` 對 Edit／Write 有 deny，樣板 :140-141，python 繞得過）。
- 便宜的一步：樣板加 `Edit`／`Write` deny `~/.claude/event-bus.sqlite3*`，擋掉工具層的誤寫。
- 真正擋住要靠 §6.4 選項 c：沙箱裡的 Bash 寫不到 `~/.claude` 的「most of its contents」，而 hooks 在沙箱外跑、驗證器照常能寫（sandboxing.md [F，近逐字]）——event-bus.sqlite3 是否在受保護範圍內要 spike 確認。

**投影表**（同一個 event-bus 檔，可隨時從日誌重建；時間欄位一律取自事件的 `ts`，不放「投影當下」的時間，逾時在讀取時算）：
```
tasks(id PK, title, state, contract_version, role, owner, session, attempt, worktree, branch,
      blocker, next_step, updated_seq)
task_conditions(task, cond_id, status, observed_version, why, verified_seq)
task_edges(src, dst, type)            -- 第 2 期：blocks | informs | split_into
entities(entity PK, source, state_json, last_seq, reconciled_at)   -- ClickUp 單、PR 的現況（reconcile 寫）
```

### 4.4 session 血統與叫醒（P2）——先 spike，再設計

**原設計打錯靶**：原本寫「`--session-id` 釘住＋不帶旗標 resume」。但 dispatch.sh 的 `--wake` **早就不帶旗標**（:376-378 註解、:388 指令），仍然分岔；腳本自己的證據指向 **stop／resume 競態**：「`claude stop` 印完 stopped 時 bg-spare 還沒放手；立刻 resume 會被判成『還在跑』而分岔」（:371-375，立即接 2 次分岔 1 次、隔 11 秒成功），所以才固定 `sleep 12`。`--session-id` 擋不住這個競態。

**已知事實**（本次修訂親自開過的文件，引文近逐字）：
| 來源 | 內容 | 對我們的意義 |
|---|---|---|
| sessions.md〈What a resumed session restores〉 | 「Not every configuration flag from the original launch is restored. If the session depended on `--mcp-config`, `--settings`, `--plugin-dir`, `--fallback-model`, or directories added with `--add-dir`, pass them again when you resume」 | 從 transcript 接回、不帶旗標 → worker 可能跑在 **user 層設定**（3,443 條 allow、`defaultMode: auto`）＝**醒來權限變大** |
| agent-view.md〈What carries over when you background〉＋〈The supervisor process〉 | 旗標「carry through to the backgrounded session」；permission mode 與這些旗標在「the supervisor later stops and restarts its process」時保留；閒置約一小時的 done session 會被 supervisor 停掉，「the next time you attach or reply, the session resumes where it left off」 | supervisor 自己停／起的路徑保留旗標；**`claude stop`＋`--bg --resume` 屬於哪一條沒寫** → 🔴 待 spike |
| agent-view.md〈Resuming … from your shell〉 | v2.1.257+：`--resume <完整 id> --bg` 「either continues that session under the same ID, or starts a copy under a new ID and prints a `note:` line explaining why」 | 分岔時 CLI 會**說原因**——dispatch.sh 目前只 grep `started a copy`，沒存 `note:` 行 |
| sessions.md〈Resume a running background session〉 | v2.1.285 起，對**還在跑**的 bg session：不帶 `--bg` 是 attach 並把 prompt 當下一回合；「With `--bg` on the command line, the resume is a background dispatch instead」。attach 路徑在命令列有 `--settings`／`--permission-mode` 等設定旗標或管線／重導向 I/O 時不送、exit 1；`--bg` 派送路徑有沒有同樣限制沒寫明 | 也許根本不需要先 `stop`：對 done 但行程還在的 session 直接送下一回合，就沒有競態、也不會丟旗標（dispatch.sh:388 有 `< /dev/null` 重導向，spike 要一併看） |
| cli-reference.md | `--session-id`：「Use a specific session ID for the conversation (must be a valid UUID)」——沒提 `--bg`／resume；`claude respawn`：「Restart a background session, running or stopped, with its conversation intact」——沒提旗標 | 兩者對我們的用法都未證實 |
| dispatch.sh:168、:409-416 | 複本跑在預設權限（respawnFlags 是 `[]`）；接回後「有沒有載入 worker-settings」只能看 respawnFlags，間接證據 | 今天就有「醒來跑在別的權限」而不自知的風險 |

**不管 spike 結果如何都成立的設計**：**任務 id 是身分，session 是一次 attempt**。每次派工、叫醒、改派都寫 `task.attempt{session}`；分岔時寫 `task.session_superseded{old, new, note}`（把 CLI 的 `note:` 行存下來）。任務血統從此不依賴 session id 穩定。

**spike（½ 天，拋棄式 session＋拋棄式 repo；要 Leon 同意，因為會起 claude）**：
| # | 問題 | 怎麼量 |
|---|---|---|
| Q1 | `claude --bg --session-id <uuid>` 能用嗎？`agents --json` 的 id 是不是那個 uuid？ | 直接跑 |
| Q2 | `claude stop`＋不帶旗標 `--bg --resume <uuid>` 之後，worker settings 還在嗎？ | settings 裡放一條哨兵 deny（例如 `Bash(touch /tmp/spike-deny-*)`）與一條哨兵 allow；接回後各試一次；`--add-dir` 的目錄還能寫嗎；`CHILL_GUARD_STRICT` hook 還會擋嗎 |
| Q3 | `claude respawn <id>` 保留上述旗標嗎？ | 同 Q2 |
| Q4 | 不先 stop：對 done、行程還在的 session 直接 `claude --resume <uuid> --bg "<msg>"`——同一個 id？有沒有 `note:`？settings 還在嗎？ | 同 Q2；另測被 supervisor 停掉（閒置 >1 小時）的 session |
| Q5 | stop 後**重傳** `--settings`／`--add-dir` 再 resume：同 id 還是複本？ | 對照 dispatch.sh 2026-10-01 的「加旗標連續 3 次分岔」（:378）是否其實是競態 |
| Q6 | 分岔時的 `note:` 寫什麼原因？ | 收集 Q2–Q5 所有 `note:` 行 |
| Q7 | （安全，§6.4）worker 內 `python3 -c` 能起 `claude`、能寫 bus DB 嗎？`--settings` 開沙箱（`sandbox.enabled`、`allowUnsandboxedCommands: false`）後呢？沙箱下 `go test`、`git push`（這台 git 把 https 改寫成 ssh，backup.sh:30；文件說 plain ssh 不走沙箱 proxy）、`gh` 還能用嗎？ | 審查預期前兩項「能」；沙箱項是選項 c 的可行性 |

**依結果決定**（spike 前不實作任何叫醒改動）：
| 結果 | 叫醒方法 |
|---|---|
| Q4 同 id 且 settings 在 | 叫醒＝不 stop、直接 `--resume <uuid> --bg`；拿掉 `sleep 12`；被 supervisor 停掉的再看 Q2 |
| Q2 settings 在 | 保留現行 stop＋resume；把 `sleep 12` 換成輪詢（若 Q6 給得出可判斷的訊號） |
| Q2 丟 settings、Q5 同 id | 叫醒時重傳旗標 |
| 沒有任何方法同時保住 id 與 settings | 放棄接回：一律在原 worktree 用完整旗標改派（現行 `_wake_relaunch` 路徑），血統只靠 `task.attempt` |

### 4.5 租約與依賴（P4／P5，第 2 期）
- 租約＝lease 檔（§4.3）的 `renew_at`＋期限（預設 15 分 🟡，不超過單次嘗試的時間上限）。過期時先查 `claude agents --json`：`waitingFor: permission prompt` → waiting_human（不是死了）；session 不在 → 回 queued（attempt+1）；超過重試上限 → blocked（retries）。借 SQS visibility timeout（research-patterns §4 [F]）。
- 優先序：整數 priority 照舊；優先帶延後（§17）。
- 依賴：`graphlib.TopologicalSorter`（🟢 本機 Python 3.14 驗證：`prepare／get_ready／done／is_active／static_order`）在每次 drain 時從 `task_edges` 重建，只放 ready 的。邊的語意借 Airflow trigger rules（同節 [F]）：`blocks` 要上游 done；`informs` 上游任何終態即可；上游 abandoned → 下游 blocked（reason=upstream），不默默跑。

### 4.6 報告的形狀（P7 剩下的部分；第 2 期以後，不在 1a）
指標倉已把內文移出 context（今天 24 份報告：內文平均 8,089 bytes，指標 182 bytes 🟢）。剩下：
- **報告標頭 schema**（worker 交件時驗證）：`{task, contract_version, end_state, conditions:{…}, summary(≤120 字), next(一行), pointers[]}`；orchestrator 預設只讀標頭。
- **分層 page-in**：標頭（~60 tokens）→ TL;DR（~260）→ 指定段落 → 全文。依據：Anthropic「Effective context engineering」建議子 agent 回「condensed, distilled summary」並以輕量識別碼按需載入（research-patterns §7 [F]）。

---

## 5. System：事件匯流（bus／queue／cache）

Leon：「design bus, queue, cache liked thing to deal with different source message」。原則：**輕量、本機、不引入 Kafka 級元件**。第 0 期已上線（commit 594a7a7）。

### 5.1 進件層（ingest）：統一事件格式（對照 CloudEvents，research-bus [F]）
| 欄位 | 意義 | CloudEvents |
|---|---|---|
| seq | 單調遞增（SQLite AUTOINCREMENT，不重用）＝游標 | — |
| source | clickup／github／task／panel／worker／hwmon／decision … | source |
| entity | `clickup:task/86eyuzf78`、`github:org/repo#123`、`task:t-…` | subject |
| kind | comment、reply、status、ci、review；task 串流的 created、attempt、verified、amended … | type |
| actor／actor_self | 誰；是不是 Leon 自己 | 擴充 |
| ts | 來源端時間 | time |
| dedup_key | 來源端唯一鍵（UNIQUE）；task 串流用 `task:<id>:<kind>:<stream_ver>`（§4.3） | id（source+id 唯一） |
| summary／url／payload_ref | 一行摘要；連結；原始資料指標（快照／orch-mail） | dataref（擴充） |
| payload（第 1a 期新增） | JSON 內容，上限 16 KiB 🟡；超過走 orch-mail | data |
| stream／stream_ver（第 1a 期新增） | 預期版本 append 的串流與版本；外部觀測事件為 NULL | — |
| writer（第 1a 期新增） | 哪段程式寫的（自我申報，稽核用，§4.3） | 擴充 |

來源對照：
| 來源 | 轉接器 | 狀態 |
|---|---|---|
| ClickUp 欄位／描述／留言／串內回覆／附件 | panel tracking 引擎 → tracking_bus.publish | ✅ 第 0 期 |
| GitHub PR／issue 留言、review、CI、通知 | 同上 | ✅ 第 0 期 |
| 任務事件 | `task.py`（dispatch.sh、auto_verify 呼叫） | 第 1a 期（shadow） |
| 決策收件匣（建立／回覆／撤回）、mail.state | panel_decisions／orch_mail 寫入後 publish，**雙寫**（舊檔仍是權威，可回退） | 第 2 期 |
| worker 等待／lease 過期 | lease 檔 → ingester 只寫轉移（§4.3）；心跳本身不進日誌 | 第 2 期 |
| 部署（cd.yml run）、hwmon 警示 | progress.py、hwmon digest | 延後（沒有讀者需要前不接） |
| Slack | 未接 | — |

### 5.2 日誌與佇列語意（research-bus [F]）
- 只追加；`INSERT OR IGNORE` on `dedup_key`＝重送冪等；**至少一次**投遞（處理完才前進游標）。
- 寫入用 `BEGIN IMMEDIATE`（WAL 下讀升寫可能 SQLITE_BUSY，sqlite.org/lang_transaction.html [F]）；只放本機磁碟（WAL 不支援網路檔案系統，sqlite.org/wal.html [F]）。
- 訂閱者各自游標（`cursors` 表，只前進）；處理不了的進 `dead`（不擋游標，人工看）；**嚴格順序的投影**遇錯就停並告警，不丟 DLQ（DLQ 會破壞順序，SQS DLQ 文件 [F]）。
- 背壓：拉取式天然背壓（`LIMIT n`）；監看 lag＝`max(seq) − cursor`（`event_bus.py stats` 已提供）。
- 定期 `wal_checkpoint(TRUNCATE)`，避免讀者不斷時 WAL 無限長大（wal.html [F]）。

### 5.3 快取／狀態（投影）
- `entities`、`tasks`… 都是日誌的投影，可整個重建（Fowler「Event Sourcing」：事件日誌與狀態都能當系統紀錄、可重放重建，research-bus [F]；Azure：「Snapshots are an optimization, not a replacement for the eventstream」[F，近逐字]）。第 1a 期驗收：刪掉投影、重建，位元組一致。
- **reconcile**：定期全量拉（tracking 的深抓、dispatch board 對帳、`claude agents --json`）→ 跟投影比 → 差異寫成 `origin=reconcile` 事件（不直接改投影）。通知類訂閱者**忽略 reconcile 與重建**（Fowler 的 replay 危險 [F]）。
- TTL：外部實體的投影帶 `reconciled_at`；超過 2×輪詢週期沒更新 → 標「可能過期」。

### 5.4 路由（誰收什麼）——規則檔延後
今天活著的路由只有兩條，寫死在程式裡就夠：ClickUp 別人的 comment／reply → A-1「回覆 X」（open_items.from_replies，第 0 期）；同一事件 → 通知 orchestrator 一行（`PANEL_TRACKING_NOTIFY=1` 才開，26a5c6c；預設關）。第 1a 期不加路由（shadow：A-1 的驗證列仍來自 dispatch-verify，open_items.build 已有）；第 1b 期才把那些列改由 `task.verified` 投影產生。原構想的 `routes.json`＋router 訂閱者延後（§17）。

### 5.5 與既有元件的合併
| 既有 | 去向 |
|---|---|
| orch-mail | 保留為「RAM／內容倉」；大 payload 走它（claim-check）。狀態檔（states/*.jsonl）第 2 期**雙寫**成 `mail.state` 事件；舊檔維持權威直到比對一週零差異 🟡，回退＝停寫事件 |
| dispatch/inbox.py（intent、closed） | 第 1a 期：intent 照寫，同時寫 `task.created`（shadow）；closed 照寫，同時寫 `task.closed`。第 1b 期才把權威切到事件，inbox.py 退化成相容層 |
| dispatch-verify/（auto_verify 記錄） | 第 1a 期照寫，同時寫 `task.verified`，並記同一個 dedup_key（偽造偵測，§4.3） |
| jobs/<id>/inbox（訊息投遞） | 保留（Claude Code 的 Stop hook 投遞機制）；不進匯流 |
| dispatch-queue/ | 第 2 期改成 `tasks` 投影的 queued 狀態＋lease；--drain 讀投影 |
| clickup_watch（mirror.py） | 不接；它沒有排程。保留作為「需要時 agent 手動深挖」的工具；tracked.py 的「指派給我」概念已併進 tracking_bus |
| progress.py（任務進度、部署） | 延後（§5.1） |
| eval/events.py（eval 事件流；dispatch.sh:133 呼叫 `~/lab/orch-tools/eval/events.py`） | 不動。它是 ADR 0022 的量測資料，跟 task 事件重疊但讀者不同；第 1b 期後再評估是否改由 task 事件投影產生 |

### 5.6 耐久性與故障（task 寫入；第 1a 期）
今天的匯流**刻意 fail-open**（event_bus.py:26；tracking_bus.py:9、:65-67 吞掉例外只回錯誤字串）。對**觀測**事件這是對的：tracking 下一輪會重抓、dedup 保證不重複。對**系統紀錄**不行——寫丟一筆 `task.created`，任務就不存在。
- **派工前的寫入 fail-closed**：`task.created` 寫不進去 → dispatch.sh 拒派、印原因與「`DISPATCH_TASKS=0` 可暫時退回舊路徑」。此時還沒起任何 session，拒派沒有副作用。🟡 代價：shadow 期間匯流壞掉會擋住真實派工——旗標關掉就回到今天的行為。
- **派工後的寫入 spool＋重放**：`task.attempt`（session 已經起來了）、`task.verified`（Stop hook 只有 30 秒，樣板 :204）、`task.closed` 寫不進去 → 追加到 `~/.claude/task-spool.jsonl`（flock，單一檔保序）。`task.py` 每次寫入前先重放 spool；watchdog 週期也重放。重放用原 dedup_key 與 stream_ver（§4.3）→ 不重複；撞版本衝突 → 進 `dead`＋告警，不丟。
- **`synchronous=NORMAL` → FULL**（event_bus.py:72）：sqlite.org/pragma.html（本次開，近逐字）：WAL＋NORMAL「A transaction committed in WAL mode with synchronous=NORMAL might roll back following a power loss or system crash」；應用程式當掉則不會。量很小（每天數百筆以內 🟡），每次 commit 多一次 fsync 可以接受。🔴 文件沒寫這個 pragma 是每連線還是存在檔案裡——所以直接在 `connect()` 統一設，不依賴只在 task.py 的連線設。
- **備份**：dispatch/backup.sh 只同步 `skills/dispatch` 與 memory（:68-69），沒有 event-bus.sqlite3（也沒有 intent／verify 檔）。加每日線上備份（Python `sqlite3.Connection.backup`）到 `~/lab/backups/event-bus-YYYYMMDD.sqlite3`、留 14 份 🟡。**不推 GitHub**：裡面有 ClickUp 留言摘要；要不要異地備份由 Leon 決定（§16）。
- **復原程序**：(1) `PRAGMA integrity_check` 失敗或檔案遺失 → 停用 `DISPATCH_TASKS`、還原最近備份；(2) 重放 spool；(3) tracking 深抓重送外部事件（同 dedup_key 自動去重）；(4) 第 1a 期舊檔仍是權威，task 串流的缺口用 intent／verify／closed 檔補寫 `origin=reconcile` 事件；(5) 刪投影、重建、`task.py check`。

### 5.7 投遞：事件驅動叫醒＋`delivery: inbox|interrupt`（2026-10-15 追加；設計，未實作）
**實例**：Leon 對 28ae05ba 那份報告的整體留言（mail `ff11ab55300d8986`）放進收件匣後沒人看到——收件人閒置，Stop hook 永遠不會觸發。今天的投遞只有「下一次 Stop」一條路。

**機制（research-wake，官方文件；未在本機實測的標 🔴）**
| 機制 | 對工作中的 session | 對閒置／done 的 session | 對已停止（閒置 ~1 小時被 supervisor 停掉）的 | 誰能用 |
|---|---|---|---|---|
| SendMessage（cross-session） | 下一次工具呼叫之間送達，不打斷正在跑的工具 | 直接開新的一回合 | 送不到（沒有 inbox socket） | 只有 Claude session（orchestrator 可以；腳本不行） |
| Stop hook（deliver-inbox.sh，現行） | 回合結束時 | 不會觸發 | 不會觸發 | 檔案收件匣，誰都能寫 |
| PostToolUse `additionalContext`（新） | 下一次工具呼叫後就送（＝「下一輪」） | 不會觸發 | 不會觸發 | 同上 |
| `claude respawn <id>` | — | — | 同 id 接回 transcript、保留 `--bg` 設定（🟡 文件；**§4.4 spike Q3 要量**） | 腳本可以 |
| `asyncRewake` hook | — | 文件說 exit 2 會叫醒 Claude；**閒置時有沒有用 🔴**，進 spike | — | — |
| `claude --resume <id> "msg"` | **不要用在腳本**：I/O 被重導向或帶 `--settings` 等旗標時「sends nothing and exits with status 1」；兩個寫入者會交錯同一個 transcript | | | |

**SendMessage 的權限陷阱**：送件者與收件者的權限類別不同（bypassing vs prompting）→ 訊息**被扣住**，背景 session 沒有終端機時會一直扣到有人 attach。對策：worker／orchestrator 的 settings 加 `crossSessionInbound: "accept"`（樣板產生，§6.2）；訊息「never counts as your consent」——不能拿來答權限提示，這點正好是我們要的。

**設計**
1. **每封信有 `delivery`**：`orch_mail.py put --delivery inbox|interrupt`（預設依 kind）；面板留言／回答決策時有切換鈕。
   | 種類 | 預設 |
   |---|---|
   | Leon 回答決策 | interrupt |
   | Leon 對報告的留言 | **Leon 選**（面板切換鈕，記住上次選擇） |
   | fyi、hwmon 一般告警、ClickUp／GitHub 觀測事件 | inbox |
   | hwmon 機器危急（記憶體／磁碟紅線） | interrupt（只送給該實例 orchestrator） |
2. **Leon 的留言／決策回答永遠送一行指標給該實例的 orchestrator**（不管 delivery 是什麼）：`[Leon 回覆] <決策 id> → orch_mail.py get <mid>`。收件 worker 已閒置時，由 orchestrator 決定叫不叫醒。
3. **誰能送 interrupt**：Leon（面板）、orchestrator → 任何本實例 worker；worker → 只能送給自己的 manager／orchestrator；hwmon → 只有機器危急。`put` 驗證 sender 角色（§6，角色在 1a 只是標籤 → 這一條在角色上線前**只是慣例**，寫進 §6.4 表）。
4. **送 interrupt 的路徑**（寫入 store／決策之後觸發；panel 與 orch_mail 都只寫一筆 `mail.wake_requested` 事件，由 orchestrator 執行——**只有 Claude session 能 SendMessage**）：
   - 先查 `claude agents --json --all`（文件建議的輪詢介面；`~/.claude/jobs/*`、`sessions/<pid>.json` **不是穩定介面**，不依賴）：
     - `status` 存在（行程活著，busy／idle 皆可）→ SendMessage 一行指標；
     - `state: stopped` 或沒有行程 → 等 spike Q3：`respawn` 保得住 settings → respawn、等 `status` 出現、再 SendMessage；保不住 → 不叫醒，留 inbox，告訴 orchestrator「X 停著，要改派嗎」；
     - `waitingFor: permission prompt` → 不送（送了也答不了），A-1 顯示。
   - **fail-open 退回 inbox**：SendMessage 回 `Not sent`／被扣住／逾時 → 信照樣在 inbox（本來就先寫 store），記 `delivery_result=deferred`，通知 orchestrator 一行。
   - 叫醒的分岔風險（§4.4）：SendMessage 不經 resume，沒有 stop／resume 競態；`respawn` 的分岔與權限問題等 spike。
5. **工作中的 worker 下一輪就收到**：加 PostToolUse hook（matcher `*`）讀同一個 jobs/<id>/inbox，只投遞 `delivery=interrupt` 的指標，用 `mv` 原子取走；Stop hook 照舊投遞全部。PostToolUse 每次工具呼叫都跑 → 必須**快**（只 stat 一個目錄，空就 exit 0，🟡 目標 < 20 ms）且 fail-open。
6. **限流與合併**：每個收件人同時最多一個待送 interrupt；60 秒內的新 interrupt 併進同一則（一行列多個 mid）；每個收件人每 30 秒最多 1 次 SendMessage（文件有 burst 拒收與 50 則佇列上限）；超過的降成 inbox。
7. **紀錄與確認**：每次投遞寫 `mail.delivered{mid, to_session, path: sendmessage|posttooluse|stop|inbox, result}` 事件；SendMessage 帶 `notify_when_idle`，收到通知記 `mail.turn_after`——**這只證明對方在信之後結束過一回合，不是已讀**（文件沒有已讀回條）。真正的已讀仍是 worker 跑 `orch_mail.py get`（既有 ack／state=delivered）。
8. **輪詢 vs webhook**：**繼續輪詢**。筆電在 NAT 後面，webhook 要隧道或中繼（新的外部暴露面，與 ntfy 相同的未決授權問題）；`gh webhook forward` 官方標明只供測試。改進輪詢：GitHub 帶 `If-None-Match`＋授權（304 不計主要額度，GitHub REST best practices）；適應式間隔——有變化 60 秒、連續無變化逐步退到 5 分；ClickUp 遠低於每 token 每分 100 次（Free／Unlimited／Business），遇 429 照 `X-RateLimit-Reset` 退避。

**實作順序**（Leon 選定後；都是 shadow → 開旗標）：(a) `delivery` 欄位＋Leon 留言一行指標（不需要 spike）；(b) PostToolUse 投遞 hook＋樣板 `crossSessionInbound`（控制平面 → patch 給 Leon）；(c) orchestrator 端的 interrupt 執行＋限流＋紀錄；(d) 停止中 session 的 respawn 叫醒——**等 spike Q3**。(e) 輪詢改 ETag／適應式間隔，獨立。

---

## 6. System：角色與委派（RBAC）
（研究：research-cc-sessions.md；Leon：「role based management for auth of session(worker), each worker may assign sub worker with equal or lower auth」）

### 6.1 角色（目標設計；**不在第 1a 期**，上線前提見 §6.4）
| 角色 | 用途 | 工具面 | git／gh | 可寫目錄 | 收窄靠什麼才算數 | 時間上限 🟡 |
|---|---|---|---|---|---|---|
| reader | 查資料、盤點、回答 | Read／Grep／Glob／WebSearch／WebFetch；**沒有 Bash** | 無 | 只有 `$JOB/tmp` | role settings `deny: ["Bash"]`（選項 b）——不靠直譯器黑名單 | 30 分 |
| analyst | 研究、寫報告、設計 | reader＋python3 跑分析 | 無 push | 自己的 worktree | **沒有沙箱前收窄不了**：python3 做得到 uid 能做的一切 → 等同 coder 信任；選項 c 之後才是真的窄 | 2 時 |
| coder | 改程式、開 PR | 現行 worker-settings | push `(fix\|feat)/LeonLi/*`（⚠️ 今天不是強制，§6.4）、`gh pr create`（draft） | worktree＋`--add-dir` | 現狀 | 8 時 |
| releaser | 合併、部署相關 | coder＋`gh pr merge`、`gh run rerun` | 推 develop（依 next_action 規則） | 同上 | 只由決策授予；每次合併仍要決策（§9.2） | 個案 |
| orchestrator | 派工、決策、轉述 | 讀全部狀態；dispatch CLI | 無直接寫入程式 | 狀態目錄 | — | — |

orchestrator 不是「最高權限」而是「不同權限」：它能派工與開決策，但**不能直接改程式**（跟現在一樣）。原表的 USD 上限拿掉：沒有 USD 量測與強制（§12）；時間上限是 🟡 自訂值，只記不擋。

### 6.2 角色 → settings（產生，不手寫）
- `roles/<role>.json`：只寫**差異**（deny 增量、defaultMode、env、sandbox）；`render_role_settings(role)` 用現行 `config.render_worker_settings()` 的流程產生 `worker-settings.<role>.json`，dispatch 時 `--settings` 指過去。
- 共同 deny（所有角色）：現行 deny 全部保留（rm／curl／sudo、git reset --hard、claude:*、改 ~/.claude/settings*／hooks／skills／dispatch-verify／intent、~/.ssh），**加** Edit／Write `~/.claude/event-bus.sqlite3*`、`~/.claude/task-spool.jsonl`、`~/.claude/task-leases/**`（mod 的 `$.fs.write` 不經工具權限，不受影響）。
- `--add-dir` 仍是每次派工的旗標，dispatch 依角色驗證（reader 不給）。
- **跨層合併的現實**（🟢 本次計數 `~/.claude/settings.json`）：user 層 `permissions.allow` 3,443 條（Bash 3,226、WebFetch 160、Read 32、MCP 12…）、deny 0、`defaultMode: auto`，其中有 `Bash(git push *)`、`Bash(git push origin main)`、`Bash(git commit:*)`、`Bash(git add -A)`、`Bash(python3:*)`。陣列在非 managed 層合併（research-cc-sessions [F]）→ 這些 allow 全部進每個 worker。所以「少給 allow」對收窄**毫無作用**；收窄只能靠 deny（deny 優先，「An allow rule can't carve an exception out of a deny rule」，permissions.md，審查 spot-check [F]）或不載入 user 層。
- 不載入 user 層的兩條路（都要先驗證）：(1) `--setting-sources project,local`（cli-reference：「Comma-separated list of setting sources to load (`user`, `project`, `local`)」[F，近逐字]）——user 層的 hook（block-cd、git 守門）也會一起消失，要搬進 role settings；此時 `--settings` 是否仍載入文件沒寫 → 🔴，列入 spike。(2) 清理 user 層 allow——影響 Leon 自己的互動 session，Leon 決定（§16）。

### 6.3 委派只降不升（attenuation）——延後，隨階層（§9）
- 規則（目標）：子任務 `role ≤ parent.role`（偏序：reader < analyst < coder < releaser；orchestrator 另一支，可派任何 ≤ coder 的；releaser 只能由決策授予）。
- **原設計的執行點不成立**：原本說「worker 不能自己跑 `claude`（deny `claude:*`），所以開子 session 只能經 dispatch，入口檢查就是瓶頸」。但 worker 能跑 python3／node／go test → 能起 `claude`（🟡 推論，spike Q7 實測）。⇒ 在選項 b／c 落地前，入口檢查只能當**稽核**：reconcile 把 `claude agents --json` 裡「沒有任何 `task.attempt` 對應的 session」列為「未登記 session」告警。
- 概念來源：macaroons 的 caveat 只能收窄、UCAN「each delegation MUST either directly restate or attenuate」（research-cc-sessions D [F]）。我們不做密碼學 token——結構上同構，檢查靠入口＋稽核。
- 深度與數量：最多 2 層、每個 manager 同時 ≤ 3 個子 worker 🟡；全域照 capacity。

### 6.4 harness 強制 vs 只是慣例（誠實版）
| 規則 | 今天強制？ | 證據 |
|---|---|---|
| deny 規則（Bash 指令、檔案路徑、MCP 寫入工具） | ⚠️ 只對**比對得到的工具呼叫**強制。Bash 規則比對指令文字；樣板允許的 `python3`／`python`／`node`／`go test`／`make lint` 裡面做什麼都看不到。另外已安裝 mod 的 `tool.check` 能覆寫 deny（沒有 managed settings，§10.3） | 樣板 :15、:44-45、:58、:60；permissions.md [F]（審查 spot-check） |
| 不能自己開 session（`Bash(claude:*)` deny，樣板 :111） | ❌ 不強制：`python3 -c "import subprocess; subprocess.run(['claude', …])"` 不以 `claude` 開頭 | 🟡 推論（高信心）；spike Q7 |
| 只有閘門能寫 task 事件 | ❌ 慣例＋稽核（writer 欄、雙處比對，§4.3） | DB `-rw-r--r--` 同 uid 🟢 |
| 不能改 `~/.claude/settings*`、`hooks/**`、`skills/**` | ⚠️ 只擋 Edit／Write 工具（樣板 :132-139）；Bash 裡的 python 照寫 → worker 能改**之後所有 session** 的設定與 hook | 同上推論 |
| 子 worker 角色 ≤ 父 | ❌ 慣例（前提「開 session 只有 dispatch 一條路」不成立） | 上兩列 |
| subagent 不超過父 session 權限 | ✅ 強制（繼承）；⚠️ 父在 default 模式時 subagent 的 permissionMode 可能升級——🔴 文件讀法未確認，**所以 worker 一律不用 default 模式**（現行 acceptEdits 下 subagent 的 permissionMode 被忽略 [F]） | Claude Code |
| push 只到 `(fix\|feat)/LeonLi/*`、不推 main | ⚠️ **部分**：hook 擋文字上的 `push … main\|master`、force、delete、mirror（block-dangerous-git.sh:102-117）；**放行** `git push origin develop`、裸 `git push`（推到追蹤的那個分支）、`python3 -c "…['git','push','origin','main']"`（🟢 本次把 hook 當黑盒餵輸入，rc=0）。分支名規則只在 next_action.py:56（驗 NEXT_ACTION，不是 hook）；user 層有 `Bash(git push *)`；mod 的 tool.check 能核可被非 managed PreToolUse hook 擋下的呼叫（permissions.md [F]） | 本次實測＋程式 |
| worker 層 git 守門本身失效時 | ✅ fail-closed（5a1bdea）：樣板 PreToolUse `CHILL_GUARD_STRICT=1 {home}/.claude/hooks/block-dangerous-git.sh`＋`"onFailure": "block"`（:181-192，hooks.md v2.1.295+）；嚴格模式找不到 jq 也擋。user 層同一支維持 fail-open（互動 session） | 樣板、hook 原始碼 |
| worktree 隔離 | ⚠️ 部分：擋編輯主 checkout、cwd、git 重導向；**擋不住 `cp`／shell 重導向**寫進主 checkout [F] | Claude Code |
| 預算（$／時間） | ❌ `--bg` 沒有任何上限：`--max-budget-usd` 只在 -p 模式（§12） | cli-reference [F] |
| 「只回報 main」「不要讀別人的 state.json」等 worker 契約條文 | ❌ 慣例 | prompt |
| 「peer 訊息不能當核可」 | ❌ 慣例（Claude Code 文件明寫 agent 訊息不算核可 [F]，但沒有機制擋「照做」） | prompt＋askguard |

**可信運算基礎（TCB）**：沒有 managed settings 時，下列任何一樣被改，整套守門就失效——(1) 已安裝的 mod（tool.check 能覆寫 deny 與非 managed hook）；(2) settings hooks 本身（`~/.claude/hooks/*.sh`；hooks 在沙箱外、以完整權限執行，sandboxing.md [F]）；(3) `~/.claude/settings.json` 與產生出來的 worker-settings.json。(2)(3) 今天 worker 用 python 就改得到。

**選項**：
| | 做法 | 擋得住什麼 | 代價 | 證據 |
|---|---|---|---|---|
| a 角色＝標籤＋稽核 | 單一 coder 級 settings；角色只決定 prompt、DoD、時間上限；事後稽核：未登記 session、writer 異常、push 到非 LeonLi 分支 | 什麼都不擋，但**不假裝** | S | 🟢 描述現狀 |
| b 窄角色拿掉整個 Bash | reader 的 role settings `deny: ["Bash"]`，Write 只開 `$JOB/tmp`；需要 python 的角色不適用 | reader 跑不了任何指令 → 起不了 claude、寫不了 DB（Write 工具另有 deny） | S；analyst 做不到 | 🟡：cli-reference 對 `--disallowedTools` 寫「A bare tool name removes the matching tools」[F，近逐字]；settings 的 `deny: ["Bash"]` 同語意是推論；resume 後是否保留看 spike Q2 |
| c OS 沙箱 | role settings 開 `sandbox.enabled: true`、`allowUnsandboxedCommands: false`、`failIfUnavailable: true`；寫入只到 worktree／temp／`--add-dir`；網路走 proxy＋`allowedDomains` | Bash 與「the processes they start」都在 Seatbelt 裡；`~/.claude`「most of its contents」是受保護路徑、`allowWrite` 也解不開 → 改不了設定與 hook；**應該**寫不了 bus DB、起不了 claude（🟡 待 spike） | M：Read／Edit／Write／WebFetch、hooks、MCP、mod **不在沙箱內**（仍靠權限規則）；plain ssh 不走 proxy → 這台的 git（https 改寫成 ssh，backup.sh:30）可能推不出去；`gh`、`go` 下載要列網域 | 🟢 sandboxing.md（本次親自開，近逐字）；🟡 對我們流程的可行性 → spike Q7 |

**建議**：
1. **現在**：採 a。第 1a 期不做角色、不宣稱任何角色邊界；樣板加上面那幾條便宜的 Edit／Write deny。
2. **spike Q7 一併測 c**。若 `go build/test`、git push、gh 都能用，而 python 起 claude、寫 bus DB、改 `~/.claude/settings.json` 都被擋 → **c 成為所有 worker 的基線**，排在任何角色之前——它同時修掉 §4.3 的偽造風險與 TCB 的 (2)(3)。
3. reader 可以用 b（不需要沙箱也成立）；analyst 在 c 之前誠實標「＝coder 信任」。
4. user 層 3,443 條 allow 的清理：與角色無關，但決定每個 worker 的實際權限（例如 `Bash(git push origin main)`）——提案給 Leon，本設計不自行動手（§16）。
5. 若要 push 規則有意義：git 守門加分支白名單（只放 `(fix|feat|merge)/LeonLi/*`，對齊 next_action.py:56）、擋裸 `git push`。這仍是文字比對、python 繞得過——真正的邊界還是 c。

---

## 7. System：session vs subagent（goroutine vs process）
（全部依 research-cc-sessions.md，code.claude.com 文件 [F]）

| 面向 | subagent（Agent 工具） | 新 session（`claude --bg`／dispatch） |
|---|---|---|
| context | 自己的 context，只把摘要回給父 | 完全獨立 |
| 權限 | **繼承父 session 的規則**；父在 acceptEdits／auto／bypass 時用父的模式；可用 `tools`／`disallowedTools`／deny 收窄 | 由自己的 settings 決定（我們的角色） |
| 生命週期 | 每次呼叫一個實例；有 agent id 的可用 SendMessage 續（Explore／Plan 不行）；transcript 30 天清 | 自己存活；可被叫醒、attach、stop |
| 背景 | 可背景跑；權限提示會冒到父 session | `--bg`；提示顯示為 Needs input（不會自動拒絕） |
| worktree | `isolation: worktree`（沒改動自動刪） | `-w` 自己的 worktree |
| 巢狀／並行 | 預設最多 3 層、20 個同時 | 由 capacity 管 |
| 費用 | 算進同一個使用額度；結果佔父 context | 獨立計算 |
| 能被獨立驗證／追蹤 | ❌（沒有自己的任務／Stop hook 驗證） | ✅（auto_verify、面板、事件） |

**決策規則**：
- 用 **subagent**：≤30 分鐘、唯讀或只產生一份結果檔、結果只需要回給父、不需要被叫醒或獨立驗證、權限與父相同或更窄。例：盤點、讀文件、研究、review。
- 用 **新 session**：要寫程式並開 PR、要自己的 worktree 與分支、需要**不同角色**（尤其是比父更窄但要長時間跑）、要能被 orchestrator 叫醒／追蹤／驗證、預計超過一個 context window。
- 介於中間（長但唯讀）：開 session（目標是 reader 角色；角色上線前就是 coder 級 settings，§6.4）——因為要能被看見與叫醒。

---

## 8. 前沿設計評估（在課本骨架之上）
（依 research-frontier.md。只收一手來源、親自打開；查不到的標 🔴 不推薦。）

查證方式：每個來源都在 2026-10-14 親自打開；Azure 與 Capsicum 為逐字擷取，其餘由網頁擷取工具取得的引文（**近逐字**，公開引用前要再核一次）。**沒打開的（LangGraph、Greg Young 的 CQRS PDF、seL4、Akka）標 🔴，不列入建議。** 細節與完整引文：research-frontier.md。

| 設計 | 成熟度 | 一手來源（版本／日期） | 依據（近逐字擷取；Azure、Capsicum 為逐字） | 解決什麼 | 跟骨架的差別 | 能否用我們的輕量工具做 |
|---|---|---|---|---|---|---|
| MemGPT | 研究原型 | arXiv 2310.08560 v2（2024-02-12），Packer et al. | "intelligently manages different memory tiers in order to effectively provide extended context" | 單一 agent 的 context 不夠用 | 由 **LLM 自己**呼叫函式換頁；我們是讀者按需 page-in | 部分：分層已有；可借「常駐核心區塊」 |
| Letta（MemGPT 後繼） | 產品（持續開發） | github.com/letta-ai/letta；docs.letta.com memory-blocks（legacy V1 SDK） | "Memory blocks are structured sections of the agent's context window that persist across all interactions." | 長跑 agent 壓縮後失去方向 | 我們沒有「固定常駐」的那一塊 | 可：每個 worker 一個小檔（角色、目標、契約版本、指標），SessionStart／壓縮後由 mod 注入 |
| AIOS | 研究原型 | arXiv 2403.16971 v5（2025-08-12），Mei et al. | kernel "provides fundamental services (e.g., scheduling, context management, memory management, storage management, access control)" | 多 agent 共用 LLM 資源的排程 | 它在 LLM 呼叫**底下**攔截 | 不可：攔不到 Claude Code 自己的 LLM 迴圈；只證明類比成立 |
| Anthropic「Building effective agents」 | 廠商指引 | anthropic.com/engineering/building-effective-agents（2024-12-19） | "Workflows are systems where LLMs and tools are orchestrated through predefined code paths." | 何時用固定流程、何時用 agent | 我們的 orchestrator 就是其中的 orchestrator-workers | 可：可預測的雜事（sweep、digest、triage、通知）寫成腳本，不交給 orchestrator 判斷 |
| Anthropic 多 agent 研究系統 | 產品實作記錄 | anthropic.com/engineering/multi-agent-research-system（2025-06-13） | 子 agent "store their work in external systems, then pass lightweight references back to the coordinator"；多 agent "about 15× more tokens than chats" | 協調者 context 與成本 | 印證指標倉；提醒成本 | 可：維持並行上限（不是越多 worker 越好）；可續跑 |
| OpenAI Agents SDK handoffs | 產品 SDK | openai.github.io/openai-agents-python/handoffs/ | 預設新 agent "gets to see the entire previous conversation history"；input_filter "must return a new HandoffInputData." | 委派時傳多少上下文 | 我們是不同行程、只給簡報＋指標 | 部分：借「交接輸入過濾」——一個明確函式決定子 worker 看得到什麼；不用它的 runtime |
| Temporal | 產品 | docs.temporal.io/workflows、/activities | "This history is the source of truth for everything that happens in the Workflow."；Activity "We recommend that it be idempotent, so retries can be processed without duplicate side effects." | 多步流程中途掛掉，重跑時已完成的步驟不重做 | 我們的日誌記發生了什麼，但沒有擋「續跑時重複 push／deploy」 | 部分：不跑伺服器；學它的切法——控制邏輯讀日誌、對外動作（syscall）是帶冪等鍵的 activity；LLM session 本身是 activity 不是 workflow |
| DBOS | 產品函式庫 | docs.dbos.dev；python configuration | system_database_url "may be either Postgres or SQLite, though Postgres is recommended for production." | 同上，免伺服器 | 證明 SQLite 也能當步驟日誌 | 可（當參考設計）：stdlib 自己寫 `steps` 表，不 pip 裝（官方建議正式環境用 Postgres） |
| Erlang/OTP supervisor | 產品（OTP 29.1.1） | erlang.org/doc/system/sup_princ.html | one_for_one："only that process is restarted"；`transient`："restarted only if it terminates abnormally" | worker 死了怎麼辦、避免重啟風暴 | 骨架有 supervisor 但沒有重啟策略 | 可：一個欄位＋計數器（§9.3） |
| Macaroons | 研究論文（NDSS 2014） | research.google 論文頁，Birgisson et al. | caveats "attenuate and contextually confine when, where, by who, and for what purpose" | 委派的權限只能縮小 | 我們是角色（環），它是沿鏈傳遞的能力 | 部分：只做結構上的子集檢查，不做密碼學 |
| UCAN | 規格（v1.0.0） | github.com/ucan-wg/spec | "Each direct delegation MUST either directly restate or attenuate (diminish) its capabilities." | 同上，可機器檢查 | 同上 | 部分：dispatch 入口檢查子 ⊆ 父（§6.3） |
| Capsicum | 研究論文（USENIX Security 2010） | usenix.org 論文頁＋PDF，Watson et al. | "Capsicum extends, rather than replaces, UNIX APIs…" | 在既有 OS 上加能力模式 | — | 原則：疊在 Claude Code 權限上，不另做授權系統 |
| Event Sourcing（Azure） | 官方文件（ms.date 2026-03-27） | learn.microsoft.com/azure/architecture/patterns/event-sourcing | "Track the last processed event sequence number for each consumer and skip duplicates…"；不適合 "Prototypes, minimum viable products (MVPs)…" | 可稽核、可重建 | 我們的匯流已是最小事件庫 | 可：補紀律（預期版本 append、事件 `v` 欄、補償事件不改舊事件、快照）；**只用在協調日誌**，wiki／repo 維持一般狀態 |
| CQRS（Azure） | 官方文件（ms.date 2025-02-20） | …/patterns/cqrs | "significant complexity … when combined with the Event Sourcing pattern"；不適合 "The domain or the business rules are simple." | 讀寫模型分離 | 我們的投影已是讀模型 | 只借「讀模型＝投影」；**不分庫** |

### 8.1 建議（只從已查證的；審查後依「先量測再加」重排）
| 借什麼 | 處置 |
|---|---|
| 事件溯源紀律的**基本款**：預期版本 append（同一 task 串流）、冪等消費者 | **第 1a 期**（§4.3） |
| 事件溯源進階：事件 `v` 欄、補償事件、長串流快照 | 延後（§17）；Azure 自己也說它不適合 MVP（上表） |
| syscall 的持久化步驟日誌（Temporal／DBOS 的切法） | 延後（§17）：重推同一個 sha 是 no-op、NEXT_ACTION 有閘門（next_action.py）、重複 PR 用 `gh pr list --head` 查得到；等真的發生重複對外動作再做 |
| OTP 重啟策略＋強度上限 | 延後，隨階層（§9）；我們的「2 次／60 分」是 🟡 自訂值，OTP 預設是 1 次／5 秒 [F] |
| 委派時的權限子集檢查 | 延後，且依 §6.4 選項（沒有 b／c 時只能稽核） |
| 常駐核心區塊（Letta memory blocks） | 第 2 期候選（mod 在 SessionStart／壓縮後注入，≤1 KB 🟡），非必要 |
| 交接輸入過濾＋能寫成流程的就別交給 LLM＋並行上限 | 照做（原則，不需要新元件） |

不採用：Temporal 伺服器／DBOS on Postgres（一台 Mac 不值得維運）、CQRS 分庫、全面事件溯源、AIOS 式 kernel、Letta 伺服器或 OpenAI SDK 當 runtime（取代而非疊加）、密碼學 macaroons／UCAN（單一信任域，付成本買不到安全）。

---

## 9. 階層、pull 式進度、存活監督
（Leon：「so many job could be done by themself without keep report to orchestrator, still, the orchestrator need to know the progress, the worker may be some mid level manager」）

> **本節不排期（審查 #12）。** 保留下來的只有原則：進度寫日誌、讀者自己拉、只有例外往上推（§9.4）——第 1a 期的任務投影就已經支援。manager／監督樹／預算切分／認養（§9.1–§9.3）要過**量測閘門**才做：
> - 量什麼：`dispatch/token_audit.py --session <orchestrator id>`（:613）連續 7 天，分出 (1) 讀報告吃掉的 tokens、(2) **因報告而喚醒的回合**數 × 每回合重讀的前綴大小。
> - 門檻 🟡：(2) 佔 orchestrator 每天 tokens 的 ≥20%，或 Leon 實際碰到「一個目標要 ≥4 個 worker 協作」的案例。沒過門檻就不做——§9.5 估的邊際節省只有 ~5.6k tokens／天 🟡，而多 agent 約 15× tokens（Anthropic 多 agent 研究系統 [F]）。
> - 以下 §9.1–§9.3、§9.5 保留為過閘門後的設計草稿。

### 9.1 結構
orchestrator（排程器＋中斷處理）→ **manager worker**（擁有一個目標：一個 sprint feature、一批 review backlog；角色通常 coder 或 analyst）→ leaf worker。manager 自己也是一個任務（有契約、DoD＝子任務全部終結＋自己的整合條件）。

### 9.2 manager 可自決 vs 必須升級
| 可自決（記事件即可） | 必須升級（開決策或升級到父） |
|---|---|
| 拆分成子任務（角色 ≤ 自己、預算從自己切） | 擴大範圍（DoD 增加、目標改變） |
| 子任務重試（在重試上限內） | 對外／prod 動作（merge 到受保護分支、部署、對外留言、通知客戶） |
| 縮小子任務範圍（記 amended） | 提升任何人的角色 |
| 選擇實作方式、排子任務順序 | 超出預算（任務或子任務） |
| 停掉並重派卡死的子任務 | 只有 Leon 能回答的事（規格、優先、取捨） |
| 合併子任務的產出 | 連續失敗超過監督上限（§9.3） |

### 9.3 存活：心跳、監督樹、manager 死掉時
（research-patterns §9：Erlang/OTP supervisor、Temporal Parent Close Policy、k8s Lease／ownerReferences 皆 [F]）
- **心跳**：見 §4.3／§4.5——lease 檔（等同 k8s Lease 的 renewTime），不進日誌；逾時 15 分 🟡。逾時先查 `claude agents --json`：`waitingFor: permission prompt` → `waiting_human`（不是死了）；不在了 → 租約過期流程。（第 2 期，不依賴階層）
- **manager 監督子任務**：OTP `one_for_one`、子任務 `transient`（只有異常結束才重啟）、強度上限每 manager 60 分鐘內 2 次重啟 🟡（自訂值；OTP 預設是 1 次／5 秒 [F]，尺度不同是因為一次 LLM 重啟要幾分鐘到幾十分鐘）；超過 → manager 自己 blocked 並升級給 orchestrator（OTP：超過強度上限時 supervisor 終止自己並往上升級 [F]）。
- **manager 死掉時子任務怎麼辦**：預設 **abandon＋重新認養**（Temporal `Abandon`、k8s `orphan`）——子任務繼續跑（它們的成果在自己的 worktree），orchestrator 認養（寫 `task.reparented`），manager 若在重啟上限內就重派。只有契約標 `on_parent_close: cancel` 的才取消（過閘門後契約才加這個欄位；第 1a 期的契約沒有）。**不用 Temporal 預設的 Terminate**：中途殺 LLM session 浪費花費、留下髒 worktree。

### 9.4 進度是拉的，不是推的
- 每個任務／子任務只寫自己的事件（狀態、最後一步、阻塞、下一步）；**沒有逐層轉述**。
- 讀者（orchestrator、面板）從投影 `tasks` 讀；第 1a 期是平的清單（`task.py show`）。過閘門後才有 manager rollup（`manager X：5 子任務｜3 running、1 verifying、1 blocked（等 Rachel）`）與面板「任務樹」視圖。
- **只有例外主動往上推一行指標**：升級、blocked、失敗、超預算、DoD False。依據：k8s 的 level-triggered 觀察（[F]）——中間層死了，葉子的進度照樣看得到。

### 9.5 context 預算估算 🟡
以今天實測（24 份報告；內文平均 8,089 bytes、TL;DR 780、指標 182 bytes 🟢；中文 UTF-8 約 3 bytes／token 估）：
| 模式 | orchestrator 每天為報告吃的 context |
|---|---|
| 指標倉之前（全文轉述） | 24 × ~2,700 ≈ **65k tokens** |
| 今天（指標＋讀 TL;DR） | 24 × (~60＋~260) ≈ **7.7k tokens** |
| 本設計（只讀例外＋每次查 rollup） | 例外 ~5 × 320＋rollup 查詢 ~6 次 × ~80 ≈ **2.1k tokens** |
上表全部 🟡（3 bytes／token 是估計）。從「今天」到「本設計」的邊際只有 ~5.6k tokens／天——單看這個不值得做階層。另外可能省下的是**回合數**：今天每份報告都會喚醒 orchestrator 一回合（每回合重讀整個 context）；pull 模式下非例外不喚醒。這部分**沒量過**，就是上面閘門要量的東西。

---

## 10. System／UI 交界：session 內的 mod＝per-process agent
（Leon 核准的章節；能力查證見 research-mods.md）

依據：research-mods.md（code.claude.com 文件＋本機 Claude Code 2.1.299 的 mod 型別定義 claude-code.d.ts，行號在底稿）。E＝harness 保證、C＝我們的慣例、U＝未查證。

### 10.1 四個職責
| 職責 | 做什麼 | 用到的 mod 能力 | 現有基礎（chill-guards） |
|---|---|---|---|
| 感測 sensor | 覆寫自己的 lease 檔 `{session, renew_at, step, context_pct}`，節流 ≥60 秒 🟡；**不直接寫 DB**（§4.3：由 ingester 只把轉移寫進日誌）。收工驗證仍由 auto_verify Stop hook 負責 | `session.measure`／`turn.complete` 的 usage、`$.session.usage().context.percent`（E）；寫檔 `$.fs.write`（整檔覆寫，E）。原設計用 `$.process.run(["sqlite3", …])` 直接寫匯流——取消：每次開子行程、sqlite3 CLI 的鎖等待預設值未查（🔴）、而且讓「誰能寫 task 事件」更難稽核 | ctxguard 已讀 context%；token-audit 已讀 usage |
| 執行 enforcer | 依角色擋工具／目錄／push（**第二道，不是安全邊界**——§6.4、§10.3） | `tool.call` 回 `{deny}`（內建＋MCP 工具都會經過，subagent 迴圈也會，E）；`agent.spawn` 可擋開 subagent（E） | repo 的 chill-guards（0.2.1）與已安裝的 0.2.0 **都沒有註冊 `tool.call`**（只有 classic.Stop／session.measure／session.start／command.run）。沒有 `.catch`、會 fail-open 的 Bash `tool.call` 守門只存在另一個 session 的 dev-mod（`~/.claude/dev-mods/261c2659…/chill-guards`，v0.1.0）。worker 的 git 守門是 **settings hook**，5a1bdea 起 fail-closed（樣板 :181-192） |
| 入口 entry | `/task new｜done｜amend`、`/escalate`、`/handoff`：一致的契約修訂與升級入口 | `$.command.register`＋`command.run`（不耗模型回合，E） | `/token-audit` 已是這個形狀 |
| 顯示 display（UI 半邊） | 狀態列：任務 id、契約版本、最近一次驗證的 T／F／U 計數、等待中 | `$.ui.status`、AbovePrompt band（E；只在 terminal／Desktop 畫） | statusline、hwmon digest |

### 10.2 mod 怎麼知道自己的角色
優先序：(1) **session id → 註冊表**（`$.session.id()`＋`$.fs.read` 讀 tasks 投影匯出的 `roles/<session>.json`；C，跟現有 instances.ts 同做法）；(2) `--settings` 裡的 `env.CHILL_ROLE`，以 `$.settings.read()` 讀（E）；(3) `$.env.get("CHILL_ROLE")`（E；但 `claude --bg` 子行程會不會帶上啟動 shell 的環境 🔴 U，要實測）。三者不一致時取**最窄**的角色。

### 10.3 強制力與失效行為（重要）
- mod 守門預設 **fail-open**：hook 丟例外、超過 10 秒自身時間預算、或回錯形狀 → 被跳過（E，d.ts HookBudget）。要 fail-closed 必須掛 `.catch(($,e,next) => next.called ? next(e) : {deny: 'guard failed'})`（E）；`.catch` 自己再丟或超過 1 秒仍是跳過。
- settings hook（shell）：exit 2 擋；其他非零碼不擋；逾時不擋；要 fail-closed 用 `"onFailure": "block"`（v2.1.295+，E；對 Stop／SubagentStop／async 無效）。**現況（5a1bdea）**：worker 樣板的 PreToolUse Bash 已是 `CHILL_GUARD_STRICT=1 {home}/.claude/hooks/block-dangerous-git.sh`＋`"onFailure": "block"`，嚴格模式找不到 jq 也擋；user 層同一支刻意維持 fail-open（hook 指錯檔會擋住所有互動 session）。同一個 commit 也把樣板裡被洗成 `/Users/me` 的路徑還原成 `{home}`。
- ⚠️ **mod 可以放寬**：mod 的 `tool.check` 在規則與 PreToolUse 之後回答、**可以覆寫**——包括 ask 規則、非 managed 的 PreToolUse 擋下、甚至 **deny 規則**（除非有 managed settings 或 Team／Enterprise 方案；permissions.md，E）。這台 Mac 沒有 managed settings ⇒ **任何裝上的 mod 都是可信運算基礎（TCB）的一部分**。
- ⚠️ **TCB 不只 mod**：settings hooks 本身（`~/.claude/hooks/*.sh`）、`~/.claude/settings.json`、產生出來的 worker-settings.json 也是——它們只對 Edit／Write 工具有 deny，worker 在 Bash 裡用 python 就改得到（§6.4）。對策依強度：只裝自己寫、有測試的 mod（現在）；選項 c 沙箱讓 Bash 寫不到 `~/.claude`（spike 後）；managed settings 層（影響全機，Leon 決定，§16）。
- 延遲：mod 在行程內跑、不開子行程；沒有公開的每次延遲數字（U）。mod 不耗模型 tokens，除非呼叫 `$.model.*`；注入的文字（deny 理由、prompt.compose）算輸入 tokens（U，合理推論）。

### 10.4 跟中央的分工
| 在 mod（跟 session 同生同死） | 在中央（System，獨立存活） |
|---|---|
| 感測自己這個 session、寫 lease 檔 | 事件匯流、ingester、投影、reconcile |
| 依角色擋自己的工具呼叫（第二道） | deny 規則與角色 settings 的產生；沙箱（若採選項 c） |
| 入口命令：把使用者／agent 的意圖交給 `task.py` | 寫入閘門驗證（契約修訂規則、決策 id） |
| 顯示自己任務的狀態列 | 面板（任務清單、A-1、收件匣） |
| — | 轉接器（ClickUp／GitHub）、排程、租約 |
原則：**mod 掛了，系統要能察覺並兜底**（lease 逾時＋`claude agents --json` reconcile）。**安全不能靠 mod，也不能只靠 deny 規則**：deny 是文字比對、mod 能覆寫它；唯一的 OS 層邊界是沙箱（§6.4 選項 c），在那之前誠實當成「沒有邊界」。

---

## 11. 八個痛點逐一（建議）
| # | 建議 | 依據 | 期別 |
|---|---|---|---|
| P1 卡在權限 | 主要＝輪詢 `claude agents --json`（`state: blocked`、`waitingFor: permission prompt`，agent-view [F]）→ A-1 一行；lease 逾時當後備；wake_stuck 降為最後後備。Notification hook 推播 🔴：agent-view 只寫「While agent view is open」時以 `agent_needs_input` 觸發（近逐字），關著時沒寫——證實前不當主要方案 | agent-view [F]；research-patterns §1 | 2 |
| P2 wake 分岔 | 任務 id＝身分、session＝attempt；叫醒方法依 spike 結果（§4.4 決策表）；分岔寫 `session_superseded{note}` | §4.4 | spike → 1b |
| P3 驗證 | 三值條件＋契約版本、漏列必備＝U（1a）；參數由驗證器從任務自取、worker 建議要過歸屬檢查（1b） | §4.1 | 1a／1b |
| P4 佇列 | lease＋重試上限→blocked；優先帶延後 | §4.5、§17 | 2 |
| P5 依賴 | graphlib ready-set＋三種邊 | §4.5 | 2 |
| P6 狀態散落 | task 串流進匯流（1a shadow）→ 權威切到事件（1b）；決策／mail.state 雙寫（2） | §4.3、§5.5 | 1a／1b／2 |
| P7 context | pull 原則（1a 投影已支援）；報告標頭 schema＋分層 page-in（2）；階層 rollup 過閘門才做 | §4.6、§9 | 2／閘門 |
| P8 worktree | 任務終態＋未 lock＋寬限期才可清；開工 `git worktree lock --reason task:<id>`；保留封存後 remove | research-patterns §8 [F] | 2 |

## 12. 成本上限（每任務）🟡——只記不擋，enforcer 延後
- **現實**：`--bg` worker 今天沒有任何花費上限。`--max-budget-usd` 是「(print mode only)」、用客戶端估計、resume 時「totals restored from earlier runs don't count」（cli-reference [F]，近逐字）——不適用於我們的 `--bg` worker。mod 讀得到的是 tokens 與 context%（`session.measure`／`turn.complete` usage，research-mods E），**不是 USD**；USD 要自己用價目表換算，價目會變（🟡）。今天也沒有任何東西會因為 `task.blocked{budget}` 去停掉 session。
- **第 1a 期**：契約保留 `budget` 欄位（只有時間，🟡 自訂值）；投影算 created→closed 的牆鐘時間與 attempt 數，**只顯示、不擋**。原稿的 USD 上限與 manager 預算切分拿掉（沒有量測）／隨階層延後。
- **enforcer 兩個候選**（延後，觸發條件見 §17）：(i) **中央**：reconcile 看到超過上限 → `claude stop <id>`＋`task.blocked{budget}` → 決策收件匣（加預算／縮範圍／放棄）；簡單，但要等一個 reconcile 週期。(ii) **mod**：超過上限後 `tool.call` 對 Read 以外一律 deny，session 停在原地變 blocked；即時，但 mod 守門預設 fail-open（要 `.catch`，§10.3），且 tokens→USD 換算要放進 mod。建議先 (i)。
- 原則不變：用完一律進收件匣，**不默默重試**。

## 13. 重用 vs 取代（總表）
| 元件 | 處置 |
|---|---|
| event_bus.py | 1a：schema 遷移、預期版本 append、`synchronous=FULL`、每日線上備份 |
| dispatch.sh／orch.sh | 重用；1a 加 task id（進 INTENT_JSON 與 prompt）、派工前寫 `task.created`（fail-closed）、派出後寫 `task.attempt`；`--parent`／`--role` 延後 |
| worker-settings.template.json | 1a 只加 Edit／Write deny（event-bus DB、spool、lease）；角色化依 §6.4 選項 |
| verify.py／auto_verify | 1a：auto_verify 額外寫 `task.verified`（三值對照，§4.1）並在 dispatch-verify 記同一個 dedup_key；1b：參數綁定 |
| capacity.py | 重用 admission；第 2 期佇列改投影＋lease（優先帶延後） |
| wake_stuck.py | 第 2 期降級為後備 |
| worktree_sweep.py | 重用；第 2 期資格改「任務終態＋未 lock＋寬限期」 |
| orch_mail.py | 重用（RAM／大 payload 的 claim-check）；mail.state 第 2 期雙寫 |
| panel_decisions.py | 重用；第 2 期雙寫 publish |
| tracking 引擎 | 重用（驅動程式）；第 4 期搬出面板行程 |
| clickup_watch | 不接（無排程）；保留工具 |
| open_items.py | 1a 不動（shadow）；1b 驗證列改讀 `task_conditions` 投影；第 2 期其餘改讀 `tasks`／`entities` 投影 |
| chill-guards mod | 第 2 期加 lease 感測；不當安全邊界 |
| inbox.py intent／closed | 1a 照寫（權威）＋shadow；1b 退化成投影的相容層 |

## 14. 遷移步驟
| 期 | 內容 | 驗收 | 回退 |
|---|---|---|---|
| 0 ✅ | 事件匯流＋ClickUp／GitHub 轉接＋追蹤補洞＋「回覆 X」（594a7a7） | 單元＋瀏覽器測試；live 檔未被測試建立 | 不呼叫 publish 即停用 |
| spike（½ 天，可與 1a 並行） | §4.4 Q1–Q7：`--session-id`、stop＋resume／respawn／不 stop 直接送是否保留 settings 與 id；worker 內 python 能否起 claude、寫 bus；沙箱可行性 | 每題一行結論＋原始輸出存 orch-mail；依 §4.4 決策表選叫醒方法、依 §6.4 決定選項 c 去留 | 拋棄式 session 與 repo，結束即刪；不碰 live DB |
| **1a** | 見下方定義（審查版原樣） | 見下方驗收 | `DISPATCH_TASKS=0`：dispatch 與 auto_verify 零匯流寫入，行為回到今天 |
| 1b | 參數綁定（§4.1）；權威切到事件（inbox.py 變相容層、A-1 讀投影）；依 spike 改叫醒（§4.4） | 1a 的 shadow 連續 7 天零未解釋差異 🟡 才切；「拿別人的 PR 交差」測例被判 rejected、條件不為 T | 切回舊檔權威（事件照寫） |
| 2 | lease 檔＋ingester；`claude agents --json` 輪詢上 A-1（P1）；lease 過期回佇列；依賴 ready-set；worktree lock；決策／mail.state 雙寫；報告標頭 schema；（可選）核心區塊注入 | 卡權限 ≤1 個輪詢週期上 A-1；lease 過期回佇列；雙寫 7 天零差異 🟡 | 各項旗標獨立關 |
| 3 | 安全基線：依 spike 採選項 c（沙箱）；之後才有角色（reader 用 b）。**若 spike Q7 通過，本期可提前到 1b 之後立刻做**（不依賴第 2 期） | 沙箱下 7 天真實工作零誤擋（或列出必要例外）；Q7 的繞過測例全部被擋 | role settings 拿掉 sandbox 區塊 |
| 4 | System／UI 拆目錄；tracking 引擎獨立常駐（**需 Leon 同意 launchd**） | 面板關掉時 ClickUp 照追 | 回到面板內執行緒 |
| — | 延後／待量測：§17 | 各自的觸發條件 | — |

**第 1a 期定義**（審查提出的最小切片，原樣採用）：
1. **schema 遷移**：events 加 `payload`、`stream`、`stream_ver`、`writer`；`UNIQUE(stream, stream_ver)`（§4.3）。
2. **`task.py` 閘門**：`create`、`amend`（只能縮小；擴大要 `--decision <id>`，否則拒絕）、`verified`、`close {done|abandoned|split}`、`rebuild`、`show`（另加 `check`：偽造偵測與 shadow 比對）。寫入 fail-closed（bus 壞 → dispatch 拒派）或 spool＋重放（§5.6）。
3. **dispatch.sh** 寫 `task.created`（契約＝今天的 `--expect`／`--require`／`--after`；task id 放進 INTENT_JSON）與派出後的 `task.attempt{session}`。**還沒有租約與逾時處理。**
4. **auto_verify** 寫 `task.verified{contract_version, conditions{id: T|F|U}}`；漏列必備＝U；done 要求當前版本全 T。
5. **shadow 模式**：intent／verify／closed 檔仍是權威；每天比對投影與它們。

順手做（便宜、與 1a 同一批）：`synchronous=FULL`、每日備份、樣板 Edit／Write deny。
**明確不在 1a**：決策／mail.state 進匯流、租約、`--session-id`、步驟日誌、角色。

**第 1a 期驗收**：
1. 3 次真實派工，在 `task.py show` 裡看得到 created → attempt → verified。
2. 刪掉投影、`task.py rebuild` → 位元組一致。
3. claims 少一個必備 kind → 該條件 U、state ≠ done；不帶決策 id 的擴大 amend 被拒，並寫 `task.rejected`。
4. bus DB 不可寫 → dispatch 拒派（或 spool）；恢復後重放沒有重複。
5. 3 天 shadow 比對：0 個**未解釋**的差異（已解釋的類別事先列好：漏列必備＝U vs 今天的 fail／no_claims；CI 待跑＝U vs awaiting_ci）。
6. 既有測試套件全綠；旗標關閉時 dispatch 零匯流寫入。

## 15. 風險
- **shadow 期雙軌**：intent／verify／closed 與 task 事件並存，可能不一致。⇒ 1a 舊檔是權威、事件只拿來比；每天 diff，差異分「已解釋」與「未解釋」，只有未解釋的算 bug。
- **fail-closed 擋住真實派工**：shadow 期間匯流壞掉就拒派（§5.6）。⇒ `DISPATCH_TASKS=0` 立即退回；拒派訊息寫明怎麼退。
- **SQLite 寫者**：tracking、dispatch、auto_verify、task.py 都會寫。⇒ BEGIN IMMEDIATE＋timeout 5 秒（event_bus.py:70）；量小 🟡；mod 不直接寫（lease 檔）。
- **耐久性**：`synchronous=NORMAL` 斷電或系統當機可能掉已 commit 的交易（§5.6）。⇒ FULL＋每日備份＋復原程序。
- **偽造與繞過**：worker 同 uid、能跑 python → 能寫任何事件、（推論）能起 claude、能改 `~/.claude` 的設定與 hook（§4.3、§6.4）。⇒ 1a：writer＋雙處比對（偵測，不是防止）；spike 後：沙箱（選項 c）。
- **叫醒時換了權限**：從 transcript 接回可能丟 `--settings`／`--add-dir`（sessions.md）→ worker 醒來跑在 user 層 3,443 條 allow。⇒ spike 前不改叫醒流程；dispatch.sh 現有的 respawnFlags 警告（:411-416）保留。
- **user 層 allow 合併**：每個 worker 都繼承 `Bash(git push *)`、`Bash(git push origin main)`、`Bash(git add -A)`…（§6.2）。⇒ 清理提案交 Leon（§16）。
- **mod 與 hooks 是 TCB**（§10.3）。⇒ 只裝自己寫、有測試的 mod；沙箱；managed 層另案。
- **更正原稿的一條風險**：原稿寫「chill-guards 的 `tool.call` Bash 守門沒有 `.catch`、fail-open，第 2 期修」。實際上那只存在另一個 session 的 dev-mod（261c2659，v0.1.0）；已安裝的 0.2.0 與 repo 的 0.2.1 沒有 tool.call。worker 的 git 守門是 settings hook，5a1bdea 起 fail-closed；user 層 hook 維持 fail-open 是刻意的。
- **範圍蔓延**：§17 每項都有觸發條件，沒觸發就不做；bitemporal、密碼學 token、工作流引擎都不做（§8）。
- **類比誤導**：把 OS 機制直接搬（例如 deterministic replay）會失敗——§2.1。
- **成本**：多 agent 約 15× tokens（Anthropic 多 agent 研究系統 [F]）。⇒ 階層要過量測閘門（§9）；並行上限照舊。

## 16. 要 Leon 確認
決策 a8d05051217c 已選 **A（分期做）**。審查後重新設計，要確認的是範圍與順序（可在同一則回覆）：
1. **第 1a 期**（§14 定義與驗收，審查版原樣）——照做／要調整哪一項？
2. **spike 開跑**（§4.4 Q1–Q7，½ 天）：會起幾個拋棄式 `claude --bg` session 與拋棄式 repo；Q7 在 worker 裡試 python 起 claude、寫一個**測試用** bus 檔（`EVENT_BUS_DB` 指到 /tmp），不碰 live DB。同意？
3. **角色的安全選項**（§6.4）：建議 **a 現在＋c 進 spike**，reader 可用 b。或者：b／c 都不做，角色永遠只是標籤。
4. **user 層 3,443 條 allow 要不要清**？至少 `Bash(git push origin main)`、`Bash(git push *)`、`Bash(git add -A)` 這類會流進每個 worker 的——會影響你自己的互動 session。要的話另開 dry-run 清理提案。
5. **匯流寫不進去時**：派工 fail-closed 拒派（建議）還是一律 spool 照派？
6. **event-bus DB 備份**：只留本機 14 份（建議），還是要異地？（含 ClickUp 留言摘要，不推 GitHub。）
延續的問題：(7) 第 4 期 tracking 改 launchd 常駐——方向先同意、實作前再問時間？(8) managed settings 層（讓 mod 覆寫不了 deny、讓沙箱變 admin-required；影響這台所有 session）——等 spike 結果再問。（`notify_orchestrator` 已由決策 1b27a910f1c3 同意在 8799 試用。）

追加（2026-10-15，§5.7 投遞）：(9) 照 §5.7 做 `delivery: inbox|interrupt`，順序 a→e、d 等 spike？（建議：是）(10) Leon 對報告的留言預設 interrupt 還是 inbox？（建議：面板切換鈕、預設 interrupt——你特地留言通常就是要對方現在看到）(11) worker 設定加 `crossSessionInbound: "accept"`（不加的話 SendMessage 可能被扣到有人 attach）？(12) 輪詢不改 webhook？（建議：是）

## 17. 延後／待量測
審查的「cut」清單＋本次修訂一併延後的項目。每項只在觸發條件成立時才重新打開（門檻都是 🟡 自訂值）。
| 項目 | 原在 | 為什麼延後 | 觸發條件 |
|---|---|---|---|
| 知識索引層（page table） | §2.2 | 沒有「worker 依過期規格／wiki 做錯」的實例 | 30 天內出現 ≥2 例，或 Leon 要求 |
| 路由規則檔（`routes.json`）＋router 訂閱者 | §5.4 | 活路由只有 2–3 條，寫死在 tracking_bus／open_items 就夠 | 路由規則 ≥5 條，或一個月內改規則 ≥3 次 |
| 優先帶（SRE criticality） | §4.5 | 單一使用者、`max_active_workers` 3（樣板 :3 的算式）；整數 priority 夠用 | 佇列同時 ≥5 件，且出現「Leon 等著的被排在後面」案例 |
| syscall 持久化步驟日誌 | §8.1 | 重推同一個 sha 是 no-op；NEXT_ACTION 有閘門（next_action.py）；重複 PR 用 `gh pr list --head` 查得到 | 實際發生一次重複對外動作（重複 PR、重複留言、重複刪除） |
| 事件溯源進階：事件 `v` 欄、補償事件、快照 | §8.1 | 量小（task 事件每天數十筆 🟡）；Azure 自己說不適合 MVP | 單一串流 >1,000 筆，或 rebuild >5 秒 |
| 階層：manager 任務、OTP 重啟、預算切分、認養、委派子集檢查 | §9、§6.3 | 邊際節省 ~5.6k tokens／天 🟡；多 agent ~15× tokens | §9 的量測閘門 |
| 預算 enforcer | §12 | `--bg` 沒有 harness 機制；USD 要自己換算 | 一次失控（單任務 >8 小時或明顯異常花費無人察覺），或 Leon 要求 |
| Notification hook 當推播 | §11 P1 | `--bg`、agent view 關著時會不會觸發未證實 | spike 或之後實測證實會觸發 |
| 部署／hwmon 事件進匯流 | §5.1 | 沒有讀者需要 | 有投影或通知要用到 |

---

## 附錄 A：來源（只列本 session 親自開過的；細節與引文在各研究底稿）
| 主題 | 來源 | 底稿 |
|---|---|---|
| Claude Code：agent view、hooks、headless、CLI、sessions、sub-agents、permissions、settings、worktrees、mods overview | code.claude.com/docs/en/{agent-view, hooks, headless, cli-reference, sessions, sub-agents, permissions, settings, worktrees, plugins/mods/overview} | research-cc-sessions.md、research-patterns.md、research-mods.md |
| Claude Code mod 型別（2.1.299） | 本機 plugin-authoring/types/claude-code.d.ts、reference.md | research-mods.md |
| k8s：API conventions、GC、Leases | github.com/kubernetes/community …/api-conventions.md；kubernetes.io docs | research-patterns.md |
| SQS visibility timeout、DLQ | docs.aws.amazon.com SQS Developer Guide | research-patterns.md、research-bus.md |
| Google SRE book「Handling Overload」 | sre.google/sre-book/handling-overload/ | research-patterns.md |
| Airflow DAGs／trigger rules | airflow.apache.org/docs/…/core-concepts/dags.html | research-patterns.md |
| GitHub required／status checks | docs.github.com | research-patterns.md |
| git-worktree | git-scm.com/docs/git-worktree | research-patterns.md |
| Temporal：detecting failures、retry、parent close policy、workflows、activities | docs.temporal.io | research-patterns.md、research-frontier.md |
| Erlang/OTP supervisor | erlang.org/doc/system/sup_princ.html（OTP 29.1.1） | research-patterns.md、research-frontier.md |
| Anthropic：effective context engineering、building effective agents、multi-agent research system | anthropic.com/engineering/… | research-patterns.md、research-frontier.md |
| Event Sourcing（Fowler）、Azure Event Sourcing／CQRS | martinfowler.com/eaaDev/EventSourcing.html；learn.microsoft.com/azure/architecture/patterns/… | research-bus.md、research-frontier.md |
| SQLite WAL、transactions、autoincrement、conflict | sqlite.org/{wal, lang_transaction, autoinc, lang_conflict}.html | research-bus.md |
| CloudEvents | github.com/cloudevents/spec | research-bus.md |
| outbox／idempotent consumer | microservices.io | research-bus.md |
| MemGPT、AIOS、Letta、OpenAI handoffs、DBOS、macaroons、UCAN、Capsicum | arXiv 2310.08560 v2、2403.16971 v5；github.com/letta-ai/letta；docs.letta.com；openai.github.io/openai-agents-python；docs.dbos.dev；research.google；github.com/ucan-wg/spec；usenix.org | research-frontier.md |
| Python graphlib | 本機 Python 3.14.3 `graphlib.TopologicalSorter`（docstring） | 本文 §4.5 |
| **修訂時重開／新開**（2026-10-14） | code.claude.com/docs/en/sessions（〈Resume a running background session〉〈What a resumed session restores〉）、/agent-view（〈What carries over when you background〉〈The supervisor process〉、從 shell resume、Notification）、/cli-reference（`--session-id`、`--setting-sources`、`--max-budget-usd`、`respawn`、`--disallowedTools`）、/sandboxing（新開：範圍、受保護路徑、網路、`--settings` 開啟方式）；sqlite.org/pragma.html（synchronous） | 本文 §4.4、§5.6、§6.2、§6.4、§11、§12 |
| **修訂時的本機查證** | `~/.claude/settings.json` 的 allow／deny 計數（只計數與篩選，不改）；把 block-dangerous-git.sh 當黑盒餵 5 個指令看 exit code；in-memory SQLite 3.51.2 試跑 schema 遷移；grep 三份 chill-guards 的 `tool.call`；`ls -l` event-bus.sqlite3；讀 dispatch.sh、verify.py、auto_verify.py、event_bus.py、tracking_bus.py、backup.sh、worker-settings.template.json、next_action.py、token_audit.py | 本文〈審查與修訂〉 |

🔴 沒打開、不作為建議依據：Gray & Cheriton「Leases」（SOSP 1989）、Garcia-Molina & Salem「Sagas」（1987）、Borg／Omega 論文、「Build Systems à la Carte」、Meyer Design by Contract、LangGraph、Greg Young CQRS PDF、seL4、Akka；Kreps「The Log」原文 404（只讀到鏡像，本文已不引用）、Kafka 官方文件頁沒載入（讀的是 Confluent 鏡像）。

🔴 修訂時仍未證實（全部列進 spike 或標為待查，不作為建議依據）：Notification hook 在 agent view 關著時是否對 `--bg` 觸發；`claude stop`＋`--bg --resume`、`respawn` 是否保留 `--settings`／`--add-dir`；`--setting-sources` 排除 user 時 `--settings` 是否仍載入；settings 的 `deny: ["Bash"]` 是否等同 `--disallowedTools Bash`；event-bus.sqlite3 是否在沙箱「most of its contents」的受保護範圍；`PRAGMA synchronous` 是每連線還是存在檔案；sqlite3 CLI 的預設鎖等待；permission-modes 的 protected paths（沒開）。
