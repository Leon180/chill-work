# `NEXT_ACTION.json` schema（v1）

程式內常數：`next_action.py` 的 `SCHEMA_VERSION`、`TOP_REQUIRED`、`TOP_OPTIONAL`、`ACTION_FIELDS`、`PATTERNS`、`CLAIMS_REF`。本檔與常數不一致時**以常數為準**，並回報本檔過期。

## 位置與生命週期

- worker 的 **worktree 根目錄**，檔名固定 `NEXT_ACTION.json`。
- **不 commit**（`N2.not_committed` 會擋）。`git status` 檢查時只忽略未追蹤的 `NEXT_ACTION.json` 與 `CLAIMS.jsonl`。
- 大小 ≤ 16 KB。

## 形狀

```json
{
  "version": 1,
  "actions": [
    {"action": "push",    "repo": "example-org/example-repo",
     "branch": "fix/LeonLi/TICKET-1-fee-rounding",
     "head_sha": "<40 位小寫 hex>", "claims_ref": "CLAIMS.jsonl"},
    {"action": "open_pr", "repo": "example-org/example-repo",
     "branch": "fix/LeonLi/TICKET-1-fee-rounding", "base": "develop",
     "head_sha": "<同上>", "claims_ref": "CLAIMS.jsonl"}
  ],
  "summary": "修 fee 四捨五入；測試 12/12（只顯示，不參與判定、不執行）"
}
```

## 欄位（封閉：多一個＝拒絕，少一個＝拒絕）

| 頂層 | 必填 | 型別／限制 |
|---|---|---|
| `version` | ✓ | 整數 `1` |
| `actions` | ✓ | 陣列，1–4 項，**依序**執行 |
| `summary` |  | 字串 ≤200 字、不含控制字元；**只顯示不執行** |

| action | 必填欄位（剛好這些） | 對應常駐授權 |
|---|---|---|
| `push` | `action` `repo` `branch` `head_sha` `claims_ref` | A1（#1） |
| `open_pr` | 上列＋`base` | A2（#2） |
| `merge_into` | 上列＋`base` `pr` | A3（#3） |
| `panel_merge_restart` | 上列＋`base`（必須 `main`），`repo` 必須 `example-org/chill-work`；dispatch config `panel.merge_mode` 必須是 `local`（沒設＝`pr`＝一律擋，改走 push＋open_pr） | A4（#4） |
| `post_draft` 或任何其他字串 | 不檢查欄位 | **A5／清單外 → 一律 `blocked`＋升級給 Leon** |

| 欄位 | 限制 |
|---|---|
| `repo` | `^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$`；擁有者另限 `example-org`／`example-org` |
| `branch`、`base` | `^[A-Za-z0-9][A-Za-z0-9._/-]{0,199}$`，且不含 `..`、`//`、`@{`，不以 `.lock`、`/`、`.` 結尾 |
| `head_sha` | `^[0-9a-f]{40}$`——worker 交件當下的分支 tip |
| `pr` | 正整數（排除 bool） |
| `claims_ref` | 只能是字面 `"CLAIMS.jsonl"` |

**為什麼沒有 `title`／`body`／`command`／`merge_method`**：任何自由文字欄位都會被當成「worker 替 orchestrator 決定要執行的內容」。PR 標題與合併方式由 orchestrator 自己決定。字元集不含空白、`;`、`$`、`` ` ``、`|`、`&`、引號，所以 `"branch": "x; git push -f"` 在 schema 層就被拒。

## 判定

每條規則 `{rule, action_index, ok, evidence}`；`ok` 為 `true`／`false`／`null`。

| 總結 | 條件 | 結束碼 |
|---|---|---|
| `ready` | 全部 `true` | 0 |
| `blocked` | 任一 `false`（前提查得到且不成立） | 1 |
| `unknown` | 沒有 `false`，但有 `null`（讀不到、網路失敗、verify.py 自己出錯） | 2 |

輸出另含 `pins`（執行前要再比對的 ref→sha）與 `steps`（只有 `ready` 才有，人可讀，**本工具不執行**）。
