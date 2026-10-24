# 提案 v2：桌面寵物——技術比較、後續維護、跨平台（2026-10-14）

> Leon（決策 2c01c1361306）：「分析過哪些技術，為什麼最後選這個？我需要考慮後續維護和擴展以及遷移到不同平台像是 ios/android」
> v1 只看了 macOS 上的因素（記憶體、能不能重用 SVG、權限）。v2 補上維護成本、擴展性、跨平台。
> 研究原文附一手來源：`proposal-panel-progress-evidence/pets-v2-research.md`（v1 的：`pets-research.md`）。
> 標記：🟢 有引用；🟡 推論。團隊組成（後端寫 Go，面板是 Python＋JS，沒有人天天寫 Swift／Kotlin／Dart／Rust）是**假設** 🟡。

## TL;DR

1. **結論不變，還是 A2**：Swift 寫一個 macOS 透明覆蓋視窗，裡面用一個 WKWebView 跑 `pets.html`，重用面板的 JS 和 SVG。另外加三個調整（見 §4）。
2. **「跨平台框架」在寵物這件事上幫不上忙。** 原因是「浮在所有視窗上的寵物」本身就綁平台：
   - **iOS**：第三方 app 根本沒有浮動視窗 🟡。
   - **Android**：可以做浮動視窗，但要使用者到設定裡另外開權限 🟡。
   - **Flutter／React Native／Compose**：在 macOS 上做這種浮動視窗都得靠外掛或原生程式碼補。Flutter 的多視窗功能還是實驗性的，只在 main 頻道 🟢。
3. **「搬到手機」其實是做另一個產品：同一份資料，換一種呈現方式。**
   - iOS 能用的是 Live Activity（最多 8 小時、資料上限 4 KB、遠端更新要靠推播，而且推播有額度）🟢、Widget（一天約 40–70 次更新）🟢、一般推播。
   - Android 是浮動視窗、通知、Widget（最快 30 分鐘更新一次）🟢。
   - 另外手機連不到 Mac 的 127.0.0.1，需要中繼：Go 寫的小推播服務、Tailscale，或 ntfy 這類現成推播 🟡。
4. **真正要做成跨平台的是三層「共用核心」**，這三層是純 JSON 和 SVG，維持可攜的成本幾乎是零：
   - API 契約（`/api/open-items` 的 JSON Schema）；
   - `pets.json`：狀態對應到什麼動作、顏色，寫成資料而不是程式；
   - 從面板匯出的 SVG 角色檔。
   每個平台只寫一層很薄的殼，殼的程式碼不管選哪個框架都會因平台而不同。
5. **維護面**：
   - A2 約九成的程式碼是面板既有、團隊本來就在維護的 JS 和 SVG；Swift 殼約 300–500 行，用的是很穩定的 AppKit API 🟡。
   - Electron 全部用 JS 寫，但每 8 週出一個大版本、只支援最新 3 個 🟢，記憶體大約是 A2 的 2 倍 🟡。
   - Tauri 要多學 Rust；Flutter、React Native、Compose 要多學 Dart 或 Kotlin。

## 1. 比較過哪些技術（決策矩陣）

### 1a. macOS 覆蓋視窗的四種能力

| 技術 | 透明 | 永遠在最上層 | 滑鼠穿透 | 拖曳 |
|---|---|---|---|---|
| **A2** Swift＋WKWebView（一個覆蓋視窗） | ✅ | ✅ | ✅（游標在寵物上時才關穿透） | ✅ |
| A1 Swift＋SpriteKit（一隻一個視窗） | ✅ | ✅ | ✅（系統原生處理） | ✅ |
| Electron | ✅ | ✅ | ✅ `setIgnoreMouseEvents` | ✅ |
| Tauri v2 | ✅ | ✅ | ✅ | ✅（但要額外開權限） |
| Flutter desktop | 只能靠外掛 `window_manager` | 只能靠外掛 | 只能靠外掛 | 只能靠外掛；**多視窗是實驗功能** 🟢 |
| React Native（含 macOS 版） | ❌ 沒有對應的 JS API，要另寫原生模組 | ❌ | ❌ | ❌ |
| Compose Multiplatform | ✅ | 🟡 | ❌ 找不到 API，要另寫原生程式碼 | ✅ |

