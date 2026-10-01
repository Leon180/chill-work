# 邊界設計：把 panel＋orchestrator＋AI 工具抽成「可下載即用」的開源引擎

- 狀態：Proposed（設計，不動現有 code）
- 日期：2026-10-01
- 目標帳號：**github.com/Leon180**（個人，與 panel 現有 personal remote 一致）
- 決策者：Leon
- 範圍：panel（cat-cafe-panel）、orchestrator（orchestrator-v2）、dispatch 技能與 hooks（~/.claude）、eval（agent-lab）
- ⚠️ 名稱 `fleet` 為暫定工作名。⚠️ 另見 §8 兩個前置確認（帳號、IP）。

## 0. 一句話
不是「把三個 repo 合併」，而是**把「可重用引擎」與「你公司專屬的設定／內容」沿著一條已經半成形的縫切開**：引擎進個人公開 repo，設定與內容留本機（私有）。使用者 clone 引擎、填自己的 `config`，就能跑自己的 agent 艦隊。

## 1. 目標 / 非目標
**目標**
- 一個 `git clone` + `./install.sh` + 填 `config.example` 就能跑的 repo。
- 零公司識別資料外流（repo 名、內網位址、單號、同事個資、憑證、路徑）。
- 後續可打包成 app（§7）。

**非目標（這份不做）**
- 不搬動 / 不公開任何工作帳號 repo（orchestrator-v2、agent-lab、cat-cafe-panel 都留原處）。這份是**乾淨抽取**，不是遷移。
- 不動現有 live code（純設計）。
- 不含 agent-lab 的 handoff／experiments（那是研究日誌，不是引擎）。

## 2. 兩層定義
| | 引擎層（進公開 repo） | 設定／內容層（留本機私有） |
|---|---|---|
| 本質 | 泛用機制，任何人都能用 | 你的艦隊的事實與憑證 |
| 版控 | github.com/Leon180（公開或私有皆可） | 本機 git，或你自己的私有 remote |
| 例 | dispatch 邏輯、panel UI、verify、hooks | 專案登記表、repo 路徑、ClickUp/Slack token、內部 skill |

## 3. 逐元件分類

### 3.1 Panel（cat-cafe-panel，~41 個 py 模組 + js/ + html）— **幾乎全是引擎**
- **引擎**：`panel.py`、`panel_liveness/resources/decisions/notes/close_sweep/next_action/respawn/restore/orch/proctree/remove/inbox/import/tokens.py`、`progress*.py`、`tracking*.py`、`term*.py`、`js/`、`*.html`、`tests/`、`docs/adr/`。
- **需參數化（已半做）**：資料路徑已用 `PANEL_*` env 覆寫（SESSIONS_DIR、JOBS_DIR、PROJECTS_DIR、NOTES_PATH、TRACKING_DIR、ORCH_REGISTRY、DECISIONS_PATH…）→ 只要把預設值收進 `config`。
- **整合點需抽掉憑證**：`slack_*.py`（Slack token/channel）、ClickUp 相關 → 走 `.env`。
- **私有**：推送目標（目前 personal `Leon180`）、任何 worlds/ 內的客製。
- 待修技術債（已知）：full `unittest discover` 的 import-order 污染（見該 repo ADR 0022）；要公開前值得把那 3 個路徑常數改惰性讀取。

### 3.2 Orchestrator（orchestrator-v2）
- **引擎**：`orch.sh`、`_run.py`、`active.py`、`branch_rules.py`、`config.py`、`control.py`、`projects.py`、`respawn.py`、`spawn_requests.py`、`watchdog.sh`、`test_v2.py`。
- **私有/設定**：`config.json`（**projects 登記表**＝公司 repo、base branch、CI gate——這是最大一塊私有）、`worker-settings.template.json`（公司路徑白名單）、`com.leon.orch-watchdog.plist`（本機路徑）。
- **需 scrub → 範本**：`worker-contract.md`（含公司 repo、流程用語）→ `worker-contract.example.md`。
- 待清：9 個 `.bak-*`、`backups/`、`prompts/`（打包前清掉，不進 repo）。

### 3.3 Dispatch 技能與 hooks（~/.claude/skills/dispatch + hooks）
- **引擎（結構上是艦隊核心，雖目前未追蹤）**：`dispatch.sh`、`verify.py`、`auto_verify.py`、`capacity.py`、`pool.py`、`board.py`、`inbox.py`、`next_action.py`、`record.py`、`rules.py`、`verify_rules.py`、`state.py`、`sync.py`、`reconcile.py`、`relabel.py`、`wake_stuck.py`、`evidence.py`、`questions.py`、`token_audit.py`、`backup.sh`、`run.sh`、tests、`next_action.schema.md`、`SKILL.md`、`README.md`。
- **整合點需抽憑證**：`clickup.py`（ClickUp API）、`config.py`（讀路徑/帳號）→ `.env` + `config`。
- **需 scrub**：`worker-contract.md`、`HANDOFF-static.md`（公司脈絡）。
- **hooks（引擎，泛用防護）**：`block-cd.sh`、`block-dangerous-git.sh`、`deliver-inbox.sh`（＋各自 `.test.sh`）。

