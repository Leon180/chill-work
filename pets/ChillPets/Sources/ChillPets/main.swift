// 桌面寵物的 macOS 殼：選單列小圖示＋主螢幕上一個透明、置頂、預設滑鼠穿透的 NSPanel，裡面一個 WKWebView 跑 /pets.html。
// 游標移到寵物上（頁面回報的熱區）才讓視窗接收滑鼠；點擊與長按拖曳都在頁面裡處理。
// 不開機自動啟動（Leon 2026-10-14）：要用就手動跑，選單列「結束」關掉。
import AppKit
import ChillPetsCore
import WebKit

final class PetsController: NSObject, WKScriptMessageHandler, NSApplicationDelegate {
    private let pageURL = PetsConfig.pageURL(env: ProcessInfo.processInfo.environment)
    private var panel: NSPanel!
    private var webView: WKWebView!
    private var rects: [PetRect] = []
    private var statusItem: NSStatusItem!
    private var hoverTimer: Timer?

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)          // 沒有 Dock 圖示
        makePanel()
        makeStatusItem()
        // 游標位置輪詢：30 Hz。在寵物上就收滑鼠，不在就整片穿透。
        hoverTimer = Timer.scheduledTimer(withTimeInterval: 1.0 / 30.0, repeats: true) { [weak self] _ in self?.updateClickThrough() }
    }

    private func makePanel() {
        let frame = NSScreen.main?.frame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        panel = NSPanel(contentRect: frame, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        panel.isOpaque = false
        panel.backgroundColor = .clear
        panel.hasShadow = false
        panel.level = .floating
        panel.collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary]
        panel.ignoresMouseEvents = true

        let content = WKUserContentController()
        content.add(self, name: "pets")
        let config = WKWebViewConfiguration()
        config.userContentController = content
        webView = WKWebView(frame: NSRect(origin: .zero, size: frame.size), configuration: config)
        webView.setValue(false, forKey: "drawsBackground")   // 透明：頁面空白處就是桌面
        webView.autoresizingMask = [.width, .height]
        panel.contentView = webView
        webView.load(URLRequest(url: pageURL))
        panel.orderFrontRegardless()
    }

    private func makeStatusItem() {
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
        statusItem.button?.title = "🐾"
        let menu = NSMenu()
        menu.addItem(withTitle: "重新載入", action: #selector(reload), keyEquivalent: "r").target = self
        menu.addItem(withTitle: "顯示／隱藏", action: #selector(toggle), keyEquivalent: "h").target = self
        menu.addItem(.separator())
        menu.addItem(withTitle: "結束", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        statusItem.menu = menu
    }

    @objc private func reload() { webView.reload() }
    @objc private func toggle() { panel.isVisible ? panel.orderOut(nil) : panel.orderFrontRegardless() }

    private func updateClickThrough() {
        guard panel.isVisible else { return }
        let mouse = NSEvent.mouseLocation
        let f = panel.frame
        let (x, y) = HitTest.cssPoint(mouseX: mouse.x, mouseY: mouse.y, frameX: f.minX, frameY: f.minY, frameHeight: f.height)
        let over = HitTest.isOverPet(rects, cssX: x, cssY: y)
        if panel.ignoresMouseEvents == over { panel.ignoresMouseEvents = !over }
    }

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        switch MessageParser.parse(message.body, panel: pageURL) {
        case .rects(let r): rects = r
        case .open(let url): NSWorkspace.shared.open(url)
        case nil: break                                   // 格式不對或網址不在白名單：什麼都不做
        }
    }
}

let app = NSApplication.shared
let controller = PetsController()
app.delegate = controller
app.run()
