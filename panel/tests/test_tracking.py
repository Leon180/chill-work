"""任務自動追蹤的單元測試。**不打任何網路**：ClickUp 與 gh 都換成假的。

    python3 -m unittest tests/test_tracking.py -v
"""
import json
import os
import stat
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import tracking            # noqa: E402
import tracking_bind       # noqa: E402
import tracking_notify  # noqa: E402
import tracking_sources as src  # noqa: E402
import tracking_tree as tt  # noqa: E402

REPO = "Acme/app"
T = "86abc1234"


class FakeClickUp:
    """照 REST v2 的形狀回資料。`pages` 是 {path: dict}，測試過程中直接改。"""
    instances = []
    pages = {}

    def __init__(self, token):
        if not token:
            raise src.SourceError("未設定 ClickUp token")
        self.meter = []
        FakeClickUp.instances.append(self)

    def get(self, path):
        self.meter.append({"path": path, "status": 200, "bytes": 10, "ms": 1})
        key = path.split("?include_subtasks")[0]
        if "/comment?start=" in path:
            return {"comments": []}                  # 假資料只有一頁
        if key not in FakeClickUp.pages:
            raise src.SourceError(f"ClickUp HTTP 404 {path}")
        return json.loads(json.dumps(FakeClickUp.pages[key]))


class RawText(str):
    """FakeGhServer 的 body 是它時原樣回（job log 這種不是 JSON 的端點）。"""


class FakeGhServer:
    """模擬 `gh api -i`：每個路徑有 (etag, body, 額外標頭)；帶對的 If-None-Match 或 If-Modified-Since 回 304。"""
    WRITE_FLAGS = ("-X", "--method", "-f", "--raw-field", "-F", "--field", "--input")

    def __init__(self):
        self.pages, self.calls, self.cmds, self.n = {}, [], [], 0
        self.fails = {}          # {path: [status, stderr, 還要失敗幾次（None＝一直失敗）]}

    def put(self, path, body, headers=None):
        self.n += 1
        self.pages[path] = (f'"e{self.n}"', body, dict(headers or {}))

    def run(self, cmd, **kw):
        # 獨立於 tracking_sources.assert_read_only 的第二道：那道被拿掉、又有人加了寫入旗標，這裡照樣炸
        assert cmd[:3] == ["gh", "api", "-i"], cmd
        assert not any(c in self.WRITE_FLAGS or c.split("=", 1)[0] in self.WRITE_FLAGS for c in cmd), f"追蹤不得寫入：{cmd}"
        self.cmds.append(list(cmd))
        path = cmd[-1]
        hdrs = dict(cmd[i + 1].split(": ", 1) for i, c in enumerate(cmd[:-1]) if c == "-H")
        sent, since = hdrs.get("If-None-Match"), hdrs.get("If-Modified-Since")
        self.calls.append((path, sent or since))
        fail = self.fails.get(path)
        if fail and (fail[2] is None or fail[2] > 0):
            if fail[2] is not None:
                fail[2] -= 1
            head = f"HTTP/2.0 {fail[0]} X\r\n\r\n{{}}" if fail[0] else ""
            return types.SimpleNamespace(stdout=head, stderr=fail[1], returncode=1)
        if path not in self.pages:
            return types.SimpleNamespace(stdout="HTTP/2.0 404 Not Found\r\n\r\n{}",
                                         stderr="gh: Not Found (HTTP 404)", returncode=1)
        etag, body, extra = self.pages[path]
        head = "".join(f"{k}: {v}\r\n" for k, v in extra.items())
        if sent == etag or (since is not None and since == extra.get("Last-Modified")):
            return types.SimpleNamespace(stdout=f"HTTP/2.0 304 Not Modified\r\nEtag: {etag}\r\n{head}\r\n",
                                         stderr="gh: HTTP 304", returncode=1)
        payload = str(body) if isinstance(body, RawText) else json.dumps(body)
        return types.SimpleNamespace(stdout=f"HTTP/2.0 200 OK\r\nEtag: {etag}\r\n{head}\r\n{payload}",
                                     stderr="", returncode=0)


def cu_task(tid=T, status="in progress", assignees=(("1", "leon"),), desc="第一段\n\n第二段\n\n第三段",
            subtasks=(), attachments=(), noise=0):
    return {"id": tid, "name": f"task {tid}", "url": f"https://app.clickup.com/t/{tid}",
            "status": {"status": status}, "text_content": desc,
            "date_updated": str(1000 + noise), "points": noise,        # 白名單外的欄位，變了也不算
            "assignees": [{"id": int(a), "username": u} for a, u in assignees],
            "subtasks": [{"id": i, "name": n, "status": {"status": "open"}} for i, n in subtasks],
            "attachments": [{"id": i, "title": n, "size": 10, "url": f"https://x/{i}?Expires={noise}"}
                            for i, n in attachments]}


def cu_comment(cid, text, date, rc=0, user="pm"):
    return {"id": cid, "comment_text": text, "date": date, "reply_count": rc,
            "user": {"id": 7, "username": user}}


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


class Harness:
    def __init__(self, test, cats=None, board=None, intents=None, token="tok"):
        self.dir = tempfile.mkdtemp(prefix="trk-")
        test.addCleanup(lambda: __import__("shutil").rmtree(self.dir, ignore_errors=True))
        os.environ.pop(tracking.TOKEN_ENV, None)
        if token:
            os.environ[tracking.TOKEN_ENV] = token
        test.addCleanup(lambda: os.environ.pop(tracking.TOKEN_ENV, None))
        self.calls = {"cats": 0, "board": 0, "agents": 0, "intents": 0, "repo": 0}
        self.gh = FakeGhServer()
        # 通知來源每輪都會打（它是「發現目標」的來源）；預設給一頁空的，既有測試不受影響
        self.gh.put(tracking_notify.LIST_PATH, [], {"Last-Modified": "Mon, 14 Sep 2026 00:00:00 GMT",
                                                    "X-Poll-Interval": "60"})
        self.sleeps = []                       # 重試的間隔記在這裡，不真的睡
        self.clock = Clock()
        self.cats = cats if cats is not None else [{"id": "aaaa1111", "name": "worker", "group": "working"}]
        self.board = board or {"age_s": 10, "data": {"sessions": [], "items": []}}
        self.intents = intents if intents is not None else {"aaaa1111": {"ticket": f"CU-{T}"}}
        self.agents = []
        self.tracker = self.make()

    def _count(self, name, value):
        def f():
            self.calls[name] += 1
            return value() if callable(value) else value
        return f

    def make(self):
        if getattr(self, "tracker", None):
            self.tracker.release()        # 模擬「重啟」：舊行程放掉單一寫者鎖，新的才拿得到
        providers = {"cats": self._count("cats", lambda: self.cats),
                     "board": self._count("board", lambda: self.board),
                     "agents": self._count("agents", lambda: self.agents),
                     "intents": self._count("intents", lambda: (self.intents, "")),
                     "repo": self._count("repo", REPO)}
        clients = {"clickup": FakeClickUp,
                   "github": lambda: src.GitHubGh(runner=self.gh.run, sleeper=self.sleeps.append)}
        return tracking.Tracker(self.dir, providers, clients, sleeper=lambda s: None,
                                token_dir=self.dir, clock=self.clock)

    def round(self, advance=600):
        self.clock.t += advance
        self.tracker.next_at = 0
        return self.tracker.run_round()


