# clickup_watch — ClickUp 異動鏡像

把 ClickUp 的追蹤子樹攤成一個檔案一個節點，用 **git 當 diff 引擎**。

設計理由來自實測（原始量測紀錄 CLICKUP-WATCH.md 屬私有研究筆記，未隨 repo 附）。三句話版本：

1. **`date_updated` 是會說謊的彙總值**——8 種操作只有 3 種會推進它
   （Q9）。thread 回覆、留言改寫、留言刪除、子任務新增全部不動。
   ⇒ **不能靠時間戳剪枝，追蹤集內一律全量重抓。**
2. **ClickUp 的 id 穩定**（留言內文被改寫後 id 不變）
   ⇒ 不需要 tree-diff 演算法，diff 退化成「id 集合差」+「同 id 文字差」。
3. **webhook 補不完**（Q11.3：官方 28 個事件沒有 thread 回覆、沒有留言刪除、
   沒有 Doc 事件）⇒ 全量抓取 + diff 是唯一全覆蓋的方法。

## 架構上的硬限制：抓取層不在這支腳本裡

MCP 工具只有 agent 叫得動，而這台機器**沒有 ClickUp API token**
（設定走 OAuth，`env` 是空的）。所以：

```
agent 呼叫 MCP  ──►  把原始回應寫進 raw/  ──►  mirror.py 負責其餘全部
    （只有 agent 做得到）                      （純本機，可獨立重跑）
```

日後若拿到 personal API token，可以在 `mirror.py` 旁邊加一個 fetch 模組，
其餘完全不用改——這也是刻意把抓取與轉換切開的原因。

## 用法

```sh
# 1. agent 把 MCP 回應存成 raw/<kind>.<id>.json（命名見下）
# 2. 攤進鏡像
python3 mirror.py --root ~/clickup-mirror ingest --raw ./raw
# 3. 存成一個快照
python3 mirror.py --root ~/clickup-mirror commit -m "2026-09-07 14:00"
# 4. 看這一輪動了什麼
python3 mirror.py --root ~/clickup-mirror report --base HEAD~1 --diff
python3 mirror.py --root ~/clickup-mirror report --json   # 面板 / agent 用
```

## `report --json`：面板與 agent 的介面

```json
{
  "base": "HEAD~1",
  "head": "004ea42043bff047715464d598dadcace3b7c43b",
  "summary": {"modified": 1},
  "changes": [{
    "kind": "task_description",
    "task_id": "86aaaaaa2",
    "change": "modified",
    "path": "tasks/86aaaaaa2/description.md",
    "summary": "單 86aaaaaa2 的描述",
    "meta": {},
    "diff": "@@ -3,7 +3,7 @@ ... -共 3 個項次 +共 4 個項次（PM 更正）",
    "diff_truncated": true
  }]
}
```

`kind` 是封閉集合，路徑會被還原成 ClickUp 的節點身分，面板不必自己 parse 路徑：

| `kind` | 帶的 id | 對應的 PM 動作 |
|---|---|---|
| `list_index` | `list_id` | 單被加入/移出清單、排序變動 |
| `task_fields` | `task_id` | 狀態／優先度／負責人等欄位 |
| `task_description` | `task_id` | **PM 直接改規格內文** |
| `comment` | `task_id`, `comment_id` | 留言新增／**事後改寫**／刪除 |
| `reply` | `task_id`, `comment_id`, `reply_id` | **thread 內補規格**／刪除 |
| `doc_page` | `doc_id`, `page_id` | PRD 文件某一頁被改 |

`change` ∈ `added` / `modified` / `deleted` / `renamed`。

- **`meta`** 是該節點現值的 front matter，讓面板直接顯示「誰寫的／誰改的」
  （留言帶 `user`、doc page 帶 `edited_by`）。描述沒有這個資訊是因為
  **ClickUp 本身不提供 task 描述的 `edited_by`**，不是我們沒抓。
- **`deleted` 的節點不帶 `diff`**（沒有新內容可給），要看原文用
  `git show <base>:<path>`。
