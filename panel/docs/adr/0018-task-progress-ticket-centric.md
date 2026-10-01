# 0018：任務進度以 ClickUp 單為中心；第一階段只做 example-repo

- 狀態：Accepted
- 日期：2026-09-15
- 決策者：Leon（「就工程師角度，我會關心的是這個任務進行到哪裡？是不是發 PR 了？目前合到哪些環境了？」；追加「動態有包含 github 了，但是動態上沒有連結到任務」）
- 出處：`TRACKING.md`「任務進度（以 ClickUp 單為中心；Leon 2026-09-15 定案，第一階段只做 example-repo）」全節；commit `03d3e6d` 訊息；`~/lab/experiments/2026-09-15-panel-task-progress/TASK-PROGRESS.md`

## 背景
任務動態回答「發生了什麼」，但工程師要的是「這張單走到哪」。

## 決定
- 任務動態多一個分頁「任務進度」：**每張單一列**，PR（含 CI）＋ develop／dev env／main／release／prod 五個徽章（✅／⏳ k/n／?／—）；`GET /api/tasks/progress` 唯讀、不收參數、遠端層可看、回應不含本機路徑。
- 挑單：ClickUp 指派給 Leon、45 天內更新、程式端再濾 done；加上有 session 綁定的單與釘選 PR 反查的單；取最新 60 張、寫「還有 N 張沒列」。
- 單號 ↔ PR：PR 標題或 head 分支含 `CU-<id>` 或 `<id>`，前後不能緊鄰英數字。
- 階段判定用面板自己的 bare mirror 做包含判定；判不出就標 `?` 並寫原因（不猜）。
- **與任務動態同一個開關、同一把單一寫者鎖**：追蹤關閉或面板唯讀時一個呼叫都不發、連 mirror 都不建。
- 動態 ↔ 任務關聯：每輪替所有動態掛 `task` 並把綁定那張單的 session 併進 `cats`；舊事件補掛不重發、不改已讀。
- 第一階段只看 example-repo；portal-api／CS 前端／pdfcpu 是第二階段。

## 理由
- 以單為中心是 Leon 的觀點（上引原話）；第一階段限一個 repo，因為部署 job 名稱、image 名稱、分支模型各 repo 不同（`TRACKING.md`「已知限制」）。
- `?` 是誠實的「判定不出」，不是 bug——例：開著的 feature base PR 對 main／prod 常是合併模擬衝突（`TRACKING.md`「已知限制」；同 [0002](0002-only-draw-verified-signals.md) 的判準）。

## 後果與代價
- 每輪多出 git／gh／kubectl 呼叫（`TASK-PROGRESS.md` 實測第一輪 git 734、gh 53、kubectl 1，之後補了 memo，🟡 補完後的數字以報告為準）。
- dev 視窗只看最近 20 個 develop push run；PR 索引第一次只翻 10 頁。
- `include_closed=false` 仍會回 done 的單，要程式端濾（🟢 `TRACKING.md`「哪些單」）。

## 相關
- [0011](0011-tracking-bound-only-panel-only-default-off.md)、[0016](0016-github-notifications-and-pins.md)
