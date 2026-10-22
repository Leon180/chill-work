"""輪詢節奏（tracking_pace；§5.7 第 8 點）：適應式間隔、ClickUp 429 依重設時間退避、追蹤迴圈照著排下一輪。

    python3 -m unittest tests/test_tracking_pace.py -v
"""
import email.message
import io
import os
import sys
import unittest
import urllib.error

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import tracking_pace as tp  # noqa: E402
import tracking_sources as src  # noqa: E402
from test_tracking import FakeClickUp, Harness, T, cu_comment, cu_task  # noqa: E402


class PureTest(unittest.TestCase):
    def test_fast_after_change_then_double_up_to_base(self):
        seq, cur = [], None
        for fresh in (0, 3, 0, 0, 0, 0, 1):
            cur = tp.next_interval(cur, 600, fresh)
            seq.append(cur)
        self.assertEqual(seq, [600, 120, 240, 480, 600, 600, 120])

    def test_base_is_ceiling_and_floor_respected(self):
        self.assertEqual(tp.next_interval(None, 90, 5), 90)            # 設定比 FAST 還短：用設定
        self.assertEqual(tp.next_interval(120, 3600, 0), 240)
        self.assertEqual(tp.next_interval(120, 600, 0, adaptive=False), 600)   # 關掉＝固定

    def test_retry_at_from_headers(self):
        now = 1000
        self.assertEqual(tp.retry_at({"X-RateLimit-Reset": "1045"}, now), 1045)
        self.assertEqual(tp.retry_at({"Retry-After": "30"}, now), 1030)
        self.assertEqual(tp.retry_at({}, now), now + tp.DEFAULT_BACKOFF_S)
        self.assertEqual(tp.retry_at({"X-RateLimit-Reset": "999"}, now), now + tp.DEFAULT_BACKOFF_S)   # 過去的值不信
        self.assertEqual(tp.retry_at({"X-RateLimit-Reset": "99999999"}, now), now + tp.MAX_BACKOFF_S)  # 太遠封頂
        self.assertEqual(tp.retry_at({"X-RateLimit-Reset": "abc", "Retry-After": "x"}, now), now + tp.DEFAULT_BACKOFF_S)
        self.assertEqual(tp.next_at(100, 120, 500), 500)
        self.assertEqual(tp.next_at(100, 120, 0), 220)


def _http_error(code, headers):
    msg = email.message.Message()
    for k, v in headers.items():
        msg[k] = v
    return urllib.error.HTTPError("https://api.clickup.com/x", code, "x", msg, io.BytesIO(b'{"err":"rate"}'))


class ClickUp429Test(unittest.TestCase):
    def test_429_blocks_client_and_does_not_retry(self):
        calls, sleeps = [], []

        def opener(req, timeout):
            calls.append(req.full_url)
            raise _http_error(429, {"X-RateLimit-Reset": str(int(__import__("time").time()) + 40)})

        cu = src.ClickUpREST("tok", opener=opener, sleeper=sleeps.append)
        with self.assertRaises(src.SourceError) as ctx:
            cu.get("/task/1")
        self.assertEqual(len(calls), 1, "429 不立刻重試")
        self.assertEqual(sleeps, [])
        self.assertTrue(ctx.exception.retry_at)
        self.assertNotIn("tok", str(ctx.exception))
        with self.assertRaises(src.SourceError):
            cu.get("/task/2")
        self.assertEqual(len(calls), 1, "重設之前同一個 client 不再打")

    def test_500_still_retried_once(self):
        calls = []

        def opener(req, timeout):
            calls.append(1)
            raise _http_error(503, {})

        with self.assertRaises(src.SourceError):
            src.ClickUpREST("tok", opener=opener, sleeper=lambda s: None).get("/x")
        self.assertEqual(len(calls), 2)                                      # 對照：一般暫時性錯誤照舊重試


class TrackerPaceTest(unittest.TestCase):
    def setUp(self):
        FakeClickUp.pages = {
            "/user": {"user": {"id": 1, "username": "leon"}},
            f"/task/{T}": cu_task(),
            f"/task/{T}/comment": {"comments": [cu_comment("c1", "舊的留言", "900")]},
        }
        self.h = Harness(self)
        self.h.tracker.handle_post("enable", {})

    def test_effective_interval_follows_activity(self):
        tr = self.h.tracker
        self.h.round()
        self.assertEqual(tr.effective_s, 600)                               # 基準線那輪沒有新動態
        FakeClickUp.pages[f"/task/{T}/comment"] = {"comments": [cu_comment("c2", "新的", "1100"),
                                                                  cu_comment("c1", "舊的留言", "900")]}
        self.assertEqual(self.h.round(), 1)
        self.assertEqual(tr.effective_s, 120)
        self.assertEqual(tr.next_at, self.h.clock.t + 120)
        self.h.round()
        self.assertEqual(tr.effective_s, 240)
        snap = tr.snapshot()
        self.assertEqual((snap["effective_interval_s"], snap["adaptive"], snap["rate_limited_until"]), (240, True, ""))
        again = self.h.make()                                               # 重啟後沿用
        self.assertEqual(again.effective_s, 240)

    def test_adaptive_off_keeps_fixed_interval(self):
        tr = self.h.tracker
        tr.config["adaptive"] = False
        FakeClickUp.pages[f"/task/{T}/comment"] = {"comments": [cu_comment("c2", "新的", "1100")]}
        self.h.round()
        self.h.round()
        self.assertEqual(tr.effective_s, 600)

    def test_rate_limit_pushes_next_round(self):
        tr = self.h.tracker
        orig = FakeClickUp.get

        def limited(client, path):
            client.blocked_until = self.h.clock.t + 1000
            raise src.SourceError("ClickUp HTTP 429", src.TRANSIENT, client.blocked_until)

        FakeClickUp.get = limited
        self.addCleanup(setattr, FakeClickUp, "get", orig)
        self.h.round()
        self.assertEqual(tr.next_at, self.h.clock.t + 1000)
        self.assertTrue(tr.snapshot()["rate_limited_until"])


if __name__ == "__main__":
    unittest.main()