### 1b. 其他平台、可共用的程度、維護成本、升級風險、記憶體

| 技術 | iOS | Android | Win／Linux | 可共用的程式碼 | 維護成本（對 Go＋Python＋JS 團隊） | 升級風險 | 記憶體（10–20 隻，估） |
|---|---|---|---|---|---|---|---|
| **A2** | 殼不能用，網頁可放進 iOS app 的 WebView（但不會浮在其他 app 上） | 網頁可放進 Android WebView | 殼不能用，網頁可給 Electron 或 Tauri 載入 | 繪圖、邏輯、資料層都是面板的 JS（100%） | 低：Swift 約 300–500 行，其餘是自己人熟悉的 JS | 低 | 80–150 MB |
| A1 | SpriteKit 有 iOS 版，但一樣沒有浮動視窗 | ❌ | ❌ | 只有角色素材；邏輯要用 Swift 重寫 | 中：Swift 比 A2 多 | 低 | 30–60 MB |
| Electron | ❌ | ❌ | ✅ | 100% JS | 語言最合，但 npm 和 Electron 的升級追不完 | 中：每 8 週一個大版本 🟢 | 200–300 MB |
| Tauri v2 | 有行動版目標，但浮動視窗 API 只有桌面版 🟢 | 同 iOS | ✅ | 繪圖和邏輯是 JS，外殼是 Rust | 中高：要學 Rust | 中：v2 還年輕 | 100–180 MB |
| Flutter | ✅（沒有浮動視窗） | ✅（浮動視窗要靠外掛） | ✅ | 繪圖和邏輯都是 Dart，角色要重畫 | 高：要學 Dart，浮動視窗靠第三方外掛 | 高（對這個用途） | 60–120 MB |
| React Native | ✅ | ✅ | Windows ✅、Linux ❌ | 邏輯和資料是 JS／TS，繪圖要重做 | 高：浮動視窗每個平台都要寫原生碼，三個 fork 要同步升級 | 高 | 80–150 MB |
| Compose MP | ✅（iOS 版已穩定 🟢） | ✅ | ✅（JVM） | 邏輯和繪圖是 Kotlin，角色要重畫 | 高：Kotlin＋Gradle＋JVM | 中 | 150–300 MB |

**怎麼讀這兩張表**：
- 只有 A2、A1、Electron、Tauri 四個，在 macOS 上把四種能力都做成官方、有文件的 API。
- 號稱「哪裡都能跑」的 Flutter／React Native／Compose，偏偏在 macOS 覆蓋視窗最弱。
- 它們的跨平台優勢，只對「手機上的狀態 app」這種**另一個產品**有用。

## 2. 各平台的限制：所以「搬到手機」實際上是什麼

| 平台 | 有沒有浮動寵物 | 實際可做的替代 | 限制（🟢 有引用） |
|---|---|---|---|
| iOS | ❌ 第三方 app 沒有可以浮在其他 app 上的視窗 🟡 | Live Activity／動態島 | 最多 8 小時；鎖定畫面最多 12 小時；資料上限 4 KB；本身不能連網；遠端更新要靠 ActivityKit 推播，而推播有每小時額度 |
| | | Widget | 一天約 40–70 次更新，約每 15–60 分鐘一次 |
| | | 推播 | 需要伺服器持有 APNs 金鑰 🟡 |
| Android | ⚠️ 浮動視窗做得到，但要使用者到設定裡開權限 🟡 | 浮動視窗（像 Facebook 聊天頭像那種） | 自己側載的 app 不受 Play 政策限制 🟡 |
| | | Bubbles | API 30 以上必須是「對話」類型才會顯示 |
| | | Widget | 最快 30 分鐘更新一次 |
| 共通 | — | 中繼 | 手機連不到 Mac 的 127.0.0.1：Tailscale（只在 app 開著時有效）、Go 寫的推播中繼（Live Activity 一定要）、ntfy／Slack DM（不用寫手機程式）🟡。只要把 API 開到網路上，就得加驗證和限流 |

