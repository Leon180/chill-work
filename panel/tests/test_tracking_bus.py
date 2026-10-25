"""追蹤 → 事件匯流（tracking_bus.py）：轉接、追蹤集補洞（指派給你／未回覆決策）、「別人留言等你回」投影、orchestrator 通知。

**不打任何網路**：ClickUp 用 tests/test_tracking.py 的 FakeClickUp；匯流在暫存 SQLite。
重現 2026-10-14 的 86eyuzf78：綁定的 session 結案後，單還在進行、PM 又留言，面板沒抓到。

    python3 -m unittest tests/test_tracking_bus.py -v
"""
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import open_items as oi             # noqa: E402
import tracking_bus as tb           # noqa: E402
from test_tracking import T, FakeClickUp, Harness, cu_comment, cu_task   # noqa: E402

LEON = "leon"


def row(seq, kind="comment", actor="pm", self_=False, source="clickup", entity=f"clickup:task/{T}"):
    return {"seq": seq, "source": source, "entity": entity, "kind": kind, "actor": actor, "actor_self": self_,
            "ts": 1000.0 + seq, "summary": f"留言 {seq}", "url": f"https://app.clickup.com/t/{T}"}


class AdapterTest(unittest.TestCase):
    def test_entity_of(self):
        self.assertEqual(tb.entity_of(f"cu:{T}:v3:comments/9:comment"), ("clickup", f"clickup:task/{T}"))
        self.assertEqual(tb.entity_of("gh:org/repo#12:v1:ci:ci"), ("github", "github:org/repo#12"))
        self.assertEqual(tb.entity_of("weird:key"), (None, None))

    def test_to_bus_maps_fields(self):
        e = {"key": f"cu:{T}:v2:comments/c9:comment", "kind": "comment", "head": "新留言（PM）", "text": "請看\n第 4 點",
             "author": "PM", "self": False, "link": f"https://app.clickup.com/t/{T}"}
        out = tb.to_bus(e, 123.0)
        self.assertEqual((out["entity"], out["kind"], out["actor"], out["dedup_key"], out["ts"]),
                         (f"clickup:task/{T}", "comment", "PM", e["key"], 123.0))
        self.assertEqual(out["summary"], "新留言（PM）：請看 第 4 點")

    def test_publish_fail_open(self):
        n, err = tb.publish([{"key": f"cu:{T}:v1:x:comment", "kind": "comment"}], 1.0, path="/dev/null/nope.sqlite3")
        self.assertEqual(n, 0)
        self.assertIn("寫不進去", err)


class OriginsTest(unittest.TestCase):
    def test_decision_tickets_open_and_clickup_only(self):
        ds = [{"id": "a" * 12, "status": "open", "ref": "CU-86eyuzf78"}, {"id": "b" * 12, "status": "open", "ref": "#8152"},
              {"id": "c" * 12, "status": "answered", "ref": "86zz00016"}, {"id": "d" * 12, "status": "open", "ref": "86eyy8hkn"}]
        self.assertEqual(tb.decision_tickets(ds), {"86eyuzf78": "a" * 12, "86eyy8hkn": "d" * 12})

    def test_fetch_assigned(self):
        class Cu:
            def get(self, path):
                return {"/user": {"user": {"id": 5}}, "/team": {"teams": [{"id": "9"}]},
                        "/team/9/task?assignees%5B%5D=5&subtasks=true&page=0": {"tasks": [{"id": "86x1", "name": "A"}]}}[path]
        self.assertEqual(tb.fetch_assigned(Cu()), ({"86x1": "A"}, ""))

        class Broken:
            def get(self, path):
                raise OSError("down")
        tickets, err = tb.fetch_assigned(Broken())
        self.assertIsNone(tickets)                                       # 抓不到＝None，不是空的（分得開）
        self.assertIn("down", err)