# ── 樹：正規化、Merkle、diff ─────────────────────────────
class TreeTest(unittest.TestCase):
    def build(self, **kw):
        return tt.clickup_tree(cu_task(**kw), [cu_comment("c1", "hi", "900")], {}, None)

    def test_volatile_fields_do_not_change_root(self):
        """對照組的單元版：白名單外的欄位與簽章網址查詢字串變了，根雜湊不能變。"""
        a = self.build(attachments=[("a1", "x.png")], noise=1)
        b = self.build(attachments=[("a1", "x.png")], noise=2)
        self.assertEqual(tt.root_hash(a), tt.root_hash(b))
        s1 = tt.clean_text("看圖 https://t.clickup-attachments.com/a.png?Expires=1&Signature=abc 完")
        s2 = tt.clean_text("看圖 https://t.clickup-attachments.com/a.png?Expires=2&Signature=def 完")
        self.assertEqual(s1, s2)
        self.assertIn("a.png", s1)

    def test_merkle_diff_finds_exact_paths(self):
        a = self.build()
        b = json.loads(json.dumps(a))
        b["task"]["status"] = "review"
        b["comments"]["c1"]["replies"]["r1"] = {"author": "pm", "date": "950", "text": ["x"]}
        paths = [(op, "/".join(p)) for op, p, _, _ in tt.diff(a, b)]
        self.assertEqual(paths, [("added", "comments/c1/replies/r1"), ("modified", "task/status")])
        self.assertEqual(tt.diff(a, json.loads(json.dumps(a))), [])

    def test_description_paragraph_report(self):
        a = self.build(desc="一\n\n二\n\n三\n\n四")
        b = self.build(desc="一\n\n二\n\n三（改）\n\n四")
        ev = tt.events_from(tt.diff(a, b), a, b)
        self.assertEqual(ev[0]["head"], "描述被改寫")
        self.assertIn("第 3 段被改寫", ev[0]["text"])

    def test_ci_verdict(self):
        self.assertEqual(tt.ci_verdict([])[0], "none")
        self.assertEqual(tt.ci_verdict([{"status": "queued"}])[0], "pending")
        self.assertEqual(tt.ci_verdict([{"status": "completed", "conclusion": "success"},
                                        {"status": "completed", "conclusion": "skipped"}])[0], "success")
        self.assertEqual(tt.ci_verdict([{"status": "in_progress"},
                                        {"status": "completed", "conclusion": "failure", "name": "lint"}]),
                         ("failure", ["lint"]))


# ── 開關 ────────────────────────────────────────────────
class DisabledTest(unittest.TestCase):
    def test_disabled_makes_zero_calls(self):
        FakeClickUp.instances.clear()
        h = Harness(self)
        self.assertFalse(h.tracker.config["enabled"], "預設必須是關")
        self.assertEqual(h.tracker.run_round(), 0)
        self.assertEqual(sum(h.calls.values()), 0, "關閉時連綁定來源都不該碰")
        self.assertEqual(FakeClickUp.instances, [])
        self.assertEqual(h.gh.calls, [])

    def test_source_without_targets_is_not_called(self):
        """2026-09-11 對實例抓到的：零個 GitHub 目標時仍打了一次 `gh api user`。"""
        FakeClickUp.pages = {"/user": {"user": {"username": "leon"}}, f"/task/{T}": cu_task(),
                             f"/task/{T}/comment": {"comments": []}}
        h = Harness(self)
        h.tracker.handle_post("enable", {})
        h.tracker.run_round()
        # 通知來源本身是「發現目標」的來源，沒有目標也要打（test_tracking_watch.py 另測）；這裡守的是 `gh api user` 與目標抓取
        self.assertEqual([c for c in h.gh.calls if not c[0].startswith("notifications")], [],
                         "只有 ClickUp 目標時，除了通知來源，gh 一次都不該被叫")

    def test_second_panel_on_same_store_is_read_only(self):
        """2026-09-11：測試用的面板讀到 Leon 真的追蹤目錄，跟 8787 一起輪詢、搶寫同一份檔。"""
        FakeClickUp.pages = {"/user": {"user": {"username": "leon"}}, f"/task/{T}": cu_task(),
                             f"/task/{T}/comment": {"comments": []}}
        h = Harness(self)
        h.tracker.handle_post("enable", {})                       # 第一個面板拿到鎖
        other = tracking.Tracker(h.dir, h.tracker.p, h.tracker.c, sleeper=lambda s: None,
                                 token_dir=h.dir, clock=h.clock)
        self.addCleanup(other.release)
        FakeClickUp.instances.clear()
        other.next_at = 0
        self.assertEqual(other.run_round(), 0)
        self.assertEqual(FakeClickUp.instances, [], "第二個面板不能對外呼叫")
        self.assertFalse(os.path.exists(os.path.join(h.dir, "state.json")), "第二個面板不能寫檔")
        ok, msg = other.handle_post("disable", {})
        self.assertFalse(ok)
        self.assertIn("另一個面板", msg)
        snap = other.snapshot()
        self.assertTrue(snap["passive"] and not snap["enabled"])
        self.assertIn(str(os.getpid()), snap["error"], "要說出是哪個行程在負責")
        h.tracker.release()                                       # 寫者結束（例：8787 重啟）
        self.assertTrue(other.run_round() >= 0 and other.lock.held, "寫者走了，下一個接得起來")

    def test_enable_persists_across_restart(self):
        h = Harness(self)
        self.assertTrue(h.tracker.handle_post("enable", {})[0])
        self.assertTrue(h.make().config["enabled"])
        h.tracker.handle_post("disable", {})
        self.assertFalse(h.make().config["enabled"])


