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

    def test_query_newest_returns_the_latest_matches_in_order(self):
        bus.append([ev(f"c{i}", kind="comment") for i in range(5)] + [ev(f"s{i}", kind="status") for i in range(3)],
                   self.db)
        got = bus.query(self.db, kinds=("comment",), limit=2, newest=True)
        self.assertEqual([r["dedup_key"] for r in got], ["c3", "c4"])
        self.assertEqual([r["dedup_key"] for r in bus.query(self.db, kinds=("comment",), limit=2)], ["c0", "c1"])

    def test_named_backups_keep_their_own_history(self):
        bus.append([ev("a")], self.db)
        dest = os.path.join(self.tmp.name, "bk")
        os.makedirs(dest, exist_ok=True)
        for day in ("20260101", "20260102", "20260103"):
            for name in ("event-bus-work", "event-bus-app"):
                open(os.path.join(dest, f"{name}-{day}.sqlite3"), "w").close()
        bus.backup(dest, self.db, keep=2, name="event-bus-work")
        names = sorted(os.listdir(dest))
        self.assertEqual(sum(n.startswith("event-bus-work-") for n in names), 2)
        self.assertEqual(sum(n.startswith("event-bus-app-") for n in names), 3)             # 別的實例的不動
        with self.assertRaises(bus.BusError):
            bus.backup(dest, self.db, name="../x")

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



def tev(task="t-1", kind="task.created", ver=1, payload=None, writer="task.py"):
    return {"source": "task", "entity": f"task:{task}", "stream": f"task:{task}", "kind": kind, "ts": 1000.0 + ver,
            "dedup_key": f"task:{task}:{kind}:{ver}", "payload": payload or {"v": ver}, "writer": writer}


class StreamTest(unittest.TestCase):
    """第 1a 期：schema v1、預期版本 append、備份（DESIGN-worker-task-model §4.3、§5.6）。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "bus.sqlite3")

    def test_migrates_v0_file_in_place(self):
        import sqlite3
        conn = sqlite3.connect(self.db)
        conn.executescript(bus.SCHEMA)                                       # 舊版（v0）的表
        conn.execute("INSERT INTO events (source, entity, kind, ts, dedup_key, ingested_at) VALUES"
                     " ('clickup','clickup:task/x','comment',1,'old',1)")
        conn.commit()
        conn.close()
        rows = bus.query(self.db)
        self.assertEqual((rows[0]["dedup_key"], rows[0]["stream"], rows[0]["payload"]), ("old", None, ""))
        conn = bus.connect(self.db)
        self.assertEqual(conn.execute("PRAGMA user_version").fetchone()[0], bus.SCHEMA_VERSION)
        self.assertEqual(conn.execute("PRAGMA synchronous").fetchone()[0], 2)          # FULL
        conn.close()
        bus.connect(self.db).close()                                          # 重跑遷移無事

    def test_expected_version_append(self):
        seq, how = bus.append_stream(tev(ver=1), 0, self.db)
        self.assertEqual(how, "written")
        self.assertEqual(bus.append_stream(tev(ver=1), 0, self.db), (seq, "duplicate"))   # 重送＝已寫過，不是衝突
        with self.assertRaises(bus.Conflict) as ctx:
            bus.append_stream(tev(kind="task.attempt", ver=1), 0, self.db)    # 別人先寫了 v1
        self.assertEqual(ctx.exception.current, 1)
        bus.append_stream(tev(kind="task.attempt", ver=2), 1, self.db)
        got = bus.read_stream("task:t-1", self.db)
        self.assertEqual([(r["stream_ver"], r["kind"], r["writer"]) for r in got],
                         [(1, "task.created", "task.py"), (2, "task.attempt", "task.py")])
        self.assertEqual(json.loads(got[0]["payload"]), {"v": 1})
        self.assertEqual(bus.stream_version("task:t-1", self.db), 2)
        self.assertEqual(bus.stream_version("task:other", self.db), 0)

    def test_unique_stream_version_enforced_by_db(self):
        import sqlite3
        bus.append_stream(tev(ver=1), 0, self.db)
        conn = bus.connect(self.db)
        with self.assertRaises(sqlite3.IntegrityError):
            with conn:
                conn.execute("INSERT INTO events (source, entity, kind, ts, dedup_key, ingested_at, stream, stream_ver)"
                             " VALUES ('task','task:t-1','x',1,'other-key',1,'task:t-1',1)")
        conn.close()

    def test_stream_validation_and_payload_cap(self):
        for bad in ({**tev(), "stream": "../x"}, {**tev(), "payload": {"x": "a" * (bus.PAYLOAD_MAX + 1)}},
                    {**tev(), "writer": "Bad Writer"}):
            with self.subTest(bad=str(bad)[:60]), self.assertRaises(bus.BusError):
                bus.append_stream(bad, 0, self.db)
        with self.assertRaises(bus.BusError):
            bus.append_stream(tev(), -1, self.db)

    def test_backup_keeps_n_and_checks_integrity(self):
        bus.append_stream(tev(), 0, self.db)
        dest = os.path.join(self.tmp.name, "backups")
        for day in range(5):
            target, _ = bus.backup(dest, self.db, keep=3, now=1_790_000_000 + day * 86400)
        names = sorted(os.listdir(dest))
        self.assertEqual(len(names), 3)
        self.assertEqual(os.path.basename(target), names[-1])
        self.assertEqual(len(bus.read_stream("task:t-1", target)), 1)        # 備份讀得回來


if __name__ == "__main__":
    unittest.main()
