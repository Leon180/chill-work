#!/usr/bin/env python3
"""`/api/state` 效能修正的測試：transcript mtime 索引、state() 單飛。

跑法：python3 -m unittest discover -s tests -p 'test_state_perf.py'
projects 一律是暫存目錄，不碰真的 ~/.claude/projects。
"""
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="panel-state-perf-",
                        dir=os.path.join(os.environ["CLAUDE_JOB_DIR"], "tmp")
                        if os.environ.get("CLAUDE_JOB_DIR") else None)
os.environ.setdefault("PANEL_ORCH_REGISTRY", os.path.join(_TMP, "dispatch-orchestrators"))
os.environ.setdefault("PANEL_NOTES_PATH", os.path.join(_TMP, "notes", "panel-notes.json"))
os.environ.setdefault("PANEL_TRACKING_DIR", os.path.join(_TMP, "tracking"))
os.environ["PANEL_HEADLESS"] = "1"
if not os.environ.get("PANEL_PORT"):
    with socket.socket() as _s:
        _s.bind(("127.0.0.1", 0))
        os.environ["PANEL_PORT"] = str(_s.getsockname()[1])

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import panel           # noqa: E402
import panel_liveness  # noqa: E402

UUID_A = "11111111-1111-1111-1111-111111111111"
UUID_B = "22222222-2222-2222-2222-222222222222"


class TranscriptIndexTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="projects-", dir=_TMP)
        patcher = mock.patch.object(panel_liveness, "PROJECTS_DIR", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self.root, True)
        panel_liveness._mtime_index.update(at=0.0, map={})

    def _write(self, project, uuid, mtime):
        os.makedirs(os.path.join(self.root, project), exist_ok=True)
        path = os.path.join(self.root, project, uuid + ".jsonl")
        with open(path, "w") as handle:
            handle.write("{}\n")
        os.utime(path, (mtime, mtime))

    def test_newest_across_projects_and_none_when_absent(self):
        self._write("p1", UUID_A, 1000)
        self._write("p2", UUID_A, 2000)
        self._write("p1", UUID_B, 500)
        now = time.time()
        self.assertEqual(panel_liveness._transcript_mtime(UUID_A, now), 2000)
        self.assertEqual(panel_liveness._transcript_mtime(UUID_B, now), 500)
        self.assertIsNone(panel_liveness._transcript_mtime("33333333-3333-3333-3333-333333333333", now))

    def test_one_scan_serves_many_lookups(self):
        for i in range(300):          # 超過舊版逐筆快取 256 筆就清空的門檻
            self._write("p", "%08x-1111-1111-1111-111111111111" % i, 1000 + i)
        now = time.time()
        with mock.patch.object(panel_liveness, "_scan_transcripts",
                               wraps=panel_liveness._scan_transcripts) as scan:
            for i in range(300):
                self.assertEqual(
                    panel_liveness._transcript_mtime("%08x-1111-1111-1111-111111111111" % i, now),
                    1000 + i)
            self.assertEqual(scan.call_count, 1)

    def test_rescans_after_ttl(self):
        self._write("p", UUID_A, 1000)
        now = time.time()
        self.assertEqual(panel_liveness._transcript_mtime(UUID_A, now), 1000)
        self._write("p", UUID_A, 3000)
        self.assertEqual(panel_liveness._transcript_mtime(UUID_A, now), 1000)   # TTL 內仍是快取
        self.assertEqual(panel_liveness._transcript_mtime(UUID_A, now + panel_liveness.TTL_S + 1), 3000)

    def test_missing_projects_dir_is_empty_not_error(self):
        with mock.patch.object(panel_liveness, "PROJECTS_DIR", os.path.join(self.root, "nope")):
            self.assertIsNone(panel_liveness._transcript_mtime(UUID_A, time.time()))


class StateSingleFlightTest(unittest.TestCase):
    def setUp(self):
        panel._cache.update(at=0.0, data=None)
        panel._flight["event"] = None

    def test_concurrent_callers_share_one_snap(self):
        calls = []
        gate = threading.Event()

        def slow_snap():
            calls.append(1)
            gate.wait(5)
            return {"cats": [], "n": len(calls)}

        results = []
        with mock.patch.object(panel, "_snap", slow_snap):
            threads = [threading.Thread(target=lambda: results.append(panel.state())) for _ in range(8)]
            for t in threads:
                t.start()
            time.sleep(0.3)
            gate.set()
            for t in threads:
                t.join(10)
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(results), 8)
        self.assertTrue(all(r["n"] == 1 for r in results))

    def test_invalidated_cache_waits_for_fresh(self):
        with mock.patch.object(panel, "_snap", side_effect=[{"v": 1}, {"v": 2}]):
            self.assertEqual(panel.state()["v"], 1)
            panel._cache["at"] = 0           # 寫入動作後的失效
            self.assertEqual(panel.state()["v"], 2)

    def test_stale_served_while_another_computes(self):
        panel._cache.update(at=time.time() - panel.CACHE_TTL - 1, data={"v": "old"})
        gate = threading.Event()
        started = threading.Event()

        def slow_snap():
            started.set()
            gate.wait(5)
            return {"v": "new"}

        with mock.patch.object(panel, "_snap", slow_snap):
            leader = threading.Thread(target=panel.state)
            leader.start()
            self.assertTrue(started.wait(5))
            self.assertEqual(panel.state()["v"], "old")     # 不卡在 leader 後面
            gate.set()
            leader.join(10)
        self.assertEqual(panel.state()["v"], "new")

    def test_failed_snap_releases_flight(self):
        with mock.patch.object(panel, "_snap", side_effect=[RuntimeError("boom"), {"v": 1}]):
            with self.assertRaises(RuntimeError):
                panel.state()
            self.assertIsNone(panel._flight["event"])
            self.assertEqual(panel.state()["v"], 1)


class RiskScanBoundedTest(unittest.TestCase):
    def test_background_scans_never_exceed_worker_limit(self):
        import inbox
        dirs = [tempfile.mkdtemp(prefix="wt-", dir=_TMP) for _ in range(40)]
        lock = threading.Lock()
        state = {"now": 0, "peak": 0, "done": 0}
        finished = threading.Event()

        def fake_at_risk(_path):
            with lock:
                state["now"] += 1
                state["peak"] = max(state["peak"], state["now"])
            time.sleep(0.02)
            with lock:
                state["now"] -= 1
                state["done"] += 1
                if state["done"] == len(dirs):
                    finished.set()
            return (0, 0)

        inbox._risk_cache.clear()
        inbox._risk_pending.clear()
        with mock.patch.object(inbox, "_at_risk", fake_at_risk):
            first = [inbox._at_risk_background(d) for d in dirs]
            self.assertTrue(finished.wait(10))
            second = [inbox._at_risk_background(d) for d in dirs]   # 快取命中，不再掃
        self.assertEqual(first, [None] * len(dirs))                 # 第一次：不等結果，回未知
        self.assertEqual(second, [(0, 0)] * len(dirs))
        self.assertLessEqual(state["peak"], inbox.RISK_WORKERS)
        self.assertEqual(state["done"], len(dirs))


if __name__ == "__main__":
    unittest.main()