# ── 綁定 ────────────────────────────────────────────────
class BindingTest(unittest.TestCase):
    def board(self):
        return {"sessions": [
            {"session_id": "bbbb2222-x", "cwd": "/r/.claude/worktrees/feat-x", "tickets": []},
            {"session_id": "cccc3333-x", "cwd": "/r", "tickets": ["86zz00023"]},
            {"session_id": "dddd4444-x", "cwd": "/r", "tickets": []},
        ], "items": [
            {"ticket": "86zz00024", "worktrees": ["feat-x"], "issues": ["#12"],
             "prs": [{"number": 7, "state": "OPEN"}, {"number": 6, "state": "MERGED"}]},
            {"ticket": "86zz00023", "worktrees": ["other"], "issues": [], "prs": []},
            {"ticket": "86zz00022", "worktrees": ["r"], "issues": [], "prs": [{"number": 9, "state": "OPEN"}]},
        ]}

    def test_rules(self):
        cats = [{"id": i, "name": i, "group": "working"} for i in ("aaaa1111", "bbbb2222", "cccc3333", "dddd4444")]
        cats.append({"id": "eeee5555", "name": "closed", "group": "closed"})
        intents = {"aaaa1111": {"ticket": f"CU-{T}"}, "eeee5555": {"ticket": "86zzzz999"}}
        by_cat, targets = tracking_bind.compute(cats, self.board(), intents, [], REPO)
        self.assertEqual(by_cat["aaaa1111"]["targets"], [f"cu:{T}"])
        self.assertEqual(sorted(by_cat["bbbb2222"]["targets"]),
                         sorted(["cu:86zz00024", f"gh:{REPO}#12", f"gh:{REPO}#7"]),
                         "worktree 相同 → 追 ticket、issue、OPEN 的 PR；MERGED 的 #6 不追")
        self.assertEqual(by_cat["cccc3333"]["targets"], ["cu:86zz00023"])
        self.assertNotIn("dddd4444", by_cat, "cwd 是 repo 根目錄不算 worktree 綁定（不綁到 #9）")
        self.assertNotIn("eeee5555", by_cat, "已結案的不追")
        self.assertIn("worktree 相同", targets[f"gh:{REPO}#7"]["why"]["bbbb2222"][0])

    def test_agents_cwd_fallback_and_bad_input(self):
        cats = [{"id": "ffff6666", "name": "x", "group": "delivered"}, {"id": "../etc", "group": "working"}]
        agents = [{"id": "ffff6666", "cwd": "/r/.claude/worktrees/feat-x"}]
        by_cat, _ = tracking_bind.compute(cats, self.board(), {"../etc": {"ticket": T}}, agents, REPO)
        self.assertEqual(list(by_cat), ["ffff6666"])
        by_cat, _ = tracking_bind.compute(cats, self.board(), {}, agents, "not a repo")
        self.assertEqual(by_cat["ffff6666"]["targets"], ["cu:86zz00024"], "repo 推不出來就不追 GitHub")

    def test_intent_wins_over_transcript__ed1cf4c4(self):
        """2026-09-11 上線後：ed1cf4c4 的 prompt 順帶提到 CF1036（86zz00016），被綁去那張，
        自己的 86zz00018 反而沒追。有派工單號時，transcript 提到的單號不再用。"""
        board = {"sessions": [
            {"session_id": "ed1cf4c4-x", "cwd": "/r", "tickets": ["86zz00016"]},
            {"session_id": "cc8acff5-x", "cwd": "/r", "tickets": ["86zz00016"]},
            {"session_id": "82a01d10-x", "cwd": "/r", "tickets": ["86zz00016"]},
        ], "items": [{"ticket": "86zz00016", "worktrees": ["cf1036"], "issues": [],
                      "prs": [{"number": 7244, "state": "OPEN"}]}]}
        cats = [{"id": i, "name": i, "group": "working"} for i in ("ed1cf4c4", "cc8acff5", "82a01d10")]
        intents = {"ed1cf4c4": {"ticket": "86zz00018"}, "cc8acff5": {"ticket": "86zz00016"}}
        by_cat, targets = tracking_bind.compute(cats, board, intents, [], REPO)
        self.assertEqual(by_cat["ed1cf4c4"]["targets"], ["cu:86zz00018"], "只追自己的派工單")
        self.assertEqual(sorted(by_cat["cc8acff5"]["targets"]), ["cu:86zz00016", f"gh:{REPO}#7244"],
                         "派工單號的項目，它的 PR 也算派工單號綁的")
        self.assertEqual(targets[f"gh:{REPO}#7244"]["via"]["cc8acff5"], ["intent"])
        self.assertEqual(targets["cu:86zz00016"]["via"]["82a01d10"], ["transcript"],
                         "沒有派工單號的 session，transcript 照舊能用")
        self.assertNotIn("ed1cf4c4", targets["cu:86zz00016"]["cats"])

    def test_worktree_still_binds_with_intent(self):
        cats = [{"id": "bbbb2222", "name": "b", "group": "working"}]
        by_cat, targets = tracking_bind.compute(cats, self.board(), {"bbbb2222": {"ticket": "86zz00021"}}, [], REPO)
        self.assertEqual(sorted(by_cat["bbbb2222"]["targets"]),
                         sorted(["cu:86zz00021", "cu:86zz00024", f"gh:{REPO}#12", f"gh:{REPO}#7"]))
        self.assertEqual(targets["cu:86zz00024"]["via"]["bbbb2222"], ["worktree"])
        self.assertEqual(targets["cu:86zz00021"]["via"]["bbbb2222"], ["intent"])

    def test_started_epoch(self):
        f = tracking_bind.started_epoch
        self.assertEqual(f(1789100000000), 1789100000.0)
        self.assertEqual(f("1789100000000"), 1789100000.0)
        self.assertEqual(f(1789100000), 1789100000.0)
        self.assertAlmostEqual(f("2026-09-11T10:00:00Z"), 1789120800.0)
        for bad in (None, "", 0, True, "yesterday"):
            self.assertIsNone(f(bad), bad)
        cats = [{"id": "ffff6666", "name": "x", "group": "working"}]
        by_cat, _ = tracking_bind.compute(cats, {}, {"ffff6666": {"ticket": T}},
                                          [{"id": "ffff6666", "startedAt": 1789100000000}], REPO)
        self.assertEqual(by_cat["ffff6666"]["started"], 1789100000.0)

    def test_ticket_normalisation(self):
        self.assertEqual(tracking_bind.ticket_of("CU-86zz00003"), "86zz00003")
        for bad in ("", None, "86zz00003; rm -rf", "CU-", "../x"):
            self.assertEqual(tracking_bind.ticket_of(bad), "")


