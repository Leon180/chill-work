# dispatch

把 ClickUp、GitHub issue/PR、git、部署證據與執行中的 Claude session 盤成一張板子，
指出**平台在哪裡對狀態說謊**，並在核可後派發背景 worker session。

## 設定

```sh
cp config.example.json config.json   # 填入實際值；config.json 已 gitignore
python3 config.py                    # 確認讀得到
python3 -c "import config; config.render_worker_settings()"
```

ClickUp 走 REST，token 放 `~/.claude/.clickup_token`（不進版控）。

## 跑

```sh
python3 -c "import board, json; print(json.dumps(board.build(), ensure_ascii=False))"
bash run.sh          # 排程 runner：落檔 + 只在 P0／session 卡住時通知
```

## 設計上最重要的三條

這三條都是**踩過才知道**的，不是設計時想到的：

1. **以單號為主鍵時，證據必須涵蓋已合併的 PR。** 只看 worktree 裡的分支會漏掉
   「主修正已上線、額外加固被放棄」的情況，把正常的票判成說謊。

2. **平台的狀態詞彙要照抄，不要自己翻譯。** `ready **to** prod`（待上）與
   `**on** prod`（已上）是兩件事；自創一個 `merged` 來表達前者，就是翻譯錯誤的溫床。

3. **證明不了的環境不能宣告落差。** 沒有可靠證據來源的環境（本專案是 `test`）
   一律回 `UNKNOWN`。寧可說「不知道」也不要無中生有——否則就是系統性假警報。

## 模組

| 檔案 | 職責 |
|---|---|
| `config.py` / `config.json` | 所有環境識別字，程式碼不寫死 |
| `state.py` | canonical 狀態、平台 adapter、`divergence()`。純函式 |
| `branch_rules.py` | 部署證據、hotfix base 決策、分支規則守門 |
| `evidence.py` | 四項不依賴命名的檢查（AHEAD → P0 的守門） |
| `clickup.py` | ClickUp REST（批量取數不走 MCP） |
| `reconcile.py` | session／branch 的本機事實 |
| `board.py` | 接起來，含關聯圖與成本紀錄 |
| `sync.py` | 回寫草稿（唯讀；`apply()` 需人核可才呼叫） |
| `questions.py` | Stage 1 問題佇列（一次只准一題在途） |
| `hooks/` | 4 支 hook：卡住偵測與板外指示 |
