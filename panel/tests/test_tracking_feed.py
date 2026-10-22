"""變更 feed（tracking_feed.py；docs/DESIGN-clickup-feed.md）。沒有網路：ClickUp 換成假的、匯流是暫存 SQLite。

    python3 -m unittest tests/test_tracking_feed.py -v
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, os.path.join(HERE, "..", "evals"))
import tracking_bus as tbus  # noqa: E402
import tracking_feed as tf  # noqa: E402

DAY_MS = 86400_000
NOW = 1_792_000_000_000


def task(tid, name, status="open", stype="open", updated=NOW):
    return {"id": tid, "name": name, "status": {"status": status, "type": stype}, "date_updated": str(updated),
            "date_created": str(NOW - DAY_MS), "url": f"https://app.clickup.com/t/{tid}"}


class FakeCU:
    def __init__(self, tasks):
        self.tasks, self.paths = tasks, []

    def get(self, path):
        self.paths.append(path)
        return {"tasks": self.tasks}


class ListTest(unittest.TestCase):
    def test_settings_default_off_and_env(self):
        self.assertFalse(tf.settings({})["enabled"])
        self.assertEqual(tf.settings({})["lists"], [tf.CS_LIST])
        with mock.patch.dict(os.environ, {"PANEL_TRACKING_FEED": "1"}):
            self.assertTrue(tf.settings({})["enabled"])
        self.assertEqual(tf.settings({"feed": {"lists": ["123", "../x"]}})["lists"], ["123"])   # 只收數字 id

    def test_fetch_uses_include_closed_and_parses(self):
        cu = FakeCU([task("a1b2c3d", "退款")])
        snap = tf.fetch_list(cu, "900902239198")
        self.assertIn("include_closed=true", cu.paths[0])
        self.assertEqual(snap["a1b2c3d"]["status"], "open")
        self.assertEqual(snap["a1b2c3d"]["updated"], NOW)

    def test_diff_baseline_new_status(self):
        old = tf.fetch_list(FakeCU([task("a1", "A"), task("b2", "B")]), "L")
        self.assertEqual(tf.diff_list(None, old, "L"), [])                                # 第一次只建基準線
        new = tf.fetch_list(FakeCU([task("a1", "A", "doing", "custom", NOW + 1), task("b2", "B"), task("c3", "C")]), "L")
        evs = {(e["key"].split(":")[1], e["kind"]) for e in tf.diff_list(old, new, "L")}
        self.assertEqual(evs, {("a1", "status"), ("c3", "new_task")})
        self.assertEqual(tf.diff_list(new, new, "L"), [])

    def test_watch_only_open_recent_capped(self):
        snap = {"o1": {"name": "o1", "status_type": "open", "updated": NOW},
                "o2": {"name": "o2", "status_type": "custom", "updated": NOW - DAY_MS},
                "old": {"name": "old", "status_type": "open", "updated": NOW - 30 * DAY_MS},
                "done": {"name": "done", "status_type": "done", "updated": NOW}}
        self.assertEqual(list(tf.watch_tickets([snap], NOW, 14, 10)), ["o1", "o2"])
        self.assertEqual(list(tf.watch_tickets([snap], NOW, 14, 1)), ["o1"])


def row(seq, ticket, kind, summary, actor="pm", self_=False, source="clickup"):
    return {"seq": seq, "source": source, "entity": f"clickup:task/{ticket}", "kind": kind, "summary": summary,
            "actor": actor, "actor_self": self_, "url": f"https://app.clickup.com/t/{ticket}"}


class ComposeTest(unittest.TestCase):
    def test_collect_filters_and_merges(self):
        rows = [row(1, "a1", "status", "狀態變更：open → doing", actor=""),
                row(2, "a1", "status", "狀態變更：open → doing", actor=""),                    # list 與深抓同一次 → 一則
                row(3, "a1", "comment", "新留言：請改", actor="pm"),
                row(4, "b2", "comment", "新留言：我看看", self_=True, actor="leon"),             # 自己的不報
                row(5, "b2", "comment", "新留言：摘要", actor="Claude Bot"),                     # bot 不報
                row(6, "c3", "description", "描述被改寫：x"),                                    # 不在 feed 種類
                row(7, "x9", "comment", "新留言", source="github")]
        g = tf.collect(rows, ignore=("claude bot",))
        self.assertEqual(set(g), {"a1"})
        self.assertEqual(g["a1"]["kinds"]["status"], ["狀態變更：open → doing"])
        summary, tldr, body = tf.compose(g, {"a1": "退款失敗"})
        self.assertEqual(tldr, ["CU-a1 退款失敗：狀態 open → doing；新留言 1 則（pm）"])
        self.assertIn("## TL;DR", body)
        self.assertIn("要不要派工請先問 Leon", body)
        self.assertTrue(summary.startswith("ClickUp 異動 1 張單"))


class RoundTest(unittest.TestCase):
    def setUp(self):
        self.db = os.path.join(tempfile.mkdtemp(prefix="feed-bus-"), "bus.sqlite3")
        self.sent = []

    def deliver(self, summary, tldr, body):
        self.sent.append(tldr)
        return True, "ok"

    def publish(self, *rows):
        tbus.bus.append([{"source": "clickup", "entity": f"clickup:task/{t}", "kind": k, "actor": a,
                          "actor_self": False, "ts": 1.0, "dedup_key": key, "summary": s, "url": ""}
                         for t, k, a, s, key in rows], path=self.db)

    def test_first_enable_skips_history_but_not_next_events(self):
        self.publish(("old0001", "comment", "pm", "新留言：舊的", "k0"))
        self.assertEqual(tf.feed_round(tbus.bus, self.deliver, {}, self.db, initialized=False), (0, ""))
        self.assertEqual(self.sent, [])                                                    # 歷史不灌
        self.publish(("new0001", "new_task", "", "新單：x", "k1"))
        self.assertEqual(tf.feed_round(tbus.bus, self.deliver, {}, self.db), (1, ""))
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(tf.feed_round(tbus.bus, self.deliver, {}, self.db), (0, ""))    # 不重送
        self.publish(("new0001", "new_task", "", "新單：x", "k1"))                          # 同一個 dedup_key 再寫一次
        self.assertEqual(tf.feed_round(tbus.bus, self.deliver, {}, self.db), (0, ""))

    def test_empty_bus_at_enable_does_not_swallow_first_event(self):
        """eval R2 抓到的 bug：啟用時匯流是空的 → 游標仍是 0 → 舊寫法會把下一輪的新事件當歷史吞掉。"""
        tf.feed_round(tbus.bus, self.deliver, {}, self.db, initialized=False)
        self.publish(("d4", "new_task", "", "新單：登入卡住", "k2"))
        self.assertEqual(tf.feed_round(tbus.bus, self.deliver, {}, self.db, initialized=True), (1, ""))

    def test_failed_delivery_keeps_cursor(self):
        tf.feed_round(tbus.bus, self.deliver, {}, self.db, initialized=False)
        self.publish(("e5", "new_task", "", "新單：匯款", "k3"))
        n, err = tf.feed_round(tbus.bus, lambda *a: (False, "inbox 壞了"), {}, self.db)
        self.assertEqual(n, 0)
        self.assertIn("游標不前進", err)
        self.assertEqual(tf.feed_round(tbus.bus, self.deliver, {}, self.db), (1, ""))      # 下一輪補送


class EvalTest(unittest.TestCase):
    def test_eval_scores_perfect(self):
        import feed_eval
        result = feed_eval.run(verbose=False)
        self.assertEqual((result["recall"], result["precision"]), (1.0, 1.0), result["rounds"])
        self.assertLessEqual(result["max_mails_per_round"], 1)
        self.assertTrue(result["ok"])


if __name__ == "__main__":
    unittest.main()
