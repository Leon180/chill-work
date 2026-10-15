"""GitHub 追蹤擴充的單元測試：通知來源（tracking_notify.py）＋手動釘選（tracking_pins.py）＋合併與每輪上限（tracking_watch.py）。

**不打任何網路**：gh 換成 tests/test_tracking.py 的 FakeGhServer。每條規則都配對照組。

    python3 -m unittest tests/test_tracking_watch.py -v
"""
import os
import stat
import sys
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import tracking_notify as notify   # noqa: E402
import tracking_sources as src     # noqa: E402
import tracking_watch              # noqa: E402
from test_tracking import REPO, FakeClickUp, Harness   # noqa: E402

NOTIF = notify.LIST_PATH
ORG = "example-org"
PAPI = f"{ORG}/example-portal-api"
AUTH = f"{ORG}/example-auth"


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def thread(repo, n, reason, updated, kind="PullRequest", title="t"):
    path = "pulls" if kind == "PullRequest" else "issues"
    return {"id": f"{n}", "unread": True, "reason": reason, "updated_at": updated, "last_read_at": None,
            "subject": {"title": title, "url": f"https://api.github.com/repos/{repo}/{path}/{n}", "type": kind},
            "repository": {"full_name": repo, "owner": {"login": repo.split("/")[0]}}}


def put_pr(gh, repo, n, state="open"):
    gh.put(f"repos/{repo}/pulls/{n}", {"state": state, "comments": 0, "head": {"sha": ""}, "assignees": [],
                                       "title": f"PR {n}", "body": ""})
    gh.put(f"repos/{repo}/pulls/{n}/reviews?per_page=100", [])


class Base(unittest.TestCase):
    def setUp(self):
        FakeClickUp.pages = {}
        self.h = Harness(self, cats=[], intents={})
        self.t = self.h.tracker
        self.t.config["github_orgs"] = [ORG]      # 沒有寫死的預設 org（F4）：沒設＝一個都不收
        self.t.handle_post("enable", {})
        self.gh = self.h.gh
        self.gh.put("user", {"login": "example-org"})
        self.lm = 0

    def notifs(self, *items, interval="60"):
        self.lm += 1
        self.gh.put(NOTIF, list(items), {"Last-Modified": f"Tue, 15 Sep 2026 05:{self.lm:02d}:00 GMT",
                                         "X-Poll-Interval": interval})

    def issue(self, repo, n, state="open", comments=()):
        self.gh.put(f"repos/{repo}/issues/{n}", {"state": state, "comments": len(comments), "title": f"issue {n}",
                                                 "body": "", "assignees": []})
        if comments:
            self.gh.put(f"repos/{repo}/issues/{n}/comments?per_page=100&page=1",
                        [{"id": cid, "body": body, "user": {"login": who}, "created_at": iso(at)}
                         for cid, body, who, at in comments])

    def next_t(self):
        return self.h.clock.t + 600          # h.round() 先把時鐘推 600 秒再跑

    def targets(self):
        return {t["id"]: t for t in self.t.snapshot()["bindings"]["targets"]}

    def watch(self, repo, n):
        return self.t.notif["threads"][f"gh:{repo}#{n}"]["status"]

    def polled(self, before, path):
        return path in [p for p, _ in self.gh.calls[before:]]


