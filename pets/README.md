# pets — 桌面寵物（macOS 殼）

方案 A2（PROPOSAL-desktop-pets-v2）：Swift 選單列小 app，在**主螢幕**放一個透明、置頂、預設滑鼠穿透的 NSPanel，
裡面一個 WKWebView 跑面板的 `/pets.html`。每個未結案 worker session 都是一隻獨立桌寵，常駐桌面上並顯示狀態；一個漫畫泡泡輪播有更新的 worker。桌寵可在桌面走動、排排坐或躲在角落，參考《角色屋 桌面夥伴》的桌面陪伴模式。

| 層 | 位置 | 誰負責 |
|---|---|---|
| 全 worker 狀態 | `GET /api/state` | 面板 |
| 對應表（狀態 → 動作／角色池／頻率） | `panel/pets.json` | 資料，不是程式 |
| 畫、點擊、bubble queue、寵物定位與模式、記偏好 | `panel/pets.html`＋`panel/js/pets.js` | 頁面（換殼不用重寫） |
| 透明置頂視窗、熱區切換滑鼠穿透、開 URL | `pets/ChillPets`（Swift） | 殼（不放業務邏輯） |

- 顯示所有目前追蹤、未結案的 workers（含交件超過時間窗的 compact rows），另有角色鮮明的 orchestrator 與 decision inbox。每隻寵物可單獨拖曳，位置會按 session 記住；agent 資料已缺失時顯示數量，不靜默隱藏。
- Worker 狀態使用文字、標記與角色姿態表示。半透明泡泡每次只播一位，三角尾巴連到說話角色的圓形肖像邊緣；新摘要只播一次，無新摘要時低頻提醒；可暫停、安靜模式和調頻率。
- 點一下任一寵物會開啟專屬輸入框；worker 訊息走既有 `/api/tell`，orchestrator 走 `/api/orch/tell`，decision inbox 的文字會回覆目前待決策項目，沒有待決策時則轉給 orchestrator。各 API 只寫收件匣／決策檔，不直接喚醒或停止行程。輸入框可再開啟對應工作面板。
- 長按約 0.4 秒後拖曳；位置按角色或 session 保存，已不存在的 session 位置會清掉。控制列可切換桌面走動、排排坐、躲在角落。進度泡泡不顯示 transcript detail、pending tool payload 或自由文字 note；工作中的短摘要取自 state 的 `says`。
- **不會開機自動啟動。**
- 殼只開本機面板的網址（http、127.0.0.1／localhost、同一個 port），頁面要它開別的一律不理。

## 執行（手動）

```
swift build -c release --package-path <chill-work>/pets/ChillPets
<chill-work>/pets/ChillPets/.build/release/ChillPets          # 預設連 http://127.0.0.1:8787/pets.html
CHILL_PETS_URL=http://127.0.0.1:8799/pets.html <…>/ChillPets   # 連預覽用的面板
```
選單列的 🐾 → 「重新載入」「顯示／隱藏」「結束」。

## 測試

- `swift test --package-path pets/ChillPets`：座標換算、熱區、URL 白名單、訊息解析。
- `node panel/tests/pets-browser.cjs`（或 `run-browser-engines.py -k pets`）：全員桌寵與特殊角色、對話路由、決策回覆、拖曳／位置記憶、對話框圖層。

## 已知限制（MVP）

- 只放主螢幕：每個螢幕各開一頁的話，每隻寵物會重複出現。多螢幕之後再做（例如由殼指定哪一頁畫哪幾隻）。
- 切換滑鼠穿透是 30 Hz 輪詢游標位置，第一下點擊有可能被吃掉（v1 研究的推論）——**需要實際在桌面上試**。
- 角色用 session id 穩定分配到 `pets.json` 的內建角色池；主面板角色偏好目前仍在不同 WebView 的 localStorage，尚未共享同一份角色設定。
- `/api/state` 提供全員狀態；`/api/tasks/progress` 目前仍是平面 tickets。只有 API 回傳明確 parent/child 關係時才建立 task tree，否則平鋪並提示。此資料缺口另見 GitHub issue #5。
- worker chip 只使用目前 progress payload 中明確綁定的 session 關係；缺少權威 task-worker 關聯時，UI 保留「未連結」狀態。資料契約另見 GitHub issue #4。

## 角色匯出成靜態 SVG（給 A1／Rive／手機用）

`node tools/export-svg.cjs --out <目錄>` 會輸出每個角色 × 動作 × 毛色一張 SVG，另附 `manifest.json`（2026-10-14 實跑結果：5 個角色、360 張）。
原始碼仍然是 `panel/js/actors-vector.js`：改了角色就重跑這支，**不要手改輸出檔**。
