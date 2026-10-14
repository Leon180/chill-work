import ChillPetsCore
import XCTest

final class CoreTests: XCTestCase {
    let panel = URL(string: "http://127.0.0.1:8787/pets.html")!

    func testCoordinateFlip() {
        // 螢幕 900 高、視窗貼齊螢幕：滑鼠在 AppKit 的 (100, 800) ＝ CSS 的 (100, 100)
        let (x, y) = HitTest.cssPoint(mouseX: 100, mouseY: 800, frameX: 0, frameY: 0, frameHeight: 900)
        XCTAssertEqual(x, 100); XCTAssertEqual(y, 100)
        // 視窗在第二個螢幕（frame 原點偏移）
        let (x2, y2) = HitTest.cssPoint(mouseX: 1540, mouseY: 800, frameX: 1440, frameY: 0, frameHeight: 900)
        XCTAssertEqual(x2, 100); XCTAssertEqual(y2, 100)
    }

    func testHitTest() {
        let rects = [PetRect(x: 50, y: 50, w: 84, h: 100)]
        XCTAssertTrue(HitTest.isOverPet(rects, cssX: 60, cssY: 60))
        XCTAssertFalse(HitTest.isOverPet(rects, cssX: 200, cssY: 60))       // 對照：寵物外面
        XCTAssertFalse(HitTest.isOverPet([], cssX: 60, cssY: 60))           // 沒有寵物：整片穿透
    }

    func testURLPolicyOnlyLocalPanel() {
        XCTAssertTrue(URLPolicy.allowed(URL(string: "http://127.0.0.1:8787/#session=abcd1234")!, panel: panel))
        XCTAssertTrue(URLPolicy.allowed(URL(string: "http://localhost:8787/?view=open")!, panel: panel))
        for bad in ["https://evil.example/", "http://127.0.0.1:9999/", "file:///etc/passwd",
                    "http://user:pw@127.0.0.1:8787/", "javascript:alert(1)", "http://10.0.0.1:8787/"] {
            XCTAssertFalse(URLPolicy.allowed(URL(string: bad)!, panel: panel), bad)
        }
    }

    func testParseRectsAndRejectGarbage() {
        let msg = MessageParser.parse(["type": "rects", "rects": [["x": 1, "y": 2, "w": 84, "h": 100],
                                                                  ["x": 1, "y": 2, "w": -5, "h": 100],
                                                                  ["x": "a"]]], panel: panel)
        XCTAssertEqual(msg, .rects([PetRect(x: 1, y: 2, w: 84, h: 100)]))
        XCTAssertNil(MessageParser.parse("not a dict", panel: panel))
        XCTAssertNil(MessageParser.parse(["type": "exec", "cmd": "rm"], panel: panel))
    }

    func testParseOpenOnlyAllowedURL() {
        XCTAssertEqual(MessageParser.parse(["type": "open", "url": "http://127.0.0.1:8787/?view=open"], panel: panel),
                       .open(URL(string: "http://127.0.0.1:8787/?view=open")!))
        XCTAssertNil(MessageParser.parse(["type": "open", "url": "https://evil.example/"], panel: panel))
    }

    func testPageURLConfig() {
        XCTAssertEqual(PetsConfig.pageURL(env: [:]).absoluteString, "http://127.0.0.1:8787/pets.html")
        XCTAssertEqual(PetsConfig.pageURL(env: ["CHILL_PETS_URL": "http://127.0.0.1:8799/pets.html"]).port, 8799)
        XCTAssertEqual(PetsConfig.pageURL(env: ["CHILL_PETS_URL": "file:///x"]).port, 8787)   // 非 http 不收
    }
}