**真的能跨平台共用的**：資料契約、狀態對應表、角色素材、點擊後的 deep link 格式。
**不能共用的**：「浮在桌面上、可以拖曳」這件事本身。

## 3. 角色素材格式

- 面板的角色是 JS 函式，依姿勢回傳 SVG，再依 worker 換色；動作是 CSS class（`appearance.js:16, 35-38, 74-92`）🟢。所以可以**匯出成靜態 SVG 檔**（每個角色 × 姿勢 × 配色一張），不會被綁在瀏覽器裡。
- 各平台能用的動畫格式：
  - **Lottie**：iOS、macOS、Android、Web 有官方 runtime；Flutter 有純 Dart 版；React Native 和 Windows 是社群維護 🟢。
  - **Rive**：iOS、Android、Web、Flutter、React Native、Windows、C++ 都有官方 runtime，而且編輯器能把 SVG 匯入成可編輯的向量 🟢。
- **建議**：以匯出的 SVG 當原始檔。真的要做原生或手機版時再選 Rive，因為它的狀態機比 Lottie 的時間軸更適合「狀態 → 動畫」這種對應 🟡。

## 4. 建議的分層，以及對 A2 的影響

```
┌ 共用核心（不分平台，跟著面板 repo 一起做版本控制）─────────────────────┐
│ 1. API 契約：/api/open-items 的 JSON Schema、點擊用的 deep link #item=<ref> │
│ 2. pets.json：狀態 → 姿勢／動作／顏色；停滯分級（<10m、10–60m、>60m）     │
│ 3. 素材：export-svg 腳本匯出的 SVG（之後可加 .riv）                       │
└──────────────────────────────────────────────────────────────────────┘
  ├ macOS：A2（Swift 殼只負責視窗、滑鼠熱區、開 URL）      ← 現在做
  ├ Windows／Linux（真的需要時）：Electron 或 Tauri 載入同一份 pets.html
  ├ iOS：不做寵物 → 推播或 Live Activity 摘要（經由 Go 中繼，或 ntfy）← 有需要才做
  └ Android：浮動視窗或通知（同一個中繼）
```

**A2 結論不變**，理由：
1. 沒有任何框架能給出可以跨平台的浮動視窗：iOS 根本沒有，Android 要額外權限，Flutter／React Native／Compose 在 macOS 上都得靠外掛或原生碼補。
2. 手機版是另一種使用體驗。它靠的是共用核心加中繼，而 Go 寫的中繼比 Dart、Kotlin 或 React Native 的 app 更符合團隊現況。
3. 對熟悉 JS 的團隊來說，A2 最好維護：大部分是面板既有的 JS 和 SVG；Swift 殼小而穩定。
4. 可攜性沒有被犧牲：`pets.html`、`pets.json`、SVG 都能原封不動給 Electron／Tauri，或給手機 app 裡的 WebView 載入。

**對 A2 的三個調整**：
- 狀態對應寫在 `pets.json`，不寫死在 JS 或 Swift 裡。
- 現在就寫 `export-svg` 腳本。成本很低，之後走 A1、Rive 或手機版都用得上。
- Swift 殼只做視窗生命週期、滑鼠熱區橋接、開 URL，**不放任何業務邏輯**。

**備案順序**：
- 點擊穿透的延遲如果受不了 → 改 A1（SpriteKit＋匯出的 PNG）；
- 需要 Windows 而且沒人想碰 Swift → Electron；
- 團隊願意學 Rust → Tauri。

## 5. 限制

- Android 的權限說明和 Play 政策頁面抓不到原文 🟡。
- Compose 的 `alwaysOnTop` 引用的是第三方鏡像文件 🟡。
- 所有記憶體數字都是估計值。
- 團隊熟悉哪些語言是假設，需要 Leon 確認。
