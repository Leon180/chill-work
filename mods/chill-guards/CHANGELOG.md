# chill-guards CHANGELOG

版本規則（mod-testing-research §4.4）：**行為改變才升號**。
- patch：規則微調或修 bug；
- minor：新增 guard 或命令；
- major：block 的語意改變，或設定格式改變。

每一筆都寫「行為差異」與「對應的測試或 golden fixture」。發版時打 tag `chill-guards--vX.Y.Z` 當回滾錨點：
`git checkout chill-guards--vX.Y.Z -- mods/chill-guards`。

目前是用本機相對路徑的 marketplace，從原地載入，所以 `version` 欄位不影響實際載入哪一版——**真正的版本就是 git commit**。
如果以後改從 GitHub marketplace 安裝，manifest 裡有 `version` 就一定要升號，否則使用者收不到更新。

## 0.2.1（2026-10-14）— patch：worker 不再讀自己的 transcript
- **行為差異**：askguard 先比對登記檔、確認這支是現任 orchestrator，才讀 `session.messages()`。
  0.2.0 是先讀 messages 才判斷身分，所以每支 worker 每次結束回合都白讀一次 transcript
  （規格 askguard.py 的寫法是「worker 連 transcript 都不讀」）。擋或不擋的判定結果都不變。
- 對應的測試：`engine-askguard` 的「allow: a worker session — its transcript is never read」。
  它斷言 `session.messages` 沒被叫到、也沒去問面板。
  - 前一版這條斷言寫的是 `fs.read === 1`，Leon 實跑得到 2，原因是 askguard 和 ctxguard 各讀一次登記檔，這本來就是正確行為。
  - 所以那一版的問題在測試寫錯，而它剛好讓我們看到實作真正的缺口（多讀了 transcript）。
- 這一版也包含下面「測試分層與 CI」那段的所有內容。

## 測試分層與 CI（併入 0.2.1）
- 測試依職責拆檔：`unit-*.test.ts`（純函式，不碰 `$`）、`engine-*.test.ts`（經由 `$.classic.Stop`、`$.command.run`）。
  用檔名前綴分，不用子目錄：`claude plugin test` 會不會遞迴找子目錄沒有實測過，找漏了測試會**靜默不跑**。
- `tests/fixtures/stop-cases.ts`：askguard 的 golden 案例。3 個取自線上真的擋下的回合（2026-10-12、13，已去識別化），3 個是反例。
  在 unit 和 engine 兩層都會跑。test 環境沒有 fs，所以 fixture 寫成 TS 模組、用 import 載入，而不是在執行時讀 JSON。
- askguard 的 engine 測試補齊 7 種情況：block、allow、讀檔失敗、process 起不來、逾時（超過 5 秒）、stop_hook_active、下層已擋。
  每個 stub 都會計數，測試會斷言「該被叫到的確實被叫到」（避免 hook 被靜默跳過，卻因為 fail-open 而照樣通過）。
- ctxguard 的 engine 測試：補上 stop_hook_active，以及「不是 orchestrator 就不讀 usage」。
- CI 新增 mod 這一關：釘死 Claude Code 版本，依序跑 `claude plugin validate --strict`、marketplace 的 validate、`claude plugin test`。

## 0.2.0（2026-10-14）
- 第一版正式收進 chill-work（由 261c2659 的原型 0.1 收斂而來）。
  - askguard：Stop hook，擋下「現任 work orchestrator 提問卻沒附存在的決策 id」。
  - ctxguard：每個實例的現任 orchestrator，50／60% 時 toast；≥70% 每 5 個百分點擋一次，要求先寫交接文件。
  - 狀態列：顯示 ctx% ＋ hwmon 待摘要。
  - `/token-audit`：參數白名單。
  - 任何錯誤都回傳下層的結果（fail-open）。
- 測試：Leon 用 `claude plugin test` 跑過，42 個全過、0 失敗。
