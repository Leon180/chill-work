"""event_bus（本機事件日誌）離線測試：全部在暫存 SQLite（EVENT_BUS_DB），不碰 ~/.claude/event-bus.sqlite3。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

import event_bus as bus

HERE = os.path.dirname(os.path.abspath(__file__))


def ev(key, entity="clickup:task/86abc1234", kind="comment", actor="pm", self_=False, ts=1000.0, url="https://x/1"):
    return {"source": "clickup", "entity": entity, "kind": kind, "actor": actor, "actor_self": self_, "ts": ts,
            "dedup_key": key, "summary": f"留言 {key}", "url": url, "payload_ref": f"tracking:{key}"}


class BusTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "bus.sqlite3")

    def test_append_dedup_is_idempotent(self):
        fresh, bad = bus.append([ev("k1"), ev("k2")], self.db)
        self.assertEqual((len(fresh), bad), (2, []))
        again, _ = bus.append([ev("k1"), ev("k3")], self.db)
        self.assertEqual(len(again), 1)                                   # 重送 k1 不算新
        self.assertEqual([r["dedup_key"] for r in bus.query(self.db)], ["k1", "k2", "k3"])

    def test_invalid_rejected_valid_kept(self):
        fresh, bad = bus.append([ev("ok"), {**ev("bad"), "entity": "no colon"}, {**ev("b2"), "ts": "x"},
                                 {**ev(""), "dedup_key": ""}, "nope"], self.db)
        self.assertEqual(len(fresh), 1)
        self.assertEqual(len(bad), 4)

    def test_non_https_url_dropped_and_summary_clipped(self):
        bus.append([{**ev("k"), "url": "javascript:alert(1)", "summary": "x\n" * 500}], self.db)
        row = bus.query(self.db)[0]
        self.assertEqual(row["url"], "")
        self.assertLessEqual(len(row["summary"]), bus.SUMMARY_MAX)
        self.assertNotIn("\n", row["summary"])

    def test_cursor_read_ack_only_forward(self):
        bus.append([ev(f"k{i}") for i in range(5)], self.db)
        self.assertEqual(len(bus.read("orch", self.db)), 5)
        self.assertEqual(bus.ack("orch", 3, self.db), 3)
        self.assertEqual([r["seq"] for r in bus.read("orch", self.db)], [4, 5])
        self.assertEqual(bus.ack("orch", 1, self.db), 3)                  # 不倒退
        self.assertEqual(bus.cursor("orch", self.db), 3)
        self.assertEqual(bus.cursor("other", self.db), 0)                 # 各自的游標
        with self.assertRaises(bus.BusError):
            bus.cursor("Bad Name!", self.db)

    def test_seq_monotonic_never_reused(self):
        """AUTOINCREMENT：刪掉最後一列（理論上不會做，但防萬一）seq 也不重用——游標不會跳過新事件。"""
        bus.append([ev("a"), ev("b")], self.db)
        conn = bus.connect(self.db)
        with conn:
            conn.execute("DELETE FROM events WHERE seq = 2")
        conn.close()
        fresh, _ = bus.append([ev("c")], self.db)
        self.assertEqual(fresh, [3])

    def test_stats_lag_and_dead_letter(self):
        bus.append([ev(f"k{i}") for i in range(4)], self.db)
        bus.ack("orch", 1, self.db)
        bus.dead_letter("orch", 2, "投不出去", self.db)
        st = bus.stats(self.db)
        self.assertEqual((st["last_seq"], st["lag"], st["dead"], st["by_source"]), (4, {"orch": 3}, 1, {"clickup": 4}))

    def test_query_filters(self):
        bus.append([ev("a", kind="comment"), ev("b", kind="status"), ev("c", entity="clickup:task/zz9999999")], self.db)
        self.assertEqual(len(bus.query(self.db, kinds=("comment",))), 2)
        self.assertEqual(len(bus.query(self.db, entity="clickup:task/zz9999999")), 1)

    def test_cli(self):
        env = dict(os.environ, EVENT_BUS_DB=self.db)
        run = lambda *a: subprocess.run([sys.executable, os.path.join(HERE, "event_bus.py"), *a],  # noqa: E731
                                        capture_output=True, text=True, env=env, timeout=30)
        bus.append([ev("a"), ev("b")], self.db)
        self.assertEqual(len(run("tail").stdout.splitlines()), 2)
        self.assertEqual(run("ack", "orch", "1").stdout.strip(), "1")
        self.assertEqual(json.loads(run("read", "orch").stdout)["dedup_key"], "b")
        self.assertEqual(json.loads(run("stats").stdout)["lag"], {"orch": 1})
        self.assertEqual(run("read", "BAD NAME").returncode, 2)


if __name__ == "__main__":
    unittest.main()
