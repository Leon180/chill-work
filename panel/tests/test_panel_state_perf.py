#!/usr/bin/env python3
"""/api/state 逾時的修法：(1) 非本實例的 session 不掃 git status；(2) 快取未命中時 single-flight。

跑法：python3 -m unittest discover -s tests -p 'test_panel_state_perf.py'

症狀（2026-10-23）：app 實例的 /api/state 60 秒沒回，面板卻對 56 個別實例的 worktree 跑 git status。
原因：_settled / collect / stopped 在實例過濾（split_groups）之前就對全機每個 session 讀 risk；
state() 快取未命中時多個並行請求各自跑 _snap()。

⚠️ 刻意不在模組層 import panel，理由見 test_panel_csp.py 檔頭。
"""
import os
import sys
import threading
import time
import unittest
from unittest import mock

os.environ.setdefault("PANEL_HEADLESS", "1")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

MINE, OTHER, UNKNOWN = "aaaa1111", "bbbb2222", "cccc3333"
OWNERS = {MINE: "app", OTHER: "work"}          # UNKNOWN 歸不到
WORKTREES = {MINE: "/wt/mine", OTHER: "/wt/other", UNKNOWN: "/wt/unknown"}


def get_panel():
    import panel
    return panel


def fake_split_rows(rows, key="id"):
    mine = [r for r in rows if OWNERS.get(str(r.get(key))[:8]) == "app"]
    unknown = [r for r in rows if OWNERS.get(str(r.get(key))[:8]) is None]
    return mine, unknown, ""


def agent(jid, state="done"):
    return {"id": jid, "name": jid, "state": state}


class ForeignRiskSkipTest(unittest.TestCase):
    def setUp(self):
        self.panel = get_panel()
        self.reads = []
        self.agents = [agent(MINE), agent(OTHER), agent(UNKNOWN)]
        for patcher in (
            mock.patch.object(self.panel.panel_instance, "split_rows", side_effect=fake_split_rows),
            mock.patch.object(self.panel.inbox, "_job",
                              side_effect=lambda jid: {"worktreePath": WORKTREES[jid], "updatedAt": None}),
            mock.patch.object(self.panel, "_says", return_value=[]),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def counting_reader(self, worktree):
        self.reads.append(worktree)
        return (0, 0)

    def test_settled_reads_risk_only_for_own_instance(self):
        reader = self.panel._own_risk_reader(self.agents, self.counting_reader)
        closed = {OTHER: {"at": "t", "reason": "r"}, MINE: {"at": "t", "reason": "r"}}
        self.panel._settled(closed, self.agents, reader)
        self.assertEqual(self.reads, ["/wt/mine"])

    def test_settled_counts_unchanged_by_skip(self):
        closed = {OTHER: {"at": "t", "reason": "r"}, "dead0000": {"at": "t", "reason": "r"}}
        plain = self.panel._settled(closed, self.agents, self.counting_reader)
        reader = self.panel._own_risk_reader(self.agents, self.counting_reader)
        skipped = self.panel._settled(closed, self.agents, reader)
        shape = lambda res: ([r["id"] for r in res[0]], [r["id"] for r in res[1]],
                             [h["id"] for h in res[2]], res[3])
        self.assertEqual(shape(plain), shape(skipped))

    def test_foreign_row_gets_unknown_risk_not_zero(self):
        reader = self.panel._own_risk_reader(self.agents, self.counting_reader)
        self.assertIsNone(reader("/wt/other"))
        self.assertIsNone(reader("/wt/unknown"))
        self.assertEqual(reader("/wt/mine"), (0, 0))

    def test_shared_worktree_with_own_session_is_still_read(self):
        shared = {MINE: "/wt/shared", OTHER: "/wt/shared", UNKNOWN: "/wt/unknown"}
        with mock.patch.object(self.panel.inbox, "_job",
                               side_effect=lambda jid: {"worktreePath": shared[jid]}):
            reader = self.panel._own_risk_reader(self.agents, self.counting_reader)
        self.assertEqual(reader("/wt/shared"), (0, 0))

    def test_no_instance_filtering_reads_everything(self):
        with mock.patch.object(self.panel.panel_instance, "split_rows",
                               side_effect=lambda rows, key="id": (list(rows), [], "")):
            reader = self.panel._own_risk_reader(self.agents, self.counting_reader)
        for path in WORKTREES.values():
            self.assertEqual(reader(path), (0, 0))


class SingleFlightTest(unittest.TestCase):
    def setUp(self):
        self.panel = get_panel()
        with self.panel._lock:
            self.panel._cache.update(at=0.0, data=None)
        self.addCleanup(lambda: self.panel._cache.update(at=0.0, data=None))

    def test_concurrent_state_runs_snap_once(self):
        calls, gate = [], threading.Event()

        def slow_snap():
            calls.append(1)
            gate.wait(2)
            return {"cats": []}

        results = []
        with mock.patch.object(self.panel, "_snap", side_effect=slow_snap):
            threads = [threading.Thread(target=lambda: results.append(self.panel.state())) for _ in range(6)]
            for t in threads:
                t.start()
            time.sleep(0.2)
            gate.set()
            for t in threads:
                t.join(5)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(results), 6)
        self.assertTrue(all(r == {"cats": []} for r in results))

    def test_cache_invalidation_still_recomputes(self):
        with mock.patch.object(self.panel, "_snap", side_effect=[{"n": 1}, {"n": 2}]):
            self.assertEqual(self.panel.state(), {"n": 1})
            self.panel._cache["at"] = 0
            self.assertEqual(self.panel.state(), {"n": 2})

    def test_snap_failure_propagates_and_releases_flight(self):
        with mock.patch.object(self.panel, "_snap", side_effect=[RuntimeError("boom"), {"n": 3}]):
            with self.assertRaises(RuntimeError):
                self.panel.state()
            self.assertEqual(self.panel.state(), {"n": 3})


if __name__ == "__main__":
    unittest.main()