# ── ClickUp：快照＋比對 ─────────────────────────────────
class ClickUpTest(unittest.TestCase):
    def setUp(self):
        FakeClickUp.pages = {
            "/user": {"user": {"id": 1, "username": "leon"}},
            f"/task/{T}": cu_task(),
            f"/task/{T}/comment": {"comments": [cu_comment("c1", "舊的留言", "900", rc=1)]},
            "/comment/c1/reply": {"comments": [cu_comment("r1", "舊回覆", "950")]},
        }
        self.h = Harness(self)
        self.h.tracker.handle_post("enable", {})

    def comments(self, *rows):
        FakeClickUp.pages[f"/task/{T}/comment"] = {"comments": list(rows)}

    def heads(self):
        return [e["head"] for e in self.h.tracker.events]

    def test_baseline_silent_and_unchanged_is_quiet(self):
        self.assertEqual(self.h.round(), 0)
        self.assertEqual(self.h.tracker.events, [], "既有留言不能被當成新動態")
        self.assertEqual(self.h.round(), 0)
        self.assertEqual(self.h.tracker.targets[f"cu:{T}"]["version"], 1, "沒變就不新增版本")

    def test_new_comment_once(self):
        self.h.round()
        self.comments(cu_comment("c2", "新規格", "1100"), cu_comment("c1", "舊的留言", "900", rc=1))
        self.assertEqual(self.h.round(), 1)
        self.assertEqual(self.heads(), ["新留言"])
        self.assertEqual(self.h.tracker.events[0]["link"], f"https://app.clickup.com/t/{T}?comment=c2")
        self.assertEqual(self.h.round(), 0, "同一個事件只提示一次")

    def test_five_operations_invisible_to_date_updated(self):
        """CLICKUP-WATCH.md Q9：這 5 種都不推進 date_updated。假資料的 date_updated 也全程不動。"""
        self.h.round()
        # 1. 串內回覆新增（reply_count 1→2，淺抓就看得到）
        self.comments(cu_comment("c1", "舊的留言", "900", rc=2))
        FakeClickUp.pages["/comment/c1/reply"] = {"comments": [cu_comment("r1", "舊回覆", "950"),
                                                               cu_comment("r2", "差旅單不跳警示", "1200", user="alice")]}
        self.assertEqual(self.h.round(), 1)
        self.assertEqual(self.heads()[0], "串內回覆")
        self.assertEqual(self.h.tracker.events[0]["author"], "alice")
        # 2. 串內回覆刪除（2→1）
        self.comments(cu_comment("c1", "舊的留言", "900", rc=1))
        FakeClickUp.pages["/comment/c1/reply"] = {"comments": [cu_comment("r1", "舊回覆", "950")]}
        self.assertEqual(self.h.round(), 1)
        self.assertEqual(self.heads()[0], "串內回覆被刪除")
        # 3. 留言改寫
        self.comments(cu_comment("c1", "舊的留言（改）", "900", rc=1))
        self.assertEqual(self.h.round(), 1)
        self.assertEqual(self.heads()[0], "留言被改寫")
        # 4. 留言刪除（新留言還在，c1 在視窗內卻不見了）
        self.comments(cu_comment("c3", "x", "1300"))
        self.assertEqual(self.h.round(), 2)
        self.assertEqual(sorted(self.heads()[:2]), ["新留言", "留言被刪除"])
        # 5. 子任務新增
        FakeClickUp.pages[f"/task/{T}"] = cu_task(subtasks=[("s1", "補測試")])
        self.assertEqual(self.h.round(), 1)
        self.assertEqual(self.heads()[0], "子任務新增")

    def test_reply_edit_needs_deep_round(self):
        """淺抓只在 reply_count 變了才抓串——回覆被改寫（數量不變）要等深抓。"""
        self.h.round()                                          # 第一輪＝深抓
        FakeClickUp.pages["/comment/c1/reply"] = {"comments": [cu_comment("r1", "舊回覆（偷改）", "950")]}
        self.assertEqual(self.h.round(advance=600), 0, "淺抓看不到")
        self.assertEqual(self.h.round(advance=tracking.DEEP_EVERY_S), 1, "深抓看得到")
        self.assertEqual(self.heads()[0], "串內回覆被改寫")

    def test_old_comment_outside_window_is_not_deleted(self):
        self.h.round()
        self.comments(*[cu_comment(f"n{i}", "新", str(2000 + i)) for i in range(25)])   # c1 被擠出第一頁
        self.h.round()
        self.assertNotIn("留言被刪除", self.heads(), "擠出第一頁不等於被刪")
        self.assertEqual(self.heads().count("新留言"), 25)

    def test_status_assignee_attachment_description(self):
        self.h.round()
        FakeClickUp.pages[f"/task/{T}"] = cu_task(status="review", assignees=(("1", "leon"), ("9", "max")),
                                                  attachments=[("a1", "spec.pdf")], desc="第一段\n\n第二段\n\n第三段改")
        self.assertEqual(self.h.round(), 4)
        self.assertEqual(set(self.heads()), {"描述被改寫", "指派變更", "狀態變更", "附件新增"})

    def test_flip_flop_counts_each_time(self):
        self.h.round()
        for st in ("review", "in progress", "review"):
            FakeClickUp.pages[f"/task/{T}"] = cu_task(status=st)
            self.assertEqual(self.h.round(), 1, st)
        self.assertEqual(self.heads(), ["狀態變更"] * 3)

    def test_history_is_kept_on_disk_and_bounded(self):
        self.h.round()
        for i in range(12):
            FakeClickUp.pages[f"/task/{T}"] = cu_task(status=f"s{i}")
            self.h.round()
        hist = self.h.tracker.snaps.history(f"cu:{T}")
        self.assertEqual(len(hist), tracking.HISTORY_KEEP)
        self.assertEqual(hist[-1]["v"], 13)
        self.assertEqual(hist[-1]["changes"], ["狀態變更"])
        path = os.path.join(self.h.dir, "snapshots", f"cu_{T}.json")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(len(self.h.tracker.snapshot()["bindings"]["targets"][0]["history"]), 10)

    def test_crash_between_events_and_snapshot_neither_loses_nor_repeats(self):
        """事件已落檔、新版快照沒存上（斷電、磁碟滿）→ 下一輪重比出同一組鍵 → 只提示一次。"""
        self.h.round()
        self.comments(cu_comment("c2", "新規格", "1100"), cu_comment("c1", "舊的留言", "900", rc=1))
        real = self.h.tracker.snaps.append

        def fail_once(tid, version):
            self.h.tracker.snaps.append = real
            raise OSError("No space left on device")
        self.h.tracker.snaps.append = fail_once
        self.assertEqual(self.h.round(), 1)
        self.assertIn("寫不進快照", self.h.tracker.targets[f"cu:{T}"]["error"])
        self.assertEqual(self.h.round(), 0, "重比出同一個版本號＝同一把鍵，不能再提示一次")
        self.assertEqual(self.heads(), ["新留言"])
        self.assertEqual(self.h.tracker.targets[f"cu:{T}"]["version"], 2)

    def test_self_authored_is_auto_read(self):
        self.h.round()
        self.comments(cu_comment("c9", "我自己說的", "1500", user="leon"), cu_comment("c1", "舊的留言", "900", rc=1))
        self.assertEqual(self.h.round(), 0, "自己的留言不算新動態")
        self.assertTrue(self.h.tracker.events[0]["read"])

    def test_shallow_call_count(self):
        # 第一輪先抓指派清單（tracking_bus「追蹤集補洞」：/user＋/team，假 ClickUp 沒有 /team → fail-open，不再往下），
        # 之後 30 分鐘內不重抓；其餘是原本的深抓：/user（認自己）＋ task ＋ comment ＋ 1 個串。
        self.h.round()
        first = [m["path"] for m in FakeClickUp.instances[-1].meter]
        self.assertEqual(first[:2], ["/user", "/team"], "指派清單在最前面、抓不到就停")
        self.assertEqual(len(first[2:]), 4, "第一輪（深抓）：/user + task + comment + 1 個串")
        self.h.round()
        paths = [m["path"] for m in FakeClickUp.instances[-1].meter]
        self.assertEqual(paths, [f"/task/{T}?include_subtasks=true", f"/task/{T}/comment"],
                         "淺抓每張單 2 次呼叫（指派清單 30 分鐘內不重抓）")

    def test_missing_token_is_loud(self):
        h = Harness(self, token="")
        h.tracker.handle_post("enable", {})
        h.tracker.run_round()
        snap = h.tracker.snapshot()
        self.assertFalse(snap["sources"]["clickup"]["configured"])
        self.assertIn("未設定 ClickUp token", snap["sources"]["clickup"]["last_error"]["message"])
        self.assertIn("未設定 ClickUp token", snap["bindings"]["targets"][0]["error"])

    def test_round_cap(self):
        many = {f"a{i:07x}": {"ticket": f"86cap{i:04d}"} for i in range(60)}
        for v in many.values():
            FakeClickUp.pages[f"/task/{v['ticket']}"] = cu_task(v["ticket"])
            FakeClickUp.pages[f"/task/{v['ticket']}/comment"] = {"comments": []}
        h = Harness(self, cats=[{"id": k, "name": k, "group": "working"} for k in many], intents=many)
        h.tracker.handle_post("enable", {})
        h.tracker.run_round()
        self.assertLessEqual(len(FakeClickUp.instances[-1].meter), tracking.CLICKUP_ROUND_CAP + 2)
        self.assertIn("上限", h.tracker.snapshot()["sources"]["clickup"]["last_error"]["message"])


