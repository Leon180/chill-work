# 0020：變更流向以 PR 為主體；第 1 步只讀，test／stg 版本從 cd.yml 的 validate_inputs log 讀

- 狀態：Accepted（第 1 步）；第 2 步（開同步 PR 的按鈕）**待核可**
- 日期：2026-09-22
- 決策者：Leon（09-22 要追「合進 main 但沒進 develop」「合進 main 但還沒部署到 test／stg／prod」並看停留時間；排除規則「預設全部都要同步，只有例外要排除」）
- 出處：`PANEL-CHANGE-FLOW.md`；`progress_flow.py`、`progress_deploys.py` 模組說明

## 背景
任務進度（[0018](0018-task-progress-ticket-centric.md)）以 ClickUp 單為中心，沒帶單號的 PR 不會出現。
example-repo 近 30 天 418 支合併的 PR 裡 340 支 base main，develop 靠事後同步——漏網的正是沒人追的那幾支。

## 決定
1. 任務動態多第四個分頁「變更流向」：A（main 有、develop 沒有）、停留超過門檻、C（base main 沒合、develop 有、main 沒有）、
   B（進了 release tag、test／stg／prod 任一沒有；依 tag 摺疊），外加「判定不出」「已排除」兩個摺疊清單。
2. 判定一律沿用 `progress_git.contains`（祖先 → merge-tree 內容比對）與 `progress_stages.release_stage`；判不出是 ❔＋原因，不是「不含」。
3. **C 的前提（develop 含）要驗到才列**；判不出的進「判定不出」清單——真資料 27 支判不出，全列進 C 會淹掉真的 7 支。
4. 停留時間的「超過」只在一定為真時標：develop 到達時間取不到 PR 合併時間時用 commit 時間（下限），下限已超過才標。
5. test／stg 的版本：cd.yml 是 workflow_dispatch，run／jobs API 都沒有 inputs；`validate_inputs` job 的 log 印出 step env
   `IMAGE_TAG_INPUT`／`RUN_ID_INPUT`（🟢 09-22 實測）。環境由 deploy job 名稱最後一段 `Deploy to <env> K8s` 決定。
   prod 仍以 kubectl 為主，讀不到才退到同一份 cd.yml 資料（取代舊的「只認從 v* tag 觸發的 run」退路）。
6. 排除規則只有一份（`progress_flow.EXCLUSIONS`）：Release PR、只改 `.github/**`、label `sync-develop: n/a`（label 只管 A／C）。
7. 第 1 步**沒有任何按鈕與寫入端點**；「開同步 PR」是第 2 步，端點草稿在 `PANEL-CHANGE-FLOW.md`，另外核可。

## 理由
- 同 [0002](0002-only-draw-verified-signals.md)：可愛的畫面讓人更相信它——判不出就寫判不出，線索（標題提到 `#<號>` 的 develop PR）只當線索。
- 讀 log 而不是 kubectl 打 staging cluster：不用新增 kubectl context 權限與守門，而且 cd.yml 的 inputs 就是「部署了哪一版」的定義。

## 後果與代價
- 第一次算要 ~120 秒（7,075 支 git 指令，真資料）；之後包含判定有快取，~12 秒。每輪上限 90 秒，沒算到的標「下一輪接著算」。
- cd.yml 每個新 run 多 2 次 GitHub 呼叫（jobs＋log；ci_workflow_run_id 部署再 1 次），查過就快取。第一次 50 個 run 分 5 輪補完。
- log 過了保留期就讀不出版本（寫原因、不猜）；test／stg 很久沒部署時，「最近一次成功」會一直沿用記住的那筆。
- PR 索引多存 labels；索引版本改 2，第一次會重建（10 頁）。

## 相關
- [0002](0002-only-draw-verified-signals.md)、[0008](0008-single-screen-complete-closed-strong-auth.md)、[0018](0018-task-progress-ticket-centric.md)
