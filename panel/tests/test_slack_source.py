#!/usr/bin/env python3
"""Slack 唯讀引擎的單元測試（假 transport，**一行真的網路都不打**）。

跑法：python3 -m unittest discover -s tests -p 'test_slack_source.py'
突變：python3 tests/mutations-slack.py（證明這支測試真的有射程）

## 每一組測試在防什麼

| 測試群 | 防的事 | 拿掉對應的程式碼會紅的那條 |
|---|---|---|
| `ReadOnly` | 面板哪天長出「在 Slack 標已讀／發言」的能力 | `assert_read_only` |
| `Backoff` | 被限流之後繼續打，把 Leon 的配額燒光 | `SlackWeb.cooldown` |
| `WatchList` | 手改設定檔就能讓面板每分鐘打幾百次 | `Source.watch()` 的 `[:WATCH_MAX]` |
| `Unread` | 面板宣稱「跟 Slack 同步」而那是假的 | `_unread()` 只看快取與游標 |
| `NoLeak` | token 或 Slack 的私有網址流進畫面 | `slack_norm` 的欄位白名單 |
| `Lock` | 兩個面板搶著輪詢同一份資料（TRACKING.md 有實例） | `SlackLock` |

**這支檔案不 import panel**：理由見 tests/test_panel_csp.py 檔頭那段（模組層 import
會把 test_panel_orch／test_panel_resources 整個弄壞）。這裡連 panel 都用不到。
"""
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import slack_norm                                   # noqa: E402
import slack_source as S                            # noqa: E402

FAKE_TOKEN = "xoxp-1111111111-2222222222-" + "a" * 24
ME, OTHER = "U0LEON001", "U012AB3CD"
CH, DM = "C123ABC456", "D01ABCDEFG9"


class _Resp(io.BytesIO):
    status = 200

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Fake:
    """假 transport。`calls` 記下每一次 (method, params)——測試靠它斷言打過什麼。

    `script[method]` 可以是 dict（固定回應）、Exception（丟出來）、或 list（每次取一個）。
    """

    def __init__(self, script=None):
        self.script = dict(script or {})
        self.calls = []
        self.urls = []

    def __call__(self, req, timeout=None):
        url = req.full_url
        self.urls.append((url, dict(req.headers)))
        method, _, query = url.split("/api/", 1)[1].partition("?")
        params = dict(p.split("=", 1) for p in query.split("&") if "=" in p)
        self.calls.append((method, params))
        got = self.script.get(method, {"ok": True})
        if isinstance(got, list):
            got = got.pop(0) if got else {"ok": True}
        if isinstance(got, Exception):
            raise got
        return _Resp(json.dumps(got).encode())

    def methods(self):
        return [m for m, _ in self.calls]


def msg(ts, user=OTHER, text="hi", **extra):
    return {"type": "message", "user": user, "text": text, "ts": ts, **extra}


DEFAULT_SCRIPT = {
    "auth.test": {"ok": True, "user_id": ME, "user": "leon", "team_id": "T111"},
    "users.conversations": {"ok": True, "channels": [
        {"id": CH, "name": "backend-review", "is_private": False},
        {"id": DM, "is_im": True, "is_private": True, "user": OTHER},
    ]},
    "conversations.history": {"ok": True, "messages": [msg("1355517523.000005")]},
    "users.info": {"ok": True, "user": {"id": OTHER, "name": "an",
                                        "profile": {"display_name": "小安"}}},
}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="slack-test-")
        self._env = {k: os.environ.get(k) for k in
                     ("PANEL_SLACK", "PANEL_SLACK_DIR", "PANEL_USER_DIR", "SLACK_USER_TOKEN")}
        os.environ["PANEL_SLACK"] = "1"
        os.environ["PANEL_SLACK_DIR"] = os.path.join(self.tmp, "slack")
        os.environ["PANEL_USER_DIR"] = self.tmp
        os.environ["SLACK_USER_TOKEN"] = FAKE_TOKEN
        self.clock = [1_000_000.0]

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def make(self, script=None, watch=(CH,)):
        fake = Fake(DEFAULT_SCRIPT if script is None else script)
        src = S.Source(clients={"web": lambda tok, clock=None: S.SlackWeb(
            tok, opener=fake, clock=clock or (lambda: self.clock[0]))},
            clock=lambda: self.clock[0], sleeper=lambda _s: None)
        if watch:
            src.config["watch"] = list(watch)
        return src, fake


