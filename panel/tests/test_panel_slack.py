#!/usr/bin/env python3
"""`/api/slack/*` 的端點層：層級、封閉集合、參數驗證、關閉時零對外連線。

跑法：python3 -m unittest discover -s tests -p 'test_panel_slack.py'

引擎本身（輪詢、退避、去重、未讀、不外洩）在 tests/test_slack_source.py。
這一支只管**從 HTTP 進來這條路**：誰打得到、打得到什麼、亂送參數會怎樣。

⚠️ **這個檔刻意不在模組層 import panel**——理由與 tests/test_panel_csp.py 檔頭那段
一模一樣（`panel` 在一次 discover 裡只 import 一次，模組層級的路徑常數會被
第一個 import 它的測試模組定住，而 test_panel_orch／test_panel_resources 在 import
時就斷言那些常數指向自己的暫存目錄）。用 `get_panel()` 延後拿。

另外一個坑：`PANEL_SLACK` 是在**呼叫時**讀的（`slack_source.enabled()`），
不是 import 時。所以同一個行程裡可以開開關關，這支測試就是靠這件事做對照組。
"""
import json
import os
import re
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request

os.environ.setdefault("PANEL_HEADLESS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import slack_source as S            # noqa: E402  （這支不碰路徑常數，安全）

FAKE_TOKEN = "xoxp-1111111111-2222222222-" + "a" * 24
CH = "C123ABC456"


def get_panel():
    import panel
    return panel


class Http(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        p = get_panel()
        cls.p = p
        cls.tmp = tempfile.mkdtemp(prefix="panel-slack-")
        # PANEL_USER_DIR 是**共用的**（tracking 也讀它）。這支跑完要還原，
        # 不然同一輪 discover 裡排在後面的 test_tracking_* 會讀到我們的暫存目錄。
        cls._user_dir = os.environ.get("PANEL_USER_DIR")
        os.environ["PANEL_SLACK_DIR"] = os.path.join(cls.tmp, "slack")
        os.environ["PANEL_USER_DIR"] = cls.tmp
        cls.srv = p.ThreadingHTTPServer(("127.0.0.1", 0), p.Handler)
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        os.environ.pop("PANEL_SLACK", None)
        os.environ.pop("PANEL_SLACK_DIR", None)
        if cls._user_dir is None:
            os.environ.pop("PANEL_USER_DIR", None)
        else:
            os.environ["PANEL_USER_DIR"] = cls._user_dir

    def setUp(self):
        os.environ["PANEL_SLACK"] = "1"
        os.environ["PANEL_SLACK_DIR"] = tempfile.mkdtemp(prefix="panel-slack-case-")
        # 直接放一個引擎進去，**不起執行緒**：這支測的是 HTTP 那一層，
        # 起了執行緒就會有真的輪詢（也就有真的網路），那是 tests/test_slack_source.py 的事。
        S._source = S.Source(sleeper=lambda _s: None)

    def tearDown(self):
        if S._source:
            S._source.release()          # flock 綁在 open file description 上，
        S._source = None                 # 同一個行程裡不放掉，下一個 Source 會拿不到鎖
        os.environ.pop("PANEL_SLACK", None)

    # ── 小工具 ──────────────────────────────────────────
    def req(self, path, body=None, headers=None):
        data = json.dumps(body).encode() if body is not None else None
        h = {"Host": f"127.0.0.1:{self.p.PORT}"}
        if body is not None:
            h["X-Panel-Token"] = self.p.TOKEN
            h["Content-Type"] = "application/json"
        h.update(headers or {})
        r = urllib.request.Request(self.base + path, data=data, headers=h,
                                   method="POST" if body is not None else "GET")
        try:
            with urllib.request.urlopen(r, timeout=10) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    # ── 開關 ────────────────────────────────────────────
    def test_off_means_the_endpoints_do_not_exist(self):
        os.environ.pop("PANEL_SLACK")       # 端點層看的是 `slack_source.enabled()`，呼叫時才讀
        for path in ("/api/slack/conversations", "/api/slack/history?channel=" + CH,
                     "/api/slack/replies?channel=" + CH + "&ts=1355517523.000005"):
            status, payload = self.req(path)
            self.assertEqual(status, 404, path)
            self.assertIn("PANEL_SLACK=1", payload["error"])

    def test_on_means_they_answer(self):
        """對照組。少了它，上面那條「全部 404」在功能整個壞掉時也會綠。"""
        status, payload = self.req("/api/slack/conversations")
        self.assertEqual(status, 200)
        self.assertIn("conversations", payload)

    # ── 封閉集合 ────────────────────────────────────────
    def test_get_is_three_paths_and_no_more(self):
        for path in ("/api/slack/", "/api/slack/anything", "/api/slack/token",
                     "/api/slack/conversations/extra", "/api/slack/../state"):
            status, _payload = self.req(path)
            self.assertIn(status, (404, 400), path)

    def test_post_action_set_is_closed(self):
        for action in ("mark", "send", "react", "delete", "enable", "watch/x"):
            status, payload = self.req("/api/slack/" + action, {"channel": CH})
            self.assertEqual(status, 400, action)
            self.assertEqual(payload["message"], "不支援的動作", action)

    def test_the_two_action_lists_cannot_drift(self):
        """`panel.py` 的 `SLACK_ACTIONS` 決定「路由存不存在」，`slack_actions.Actions`
        的 dispatch 表決定「參數合不合法」。兩份名單**內容必須一樣**。

        ⚠️ 這條也是突變測試逼出來的：把 panel.py 那一道整個拿掉，測試**沒有變紅**——
        因為 slack_actions 那一層會用同樣的字回絕，兩層在名單一致時觀察不到差別。
        真正的風險不是「少一層」，是**兩份名單長歪**（加了新動作只改一邊）。
        所以這裡改成釘住那件事。
        """
        import inspect
        import slack_actions
        src = inspect.getsource(slack_actions.Actions.handle_post)
        listed = set(re.findall(r'"(\w+)": self\._', src))
        self.assertEqual(listed, set(self.p.SLACK_ACTIONS),
                         "panel.py 的 SLACK_ACTIONS 跟 slack_actions 的 dispatch 表不一致")

    def test_post_needs_the_token(self):
        r = urllib.request.Request(self.base + "/api/slack/poll", data=b"{}",
                                   headers={"Host": f"127.0.0.1:{self.p.PORT}"}, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(r, timeout=10)
        self.assertEqual(cm.exception.code, 403)
        self.assertIn(b"bad token", cm.exception.read())

    def test_post_needs_a_local_origin(self):
        status, payload = self.req("/api/slack/poll", {}, {"Origin": "https://evil.example"})
        self.assertEqual(status, 403)
        self.assertIn("bad origin", json.dumps(payload))

    def test_post_needs_a_local_host(self):
        status, payload = self.req("/api/slack/poll", {}, {"Host": "evil.example:8787"})
        self.assertEqual(status, 403)
        self.assertIn("bad host", json.dumps(payload))

    def test_get_needs_a_local_host_too(self):
        # token 是從 GET / 的 HTML 洩出去的；只擋 POST 等於沒擋（panel.py 上方 ALLOWED_HOSTS）
        status, _payload = self.req("/api/slack/conversations", None, {"Host": "evil.example:8787"})
        self.assertEqual(status, 403)

    # ── 參數驗證 ────────────────────────────────────────
    def test_bad_channel_is_400_and_not_echoed(self):
        for bad in ("<script>alert(1)</script>", "../../etc/passwd", "c123abc456",
                    "C123ABC456%00", "'; DROP TABLE"):
            status, payload = self.req("/api/slack/history?channel="
                                       + urllib.parse.quote(bad, safe=""))
            self.assertEqual(status, 400, bad)
            blob = json.dumps(payload, ensure_ascii=False)
            self.assertNotIn("script", blob.lower(), "把收到的值回印了")
            self.assertNotIn("passwd", blob)

    def test_bad_ts_is_400(self):
        status, _payload = self.req(f"/api/slack/replies?channel={CH}&ts=now")
        self.assertEqual(status, 400)

    def test_missing_params_are_400(self):
        self.assertEqual(self.req("/api/slack/history")[0], 400)
        self.assertEqual(self.req("/api/slack/replies?channel=" + CH)[0], 400)

    # ── 回應內容 ────────────────────────────────────────
    def test_snapshot_never_carries_a_token(self):
        os.environ["SLACK_USER_TOKEN"] = FAKE_TOKEN
        try:
            _status, payload = self.req("/api/slack/conversations")
            blob = json.dumps(payload, ensure_ascii=False)
            self.assertNotIn(FAKE_TOKEN, blob)
            self.assertNotIn("xoxp-", blob)
            self.assertTrue(payload["token"]["configured"], "對照組：這一輪確實讀到 token 了")
            self.assertEqual(payload["token"]["from"], f"環境變數 {S.TOKEN_ENV}")
        finally:
            os.environ.pop("SLACK_USER_TOKEN", None)

    def test_page_never_carries_a_slack_token(self):
        os.environ["SLACK_USER_TOKEN"] = FAKE_TOKEN
        try:
            r = urllib.request.Request(self.base + "/", headers={"Host": f"127.0.0.1:{self.p.PORT}"})
            with urllib.request.urlopen(r, timeout=10) as resp:
                html = resp.read().decode()
            self.assertNotIn(FAKE_TOKEN, html)
            self.assertNotIn("xoxp", html)
        finally:
            os.environ.pop("SLACK_USER_TOKEN", None)

    def test_page_flag_tells_the_frontend_whether_to_start_at_all(self):
        """`<body data-slack>`：關著的時候前端**一個請求都不該發**。

        為什麼要有這條：第一版沒有旗標，js/slack.js 每次載入都先打一次
        `/api/slack/conversations` 看會不會 404 —— 那條 404 會進 console，
        而 tests/right-term-browser.cjs 有一條「面板頁全程沒有 JS 錯誤」。
        2026-09-16 兩引擎全套跑起來才撞到。
        """
        def body_tag():
            r = urllib.request.Request(self.base + "/", headers={"Host": f"127.0.0.1:{self.p.PORT}"})
            with urllib.request.urlopen(r, timeout=10) as resp:
                html = resp.read().decode()
            return html[html.index("<body"):html.index(">", html.index("<body")) + 1]

        self.assertIn('data-slack="1"', body_tag())
        os.environ.pop("PANEL_SLACK")
        self.assertIn('data-slack=""', body_tag())
        self.assertNotIn("__SLACK__", body_tag(), "樣板的替換沒生效")

    def test_csp_still_covers_the_page(self):
        # Slack 訊息是外人寫得進來的內容；CSP 的 connect-src 是「讀到的送不出去」那一道。
        r = urllib.request.Request(self.base + "/", headers={"Host": f"127.0.0.1:{self.p.PORT}"})
        with urllib.request.urlopen(r, timeout=10) as resp:
            csp = resp.headers.get("Content-Security-Policy")
        self.assertIn("connect-src 'self'", csp)
        self.assertIn("img-src 'self' data:", csp)


class LocalOnly(unittest.TestCase):
    """Slack 的 GET 是本機層。今天只綁 127.0.0.1，所以這一道擋不到任何東西——
    它存在是為了讓「將來手機看不看得到公司對話」是一條**測得到**的決定，
    而不是綁定位址的副作用（同 panel.py `LOCAL_ONLY_POSTS` 上方那段）。"""

    def test_remote_client_is_refused(self):
        p = get_panel()
        seen = {}

        class FakeHandler(p.Handler):
            def __init__(self, path, addr):
                self.path, self.client_address = path, (addr, 1234)
                self.headers = {"Host": f"127.0.0.1:{p.PORT}"}

            def _send(self, code, body, ctype="application/json"):
                seen["code"], seen["body"] = code, body

        os.environ["PANEL_SLACK"] = "1"
        os.environ["PANEL_SLACK_DIR"] = tempfile.mkdtemp(prefix="panel-slack-layer-")
        S._source = S.Source(sleeper=lambda _s: None)
        try:
            for addr, want in (("127.0.0.1", 200), ("192.168.1.9", 403), ("::ffff:127.0.0.1", 200)):
                seen.clear()
                h = FakeHandler("/api/slack/conversations", addr)
                p.Handler.do_GET(h)
                self.assertEqual(seen["code"], want, addr)
        finally:
            if S._source:
                S._source.release()
            S._source = None
            os.environ.pop("PANEL_SLACK", None)


class ZeroOutbound(unittest.TestCase):
    """**關閉時零對外連線**，用對照組證明偵測器有射程（比照 TRACKING.md 的量法）。

    量法：把 `urllib.request.urlopen` 換成「記下來然後當成連線失敗」的東西。
    沒有對照組的話，「零命中」跟「偵測器根本沒裝上」長得一模一樣。
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="slack-zero-")
        os.environ["PANEL_SLACK_DIR"] = os.path.join(self.tmp, "slack")
        os.environ["PANEL_USER_DIR"] = self.tmp
        os.environ["SLACK_USER_TOKEN"] = FAKE_TOKEN
        self.hits = []
        self._real = S.urllib.request.urlopen
        S.urllib.request.urlopen = self._trip

    def tearDown(self):
        S.urllib.request.urlopen = self._real
        for k in ("PANEL_SLACK", "SLACK_USER_TOKEN"):
            os.environ.pop(k, None)
        S._source = None

    def _trip(self, req, timeout=None):
        # 記下來就好，不要在這裡 assert：對照組**需要**它被打到一次，
        # 在這裡爆炸會讓對照組本身失敗，於是「偵測器有沒有裝上」又變成驗不到。
        self.hits.append(getattr(req, "full_url", str(req)))
        raise OSError("測試把網路拔掉了")

    def _spin(self, src, rounds=5):
        for _ in range(rounds):
            src.run_round()
            src.history(CH)
            src.replies(CH, "1355517523.000005")
            src.snapshot()
            src.handle_post("poll", {})

    def test_no_connection_at_all_while_off(self):
        os.environ.pop("PANEL_SLACK", None)
        src = S.Source(sleeper=lambda _s: None)
        src.config["watch"] = [CH]
        self._spin(src)
        self.assertEqual(self.hits, [], "關閉時打了對外連線")

    def test_control_group_the_detector_really_fires(self):
        """少了這一條，「全滅」可能是方法壞了而不是零命中。"""
        os.environ["PANEL_SLACK"] = "1"
        src = S.Source(sleeper=lambda _s: None)
        src.config["watch"] = [CH]
        src.run_round()
        self.assertTrue(self.hits, "對照組沒有命中——偵測器本身是壞的，上面那條不算數")
        self.assertTrue(self.hits[0].startswith("https://slack.com/api/"), self.hits[0])


if __name__ == "__main__":
    unittest.main()
