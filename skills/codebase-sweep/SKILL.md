---
name: codebase-sweep
description: Audit example-repo for the recurring defect classes this codebase actually produces — divergent write paths, v1/v2 endpoint drift, terminal-state handling gaps, migration transaction misuse, error-layer leaks, and i18n/enum omissions. Use when the user says "檢視 codebase", "掃一下有沒有類似問題", "其他地方有沒有一樣的漏洞", "codebase sweep", or after fixing a bug and wanting to find the same pattern elsewhere.
---

# Codebase Sweep — 同類問題掃描

Not a generic code review (use `/code-review` for a diff). This is a **pattern hunt**: given
a defect that was just found, or on a periodic schedule, find every other place in
example-repo where the same class of mistake exists.

Config: `~/.config/chill-work/sweep.yaml`。**先讀它的 `approval_gate`：
任何涉及改動的步驟都要先回報、等 Leon 確認。** 本 skill 預設全程唯讀——
開票、改 code 都要先問，不因為「順手」就做。

---

## Choosing the ref

Ask (or infer from the user's words) which ref to audit:
- **部署版本** (`repo.prod_tag`, e.g. `v2.27.4`) — when chasing something users are hitting now.
- **main** — when checking whether a fix is complete before release.

State the ref you used in the output. Reviewing `main` when the user meant the deployed tag
produces confidently wrong answers.

```bash
git -C <repo.root> fetch --tags
git -C <repo.root> grep -n "<pattern>" <ref> -- '*.go'
```

---

## The recurring defect classes

These are derived from bugs this repo has actually shipped. Run the ones relevant to the
area under audit; run all of them for a periodic sweep.

### 1. 分歧的寫入路徑 (the #1 source of bugs here)
A field is set in one path and forgotten in another. For the field under audit, enumerate
**every** writer。**先數再鑽**——全庫 grep 動輒數百行，整包進 context 沒有意義：

```bash
# 步驟一：只看「哪些檔案、各幾處」（通常 10–30 行）
git grep -c "<field_name>" -- '*.go' | grep -v '_test\.go' | sort -t: -k2 -rn | head -20

# 步驟二：只對前幾名檔案看實際行（挑 2–3 個檔案，不要一次全開）
git grep -n "<field_name>" -- '<那幾個檔案>'
```
Cross-check these path pairs — each has produced a real bug:
- `apply` vs `modify` (送單 vs 修改送單)
- 表單填寫 vs OpenAPI 轉建
- 一般費用項目 vs 分攤 (`addApportionDocFeeItem` / `updateApportionDocFeeItem`)
- add / update / **delete** — delete is the one usually missed

Report: 「欄位 X 有 5 條寫入路徑，其中 2 條沒有設定」 with file:line for each.

### 2. v1 / v2 / overview endpoint 漂移
The same data is exposed by several endpoints; a fix lands in one.
```bash
git grep -ln "getDoc\|getDocOverview\|getDocFeeItem" -- '*.go'
```
Check `internal/controller/` (v1), `internal/controller/openapi/`, `openapiV3/`, and the
`/doc/v2/` handlers all return the field consistently. Also: does the App (older client)
still work if the field is absent?

### 3. 終態 / 反向路徑處理不對稱
Forward transitions are implemented, reverse ones are not. For any status-mutating feature,
check all of: 送單(apply) / 修改(modify/MOD) / 簽核 / **駁回** / **作廢(VOID)** / **註銷(CNL)** /
抽單 / 刪除. The known asymmetry pattern: 作廢 and 註銷 revert a derived table, but 駁回 only
recomputes and never reverts. Terminal states (`CNL`, `VOID`) must not be re-processed.

### 4. 表單類型白名單
`switch doc_id` / `if DocID == PE || DocID == DE` lists that omit a form type.
```bash
git grep -nE 'DocID *== *"(PE|DE|ER|TR)"' -- '*.go'
```
Every such whitelist is a candidate omission — 預先付款報銷單 and 企業用車單 are the ones
usually missing. List each whitelist with its members and flag short ones.

### 5. Migration transaction 慣例
Per project convention (`dbmigrateV2`): `UseTransaction: false`, manual `Begin`, **no**
`txn.Error` check, `defer Rollback` — never `recover()`, which swallows a panic and records
the migration as succeeded.
```bash
git grep -n "recover()" -- 'migrations/**/*.go'
git grep -n "UseTransaction" -- 'migrations/**/*.go'
```

### 6. 3rd-party 錯誤外洩
`gorm.ErrRecordNotFound`, `sql.ErrNoRows`, driver errors must be wrapped inside the
repository implementation, never returned to service/controller.
```bash
git grep -n "gorm\.Err\|sql\.ErrNoRows" -- 'internal/**/*.go' 'server/**/*.go' | grep -v repository
```

### 7. i18n / enum 遺漏
New statuses and labels need three touch points: the enum, `zh`/`en` yaml translations, and
`es-CO.yaml` (the code-lang file that returns raw keys). Export paths use `enum.Label` and
bypass i18n — check both.

### 8. 金額 / 匯率一致性
- 取整位數：exchange rates round to 5 decimals in this codebase — check `Round(` calls.
- 相加前 vs 相加後取整 on any 分攤 / 退款 aggregation.
- 原幣 vs 台幣: a `_twd` suffixed field computed from an unconverted 原幣 amount.

---

## 指令輸出紀律

這個 skill 天生會產生大量 grep 命中，而**命中數不等於資訊量**。一律照這個順序：

1. `git grep -c`（每檔次數）或 `-l`（只列檔名）先取得分布
2. 挑出可疑的 2–3 個檔案，才看實際行號
3. 只對真正要判斷的片段用 Read，且帶 `offset`/`limit`，不要整檔讀

進了 context 的東西每輪都會重新傳送，所以「先全抓再挑」跟「只抓需要的」成本差很多倍。

---

## Method

For each class run the greps, then **read the hits** — grep alone produces false positives
and this skill's value is that its findings are real. For every candidate finding, verify by
reading the surrounding function, then classify:

- `CONFIRMED` — you read the code and the defect is present; give the failing input.
- `SUSPECT` — pattern matches but you could not confirm the trigger; say what would confirm it.

Drop anything you cannot get to at least `SUSPECT`. A long list of maybes is worse than a
short list of certainties.

---

## Output

```
## Codebase Sweep — <ref>  (掃描 N 類，發現 M 項)

### CONFIRMED
1. [分歧的寫入路徑] legal_entity_id 在 deleteDocFeeItem 未清除
   internal/service/docFeeItem.go:1204
   觸發：刪除最後一個費用項目後,doc_manage 仍留有舊法人 id → 付款報表歸屬錯誤
   同類已修：#6699（apply/modify 路徑）

### SUSPECT
2. [表單類型白名單] reportService.go:3193 isUseDocFee 只列 DE/費用申請/差旅報銷,未含預付單
   需確認:預付單是否本來就不該進這份報表

### 已檢查無異常
- migration transaction 慣例（12 個檔案）
- 3rd-party 錯誤外洩
```

Then offer: 「要開 ticket 還是直接修？」 — do not create tickets or write code unprompted.

---

## Periodic use

For a scheduled sweep, run classes 1–4 against `main` weekly and report only new findings
(diff against the previous run's output if the user keeps one). For a post-fix sweep, run
only the class matching the bug just fixed — that is where the same mistake will be.