# ── ① 只讀 ──────────────────────────────────────────────
class ReadOnly(Base):
    def test_write_methods_are_refused_before_any_request(self):
        fake = Fake()
        web = S.SlackWeb(FAKE_TOKEN, opener=fake)
        for method in ("chat.postMessage", "chat.update", "chat.delete",
                       "conversations.mark", "reactions.add", "files.upload",
                       "conversations.invite", "admin.users.remove"):
            with self.assertRaises(S.SlackError, msg=method) as cm:
                web.call(method, {"channel": CH})
            self.assertIn("只打讀取類 method", str(cm.exception))
        self.assertEqual(fake.calls, [], "被拒絕的 method 不該送出任何請求")

    def test_a_whole_round_only_touches_read_methods(self):
        src, fake = self.make()
        src.run_round()
        self.assertTrue(fake.methods(), "對照組：這一輪要真的打過東西，否則下面的斷言沒意義")
        for method in fake.methods():
            self.assertIn(method, S.READ_METHODS, f"打了非讀取 method：{method}")
        # 比照 TRACKING.md「假的 gh 斷言沒有 -X」：直接對字面形狀斷言
        joined = " ".join(fake.methods())
        self.assertNotIn("chat.", joined)
        self.assertNotIn("conversations.mark", joined)

    def test_read_action_moves_only_the_panel_cursor(self):
        """「標為已讀」不得打 conversations.mark——那會改到 Slack 用戶端的狀態。"""
        src, fake = self.make()
        src.run_round()
        before = len(fake.calls)
        ok, message = src.handle_post("read", {"channel": CH})
        self.assertTrue(ok, message)
        self.assertEqual(len(fake.calls), before, "標為已讀不該發出任何 Slack 呼叫")
        self.assertIn("僅面板", message)
        self.assertEqual(src.cursors[CH]["seen_ts"], "1355517523.000005")

    def test_action_set_is_closed(self):
        src, _ = self.make()
        for action in ("mark", "send", "react", "delete", "", "watch/../token"):
            ok, message = src.handle_post(action, {})
            self.assertFalse(ok, action)
            self.assertEqual(message, "不支援的動作")


# ── ② 429 退避 ──────────────────────────────────────────
def _http_error(code, headers=None):
    return urllib.error.HTTPError("https://slack.com/api/x", code, "err",
                                  headers or {}, io.BytesIO(b"{}"))


