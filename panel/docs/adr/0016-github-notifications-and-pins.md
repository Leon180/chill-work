# 0016：任務動態追 GitHub 通知＋手動釘選 PR／issue

- 狀態：Accepted
- 日期：2026-09-15
- 決策者：Leon（核可「GitHub 追蹤做 1+2」）
- 出處：`TRACKING.md`「GitHub 通知來源與手動釘選」全節；commit `d44f5ab` 訊息；`~/lab/experiments/2026-09-15-panel-github-tracking/GITHUB-TRACKING.md`

## 背景
portal-api issue #140 Max 回了「VCC 可以繼續」，面板沒提示——那一串沒有綁定任何 session，而 [0011](0011-tracking-bound-only-panel-only-default-off.md) 只追有綁定的（`TRACKING.md`、`d44f5ab`）。

## 決定
- 目標來源擴成三個並合併去重：`session`（原綁定）、`notification`（Leon 的 GitHub 通知）、`pinned`（面板貼網址）。
- **通知**：固定網址 `notifications?all=true&per_page=50`＋`If-Modified-Since`、照 `X-Poll-Interval`；只收 owner 在 `github_orgs`（預設 `["example-org"]`）、`PullRequest`／`Issue`；reason 明列收哪些（mention、team_mention、review_requested、assign、author、comment、state_change、manual），不收 `subscribed` 等；第一次輪詢靜默；只由通知帶進來的串關閉後收尾一輪再停追。
- **只讀、不改 GitHub 上的已讀**：不呼叫 `PATCH /notifications` 等；`tracking_sources.assert_read_only` 只准 `gh api -i [-H …] <path>`。
- **釘選**：只收 `https://github.com/<owner>/<repo>/(pull|issues)/<n>`、驗 org；上限 50、超過拒絕不截斷；壞檔不覆寫；釘選的不自動停追，由 Leon 手動停止；pin／unpin 屬本機層（[0013](0013-local-vs-remote-layer.md)）。
- 每輪 GitHub 目標最多 60、新基準線最多 10，其餘排隊（不是錯誤）。

## 理由（`TRACKING.md`「用法的取捨」「reason 逐一取捨」摘要）
- `all=true`：Leon 常在 GitHub 上先讀掉，不帶就看不到（#140 實測 `last_read_at` 晚於 `updated_at`）。
- 補列起點是 `updated_at` 往前 1 小時而不是 `last_read_at`，否則剛好跳過 Max 那句。
- `subscribed` 會把 watch 的整個 repo 拉進來。
- 只讀守門與假 `gh` 斷言兩道，突變測試各自讓測試變紅。

## 後果與代價
- 每輪多一次通知請求（304 不耗配額，🟢 實測）。
- 貼 `/issues/<n>` 但實為 PR 時，照 issue 追（沒有 review、CI）。
- 範圍只有 example-org；其他 org 要改 `config.json`。

## 相關
- [0011](0011-tracking-bound-only-panel-only-default-off.md)、[0013](0013-local-vs-remote-layer.md)、[0018](0018-task-progress-ticket-centric.md)