# ── 補綁：新目標建基準線時補列 session 開始後的留言 ───────────
class BackfillTest(unittest.TestCase):
    NEW = "86zz00018"
    START_MS = 1_000_000_000_000          # session 開始（毫秒）

    def setUp(self):
        FakeClickUp.pages = {
            "/user": {"user": {"username": "leon"}},
            f"/task/{T}": cu_task(), f"/task/{T}/comment": {"comments": []},
            f"/task/{self.NEW}": cu_task(self.NEW),
            f"/task/{self.NEW}/comment": {"comments": [
                cu_comment("n2", "開工後 PM 補的規格", str(self.START_MS + 5000), rc=1, user="alice"),
                cu_comment("n1", "開工前的舊留言", str(self.START_MS - 5000)),
            ]},
            "/comment/n2/reply": {"comments": [cu_comment("n2r", "串內補充", str(self.START_MS + 9000), user="pm")]},
        }
        cats = [{"id": "aaaa1111", "name": "舊的", "group": "working"},
                {"id": "ed1cf4c4", "name": "CF1038", "group": "working"}]
        self.h = Harness(self, cats=cats, intents={"aaaa1111": {"ticket": T}})
        self.h.agents = [{"id": "ed1cf4c4", "startedAt": self.START_MS}]
        self.h.tracker.handle_post("enable", {})

    def bind_late(self):
        self.h.intents = {"aaaa1111": {"ticket": T}, "ed1cf4c4": {"ticket": self.NEW}}   # orchestrator 補寫 intent

    def test_late_binding_backfills_since_session_start(self):
        self.h.round()                                        # 追蹤已經在跑（T 有基準線）
        self.bind_late()
        self.assertEqual(self.h.round(), 2)
        evs = self.h.tracker.events
        self.assertEqual(sorted(e["head"] for e in evs), sorted(["新留言", "串內回覆"]))
        self.assertTrue(all(e["backfill"] for e in evs))
        self.assertTrue(all(e["cats"] == ["ed1cf4c4"] for e in evs))
        self.assertNotIn("開工前", " ".join(e["text"] for e in evs), "session 開始前的留言不補列")
        self.assertTrue(all(":v1:" in e["key"] for e in evs))
        hist = self.h.tracker.targets[f"cu:{self.NEW}"]["history"]
        self.assertEqual(hist[-1]["changes"], ["建立基準線（補列 2 則 session 開始後的留言）"])
        self.assertEqual(self.h.round(), 0, "補列過的不再提示")

    def test_first_ever_enable_does_not_backfill(self):
        self.bind_late()
        self.assertEqual(self.h.round(), 0, "第一次開啟追蹤：全部都是新目標，不把幾天份的舊留言灌進來")
        self.assertEqual(self.h.tracker.events, [])

    def test_unknown_session_start_does_not_backfill(self):
        self.h.round()
        self.h.agents = []
        self.bind_late()
        self.assertEqual(self.h.round(), 0)

    def test_cap_and_summary(self):
        FakeClickUp.pages[f"/task/{self.NEW}/comment"] = {"comments": [
            cu_comment(f"m{i}", f"留言 {i}", str(self.START_MS + 1000 * (i + 1))) for i in range(13)]}
        self.h.round()
        self.bind_late()
        self.assertEqual(self.h.round(), 11)
        heads = [e["head"] for e in self.h.tracker.events]
        self.assertEqual(heads.count("新留言"), 10)
        self.assertIn("還有較早的留言沒列出", heads)
        self.assertIn("共 13 則", [e for e in self.h.tracker.events if e["kind"] == "backfill_more"][0]["text"])

    def test_self_backfill_is_listed_but_read(self):
        FakeClickUp.pages[f"/task/{self.NEW}/comment"] = {"comments": [
            cu_comment("s1", "Leon 自己在單上留的言", str(self.START_MS + 1000), user="leon")]}
        self.h.round()
        self.bind_late()
        self.assertEqual(self.h.round(), 0)
        self.assertEqual(len(self.h.tracker.events), 1)
        self.assertTrue(self.h.tracker.events[0]["read"] and self.h.tracker.events[0]["self"])