class Backoff(Base):
    def test_429_honours_retry_after_and_blocks_the_next_call(self):
        fake = Fake({"conversations.history": _http_error(429, {"Retry-After": "7"})})
        web = S.SlackWeb(FAKE_TOKEN, opener=fake, clock=lambda: self.clock[0])
        with self.assertRaises(S.RateLimited) as cm:
            web.call("conversations.history", {"channel": CH})
        self.assertEqual(round(cm.exception.retry_after), 7)
        # 第二次連請求都不該送出去
        before = len(fake.calls)
        with self.assertRaises(S.RateLimited):
            web.call("conversations.history", {"channel": CH})
        self.assertEqual(len(fake.calls), before, "退避期間還是送了請求")
        # 時間過了就可以再打（對照組：證明退避會結束，不是永久卡死）
        self.clock[0] += 8
        fake.script["conversations.history"] = {"ok": True, "messages": []}
        web.call("conversations.history", {"channel": CH})
        self.assertEqual(len(fake.calls), before + 1)

    def test_backoff_is_per_method_because_the_limit_is_per_method(self):
        """官方：「requests to the Web API are evaluated per method, per workspace」。

        所以 conversations.history 被限流時，users.info 沒有理由跟著停。
        """
        fake = Fake({"conversations.history": _http_error(429, {"Retry-After": "60"}),
                     "users.info": {"ok": True, "user": {"id": OTHER, "name": "an"}}})
        web = S.SlackWeb(FAKE_TOKEN, opener=fake, clock=lambda: self.clock[0])
        with self.assertRaises(S.RateLimited):
            web.call("conversations.history", {"channel": CH})
        web.call("users.info", {"user": OTHER})          # 不該被擋
        self.assertGreater(web.blocked_for("conversations.history"), 0)
        self.assertEqual(web.blocked_for("users.info"), 0)

    def test_ok_false_ratelimited_also_backs_off(self):
        fake = Fake({"users.info": {"ok": False, "error": "ratelimited", "retry_after": 3}})
        web = S.SlackWeb(FAKE_TOKEN, opener=fake, clock=lambda: self.clock[0])
        with self.assertRaises(S.RateLimited):
            web.call("users.info", {"user": OTHER})
        self.assertGreater(web.blocked_for("users.info"), 0)

    def test_retry_after_is_clamped(self):
        for raw, want in (("999999", S.RETRY_AFTER_MAX_S), ("0", 1), ("nonsense", 60)):
            web = S.SlackWeb(FAKE_TOKEN, opener=Fake({"users.info": _http_error(429, {"Retry-After": raw})}),
                             clock=lambda: self.clock[0])
            with self.assertRaises(S.RateLimited) as cm:
                web.call("users.info", {"user": OTHER})
            self.assertEqual(round(cm.exception.retry_after), want, raw)

    def test_a_limited_round_stops_instead_of_hammering_every_channel(self):
        src, fake = self.make(dict(DEFAULT_SCRIPT,
                                   **{"conversations.history": _http_error(429, {"Retry-After": "30"})}),
                              watch=[CH, DM])
        src.run_round()
        hist = [m for m in fake.methods() if m == "conversations.history"]
        self.assertEqual(len(hist), 1, "被 429 之後還繼續打其他對話")
        self.assertTrue(any("429" in e for e in src.last_round["errors"]), src.last_round)

    def test_round_call_cap(self):
        web = S.SlackWeb(FAKE_TOKEN, opener=Fake(), clock=lambda: self.clock[0], cap=2)
        web.call("users.info", {"user": OTHER})
        web.call("users.info", {"user": OTHER})
        with self.assertRaises(S.SlackError):
            web.call("users.info", {"user": OTHER})


# ── ③ 白名單 ────────────────────────────────────────────
class WatchList(Base):
    def test_only_watched_channels_are_polled(self):
        src, fake = self.make(watch=[CH])
        src.run_round()
        polled = {p.get("channel") for m, p in fake.calls if m == "conversations.history"}
        self.assertEqual(polled, {CH}, "抓了沒有勾選的對話")

    def test_cap_holds_even_when_the_config_file_was_hand_edited(self):
        """設定檔是使用者手改得到的檔案。只擋在動作層＝「UI 擋住了、手改沒擋」。"""
        src, fake = self.make(watch=[f"C{n:09d}" for n in range(50)])
        self.assertEqual(len(src.watch()), S.WATCH_MAX)
        src.run_round()
        hist = [m for m in fake.methods() if m == "conversations.history"]
        self.assertEqual(len(hist), S.WATCH_MAX, "一輪打的次數超過白名單上限")

    def test_action_refuses_the_twenty_first(self):
        src, _ = self.make(watch=[f"C{n:09d}" for n in range(S.WATCH_MAX)])
        ok, message = src.handle_post("watch", {"channel": CH, "on": True})
        self.assertFalse(ok)
        self.assertIn(str(S.WATCH_MAX), message)

    def test_unwatched_conversations_are_not_readable(self):
        """白名單限制的不只是流量，也是「面板手上會有哪些對話」。"""
        src, _ = self.make(watch=[CH])
        payload, code = src.history(DM)
        self.assertEqual(code, 400)
        self.assertIn("白名單", payload["error"])

    def test_bad_ids_are_refused(self):
        src, _ = self.make()
        for bad in ("", "evil", "<script>", "C123", "c123abc456", "../../etc/passwd",
                    "C123ABC456 OR 1=1"):
            payload, code = src.history(bad)
            self.assertEqual(code, 400, bad)
            if bad:          # 空字串沒有「回印」可言
                self.assertNotIn(bad, json.dumps(payload, ensure_ascii=False),
                                 "錯誤訊息把收到的值回印了")

    def test_bad_ts_is_refused(self):
        src, _ = self.make()
        for bad in ("now", "1355517523", "1355517523.00000", "<img src=x>", "1355517523.0000055"):
            payload, code = src.replies(CH, bad)
            self.assertEqual(code, 400, bad)

    def test_unwatching_drops_the_cached_messages(self):
        src, _ = self.make()
        src.run_round()
        self.assertTrue(src.msgs.get(CH))
        src.handle_post("watch", {"channel": CH, "on": False})
        self.assertFalse(src.msgs.get(CH), "不追了還留著公司對話在記憶體裡")