# ── 通知的過濾：純函式 ───────────────────────────────────
class NotifyParseTest(unittest.TestCase):
    def test_only_example_org_org(self):
        ok = thread(PAPI, 140, "author", "2026-09-15T03:47:44Z", kind="Issue")
        self.assertEqual(notify.parse_thread(ok, (ORG,))[0], f"gh:{PAPI}#140")
        other = thread("other-org/moviehop", 3, "author", "2026-09-15T03:47:44Z")
        self.assertEqual(notify.parse_thread(other, (ORG,)), (None, "org"), "實測帳號底下有 other-org/moviehop 的通知")
        self.assertEqual(notify.parse_thread(other, ("other-org",))[0], "gh:other-org/moviehop#3", "對照：設定可擴充")

    def test_reason_filter(self):
        self.assertEqual(set(notify.REASONS), {"mention", "team_mention", "review_requested", "assign", "author",
                                               "comment", "state_change", "manual"})
        for reason in notify.REASONS:
            self.assertIsNotNone(notify.parse_thread(thread(AUTH, 1, reason, "2026-09-15T00:00:00Z"), (ORG,))[0], reason)
        for reason in ("subscribed", "ci_activity", "approval_requested", "security_alert", "invitation", ""):
            self.assertEqual(notify.parse_thread(thread(AUTH, 1, reason, "2026-09-15T00:00:00Z"), (ORG,)),
                             (None, "reason"), reason)

    def test_subject_type_and_url_are_checked(self):
        base = thread(AUTH, 1, "mention", "2026-09-15T00:00:00Z")
        check = {**base, "subject": {"type": "CheckSuite", "url": None, "title": "CI failed"}}
        self.assertEqual(notify.parse_thread(check, (ORG,)), (None, "type"), "ci_activity 那種沒有 PR 目標")
        for url in (f"https://api.github.com/repos/{ORG}/other/pulls/1",        # 跟 repository 對不上
                    f"https://api.github.com/repos/{AUTH}/issues/1",            # type 是 PR、路徑卻是 issues
                    "javascript:alert(1)", f"https://evil.com/repos/{AUTH}/pulls/1"):
            bad = {**base, "subject": {**base["subject"], "url": url}}
            self.assertEqual(notify.parse_thread(bad, (ORG,)), (None, "url"), url)
        self.assertEqual(notify.parse_thread({**base, "updated_at": "昨天"}, (ORG,)), (None, "updated_at"))