### 3.4 Skills（三類）
- **直接可帶（已判定泛用、已追蹤）**：`diagnosing-bugs`、`grill-me`、`grilling`、`handoff`、`karpathy-guidelines`、`research`、`to-questionnaire`、`verification-before-completion`、`writing-for-agents`。
- **泛用但目前未追蹤 → scrub 後可帶**：`graft`、`verify-premises`、`codebase-sweep`、`daily-work-report`。
- **公司耦合 → 留私有或做成範本**：`bug-inbox`、`ticket-triage`、`sprint-spec-check`、`pr-unblock`、`dispatch`（含公司 config）、`synced`（claude.ai 同步，不屬本 repo）。

### 3.5 Eval（agent-lab/orch-tools/eval）— **引擎**
- `events.py`、`metrics.py`、`SCHEMA.md`、`test_eval.py`（剛建，純標準庫，零公司耦合）→ 直接進引擎。

## 4. 要參數化的公司專屬值（抽成 config/env 的清單）
| 值 | 現在在哪 | 去哪 |
|---|---|---|
| 專案登記表（repo、base、CI gate、slug） | `orchestrator/config.json` `projects` | `config/projects.example.json` |
| 本機 repo 路徑（cts-member-server…） | config.json、worker-settings | `config`（每人自填） |
| GitHub 帳號 / remote | gh auth、各 repo remote | `.env`（`GH_ACCOUNT` 等） |
| ClickUp workspace/list/token | `clickup.py`、panel | `.env`（`CLICKUP_TOKEN`、`CLICKUP_WORKSPACE`…） |
| Slack token/channel | `slack_*.py` | `.env` |
| Worker 白名單路徑 | `worker-settings.template.json` | 由 config 的 repo 路徑生成 |
| worker-contract 公司用語 | `worker-contract.md` | `worker-contract.example.md` |
| Panel 資料路徑 | `PANEL_*`（已 env 化） | `config` 給預設 |

## 5. 目標 repo 結構（monorepo）
```
fleet/                      # github.com/Leon180/chill-work（暫名）
  panel/                    # 3.1 引擎
  orchestrator/             # 3.2 引擎
  dispatch/                 # 3.3 引擎（dispatch 技能核心）
  hooks/                    # 3.3 hooks
  skills/                   # 3.4 可帶的泛用 skill
  eval/                     # 3.5
  config.example/           # projects.example.json、worker-contract.example.md
  .env.example
  install.sh                # 裝 hooks＋skills、連 config、起 panel
  README.md / docs/adr/
```
使用者流程：`clone` → `cp -r config.example config && 填` → `cp .env.example .env && 填 token` → `./install.sh` → panel 起、orchestrator daemon 起。

## 6. 絕不外流清單（scrub 檢查）
- `~/.claude/projects/`（transcripts：公司原始碼、正式庫 SQL、客戶單號）、`file-history/`、`settings.json`（366KB 公司路徑）、`history.jsonl`、`sessions/`。
- 任何 `config.json` 實體值、`.bak-*`、`backups/`、`prompts/`、agent-lab 的 `HANDOFF-*`／`experiments/`。
- 公開前跑一次全文掃描：公司名、內網網域、同事姓名/email、單號格式（`CU-`、`#\d{4}`）、repo 名、絕對路徑 `/Users/…/commeet`。（`~/.claude` 已於 2026-08-10 做過一次，可沿用那套規則。）

## 7. 做成 app 的路徑（在引擎抽好之後）
1. **一鍵安裝**：`./install.sh` 或 `pipx install fleet` 或 `docker compose up`（panel + orchestrator daemon + 預設 hooks）。
2. **打包**：panel 已是本機 web server，orchestrator 已有 `.plist` daemon 範式 → 包成單一服務。
3. **GUI 安裝器 / 選單**：最後一哩，非必要。

## 8. 前置確認（兩個，Leon 拍板）
1. **帳號**：已確認 `github.com/Leon180`（個人），與 panel 現有 personal remote 一致 → 無衝突。
2. **IP 歸屬**：orchestrator-v2、agent-lab 建在**工作帳號 LeonLiCo** 下。抽成個人公開 repo 前，建議先確認這套工具的歸屬（個人專案 vs 雇主 IP），再決定公開/私有。這點只提醒，決定在你。

## 9. 分階段落地（每階段獨立、可停）
- **P0（本文）**：邊界設計。✅
- **P1**：抽最獨立的 **panel** 成 `Leon180/chill-work` 的 `panel/`（它最接近成品、耦合最少），附 `config.example` + CI。試水溫。
- **P2**：抽 orchestrator + dispatch 核心 + hooks + eval，參數化 §4 清單。
- **P3**：scrub 並帶入 §3.4 可帶的 skill。
- **P4**：`install.sh` + 文件，達成「clone 即用」。
- **P5**：打包成 app（§7）。

## 10. 待決清單
- 暫名 `fleet` 是否採用。
- 公開 or 私有 repo。
- §8 的帳號與 IP 兩項。
- P1 是否先只做 panel 試水溫（建議：是）。
