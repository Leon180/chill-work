# pets — 桌面寵物（macOS 殼）

方案 A2（PROPOSAL-desktop-pets-v2）：Swift 選單列小 app，在**主螢幕**放一個透明、置頂、預設滑鼠穿透的 NSPanel，
裡面一個 WKWebView 跑面板的 `/pets.html`。

| 層 | 位置 | 誰負責 |
|---|---|---|
| 資料 | `GET /api/open-items`（A-1） | 面板 |
| 對應表（狀態 → 動作／顏色／動態） | `panel/pets.json` | 資料，不是程式 |
| 畫、點擊、長按拖曳、記位置 | `panel/pets.html`＋`panel/js/pets.js` | 頁面（換殼不用重寫） |
| 透明置頂視窗、熱區切換滑鼠穿透、開 URL | `pets/ChillPets`（Swift） | 殼（不放業務邏輯） |

- 只顯示**卡在 Leon** 或**紅燈**的（`pets.json` 的 `show`）。點一下開面板：session 開到那一隻的抽屜（`#session=`），其他開「未結案」（`?view=open`）。
- 長按約 0.4 秒後可以拖曳，位置會記住。**不會開機自動啟動。**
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
- `node panel/tests/pets-browser.cjs`（或 `run-browser-engines.py -k pets`）：殼會收到的 rects／open、拖曳、位置記憶。

## 已知限制（MVP）

- 只放主螢幕：每個螢幕各開一頁的話，每隻寵物會重複出現。多螢幕之後再做（例如由殼指定哪一頁畫哪幾隻）。
- 切換滑鼠穿透是 30 Hz 輪詢游標位置，第一下點擊有可能被吃掉（v1 研究的推論）——**需要實際在桌面上試**。
- 角色用面板內建的向量角色（`pets.json` 的 `actor`）。

## 角色匯出成靜態 SVG（給 A1／Rive／手機用）

`node tools/export-svg.cjs --out <目錄>` 會輸出每個角色 × 動作 × 毛色一張 SVG，另附 `manifest.json`（2026-10-14 實跑結果：5 個角色、360 張）。
原始碼仍然是 `panel/js/actors-vector.js`：改了角色就重跑這支，**不要手改輸出檔**。