# ── ④ 去重、游標、未讀 ──────────────────────────────────
class Unread(Base):
    def test_same_message_twice_is_one(self):
        src, fake = self.make()
        src.run_round()
        self.clock[0] += 100
        fake.script["conversations.history"] = {"ok": True, "messages": [msg("1355517523.000005")]}
        src.run_round()
        self.assertEqual(len(src.msgs[CH]), 1)

    def test_oldest_is_the_newest_we_already_have(self):
        src, fake = self.make()
        src.run_round()
        self.clock[0] += 100
        src.run_round()
        last = [p for m, p in fake.calls if m == "conversations.history"][-1]
        self.assertEqual(last.get("oldest"), "1355517523.000005")

    def test_edits_replace_rather_than_duplicate(self):
        src, fake = self.make()
        src.run_round()
        self.clock[0] += 100
        fake.script["conversations.history"] = {"ok": True, "messages": [
            msg("1355517523.000005", text="改過了", edited={"user": OTHER, "ts": "1355517600.000001"})]}
        src.run_round()
        self.assertEqual(len(src.msgs[CH]), 1)
        self.assertEqual(src.msgs[CH][0]["text"], "改過了")
        self.assertTrue(src.msgs[CH][0]["edited"])

    def test_cache_is_capped(self):
        src, fake = self.make()
        fake.script["conversations.history"] = {"ok": True, "messages": [
            msg(f"13555175{n:02d}.000005") for n in range(99)]}
        src.run_round()
        self.clock[0] += 100
        fake.script["conversations.history"] = {"ok": True, "messages": [
            msg(f"13555176{n:02d}.000005") for n in range(99)]}
        src.run_round()
        self.clock[0] += 100
        fake.script["conversations.history"] = {"ok": True, "messages": [
            msg(f"13555177{n:02d}.000005") for n in range(99)]}
        src.run_round()
        self.assertEqual(len(src.msgs[CH]), S.KEEP_MESSAGES)
        self.assertEqual(src.msgs[CH][-1]["ts"], "1355517798.000005", "留下的應該是最新的那批")

    def test_unread_is_computed_not_taken_from_slack(self):
        """§2.4：頻道的未讀數沒有公開 API。信了 Slack 的欄位＝宣稱一件沒發生的事。"""
        src, fake = self.make()
        fake.script["users.conversations"] = {"ok": True, "channels": [
            {"id": CH, "name": "backend-review", "unread_count": 99,
             "unread_count_display": 99, "is_private": False}]}
        fake.script["conversations.history"] = {"ok": True, "messages": [
            msg("1355517523.000005"), msg("1355517524.000005")]}
        src.run_round()
        snap = src.snapshot()
        self.assertEqual(snap["unread"], 2, "未讀數應該是面板自己算的，不是 Slack 給的 99")
        blob = json.dumps(snap, ensure_ascii=False)
        self.assertNotIn("unread_count", blob, "Slack 的未讀欄位漏進回應了")

    def test_my_own_messages_are_never_unread(self):
        src, fake = self.make()
        fake.script["conversations.history"] = {"ok": True, "messages": [
            msg("1355517523.000005", user=ME), msg("1355517524.000005", user=OTHER)]}
        src.run_round()
        self.assertEqual(src.snapshot()["unread"], 1)

    def test_cursor_clears_unread(self):
        src, fake = self.make()
        fake.script["conversations.history"] = {"ok": True, "messages": [
            msg("1355517523.000005"), msg("1355517524.000005")]}
        src.run_round()
        self.assertEqual(src.snapshot()["unread"], 2)
        src.handle_post("read", {"channel": CH, "ts": "1355517523.000005"})
        self.assertEqual(src.snapshot()["unread"], 1, "游標只該清掉它以前的")
        src.handle_post("read", {"all": True})
        self.assertEqual(src.snapshot()["unread"], 0)

    def test_muted_does_not_count(self):
        src, fake = self.make()
        fake.script["conversations.history"] = {"ok": True, "messages": [msg("1355517523.000005")]}
        src.run_round()
        self.assertEqual(src.snapshot()["unread"], 1)
        src.handle_post("watch", {"channel": CH, "mute": True})
        snap = src.snapshot()
        self.assertEqual(snap["unread"], 0, "靜音的仍然被算進未讀")
        row = [c for c in snap["conversations"] if c["id"] == CH][0]
        self.assertTrue(row["muted"])
        self.assertEqual(row["unread"], 1, "靜音只是不計總數，那一列自己的數字仍要看得到")

    def test_mention_needs_my_id_in_the_text(self):
        src, fake = self.make()
        fake.script["conversations.history"] = {"ok": True, "messages": [
            msg("1355517523.000005", text=f"Hey <@{ME}>, thanks"),
            msg("1355517524.000005", text="<@U999XXXX1> 不是我"),
            msg("1355517525.000005", text="<!here> 也不是 @我")]}
        src.run_round()
        rows = src.history(CH)[0]["messages"]
        self.assertEqual([m["mention"] for m in rows], [True, False, False])

    def test_cursor_survives_a_restart_but_messages_do_not(self):
        src, fake = self.make()
        src.run_round()
        src.handle_post("read", {"channel": CH})
        again = S.Source(clients={"web": lambda tok, clock=None: S.SlackWeb(tok, opener=fake)},
                         clock=lambda: self.clock[0], sleeper=lambda _s: None)
        self.assertEqual(again.cursors[CH]["seen_ts"], "1355517523.000005")
        self.assertEqual(again.msgs, {}, "訊息內文不該從磁碟回來")


