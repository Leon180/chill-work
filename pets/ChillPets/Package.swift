// swift-tools-version:5.9
// 桌面寵物的 macOS 殼（PROPOSAL-desktop-pets-v2：A2＝Swift NSPanel 透明覆蓋視窗＋一個 WKWebView 跑 /pets.html）。
// 殼只做：視窗生命週期、依頁面回報的熱區切換滑鼠穿透、開 URL。業務邏輯全在 panel/js/pets.js。
import PackageDescription

let package = Package(
    name: "ChillPets",
    platforms: [.macOS(.v13)],
    targets: [
        // 純邏輯（座標換算、熱區判斷、URL 白名單、訊息解析）：不碰 AppKit，可以單元測試。
        .target(name: "ChillPetsCore"),
        .executableTarget(name: "ChillPets", dependencies: ["ChillPetsCore"]),
        .testTarget(name: "ChillPetsCoreTests", dependencies: ["ChillPetsCore"]),
    ]
)
