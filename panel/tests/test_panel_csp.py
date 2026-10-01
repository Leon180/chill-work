#!/usr/bin/env python3
"""面板的 Content-Security-Policy。

跑法：python3 -m unittest discover -s tests -p 'test_panel_csp.py'

為什麼有這支（PANEL-SLACK-CHAT.md §4.2）：面板要開始顯示 Slack 訊息——公司任何人、
任何 bot 都寫得進來的內容——而面板同源打得到 /api/tell、/api/wake、/api/rm。
CSP 擋不住 XSS 發生，但擋得住「把讀到的東西送出去」。

⚠️ **這一版還帶著 `script-src 'unsafe-inline'`**（panel.html 有一塊 1,385 行的內嵌
<script> 還沒搬走）。下面 test_script_src_still_allows_inline_this_step 就是釘住這件事：
第二步搬完 script、拿掉 'unsafe-inline' 時，**那條測試必須跟著改**——
它存在的目的就是不讓「暫時」變成「忘記」。
"""
import os
import sys
import threading
import unittest
import urllib.request

# ⚠️ **這個檔刻意不在模組層 import panel。**
#
# `panel`（連同 `panel_orch`、`panel_resources`）在一次 discover 裡只 import 一次，
# 模組層級的路徑常數因此由**第一個把它拉進來的測試模組**定住，而 test_panel_orch
# 與 test_panel_resources 在 import 時就斷言「那些常數指向我的暫存目錄」。
# 這支檔案的檔名排在它們前面，所以只要在這裡寫 `import panel`，那兩個模組就會
# **整個載入失敗**（測試數從 318 掉到 288，它們的 70 項根本沒跑）。
#
# 兩條踩過的死路，記下來免得下一個人重走：
#   1. 照其他測試設一整排 PANEL_*（即使用 setdefault）→ 我搶到登記檔路徑，
#      test_panel_orch 讀到空目錄，27 項變紅。
#   2. 什麼都不設但仍在模組層 import panel → 變成上面那個載入失敗。
#
# 正解是**延後 import**：等真正要用時才拿，那時其他模組早就照自己的設定載好了。
# 這支測試只打 `/`、`/graph`、`/dev-preview.html`、`/api/world`、`/js/escape.js`，
# 不碰 sessions／jobs／notes／tracking／orch 登記檔，所以不需要自己的隔離目錄。
os.environ.setdefault("PANEL_HEADLESS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def get_panel():
    """用到時才 import——理由見檔頭那段。"""
    import panel
    return panel


def parse(policy):
    """'a b; c d' → {'a': ['b'], 'c': ['d']}"""
    out = {}
    for chunk in policy.split(";"):
        parts = chunk.split()
        if parts:
            out[parts[0]] = parts[1:]
    return out


class Builder(unittest.TestCase):
    """_csp() 本身——不經 HTTP，把兩個層各驗一次。"""

    def test_local_layer_allows_exactly_the_terminal_origins(self):
        d = parse(get_panel()._csp(True))
        self.assertEqual(d["frame-src"], [f"http://127.0.0.1:{get_panel().TERM_PORT}",
                                          f"http://localhost:{get_panel().TERM_PORT}"])

    def test_remote_layer_has_no_frame_src_at_all(self):
        # 遠端層連終端的 port 都不給（do_GET 的 layer），CSP 要跟著關，
        # 不能只靠前端不畫 iframe。
        self.assertEqual(parse(get_panel()._csp(False))["frame-src"], ["'none'"])

    def test_exfiltration_paths_are_closed_in_both_layers(self):
        for local in (True, False):
            d = parse(get_panel()._csp(local))
            self.assertEqual(d["connect-src"], ["'self'"], local)        # 送不出去
            self.assertEqual(d["img-src"], ["'self'", "data:"], local)   # 追蹤像素載不進來
            self.assertEqual(d["object-src"], ["'none'"], local)
            self.assertEqual(d["base-uri"], ["'none'"], local)
            self.assertEqual(d["frame-ancestors"], ["'self'"], local)    # TERMINAL.md R16
            self.assertEqual(d["default-src"], ["'self'"], local)

    def test_form_action_is_self_not_none(self):
        # panel.html 的 #resource-search 是真的 <form>；'none' 會擋掉它的送出。
        # 'self' 一樣擋得住「把資料 POST 到外站」。
        self.assertEqual(parse(get_panel()._csp(True))["form-action"], ["'self'"])

    def test_style_src_keeps_unsafe_inline_on_purpose(self):
        # 刻意的取捨（PANEL-SLACK-CHAT.md §6.0）：panel.html 有 21 處 style="…"，
        # 而那些數值欄位在 sink 端已經跳脫過（PANEL-XSS-AUDIT.md §2.1）。
        self.assertIn("'unsafe-inline'", parse(get_panel()._csp(True))["style-src"])

    def test_script_src_still_allows_inline_this_step(self):
        # ⚠️ 這是**暫時**的狀態，不是目標狀態。第二步（搬走 panel.html 的內嵌 script）
        # 之後這條要改成 assertNotIn。留著它是為了讓那一步無法被默默跳過。
        self.assertIn("'unsafe-inline'", parse(get_panel()._csp(True))["script-src"])


class Headers(unittest.TestCase):
    """真的發請求，確認標頭有出去、而且只掛在 HTML 上。"""

    @classmethod
    def setUpClass(cls):
        p = get_panel()
        cls.srv = p.ThreadingHTTPServer(("127.0.0.1", 0), p.Handler)
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def fetch(self, path):
        req = urllib.request.Request(self.base + path,
                                     headers={"Host": f"127.0.0.1:{get_panel().PORT}"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, r.headers.get("Content-Security-Policy"), r.read()

    def test_panel_page_carries_the_policy(self):
        status, csp, body = self.fetch("/")
        self.assertEqual(status, 200)
        self.assertIsNotNone(csp, "面板首頁沒有 CSP 標頭")
        self.assertEqual(parse(csp)["connect-src"], ["'self'"])
        self.assertIn(b"<title>", body)

    def test_graph_page_carries_the_policy(self):
        _, csp, _ = self.fetch("/graph")
        self.assertIsNotNone(csp, "/graph 沒有 CSP 標頭")

    def test_dev_page_carries_the_policy(self):
        # dev-preview.html 走 _send_file，是另一條路；漏掉這條就會有一頁沒有保護。
        _, csp, _ = self.fetch("/dev-preview.html")
        self.assertIsNotNone(csp, "開發頁沒有 CSP 標頭")

    def test_json_responses_do_not_carry_it(self):
        # CSP 是給會執行 script 的文件用的；掛在 JSON 上只是雜訊。
        # 這條同時證明上面那幾條不是「所有回應都無腦加」。
        _, csp, _ = self.fetch("/api/world")
        self.assertIsNone(csp)

    def test_js_files_do_not_carry_it(self):
        _, csp, _ = self.fetch("/js/escape.js")
        self.assertIsNone(csp)


if __name__ == "__main__":
    unittest.main()