# ── ⑤ 不外洩 ────────────────────────────────────────────
class NoLeak(Base):
    def test_token_is_only_ever_in_the_authorization_header(self):
        src, fake = self.make()
        src.run_round()
        src.handle_post("read", {"channel": CH})
        blobs = [json.dumps(src.snapshot(), ensure_ascii=False),
                 json.dumps(src.history(CH)[0], ensure_ascii=False),
                 json.dumps(src.replies(CH, "1355517523.000005")[0], ensure_ascii=False),
                 json.dumps(src.config), json.dumps(src.cursors)]
        for blob in blobs:
            self.assertNotIn(FAKE_TOKEN, blob)
            self.assertNotIn("xoxp-", blob)
        for url, headers in fake.urls:
            self.assertNotIn(FAKE_TOKEN, url, "token 進了網址（網址會進 log）")
        auth = [h for _u, hs in fake.urls for k, h in hs.items() if k.lower() == "authorization"]
        self.assertTrue(auth, "對照組：本來就該有 Authorization 標頭")
        self.assertTrue(all(h == f"Bearer {FAKE_TOKEN}" for h in auth))

    def test_token_is_not_in_any_error_message(self):
        for err in (_http_error(401), _http_error(500),
                    {"ok": False, "error": "invalid_auth"},
                    OSError("connection reset")):
            web = S.SlackWeb(FAKE_TOKEN, opener=Fake({"users.info": err}))
            with self.assertRaises(S.SlackError) as cm:
                web.call("users.info", {"user": OTHER})
            self.assertNotIn(FAKE_TOKEN, str(cm.exception))
            self.assertNotIn("xoxp", str(cm.exception))

    def test_bad_token_message_does_not_echo_the_value(self):
        os.environ["SLACK_USER_TOKEN"] = "xoxb-a-bot-token-not-a-user-token"
        src, _ = self.make()
        src.run_round()
        joined = " ".join(src.last_round["errors"])
        self.assertIn("形狀不對", joined)
        self.assertNotIn("xoxb", joined)

    def test_rejecting_a_pasted_token_does_not_echo_it_either(self):
        """⚠️ 這條是突變測試逼出來的：上面那條走的是**輪詢**那條路，
        而使用者貼 token 走的是 `slack_actions._set_token`——**不同的程式碼**。
        2026-09-16 第一版突變（把 `_set_token` 的訊息改成 f-string 帶上 token）
        沒有被抓到，就是因為只測了其中一條路。"""
        src, _ = self.make()
        secret = "xoxb-NOT-A-USER-TOKEN-BUT-STILL-A-SECRET-9f3a"
        ok, message = src.handle_post("token", {"token": secret})
        self.assertFalse(ok)
        self.assertNotIn(secret, message)
        self.assertNotIn("xoxb", message)
        self.assertNotIn(secret[5:20], message, "連中間一段都不能回印")

    def test_accepting_a_token_does_not_echo_it(self):
        src, _ = self.make()
        ok, message = src.handle_post("token", {"token": FAKE_TOKEN})
        self.assertTrue(ok, message)
        self.assertNotIn(FAKE_TOKEN, message)
        self.assertNotIn("xoxp", message)
        path = os.path.join(self.tmp, "slack-token")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        # 對照組：真的寫進去了（不然上面兩條「沒有回印」在什麼都沒做時也會過）
        with open(path) as fh:
            self.assertEqual(fh.read().strip(), FAKE_TOKEN)

    def test_no_private_urls_reach_the_response(self):
        """`url_private`／`thumb_*`／`image_url` 都要 Bearer token（§2.7-9），
        前端帶不了，也絕不能把 token 放進網址。所以伺服器根本不送。"""
        src, fake = self.make()
        fake.script["conversations.history"] = {"ok": True, "messages": [msg(
            "1355517523.000005",
            files=[{"name": "log.txt", "size": 42,
                    "url_private": "https://files.slack.com/SECRET",
                    "url_private_download": "https://files.slack.com/SECRET2",
                    "thumb_1024": "https://files.slack.com/SECRET3",
                    "permalink": "https://x.slack.com/SECRET4"}],
            attachments=[{"title": "PR #812", "service_name": "github.com",
                          "image_url": "https://tracker.example/pixel.gif",
                          "thumb_url": "https://tracker.example/t.gif",
                          "from_url": "https://tracker.example/from",
                          "title_link": "https://tracker.example/link"}])]}
        src.run_round()
        blob = json.dumps(src.history(CH)[0], ensure_ascii=False)
        for secret in ("SECRET", "files.slack.com", "tracker.example", "image_url",
                       "url_private", "thumb_", "permalink", "title_link"):
            self.assertNotIn(secret, blob, f"{secret} 漏進回應了")
        rows = src.history(CH)[0]["messages"]
        self.assertEqual(rows[0]["files"], [{"name": "log.txt", "size": 42}])
        self.assertEqual(rows[0]["unfurls"],
                         [{"title": "PR #812", "service": "github.com", "text": ""}])

    def test_avatars_are_never_fetched_or_forwarded(self):
        src, fake = self.make()
        fake.script["users.info"] = {"ok": True, "user": {
            "id": OTHER, "name": "an", "is_bot": False,
            "profile": {"display_name": "小安", "image_48": "https://avatars.slack-edge.com/X.png",
                        "image_512": "https://avatars.slack-edge.com/Y.png"}}}
        src.run_round()
        blob = json.dumps(src.snapshot(), ensure_ascii=False) + json.dumps(src.users, ensure_ascii=False)
        self.assertNotIn("slack-edge.com", blob)
        self.assertNotIn("image_", blob)

    def test_message_text_is_passed_through_verbatim(self):
        """**不在伺服器端消毒**：跳脫是前端 esc() 的事，這裡動手只會讓
        「payload 原樣顯示得出來」那道斷言失效，而那正是行為變了。"""
        payload = '<img src=x onerror="alert(1)"> & <b>粗</b> "\'`'
        src, fake = self.make()
        fake.script["conversations.history"] = {"ok": True, "messages": [
            msg("1355517523.000005", text=payload)]}
        src.run_round()
        self.assertEqual(src.history(CH)[0]["messages"][0]["text"], payload)

    def test_only_two_files_ever_land_on_disk(self):
        src, _ = self.make()
        src.run_round()
        src.handle_post("read", {"channel": CH})
        src.handle_post("watch", {"channel": DM, "on": True})
        got = sorted(f for f in os.listdir(src.dir) if not f.startswith("."))
        self.assertEqual(got, ["config.json", "cursors.json"])
        blob = ""
        for name in got:
            with open(os.path.join(src.dir, name)) as fh:
                blob += fh.read()
        self.assertNotIn("hi", blob, "訊息內文寫到磁碟上了")
        self.assertNotIn(FAKE_TOKEN, blob)

    def test_config_and_cursors_are_600(self):
        src, _ = self.make()
        src.run_round()
        src.handle_post("read", {"channel": CH})
        src.handle_post("watch", {"channel": DM, "on": True})
        for name in ("config.json", "cursors.json"):
            mode = os.stat(os.path.join(src.dir, name)).st_mode & 0o777
            self.assertEqual(mode, 0o600, name)


