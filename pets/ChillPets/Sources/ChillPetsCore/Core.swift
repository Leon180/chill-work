// 殼的純邏輯。刻意不 import AppKit／WebKit：測試不需要視窗。
import Foundation

/// 頁面回報的寵物熱區（CSS px，原點在視窗左上角）。
public struct PetRect: Equatable {
    public let x: Double, y: Double, w: Double, h: Double
    public init(x: Double, y: Double, w: Double, h: Double) { self.x = x; self.y = y; self.w = w; self.h = h }

    public func contains(_ px: Double, _ py: Double) -> Bool {
        px >= x && px < x + w && py >= y && py < y + h
    }
}

/// 頁面送給殼的訊息（pets.js 的 post()）。
public enum PetMessage: Equatable {
    case rects([PetRect])
    case open(URL)
}

public enum HitTest {
    /// AppKit 的滑鼠座標（螢幕座標、原點在左下）→ 視窗內的 CSS 座標（原點在左上）。
    /// `frame` 是覆蓋視窗在螢幕上的位置與大小。
    public static func cssPoint(mouseX: Double, mouseY: Double,
                                frameX: Double, frameY: Double, frameHeight: Double) -> (Double, Double) {
        (mouseX - frameX, frameHeight - (mouseY - frameY))
    }

    /// 游標是否落在任何一隻寵物上。落在上面＝視窗要接收滑鼠；否則整片穿透到桌面。
    public static func isOverPet(_ rects: [PetRect], cssX: Double, cssY: Double) -> Bool {
        rects.contains { $0.contains(cssX, cssY) }
    }
}

public enum URLPolicy {
    /// 只開「本機面板」的網址：http、127.0.0.1／localhost、port 與 pets.html 所在的面板相同。
    /// 頁面是本機面板吐的，但殼不信任它要開的東西——開任意網址等於讓頁面能叫殼做事。
    public static func allowed(_ url: URL, panel: URL) -> Bool {
        guard url.scheme == "http", let host = url.host, ["127.0.0.1", "localhost"].contains(host) else { return false }
        return url.port == panel.port && url.user == nil && url.password == nil
    }
}

public enum MessageParser {
    /// WKScriptMessage.body（JSON 物件）→ PetMessage。格式不對就回 nil（殼什麼都不做）。
    public static func parse(_ body: Any, panel: URL) -> PetMessage? {
        guard let dict = body as? [String: Any], let type = dict["type"] as? String else { return nil }
        switch type {
        case "rects":
            guard let raw = dict["rects"] as? [[String: Any]] else { return nil }
            let rects = raw.compactMap { r -> PetRect? in
                guard let x = num(r["x"]), let y = num(r["y"]), let w = num(r["w"]), let h = num(r["h"]),
                      w > 0, h > 0, w < 2000, h < 2000 else { return nil }
                return PetRect(x: x, y: y, w: w, h: h)
            }
            return .rects(Array(rects.prefix(64)))
        case "open":
            guard let s = dict["url"] as? String, let url = URL(string: s), URLPolicy.allowed(url, panel: panel) else { return nil }
            return .open(url)
        default:
            return nil
        }
    }

    private static func num(_ v: Any?) -> Double? {
        if let d = v as? Double { return d }
        if let i = v as? Int { return Double(i) }
        if let n = v as? NSNumber { return n.doubleValue }
        return nil
    }
}

public enum PetsConfig {
    /// 面板位址：CHILL_PETS_URL 環境變數 → 預設 http://127.0.0.1:8787/pets.html。
    public static func pageURL(env: [String: String]) -> URL {
        if let s = env["CHILL_PETS_URL"], let u = URL(string: s), u.scheme == "http" { return u }
        return URL(string: "http://127.0.0.1:8787/pets.html")!
    }
}