# ── GitHub：同一套模型 ──────────────────────────────────
class GitHubTest(unittest.TestCase):
    def setUp(self):
        FakeClickUp.pages = {"/user": {"user": {"username": "leon"}}}
        board = {"age_s": 5, "data": {
            "sessions": [{"session_id": "aaaa1111-x", "cwd": "/r/.claude/worktrees/wt", "tickets": []}],
            "items": [{"ticket": None, "worktrees": ["wt"], "issues": [], "prs": [{"number": 7, "state": "OPEN"}]}]}}
        self.h = Harness(self, board=board, intents={})
        gh = self.h.gh
        gh.put("user", {"login": "example-org"})
        self.pr(state="open", comments=1, sha="s1")
        gh.put(f"repos/{REPO}/issues/7/comments?per_page=100&page=1",
               [{"id": 1, "body": "old", "user": {"login": "bob"}}])
        gh.put(f"repos/{REPO}/pulls/7/reviews?per_page=100", [])
        gh.put(f"repos/{REPO}/commits/s1/check-runs?per_page=100",
               {"check_runs": [{"name": "test", "status": "in_progress"}]})
        self.h.tracker.handle_post("enable", {})

    def pr(self, state, comments, sha, merged=None, body="PR 說明"):
        self.h.gh.put(f"repos/{REPO}/pulls/7", {
            "state": state, "merged_at": merged, "draft": False, "comments": comments, "body": body,
            "head": {"sha": sha}, "assignees": [], "title": "PR 7", "mergeable": None})

    def test_etag_steady_state_rebuilds_same_tree(self):
        self.assertEqual(self.h.round(), 0)
        before = len(self.h.gh.calls)
        self.assertEqual(self.h.round(), 0, "全部 304 → 從快取重建出同一棵樹 → 沒有事件")
        steady = [c for c in self.h.gh.calls[before:] if not c[0].startswith("notifications")]
        self.assertEqual(len(steady), 4)
        self.assertTrue(all(sent for _, sent in steady), "每個端點都要帶 If-None-Match")
        self.assertEqual(self.h.tracker.snapshot()["sources"]["github"]["not_modified"], 4)
        self.assertEqual(self.h.tracker.targets[f"gh:{REPO}#7"]["version"], 1)

    def test_review_ci_state_edit(self):
        self.h.round()
        gh = self.h.gh
        gh.put(f"repos/{REPO}/pulls/7/reviews?per_page=100",
               [{"id": 55, "state": "CHANGES_REQUESTED", "body": "請改", "user": {"login": "max"}}])
        gh.put(f"repos/{REPO}/commits/s1/check-runs?per_page=100",
               {"check_runs": [{"name": "test", "status": "completed", "conclusion": "failure"}]})
        gh.put(f"repos/{REPO}/issues/7/comments?per_page=100&page=1",
               [{"id": 1, "body": "old（改）", "user": {"login": "bob"}}])
        self.assertEqual(self.h.round(), 3)
        self.assertEqual(sorted(e["head"] for e in self.h.tracker.events), ["CI 失敗", "留言被改寫", "要求修改"])
        links = {e["head"]: e["link"] for e in self.h.tracker.events}
        self.assertEqual(links["要求修改"], f"https://github.com/{REPO}/pull/7#pullrequestreview-55")
        self.assertEqual(links["CI 失敗"], f"https://github.com/{REPO}/pull/7/checks")
        self.pr(state="closed", comments=1, sha="s1", merged="2026-09-11")
        self.assertEqual(self.h.round(), 1)
        self.assertEqual(self.h.tracker.events[0]["text"], "open → merged")

    def test_lazy_field_does_not_fake_change(self):
        """`mergeable` 這種懶算欄位不在白名單，變了只花一次配額、不生事件。"""
        self.h.round()
        self.h.gh.put(f"repos/{REPO}/pulls/7", {**self.h.gh.pages[f"repos/{REPO}/pulls/7"][1], "mergeable": True})
        self.assertEqual(self.h.round(), 0)

    def test_error_is_reported_with_text(self):
        self.h.round()
        del self.h.gh.pages[f"repos/{REPO}/pulls/7"]
        self.h.round()
        snap = self.h.tracker.snapshot()
        self.assertIn("HTTP 404", snap["sources"]["github"]["last_error"]["message"])
        self.assertTrue(snap["sources"]["github"]["last_ok_at"], "上一次成功的時間要保留")
        self.assertIn("404", snap["bindings"]["targets"][0]["error"])


# ── 頂端紅字的分級（PANEL-NEXT.md §1）─────────────────────
PR7, PR8 = f"repos/{REPO}/pulls/7", f"repos/{REPO}/pulls/8"
RESET = "Get \"https://api.github.com/x\": read tcp 10.0.0.2:5 -> 1.2.3.4:443: read: connection reset by peer"


class ErrorLevelTest(unittest.TestCase):
    """每條都成對：同一個 fixture 改一個條件，一邊上頂端、一邊不上。"""

    def setUp(self):
        FakeClickUp.pages = {"/user": {"user": {"username": "leon"}}}
        board = {"age_s": 5, "data": {
            "sessions": [{"session_id": "aaaa1111-x", "cwd": "/r/.claude/worktrees/wt", "tickets": []}],
            "items": [{"ticket": None, "worktrees": ["wt"], "issues": [],
                       "prs": [{"number": 7, "state": "OPEN"}, {"number": 8, "state": "OPEN"}]}]}}
        self.h = Harness(self, board=board, intents={})
        gh = self.h.gh
        gh.put("user", {"login": "example-org"})
        for n in (7, 8):
            gh.put(f"repos/{REPO}/pulls/{n}", {"state": "open", "comments": 0, "head": {"sha": ""},
                                               "assignees": [], "title": f"PR {n}", "body": ""})
            gh.put(f"repos/{REPO}/pulls/{n}/reviews?per_page=100", [])
        self.h.tracker.handle_post("enable", {})
        self.h.round()                                        # 基準線，全部成功

    # ⚠️ 不能叫 fail：會蓋掉 TestCase.fail，assert 失敗時呼叫到它，整個 class 的斷言就靜靜地全過
    def break_path(self, path, status=0, stderr=RESET, times=None):
        self.h.gh.fails[path] = [status, stderr, times]

    def heal(self):
        self.h.gh.fails.clear()

    def snap(self):
        return self.h.tracker.snapshot()

    def gh_error(self):
        return self.snap()["sources"]["github"]["last_error"]

    def test_transient_once_is_yellow_only_two_rounds_in_a_row_is_red(self):
        self.break_path(PR7)
        self.h.round()
        err = self.gh_error()
        self.assertEqual(self.snap()["alerts"], [], "單次暫時性失敗不上頂端")
        self.assertFalse(err["top"] or err["urgent"] or err["recovered"])
        self.assertIn("connection reset", err["message"], "但來源區塊要有原文")
        self.assertTrue(err["at"], "保留時間戳")
        self.assertEqual(self.h.tracker.targets[f"gh:{REPO}#7"]["fail_streak"], 1)
        self.h.round()                                        # 對照：同一目標連續第 2 輪
        alerts = self.snap()["alerts"]
        self.assertEqual([a["source"] for a in alerts], ["github"], "連續 2 輪就上頂端")
        self.assertEqual(self.h.tracker.targets[f"gh:{REPO}#7"]["fail_streak"], 2)

    def test_success_in_between_resets_the_streak(self):
        self.break_path(PR7)
        self.h.round()
        self.heal()
        self.h.round()
        self.break_path(PR7)
        self.h.round()
        self.assertEqual(self.snap()["alerts"], [], "失敗—成功—失敗不是「連續兩輪」")
        self.assertEqual(self.h.tracker.targets[f"gh:{REPO}#7"]["fail_streak"], 1)

    def test_transient_is_retried_once_in_the_same_round(self):
        self.break_path(PR7, times=1)                               # 第一次失敗、重試成功
        before = len(self.h.gh.calls)
        self.h.round()
        self.assertEqual([p for p, _ in self.h.gh.calls[before:]].count(PR7), 2)
        self.assertEqual(self.h.sleeps, [src.RETRY_GAP_S])
        self.assertIsNone(self.gh_error(), "重試成功就不算失敗")
        self.break_path(PR7, status=404, stderr="gh: Not Found (HTTP 404)")   # 對照：不是暫時性就不重試
        before = len(self.h.gh.calls)
        self.h.round()
        self.assertEqual([p for p, _ in self.h.gh.calls[before:]].count(PR7), 1)
        self.assertEqual(self.h.sleeps, [src.RETRY_GAP_S])

    def test_needs_human_is_red_immediately(self):
        self.break_path(PR7, status=403, stderr="gh: Resource not accessible by integration (HTTP 403)")
        self.h.round()
        err = self.gh_error()
        self.assertTrue(err["urgent"] and err["top"])
        self.assertEqual(len(self.snap()["alerts"]), 1, "403 第一輪就上頂端")
        self.assertEqual(self.h.tracker.targets[f"gh:{REPO}#7"]["error_kind"], src.NEEDS_HUMAN)

    def test_recovered_error_leaves_top_but_stays_in_source_block(self):
        self.break_path(PR7, status=403, stderr="gh: HTTP 403")
        self.h.round()
        self.assertEqual(len(self.snap()["alerts"]), 1)       # 對照：恢復前在頂端
        self.heal()
        self.h.round()
        err = self.gh_error()
        self.assertEqual(self.snap()["alerts"], [], "之後一輪成功 → 不在頂端")
        self.assertTrue(err and err["recovered"] and not err["top"], "不清掉 last_error，只標已恢復")
        self.assertIn("403", err["message"])
        self.assertGreater(self.snap()["sources"]["github"]["last_ok_at"], err["at"])

    def test_every_failed_target_is_kept_not_just_the_last(self):
        self.break_path(PR7, status=403, stderr="gh: HTTP 403")
        self.h.round()
        self.assertEqual(self.gh_error()["count"], 1)         # 對照：一個目標失敗
        self.break_path(PR8, status=403, stderr="gh: HTTP 403")
        self.h.round()
        err = self.gh_error()
        self.assertEqual(err["count"], 2)
        self.assertEqual(sorted(m.split("：")[0] for m in err["messages"]), ["#7", "#8"])
        self.assertEqual(self.snap()["alerts"][0]["count"], 2)

    def test_urgent_message_comes_first(self):
        self.break_path(PR7)                                        # #7 暫時性（排序上在 #8 前面）
        self.break_path(PR8, status=403, stderr="gh: HTTP 403")
        self.h.round()
        self.assertTrue(self.gh_error()["message"].startswith("#8"), "頂端第一則要是該紅的那則")

    def test_old_state_without_urgent_flag_still_shows(self):
        v = {"last_ok_at": 100.0, "last_error": {"at": 200.0, "message": "舊版的錯"}}
        self.assertTrue(tracking.source_view(v)["last_error"]["top"], "舊檔沒有 urgent：寧可紅")
        self.assertFalse(tracking.source_view({**v, "last_ok_at": 300.0})["last_error"]["top"])