# ── ⑥ 邊界驗證 ──────────────────────────────────────────
class Boundary(Base):
    def test_garbage_messages_are_dropped_not_crashed(self):
        for raw in (None, [], "x", {}, {"ts": "nonsense"}, {"ts": 12345},
                    {"ts": "1355517523.000005", "user": {"nested": "evil"}},
                    {"ts": "1355517523.000005", "reactions": "not-a-list"},
                    {"ts": "1355517523.000005", "files": [None, 1, "x"]}):
            out = slack_norm.norm_message(raw, ME)
            if out is not None:
                self.assertEqual(out["ts"], "1355517523.000005")
                self.assertIsInstance(out["reactions"], list)
                self.assertIsInstance(out["files"], list)

    def test_thread_broadcast_is_the_read_side_marker(self):
        """官方的 `reply_broadcast` 是 chat.postMessage 的**請求參數**；
        讀回來看到的是 subtype `thread_broadcast`（PANEL-SLACK-P1.md §1.4）。"""
        self.assertTrue(slack_norm.norm_message(
            msg("1355517523.000005", subtype="thread_broadcast"), ME)["broadcast"])
        self.assertFalse(slack_norm.norm_message(
            msg("1355517523.000005", reply_broadcast=True), ME)["broadcast"],
            "讀取端不該認 reply_broadcast——它在回應裡不存在")

    def test_dm_and_mpim_are_not_mistaken_for_private_channels(self):
        # Slack 對 im 也給 is_private: true
        self.assertEqual(slack_norm.conversation_kind({"is_im": True, "is_private": True}), "im")
        self.assertEqual(slack_norm.conversation_kind({"is_mpim": True, "is_private": True}), "mpim")
        self.assertEqual(slack_norm.conversation_kind({"is_private": True}), "private")
        self.assertEqual(slack_norm.conversation_kind({}), "channel")

    def test_long_text_is_clamped(self):
        out = slack_norm.norm_message(msg("1355517523.000005", text="x" * 99999), ME)
        self.assertEqual(len(out["text"]), slack_norm.TEXT_MAX)

    def test_interval_is_validated(self):
        src, _ = self.make()
        for bad in ("60", 1, 99999, True, 0, 3.5, -60):
            ok, _msg = src.handle_post("poll", {"interval_s": bad})
            self.assertFalse(ok, bad)
        ok, _msg = src.handle_post("poll", {"interval_s": 120})
        self.assertTrue(ok)
        self.assertEqual(src.interval(), 120)

    def test_hand_edited_interval_is_clamped(self):
        src, _ = self.make()
        src.config["interval_s"] = 1
        self.assertEqual(src.interval(), S.MIN_INTERVAL_S)
        src.config["interval_s"] = "每秒"
        self.assertEqual(src.interval(), S.DEFAULT_INTERVAL_S)

    def test_watch_flags_must_be_booleans(self):
        src, _ = self.make()
        for body in ({"channel": CH}, {"channel": CH, "on": "yes"},
                     {"channel": CH, "mute": 1}, {"on": True}, {}):
            ok, _msg = src.handle_post("watch", body)
            self.assertFalse(ok, body)

    def test_broken_config_does_not_take_the_panel_down(self):
        os.makedirs(os.environ["PANEL_SLACK_DIR"], exist_ok=True)
        with open(os.path.join(os.environ["PANEL_SLACK_DIR"], "config.json"), "w") as fh:
            fh.write("{not json")
        src = S.Source(clock=lambda: self.clock[0], sleeper=lambda _s: None)
        self.assertEqual(src.watch(), [])
        self.assertEqual(src.interval(), S.DEFAULT_INTERVAL_S)