- **`diff` 有 `--max-diff-bytes` 上限（預設 4000），超過會設 `diff_truncated`。**
  這個上限不是效能考量，是這整個設計的前提：內容留在磁碟、只有 delta 進 context。
  一頁被整份改寫的 PRD 可以有數萬字，不設限的話 `--json` 會把我們想避開的東西塞回去。

### raw 檔名約定

| 檔名 | 來源 MCP 工具 |
|---|---|
| `list.<list_id>.json` | `clickup_filter_tasks`（**務必帶 `include_closed: true`**，見 Q3.7） |
| `task.<task_id>.json` | `clickup_get_task` |
| `comments.<task_id>.json` | `clickup_get_task_comments` |
| `replies.<task_id>.<comment_id>.json` | `clickup_get_threaded_comments` |
| `docpages.<doc_id>.json` | `clickup_get_document_pages`（**不是** `list_document_pages`，後者沒有時間戳，見 Q11.5） |

`replies.*` 要帶兩個 id，因為 `get_threaded_comments` 的回應裡沒有 task id，
不帶的話無法決定要寫進哪張單底下。

## 每輪的呼叫序列

```
廣度層（可剪枝，固定 6 次）
  filter_tasks(list, order_by="updated", include_closed=true, page=0)   ×3
  get_task(每個 list 排第一的那張)                                       ×3
      → 新單、描述編輯、狀態/欄位變更、頂層留言新增、子任務新增

深度層（不可剪枝，追蹤集大小 × 1~2 次）
  對每張追蹤中的單：get_task + get_task_comments        ← 無條件，不看時間戳
  只有 reply_count 變了才：get_threaded_comments
  對每份追蹤中的 doc：get_document_pages（一次拿全部頁的時間戳 + 全文）
      → 留言改寫、留言刪除、thread 回覆增刪、doc page 變更
```

追蹤集（＝在途的那幾張單）**必須顯式維護**，推導不出來——
因為那些異動根本不會讓單浮上來。

## 鏡像結構

```
lists/<list_id>.json                              有序 id 清單（偵測新增/移除/排序）
tasks/<task_id>/task.json                         欄位（正規化後）
tasks/<task_id>/description.md                    描述全文
tasks/<task_id>/comments/<cid>.md                 每則頂層留言一個檔
tasks/<task_id>/comments/<cid>.replies/<rid>.md   thread 回覆
docs/<doc_id>/pages/<page_id>.md                  每頁一個檔（front matter 帶 edited_by）
```

一個節點一個檔，所以 git 天生就給 **新增(A) / 修改(M) / 刪除(D)** 三種，
外加歷史（`git log -p <檔案>` 回答「這句規格什麼時候改的、之前寫什麼」）
與 delta 壓縮。**agent 只讀 `report` 的輸出，永遠不讀整棵樹。**

## 三個假 diff 陷阱（已在程式裡處理）

1. **會說謊的欄位**：`subtasks_count` 在子任務存在時仍回 0（懶算，要帶 `include`
   才計算）。連同其餘 `*_count`、`status_color`、`time_spent` 一起從快照剔除。
2. **順序不穩定**：front matter 的鍵一律排序輸出；`task.json` 用 `sort_keys=True`。
3. **內容重複**：`markdown_description` / `text_content` 不進 json，只進 `.md`，
   否則同一段文字會在 diff 裡出現兩次。

## 測試

```sh
python3 test_mirror.py
```

刻意只測 `date_updated` **偵測不到**的那幾類（那是這個工具存在的理由）：
留言內文改寫 → M、留言刪除 → D、thread 回覆刪除 → D、doc page 變更 → M。
第三輪用同樣的輸入重跑，斷言**不產生新 commit**——這條在驗正規化有沒有效，
沒有它的話每輪都會滿江紅的假警報。

## 尚未做的

- **追蹤集目前沒有持久化**，要靠呼叫端自己記得要抓哪幾張。
- **doc 層級的 `dateUpdated` 是不是可信的 rollup 未驗**（只在單頁 doc 上看過相等）。
  目前的作法是直接 `get_document_pages` 拿全部頁，不依賴那個 rollup，所以不影響正確性。
- 若要長期跑，鏡像 repo 應該放在 `~/clickup-mirror` 之類的獨立位置，
  而不是任何產品 repo 裡面。