class RetryTest(unittest.TestCase):
    def client(self, outcomes, cap=None):
        import contextlib
        import urllib.error
        seq = list(outcomes)
        sleeps = []

        def op(req, timeout):
            kind = seq.pop(0)
            if kind == "reset":
                raise urllib.error.URLError("[Errno 54] Connection reset by peer")
            if kind in (401, 503):
                raise urllib.error.HTTPError(req.full_url, kind, "x", None, None)
            return contextlib.nullcontext(types.SimpleNamespace(read=lambda: b"{}"))
        return src.ClickUpREST("pk_x", opener=op, sleeper=sleeps.append, cap=cap), sleeps

    def test_clickup_transient_retry_counts_against_cap(self):
        c, sleeps = self.client(["reset", "ok"])
        self.assertEqual(c.get("/x"), {})
        self.assertEqual((len(c.meter), sleeps), (2, [2]), "重試也是一次呼叫（計入 CLICKUP_ROUND_CAP）")
        c, sleeps = self.client([503, "ok"])
        self.assertEqual(c.get("/x"), {})
        c, sleeps = self.client(["reset", "ok"], cap=1)       # 對照：到上限不重試
        with self.assertRaises(src.SourceError) as cm:
            c.get("/x")
        self.assertEqual((cm.exception.kind, sleeps), (src.TRANSIENT, []))

    def test_clickup_401_is_needs_human_and_not_retried(self):
        c, sleeps = self.client([401, "ok"])
        with self.assertRaises(src.SourceError) as cm:
            c.get("/x")
        self.assertEqual((cm.exception.kind, len(c.meter), sleeps), (src.NEEDS_HUMAN, 1, []))


# ── 保留策略（PANEL-NEXT.md §2.2 選項 ②）──────────────────
class RetentionTest(unittest.TestCase):
    def setUp(self):
        self.h = Harness(self)
        self.now = self.h.clock.t

    def ev(self, i, read, at=None, read_at=None):
        e = {"key": f"cu:{T}:v{i}:comments/c{i}:comment", "cats": ["aaaa1111"], "read": read,
             "at": self.now if at is None else at}
        if read_at is not None:
            e["read_at"] = read_at
        return e

    def finish(self):
        self.h.tracker._finish_round(self.h.clock.t, 0, "")
        return self.h.tracker.events

    def test_unread_is_not_pushed_out_by_newer_read(self):
        """舊規則「合計 300」下，250 則新的已讀會把 300 則舊未讀擠掉 250 則。"""
        read = [self.ev(i, True, read_at=self.now) for i in range(250)]
        unread = [self.ev(1000 + i, False, at=self.now - 3600) for i in range(300)]
        self.h.tracker.events = read + unread                 # 新的在前
        kept = self.finish()
        self.assertEqual(sum(1 for e in kept if not e["read"]), 300, "未讀全留")
        self.assertEqual(sum(1 for e in kept if e["read"]), tracking.READ_KEEP)
        self.assertEqual(kept[0]["key"], read[0]["key"], "截斷丟的是最舊的已讀")
        self.assertNotIn(read[-1]["key"], {e["key"] for e in kept})
        snap = self.h.tracker.snapshot()
        self.assertEqual((snap["unread"], snap["read_count"], len(snap["events"])), (300, 200, 500),
                         "快照要全送，否則已讀 tab 的數字對不上")

    def test_read_kept_seven_days_from_read_time(self):
        day = 86400
        self.h.tracker.events = [
            self.ev(1, True, at=self.now - 30 * day, read_at=self.now - 6 * day),    # 舊動態、6 天前才讀：留
            self.ev(2, True, at=self.now - 8 * day, read_at=self.now - 8 * day),     # 8 天前讀：丟
            self.ev(3, True, at=self.now - 8 * day),                                 # 沒 read_at，用 at：丟
            self.ev(4, False, at=self.now - 30 * day),                               # 未讀不看時間：留
        ]
        self.assertEqual([e["key"].split(":")[2] for e in self.finish()], ["v1", "v4"])

    def test_unread_cap_is_300(self):
        self.h.tracker.events = [self.ev(i, False) for i in range(310)]
        kept = self.finish()
        self.assertEqual(len(kept), tracking.UNREAD_KEEP)
        self.assertEqual(kept[-1]["key"], self.ev(299, False)["key"])

    def test_read_sets_read_at_and_undo_restores(self):
        t = self.h.tracker
        t.events = [self.ev(1, False), self.ev(2, True, read_at=self.now - 99)]
        self.h.clock.t += 50
        self.assertTrue(t.handle_post("read", {"all": True})[0])
        self.assertTrue(t.events[0]["read"] and t.events[0]["read_at"])
        self.assertEqual(t.events[1]["read_at"], self.now - 99, "已經是已讀的不改 read_at")
        ok, msg = t.handle_post("unread", {"keys": [t.events[0]["key"]]})
        self.assertTrue(ok, msg)
        self.assertFalse(t.events[0]["read"])
        self.assertNotIn("read_at", t.events[0])
        for bad in ({}, {"all": True}, {"cat": "aaaa1111"}, {"keys": ["x; rm"]}):
            self.assertFalse(t.handle_post("unread", bad)[0], bad)