class ProjectionTest(unittest.TestCase):
    def test_external_comment_waits_until_you_reply(self):
        rows = [row(1), row(2, actor="Linus")]
        self.assertEqual([(p["actor"], p["count"]) for p in tb.pending_replies(rows)], [("Linus", 2)])
        rows.append(row(3, kind="reply", actor=LEON, self_=True))
        self.assertEqual(tb.pending_replies(rows), [])                    # 你回了 → 消失
        rows.append(row(4, actor="Rachel"))
        self.assertEqual(tb.pending_replies(rows)[0]["count"], 1)         # 之後別人又留 → 再出現，只算新的

    def test_panel_ack_clears(self):
        rows = [row(1), row(2, kind="ack", actor=LEON, self_=True, source="panel")]
        self.assertEqual(tb.pending_replies(rows), [])

    def test_bots_status_and_github_ignored(self):
        rows = [row(1, actor="Claude Bot"), row(2, kind="status"), row(3, source="github", entity="github:o/r#1")]
        self.assertEqual(tb.pending_replies(rows), [])
        self.assertEqual(len(tb.pending_replies([row(4, actor="Linus")])), 1)     # 對照

    def test_read_does_not_create_db(self):
        path = os.path.join(tempfile.mkdtemp(prefix="bus-"), "none.sqlite3")
        self.assertEqual(tb.replies_view(path), ([], ""))
        self.assertFalse(os.path.exists(path))                            # /api/open-items 讀不會建出 live 檔

    def test_open_items_row(self):
        pend = tb.pending_replies([row(1, actor="Linus")])
        view = oi.build(2000.0, replies=pend)
        item = view["items"][0]
        self.assertEqual((item["kind"], item["owner"], item["ref"], item["next"]), ("reply", "you", f"CU-{T}", "回覆 Linus"))
        self.assertEqual(item["action"]["entity"], f"clickup:task/{T}")


class NotifyTest(unittest.TestCase):
    def setUp(self):
        self.db = os.path.join(tempfile.mkdtemp(prefix="bus-"), "b.sqlite3")
        self.sent = []

    def put(self, *rows):
        tb.bus.append([{**r, "dedup_key": f"k{r['seq']}"} for r in rows], self.db)

    def deliver(self, text):
        self.sent.append(text)
        return True, "ok"

    def test_first_enable_does_not_flood_history(self):
        self.put(row(1, actor="Linus"))
        self.assertEqual(tb.notify_round(self.deliver, self.db), (0, ""))
        self.assertEqual(self.sent, [])
        self.put(row(2, actor="Linus"), row(3, actor="Rachel"), row(4, actor=LEON, self_=True))
        n, err = tb.notify_round(self.deliver, self.db)
        self.assertEqual((n, err), (1, ""))                               # 同一張單合成一行
        self.assertRegex(self.sent[0], r"^\[事件 3\] CU-86abc1234：Linus、Rachel 留言 2 則")
        self.assertNotIn("\n", self.sent[0])
        self.assertEqual(tb.notify_round(self.deliver, self.db), (0, ""))  # 游標前進了，不重送

    def test_delivery_failure_keeps_cursor(self):
        self.put(row(1))
        tb.notify_round(self.deliver, self.db)
        self.put(row(2, actor="Linus"))
        n, err = tb.notify_round(lambda text: (False, "查無此 job"), self.db)
        self.assertEqual(n, 0)
        self.assertIn("游標不前進", err)
        self.assertEqual(tb.notify_round(self.deliver, self.db)[0], 1)   # 下一輪重送成功

    def test_many_tickets_capped(self):
        self.put(row(1))
        tb.notify_round(self.deliver, self.db)
        self.put(*[row(10 + i, entity=f"clickup:task/86t{i:06d}") for i in range(8)])
        tb.notify_round(self.deliver, self.db)
        self.assertEqual(len(self.sent), tb.NOTIFY_MAX_LINES)
        self.assertIn("另有 4 張單", self.sent[-1])