# ── ⑦ 單一寫者鎖 ────────────────────────────────────────
class Lock(Base):
    def test_second_panel_is_read_only(self):
        first, fake = self.make()
        self.assertTrue(first.lock.claim())
        second = S.Source(clients={"web": lambda tok, clock=None: S.SlackWeb(tok, opener=fake)},
                          clock=lambda: self.clock[0], sleeper=lambda _s: None)
        second.config["watch"] = [CH]
        before = len(fake.calls)
        self.assertEqual(second.run_round(), 0)
        self.assertEqual(len(fake.calls), before, "拿不到鎖的面板還是去打了 Slack")
        snap = second.snapshot()
        self.assertTrue(snap["passive"])
        self.assertIn("另一個面板", snap["error"])
        ok, message = second.handle_post("watch", {"channel": DM, "on": True})
        self.assertFalse(ok)
        self.assertIn("另一個面板", message)

    def test_lock_message_does_not_mention_tracking(self):
        src, _ = self.make()
        src.lock.claim()
        self.assertIn("Slack", src.lock.message())


# ── ⑧ 開關 ──────────────────────────────────────────────
class Switch(Base):
    def test_disabled_means_no_call_at_all(self):
        src, fake = self.make()
        os.environ.pop("PANEL_SLACK")
        self.assertFalse(S.enabled())
        self.assertEqual(src.run_round(), 0)
        self.assertEqual(fake.calls, [], "關閉時仍然打了 Slack")
        self.assertIn("沒有啟用", src.history(CH)[0].get("error", "") or
                      src._fetch(lambda w: None, lambda d: None))
        # 對照組：打開之後同一個引擎真的會打——證明上面的零不是因為測試壞了
        os.environ["PANEL_SLACK"] = "1"
        src.run_round()
        self.assertTrue(fake.calls)

    def test_start_does_not_spawn_a_thread_when_off(self):
        os.environ.pop("PANEL_SLACK")
        self.assertIsNone(S.start())
        self.assertEqual(S.snapshot()["enabled"], False)
        ok, message = S.handle_post("watch", {})
        self.assertFalse(ok)
        self.assertIn("PANEL_SLACK=1", message)


if __name__ == "__main__":
    unittest.main()