# ── 面板動作 ────────────────────────────────────────────
class ActionTest(unittest.TestCase):
    def test_closed_action_set_and_validation(self):
        t = Harness(self).tracker
        self.assertFalse(t.handle_post("rm", {})[0])
        self.assertFalse(t.handle_post("poll", {})[0], "關閉時不能手動輪詢")
        self.assertFalse(t.handle_post("selfcheck", {})[0], "關閉時不能自檢（會打 API）")
        for bad in (59, 3601, "600", True, None):
            self.assertFalse(t.handle_post("interval", {"interval_s": bad})[0], bad)
        for bad in ({}, {"keys": []}, {"keys": ["x; rm"]}, {"cat": "../x"}, {"all": "yes"},
                    {"keys": ["cu:a"] * 501}):
            self.assertFalse(t.handle_post("read", bad)[0], bad)

    def test_read_state_persists(self):
        h = Harness(self)
        t = h.tracker
        t.events = [{"key": "cu:1:v2:comments/a:comment", "cats": ["aaaa1111"], "read": False},
                    {"key": "cu:1:v2:comments/b:comment", "cats": ["bbbb2222"], "read": False},
                    {"key": "cu:1:v3:comments/c:comment", "cats": ["bbbb2222"], "read": False}]
        self.assertTrue(t.handle_post("read", {"keys": ["cu:1:v2:comments/a:comment"]})[0])
        self.assertEqual(t.snapshot()["unread_by_cat"], {"bbbb2222": 2})
        self.assertTrue(t.handle_post("read", {"cat": "bbbb2222"})[0])
        self.assertEqual(h.make().snapshot()["unread"], 0, "已讀要存檔，重啟後仍是已讀")

    def test_token_set_and_clear(self):
        h = Harness(self, token="")
        t, secret = h.tracker, "pk_12345678_" + "A" * 32
        for bad in ("", "abc", "pk_1_short", "pk_12_" + "A" * 32 + "\n; rm", None):
            ok, msg = t.handle_post("token", {"token": bad})
            self.assertFalse(ok, bad)
        ok, msg = t.handle_post("token", {"token": secret})
        self.assertTrue(ok, msg)
        self.assertNotIn(secret, msg)
        path = os.path.join(h.dir, "clickup-token")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        self.assertEqual(tracking.resolve_token(h.dir)[0], secret)
        self.assertNotIn(secret, json.dumps(t.snapshot(), ensure_ascii=False), "token 不得出現在 API 回應")
        self.assertTrue(t.handle_post("token", {"clear": True})[0])
        self.assertEqual(tracking.resolve_token(h.dir)[0], "")

    def test_selfcheck_detects_unstable_whitelisted_field(self):
        FakeClickUp.pages = {"/user": {"user": {"username": "leon"}}, f"/task/{T}": cu_task(),
                             f"/task/{T}/comment": {"comments": []}}
        h = Harness(self)
        h.tracker.handle_post("enable", {})
        h.tracker.run_round()
        h.tracker._run_selfcheck(dict(h.tracker.bindings["targets"]))
        self.assertTrue(h.tracker.snapshot()["selfcheck"]["results"][0]["stable"])
        # 白名單裡的欄位每次抓都變（例：描述裡嵌了一個每次不同的值）→ 自檢要抓出來並指出路徑
        counter = {"n": 0}
        orig = FakeClickUp.get

        def flaky(self_, path):
            data = orig(self_, path)
            if path.startswith(f"/task/{T}?"):
                counter["n"] += 1
                data["text_content"] = f"產生時間 {counter['n']}"
            return data
        FakeClickUp.get = flaky
        self.addCleanup(lambda: setattr(FakeClickUp, "get", orig))
        h.tracker._run_selfcheck(dict(h.tracker.bindings["targets"]))
        r = h.tracker.snapshot()["selfcheck"]["results"][0]
        self.assertFalse(r["stable"])
        self.assertEqual(r["diffs"], ["task/description"])


# ── 解析與小工具 ────────────────────────────────────────
class ParseTest(unittest.TestCase):
    def test_parse_http_and_link(self):
        st, hd, body = src._parse_http("HTTP/2.0 304 Not Modified\r\nEtag: \"x\"\r\n\r\n")
        self.assertEqual((st, hd["etag"], body), (304, '"x"', ""))
        st, hd, body = src._parse_http('HTTP/2.0 200 OK\nLink: a\n\n{"a": "b\\r\\n\\r\\n"}')
        self.assertEqual((st, json.loads(body)), (200, {"a": "b\r\n\r\n"}))
        link = '<https://api.github.com/x?per_page=100&page=2>; rel="next", ' \
               '<https://api.github.com/x?per_page=100&page=4>; rel="last"'
        self.assertEqual(src.last_page_of(link), 4)
        self.assertEqual(src.last_page_of(""), 1)

    def test_slug_from_url(self):
        for url in ("ssh://git@github.com/example-org/example-repo.git",
                    "git@github.com:example-org/example-repo.git",
                    "https://github.com/example-org/example-repo"):
            self.assertEqual(tracking.slug_from_url(url), "example-org/example-repo", url)
        self.assertEqual(tracking.slug_from_url(""), "")

    def test_clickup_failure_is_metered_and_token_free(self):
        import urllib.error

        def boom(req, timeout):
            raise urllib.error.URLError("Remote end closed connection without response")
        c = src.ClickUpREST("pk_secret_value", opener=boom, sleeper=lambda s: None)
        with self.assertRaises(src.SourceError) as cm:
            c.get(f"/task/{T}")
        self.assertEqual(len(c.meter), 2, "連不上也要算一次呼叫（暫時性錯誤重試 1 次，兩次都算）")
        self.assertNotIn("pk_secret_value", str(cm.exception), "錯誤訊息會上畫面，不得含 token")

    def test_bad_path_rejected(self):
        with self.assertRaises(src.SourceError):
            src.GitHubGh(runner=lambda *a, **k: None).get("-X")


if __name__ == "__main__":
    unittest.main()