class TrackerRoundTest(unittest.TestCase):
    """端到端（假 ClickUp）：重現 86eyuzf78——沒有任何 session 綁定，但單指派給你 → 照樣追、新留言進匯流、出現在「等你回」。"""

    def setUp(self):
        FakeClickUp.pages = {
            "/user": {"user": {"id": 1, "username": LEON}},
            "/team": {"teams": [{"id": "9"}]},
            "/team/9/task?assignees%5B%5D=1&subtasks=true&page=0": {"tasks": [{"id": T, "name": "差旅"}]},
            f"/task/{T}": cu_task(),
            f"/task/{T}/comment": {"comments": [cu_comment("c1", "舊留言", "900")]},
        }
        self.h = Harness(self, cats=[], intents={})                       # 沒有綁定：舊版完全不會追這張單
        self.h.tracker.bus_path = os.path.join(self.h.dir, "bus.sqlite3")
        self.h.tracker.handle_post("enable", {})

    def test_assigned_ticket_tracked_and_reply_projected(self):
        self.h.round()                                                    # 基準線：舊留言不算新
        self.assertIn(f"cu:{T}", self.h.tracker.targets)
        self.assertEqual(tb.replies_view(self.h.tracker.bus_path), ([], ""))
        FakeClickUp.pages[f"/task/{T}/comment"] = {"comments": [cu_comment("c1", "舊留言", "900"),
                                                                cu_comment("c2", "第 4 點要確認", "990", user="Linus Yu")]}
        self.h.round(advance=2000)
        pend, err = tb.replies_view(self.h.tracker.bus_path)
        self.assertEqual(err, "")
        self.assertEqual([(p["entity"], p["actor"]) for p in pend], [(f"clickup:task/{T}", "Linus Yu")])
        self.assertGreaterEqual(self.h.tracker.sources["bus"]["written"], 1)
        ok, _ = tb.ack(pend[0]["entity"], pend[0]["seq"], path=self.h.tracker.bus_path)
        self.assertTrue(ok)
        self.assertEqual(tb.replies_view(self.h.tracker.bus_path)[0], [])  # 面板「已處理」

    def test_reply_survives_many_later_events_of_other_kinds(self):
        """PLAN-P1 PR-4：以前看「最後 20000 個 seq」，task／成本事件一多，回覆就被擠出視窗、從面板消失。"""
        self.h.round()
        FakeClickUp.pages[f"/task/{T}/comment"] = {"comments": [cu_comment("c1", "舊留言", "900"),
                                                                cu_comment("c2", "要確認", "990", user="Linus Yu")]}
        self.h.round(advance=2000)
        filler = [{"source": "attempt", "entity": f"attempt:s-{i:08x}.1", "kind": "attempt.stopped", "ts": 1.0,
                   "dedup_key": f"filler-{i}", "summary": "x", "payload": {}} for i in range(20001)]
        tb.bus.append(filler, self.h.tracker.bus_path)
        pend, err = tb.replies_view(self.h.tracker.bus_path)
        self.assertEqual((err, [p["actor"] for p in pend]), ("", ["Linus Yu"]))

    def test_without_bus_path_nothing_written(self):
        """單元測試直接建 Tracker（bus_path=None）時不寫任何日誌——不會誤寫 live 的 ~/.claude/event-bus.sqlite3。"""
        self.h.tracker.bus_path = None
        self.h.round()
        self.assertNotIn("bus", self.h.tracker.sources)

    def test_notify_env_override_only_this_process(self):
        from unittest import mock
        self.assertFalse(self.h.tracker.notify_enabled())
        with mock.patch.dict(os.environ, {"PANEL_TRACKING_NOTIFY": "1"}):
            self.assertTrue(self.h.tracker.notify_enabled())
            self.assertNotIn("notify_orchestrator", self.h.tracker.config)     # 共用 config 沒被改
        with mock.patch.dict(os.environ, {"PANEL_TRACKING_NOTIFY": "0"}):
            self.assertFalse(self.h.tracker.notify_enabled())

    def test_notify_off_by_default(self):
        sent = []
        self.h.tracker.p["notify"] = lambda text: (sent.append(text) or (True, "ok"))
        self.h.round()
        FakeClickUp.pages[f"/task/{T}/comment"] = {"comments": [cu_comment("c2", "新", "990", user="Linus Yu")]}
        self.h.round(advance=2000)
        self.assertEqual(sent, [])                                        # 預設關：tracking 硬規則 ② 照舊
        self.h.tracker.config["notify_orchestrator"] = True
        self.h.round(advance=2000)                                        # 第一次啟用：只放游標
        FakeClickUp.pages[f"/task/{T}/comment"] = {"comments": [cu_comment("c2", "新", "990", user="Linus Yu"),
                                                                cu_comment("c3", "再補", "995", user="Linus Yu")]}
        self.h.round(advance=2000)
        self.assertEqual(len(sent), 1)
        self.assertIn("Linus Yu", sent[0])


if __name__ == "__main__":
    unittest.main()
