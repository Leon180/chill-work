"""動態 ↔ 任務關聯：通知／釘選來的 PR 事件掛上單號與綁定的 session；沒有單號不掛；相似單號不誤配；舊事件補掛不改已讀、不重發。

    python3 -m unittest tests/test_tracking_tasks.py -v
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import tracking_tasks as tt      # noqa: E402
from test_tracking import FakeClickUp, Harness, cu_task   # noqa: E402

N7315 = "gh:example-org/example-repo#7315:n1789108350:notification/mention:notification"
V138 = "gh:example-org/example-portal-api#138:v3:comments/9:comment"


def ev(key, title="", cats=(), read=False, **kw):
    return {"key": key, "kind": "comment", "head": "新留言", "title": title, "cats": list(cats), "read": read, "at": 1, **kw}


class ApplyTest(unittest.TestCase):
    CTX = {"known": {"86zz00015"}, "names": {"86zz00015": "[1445] 供應商匯出"}, "cats": {"86zz00015": ["6c69a58f"], "86zz00017": ["aaaa1111"]},
           "heads": {"gh:example-org/example-repo#7301": "feat/LeonLi/CU-86zz00002-prepay"}}

    def test_notification_pr_event_gets_task_and_bound_sessions__7315(self):
        out, n = tt.apply([ev(N7315, "fix(supplier): [CU-86zz00015] 繁中")], self.CTX)
        self.assertEqual(n, 1)
        self.assertEqual(out[0]["task"], {"id": "86zz00015", "url": "https://app.clickup.com/t/86zz00015", "name": "[1445] 供應商匯出"})
        self.assertEqual(out[0]["cats"], ["6c69a58f"])

    def test_any_example_org_repo_and_name_optional__portal_api_138(self):
        out, _ = tt.apply([ev(V138, "feat: [CU-86zz00017] 跨客戶對帳", cats=["aaaa1111", "bbbb2222"])], self.CTX)
        self.assertEqual(out[0]["task"], {"id": "86zz00017", "url": "https://app.clickup.com/t/86zz00017"}, "拿不到名稱只放 id 與連結")
        self.assertEqual(out[0]["cats"], ["aaaa1111", "bbbb2222"], "已有的保留、去重")

    def test_branch_counts(self):
        out, _ = tt.apply([ev("gh:example-org/example-repo#7301:v2:ci:ci", "feat(prepay): 驚嘆號")], self.CTX)
        self.assertEqual(out[0]["task"]["id"], "86zz00002")

    def test_no_ticket_is_left_alone(self):
        e = ev("gh:example-org/example-auth#241:v2:comments/1:comment", "請看 86abcdefg 這個數字")
        out, n = tt.apply([e], self.CTX)
        self.assertEqual((n, out[0]), (0, e), "標題分支都沒有 CU- 也沒有已知單號：不掛、不猜")
        self.assertNotIn("task", out[0])

    def test_bare_id_only_when_known_and_near_misses_rejected(self):
        out, _ = tt.apply([ev(N7315, "chore 86zz00015 補測試")], self.CTX)
        self.assertEqual(out[0]["task"]["id"], "86zz00015", "已知單號裸寫也認")
        for title in ("chore 86zz000150", "x86zz00015 黏字", "[CU-86zz000150]"):
            out, _ = tt.apply([ev(N7315, title)], self.CTX)
            self.assertNotEqual((out[0].get("task") or {}).get("id"), "86zz00015", title)

    def test_clickup_event_uses_key(self):
        out, _ = tt.apply([ev("cu:86zz00015:v4:comments/9:comment", "whatever")], self.CTX)
        self.assertEqual((out[0]["task"]["id"], out[0]["cats"]), ("86zz00015", ["6c69a58f"]))

    def test_multiple_tickets(self):
        out, _ = tt.apply([ev(N7315, "[CU-86zz00017] 與 [CU-86zz00015]")], self.CTX)
        self.assertEqual((out[0]["task"]["id"], out[0]["task_ids"]), ("86zz00017", ["86zz00017", "86zz00015"]))
        self.assertEqual(out[0]["cats"], ["aaaa1111", "6c69a58f"])

    def test_old_event_relink_keeps_read_and_is_idempotent(self):
        old = ev(N7315, "fix [CU-86zz00015]", read=True, read_at=123)
        out, n = tt.apply([old], self.CTX)
        self.assertEqual({k: out[0][k] for k in ("key", "read", "read_at", "at")}, {"key": N7315, "read": True, "read_at": 123, "at": 1})
        again, n2 = tt.apply(out, self.CTX)
        self.assertEqual((n, n2, len(again)), (1, 0, 1), "第二輪沒有變更")


class TrackerLinkTest(unittest.TestCase):
    """真的跑一輪：釘選的 PR（標題帶 CU-）出動態 → 掛上單號與綁定那張單的貓；預先放的舊事件補掛但不改已讀、不重發。"""
    T = "86abc1234"

    def setUp(self):
        FakeClickUp.pages = {f"/task/{self.T}": cu_task(), f"/task/{self.T}/comment": {"comments": []}}
        self.h = Harness(self, intents={"aaaa1111": {"ticket": f"CU-{self.T}"}})
        self.t = self.h.tracker
        self.t.config["github_orgs"] = ["Acme"]
        self.t.handle_post("enable", {})
        self.h.gh.put("user", {"login": "example-org"})
        self.pr("open")
        ok, _ = self.t.pins.add("https://github.com/Acme/lib/pull/5", ("Acme",), 1)
        self.assertTrue(ok)

    def pr(self, state):
        self.h.gh.put("repos/Acme/lib/pulls/5", {"state": state, "comments": 0, "head": {"sha": "", "ref": "fix/x"}, "assignees": [],
                                                  "title": f"fix: [CU-{self.T}] 別的 repo", "body": ""})
        self.h.gh.put("repos/Acme/lib/pulls/5/reviews?per_page=100", [])

    def test_round_links_new_and_old_events(self):
        self.h.round()                                         # 基準線
        old_key = "gh:Acme/lib#5:v0:comments/1:comment"
        now = self.h.clock.t                                   # 已讀保留 7 天從 read_at 算：放舊的時間會被保留策略丟掉
        self.t.events.append({"key": old_key, "kind": "comment", "head": "舊留言", "title": f"fix: [CU-{self.T}]", "cats": [],
                              "read": True, "read_at": now, "at": now})
        seen_before = list(self.t.seen)
        self.pr("closed")
        fresh = self.h.round()
        self.assertEqual(fresh, 1, "舊事件補掛不算新提示")
        new = next(e for e in self.t.events if e["key"].startswith("gh:Acme/lib#5:v2"))
        self.assertEqual(new["task"], {"id": self.T, "url": f"https://app.clickup.com/t/{self.T}", "name": f"task {self.T}"})
        self.assertEqual(new["cats"], ["aaaa1111"], "綁定這張單的貓補進 cats，🐾 按鈕才連得到")
        old = [e for e in self.t.events if e["key"] == old_key]
        self.assertEqual(len(old), 1, "不重發")
        self.assertEqual((old[0]["read"], old[0]["read_at"], old[0]["task"]["id"], old[0]["cats"]), (True, now, self.T, ["aaaa1111"]))
        self.assertNotIn(old_key, self.t.seen[len(seen_before):])
        self.assertEqual(self.t.snapshot()["unread_by_cat"].get("aaaa1111"), 1, "只有新的那則算未讀")


if __name__ == "__main__":
    unittest.main()