# ── 通知來源接進引擎 ─────────────────────────────────────
class NotifyRoundTest(Base):
    def test_first_poll_is_silent_new_thread_backfills__portal_api_140(self):
        start = self.next_t()
        self.issue(PAPI, 139, comments=[(1, "通知那一刻的留言", "pm", start - 3600)])
        self.issue(PAPI, 100)
        self.notifs(thread(PAPI, 139, "author", iso(start - 3600), kind="Issue"),
                    thread(PAPI, 100, "author", iso(start - 4 * 86400), kind="Issue"))   # 對照：超過 3 天
        self.assertEqual(self.h.round(), 0, "第一次輪詢：加入追蹤但不補列（比照第一次開啟不補列）")
        self.assertEqual(self.t.events, [])
        ids = self.targets()
        self.assertEqual(ids[f"gh:{PAPI}#139"]["origins"], ["notification"])
        self.assertNotIn(f"gh:{PAPI}#100", ids, "第一次只看最近 3 天")
        # 之後：同事在 #140 回了。Leon 已經在 GitHub 上讀過（last_read_at 比留言晚）——補列不能從 last_read_at 算
        at = self.next_t()
        self.issue(PAPI, 140, comments=[(9, "VCC 可以繼續", "maxmilian", at - 60), (8, "三小時前的", "pm", at - 3 * 3600)])
        item = {**thread(PAPI, 140, "author", iso(at - 60), kind="Issue"), "unread": False, "last_read_at": iso(at - 30)}
        self.notifs(item)
        self.assertEqual(self.h.round(), 1)
        ev = self.t.events[0]
        self.assertEqual((ev["head"], ev["author"], ev["via"], ev["cats"], ev["backfill"], ev["read"]),
                         ("新留言", "maxmilian", ["notification"], [], True, False))
        self.assertEqual(ev["link"], f"https://github.com/{PAPI}/issues/140#issuecomment-9")
        self.assertNotIn("三小時前", " ".join(e["text"] for e in self.t.events), "補列只往前 1 小時")
        self.assertEqual(self.h.round(), 0, "只提示一次")

    def test_mention_is_announced_author_is_not(self):
        self.h.round()                                              # 第一次輪詢（空的）
        at = self.next_t()
        self.issue(AUTH, 241)
        self.issue(AUTH, 242)
        self.notifs(thread(AUTH, 241, "mention", iso(at - 5), kind="Issue", title="<b>請看</b>"),
                    thread(AUTH, 242, "author", iso(at - 5), kind="Issue"))                # 對照
        self.assertEqual(self.h.round(), 1)
        self.assertEqual([(e["head"], e["label"], e["text"], e["via"]) for e in self.t.events],
                         [("GitHub 通知：被提及", "example-auth#241", "<b>請看</b>", ["notification"])])
        self.assertEqual(self.h.round(), 0)

    def test_already_bound_target_is_not_polled_twice(self):
        board = {"age_s": 5, "data": {
            "sessions": [{"session_id": "aaaa1111-x", "cwd": "/r/.claude/worktrees/wt", "tickets": []}],
            "items": [{"ticket": None, "worktrees": ["wt"], "issues": [], "prs": [{"number": 7, "state": "OPEN"}]}]}}
        h = Harness(self, board=board, intents={})
        h.tracker.config["github_orgs"] = ["Acme"]
        h.tracker.handle_post("enable", {})
        h.gh.put("user", {"login": "example-org"})
        put_pr(h.gh, REPO, 7)
        put_pr(h.gh, REPO, 8)
        at = h.clock.t + 600
        h.gh.put(NOTIF, [thread(REPO, 7, "review_requested", iso(at - 5)), thread(REPO, 8, "review_requested", iso(at - 5))],
                 {"Last-Modified": "x2"})
        h.round()
        origins = {t["id"]: t["origins"] for t in h.tracker.snapshot()["bindings"]["targets"]}
        self.assertEqual(origins, {f"gh:{REPO}#7": ["session", "notification"], f"gh:{REPO}#8": ["notification"]})
        self.assertEqual([p for p, _ in h.gh.calls].count(f"repos/{REPO}/pulls/7"), 1, "同一個目標一輪只抓一次")
        self.assertEqual(h.tracker.snapshot()["bindings"]["cats"]["aaaa1111"]["targets"], [f"gh:{REPO}#7"])

    def test_closed_notification_target_gets_one_more_round_then_stops(self):
        self.issue(AUTH, 5)
        self.notifs(thread(AUTH, 5, "comment", iso(self.next_t() - 5), kind="Issue"))
        self.h.round()                                              # 基準線
        self.issue(AUTH, 5, state="closed")
        self.assertEqual(self.h.round(), 1)
        self.assertEqual((self.t.events[0]["head"], self.watch(AUTH, 5)), ("狀態變更", "closing"))
        late = [(1, "關了之後補一句", "max", self.next_t())]
        self.issue(AUTH, 5, state="closed", comments=late)
        self.assertEqual(self.h.round(), 1, "收尾那一輪照抓：關閉後的留言看得到")
        self.assertEqual(self.watch(AUTH, 5), "stopped")
        self.issue(AUTH, 5, state="closed", comments=late + [(2, "停追之後", "max", self.next_t())])
        before = len(self.gh.calls)
        self.assertEqual(self.h.round(), 0)
        self.assertFalse(self.polled(before, f"repos/{AUTH}/issues/5"), "停追了就不再抓")

    def test_pinned_target_does_not_auto_stop(self):
        self.issue(AUTH, 5)
        self.notifs(thread(AUTH, 5, "comment", iso(self.next_t() - 5), kind="Issue"))    # 同一個目標也由通知帶進來
        self.assertTrue(self.t.handle_post("pin", {"url": f"https://github.com/{AUTH}/issues/5"}, local=True)[0])
        self.h.round()
        self.assertEqual(self.targets()[f"gh:{AUTH}#5"]["origins"], ["pinned", "notification"])
        self.issue(AUTH, 5, state="closed")
        for _ in range(3):
            before = len(self.gh.calls)
            self.h.round()
            self.assertTrue(self.polled(before, f"repos/{AUTH}/issues/5"), "釘選的關閉後照追，由 Leon 手動停")
        self.assertEqual(self.watch(AUTH, 5), "active", "有釘選就不走「收尾後停追」")
        pin = self.t.snapshot()["watch"]["pins"][0]
        self.assertEqual((pin["closed"], pin["status"]), (True, "closed"))

    def test_304_uses_if_modified_since(self):
        self.h.round()
        first = [c for c in self.gh.cmds if c[-1] == NOTIF][0]
        self.assertNotIn("-H", first, "第一次沒有 Last-Modified 可帶")
        self.h.round()
        last = [c for c in self.gh.cmds if c[-1] == NOTIF][-1]
        self.assertIn("If-Modified-Since: Mon, 14 Sep 2026 00:00:00 GMT", last)
        row = self.t.snapshot()["sources"]["notifications"]
        self.assertEqual((row["calls"], row["not_modified"], row["last_error"]), (1, 1, None))
        self.notifs()                                               # 對照：Last-Modified 變了 → 200
        self.h.round()
        self.assertEqual(self.t.snapshot()["sources"]["notifications"]["not_modified"], 0)

    def test_x_poll_interval_is_obeyed(self):
        count = lambda: sum(1 for c in self.gh.cmds if c[-1] == NOTIF)   # noqa: E731
        self.notifs(interval="3600")
        self.h.round()
        self.assertEqual(count(), 1)
        self.h.round(advance=600)
        self.assertEqual(count(), 1, "X-Poll-Interval 3600：10 分鐘後不能再打")
        self.assertFalse(self.t.snapshot()["sources"]["notifications"]["polled"])
        self.h.round(advance=3000)
        self.assertEqual(count(), 2, "滿 3600 秒才打")
        self.notifs(interval="60")                                  # 對照
        self.h.round(advance=3600)
        self.h.round(advance=120)
        self.assertEqual(count(), 4)

    def test_no_non_get_request_is_ever_sent(self):
        self.issue(AUTH, 5)
        self.t.handle_post("pin", {"url": f"https://github.com/{AUTH}/issues/5"}, local=True)
        self.issue(AUTH, 6)
        self.notifs(thread(AUTH, 6, "mention", iso(self.next_t()), kind="Issue"))
        for _ in range(3):
            self.h.round()
        self.assertTrue(any(c[-1] == NOTIF for c in self.gh.cmds), "對照：通知真的有打")
        self.assertTrue(any(c[-1] == f"repos/{AUTH}/issues/5" for c in self.gh.cmds), "對照：目標真的有抓")
        for cmd in self.gh.cmds:
            flags = cmd[3:-1]
            self.assertEqual(cmd[:3], ["gh", "api", "-i"])
            self.assertEqual(flags[::2], ["-H"] * (len(flags) // 2), cmd)
            self.assertTrue(all(v.startswith(("If-None-Match: ", "If-Modified-Since: ")) for v in flags[1::2]), cmd)
            self.assertFalse(any(w in " ".join(cmd) for w in ("PATCH", "PUT", "POST", "DELETE", "threads/")), cmd)
        self.assertIsNone(self.t.snapshot()["sources"]["notifications"]["last_error"])

    def test_assert_read_only_rejects_writes(self):
        for cmd in (["gh", "api", "-i", "-X", "PATCH", "notifications"],
                    ["gh", "api", "-i", "--method=PUT", "notifications"],
                    ["gh", "api", "-i", "-f", "read=true", "notifications"],
                    ["gh", "api", "-i", "-F", "last_read_at=x", "notifications"],
                    ["gh", "api", "-i", "--input", "x.json", "notifications/threads/1"],
                    ["gh", "api", "-i", "-H", "X-HTTP-Method-Override: PATCH", "notifications"],
                    ["gh", "api", "-i", "-H", "If-None-Match: x\nX: y", "notifications"],
                    ["gh", "api", "notifications"]):
            with self.assertRaises(src.SourceError, msg=cmd):
                src.assert_read_only(cmd)
        src.assert_read_only(["gh", "api", "-i", "-H", "If-Modified-Since: Tue, 15 Sep 2026", NOTIF])   # 對照
        src.assert_read_only(["gh", "api", "-i", "-H", 'If-None-Match: "e1"', "user"])

    def test_new_baselines_per_round_are_capped_rest_queued(self):
        self.h.round()
        at = self.next_t()
        for n in range(1, 26):
            self.issue(AUTH, n)
        self.notifs(*[thread(AUTH, n, "comment", iso(at - n), kind="Issue") for n in range(1, 26)])
        self.h.round()
        snap = self.t.snapshot()
        rows = snap["bindings"]["targets"]
        self.assertEqual(sum(1 for t in rows if t["version"]), tracking_watch.GH_NEW_PER_ROUND)
        queued = [t for t in rows if t["queued"]]
        self.assertEqual(len(queued), 15)
        self.assertIn("排隊中", queued[0]["queued"])
        self.assertEqual(([t for t in rows if t["error"]], snap["alerts"]), ([], []), "排隊不是錯誤，不上紅字")
        self.assertEqual(snap["sources"]["github"]["queued"], 15)
        self.h.round()
        self.h.round()
        self.assertEqual(sum(1 for t in self.t.snapshot()["bindings"]["targets"] if t["version"]), 25, "排隊的會輪到")

    def test_round_target_cap_keeps_session_targets_first(self):
        board = {"age_s": 5, "data": {
            "sessions": [{"session_id": "aaaa1111-x", "cwd": "/r/.claude/worktrees/wt", "tickets": []}],
            "items": [{"ticket": None, "worktrees": ["wt"], "issues": [], "prs": [{"number": 99, "state": "OPEN"}]}]}}
        h = Harness(self, board=board, intents={})
        h.tracker.config["github_orgs"] = [ORG]
        h.tracker.handle_post("enable", {})
        h.gh.put("user", {"login": "example-org"})
        put_pr(h.gh, REPO, 99)
        at = h.clock.t + 600
        for n in range(1, 6):
            put_pr(h.gh, AUTH, n)
        h.gh.put(NOTIF, [thread(AUTH, n, "comment", iso(at - n)) for n in range(1, 6)], {"Last-Modified": "x"})
        with mock.patch.object(tracking_watch, "GH_ROUND_TARGET_CAP", 3):
            h.round()
        rows = {t["id"]: t for t in h.tracker.snapshot()["bindings"]["targets"]}
        self.assertEqual(sum(1 for t in rows.values() if t["version"]), 3)
        self.assertTrue(rows[f"gh:{REPO}#99"]["version"], "session 綁定的永遠排最前面")
        self.assertEqual(sum(1 for t in rows.values() if t["queued"]), 3)
        h.round()                                                   # 對照：沒上限時全部抓
        self.assertEqual(sum(1 for t in h.tracker.snapshot()["bindings"]["targets"] if t["version"]), 6)

    def test_active_cap_is_loud(self):
        at = self.next_t()
        for n in range(1, 6):
            self.issue(AUTH, n)
        self.notifs(*[thread(AUTH, n, "comment", iso(at - n), kind="Issue") for n in range(1, 6)])
        with mock.patch.object(notify, "ACTIVE_CAP", 3):
            self.h.round()
        snap = self.t.snapshot()
        self.assertEqual(len(snap["watch"]["threads"]), 3)
        self.assertEqual([a["source"] for a in snap["alerts"]], ["notifications"])
        self.assertIn("2 串沒有加入", snap["alerts"][0]["message"])


# ── 手動釘選 ─────────────────────────────────────────────
GOOD = f"https://github.com/{PAPI}/issues/140"


class PinTest(Base):
    def pin(self, url, local=True):
        return self.t.handle_post("pin", {"url": url}, local=local)

    def path(self):
        return os.path.join(self.h.dir, "pins.json")

    def test_pin_url_validation(self):
        good = [GOOD, f"https://github.com/{ORG}/example-repo/pull/7309",
                f"https://github.com/{ORG}/example-repo/pull/7310/",
                f"https://github.com/{ORG}/example-repo/pull/7311#issuecomment-5674361138",
                "https://github.com/example-org/example-auth/issues/241"]
        for url in good:
            ok, msg = self.pin(url)
            self.assertTrue(ok, f"{url}：{msg}")
        bad = {"非 github": f"https://gitlab.com/{ORG}/x/issues/1", "http": f"http://github.com/{ORG}/x/issues/1",
               "假網域": f"https://github.com.evil.com/{ORG}/x/issues/1", "非 example-org": "https://github.com/other-org/moviehop/pull/1",
               "亂碼": "<script>alert(1)</script>", "編號 0": f"https://github.com/{ORG}/x/issues/0",
               "非數字": f"https://github.com/{ORG}/x/pull/abc", "別的頁": f"https://github.com/{ORG}/x/commits/abc",
               "路徑穿越": f"https://github.com/{ORG}/../issues/1", "換行夾帶": GOOD + "\nhttps://evil",
               "查詢字串": GOOD + "?x=1", "超長": GOOD + "#" + "a" * 300, "不是字串": 140, "沒給": None,
               "重複": GOOD}
        for name, url in bad.items():
            ok, msg = self.pin(url)
            self.assertFalse(ok, name)
        self.assertIn("example-org", self.pin(bad["非 example-org"])[1])
        self.assertIn("太長", self.pin(bad["超長"])[1])
        self.assertIn("已經在追蹤清單", self.pin(GOOD)[1])
        self.assertEqual(len(self.t.snapshot()["watch"]["pins"]), len(good))

    def test_pin_cap_rejects_without_truncating(self):
        for n in range(1, 51):
            self.assertTrue(self.pin(f"https://github.com/{AUTH}/issues/{n}")[0], n)
        ok, msg = self.pin(f"https://github.com/{AUTH}/issues/51")
        self.assertFalse(ok)
        self.assertIn("上限 50", msg)
        ids = [p["id"] for p in self.t.snapshot()["watch"]["pins"]]
        self.assertEqual((len(ids), ids[0]), (50, f"gh:{AUTH}#1"), "不截斷、不丟舊的")
        self.assertTrue(self.t.handle_post("unpin", {"id": f"gh:{AUTH}#1"}, local=True)[0])
        self.assertTrue(self.pin(f"https://github.com/{AUTH}/issues/51")[0], "對照：停掉一條就加得進去")

    def test_remote_layer_cannot_pin_or_unpin(self):
        ok, msg = self.pin(GOOD, local=False)
        self.assertFalse(ok)
        self.assertIn("本機", msg)
        self.assertFalse(self.t.handle_post("pin", {"url": GOOD})[0], "沒說是本機就當遠端")
        self.assertFalse(os.path.exists(self.path()))
        self.assertTrue(self.pin(GOOD)[0], "對照：本機可以")
        self.assertFalse(self.t.handle_post("unpin", {"id": f"gh:{PAPI}#140"}, local=False)[0])
        self.assertEqual(len(self.t.snapshot()["watch"]["pins"]), 1, "遠端層看得到清單，但移除不了")
        import tracking_actions
        self.assertEqual(tracking_actions.LOCAL_ONLY_ACTIONS, frozenset({"pin", "unpin"}))

    def test_pins_persist_and_broken_file_is_not_overwritten(self):
        self.assertTrue(self.pin(GOOD)[0])
        self.assertEqual(stat.S_IMODE(os.stat(self.path()).st_mode), 0o600)
        self.h.tracker = self.t = self.h.make()                     # 重啟
        self.assertEqual([p["id"] for p in self.t.snapshot()["watch"]["pins"]], [f"gh:{PAPI}#140"])
        for broken in ("{壞掉", '{"pins": [{"id": "gh:x"}]}', '["不是物件"]'):
            with open(self.path(), "w", encoding="utf-8") as fh:
                fh.write(broken)
            ok, msg = self.pin(f"https://github.com/{AUTH}/issues/1")
            self.assertFalse(ok, broken)
            self.assertIn("不覆寫", msg)
            self.assertFalse(self.t.handle_post("unpin", {"id": f"gh:{PAPI}#140"}, local=True)[0])
            with open(self.path(), encoding="utf-8") as fh:
                self.assertEqual(fh.read(), broken, "壞檔原封不動")
            self.assertTrue(self.t.snapshot()["watch"]["pins_error"])
        os.remove(self.path())
        self.assertTrue(self.pin(GOOD)[0], "對照：檔案移走就能寫")

    def test_pinned_target_events_and_unpin_stops(self):
        self.issue(AUTH, 9)
        self.assertTrue(self.pin(f"https://github.com/{AUTH}/issues/9")[0])
        self.assertEqual(self.h.round(), 0, "釘選的第一輪只建基準線")
        self.issue(AUTH, 9, comments=[(1, "<img src=x onerror=alert(1)>", "max", self.next_t())])
        self.assertEqual(self.h.round(), 1)
        ev = self.t.events[0]
        self.assertEqual((ev["via"], ev["cats"], ev["label"], ev["head"]), (["pinned"], [], "example-auth#9", "新留言"))
        self.assertTrue(self.t.handle_post("unpin", {"id": f"gh:{AUTH}#9"}, local=True)[0])
        before = len(self.gh.calls)
        self.h.round()
        self.assertFalse(self.polled(before, f"repos/{AUTH}/issues/9"), "停止追蹤就不再抓")
        self.assertFalse(self.t.handle_post("unpin", {"id": f"gh:{AUTH}#9"}, local=True)[0])
        for bad in (None, "gh:x", f"gh:{AUTH}#9; rm", "cu:86abc"):
            self.assertFalse(self.t.handle_post("unpin", {"id": bad}, local=True)[0], bad)


if __name__ == "__main__":
    unittest.main()
