#!/usr/bin/env python3
"""events.py + metrics.py 的測試。

跑法：python3 -m unittest test_eval  （在 eval/ 目錄下）
隔離：事件檔一律用暫存路徑，不碰真的 state/dispatch_events.jsonl。
每個「被拒絕」都配一個「合法就會過」的負對照。
"""
import json
import os
import tempfile
import unittest

import events
import metrics


class ValidationTest(unittest.TestCase):
    def test_bad_phase_rejected_good_accepted(self):
        with self.assertRaises(ValueError):
            events.build_event("t1", "not_a_phase")
        self.assertEqual(events.build_event("t1", "dispatch")["phase"], "dispatch")

    def test_bad_actor_rejected(self):
        with self.assertRaises(ValueError):
            events.build_event("t1", "dispatch", actor="martian")

    def test_verdict_only_on_verify(self):
        with self.assertRaises(ValueError):
            events.build_event("t1", "dispatch", verdict="pass")
        self.assertEqual(
            events.build_event("t1", "verify", verdict="pass")["verdict"], "pass")

    def test_empty_task_id_rejected(self):
        with self.assertRaises(ValueError):
            events.build_event("  ", "dispatch")

    def test_build_event_does_not_mutate_input(self):
        fields = {"detail": {"a": 1}}
        events.build_event("t1", "dispatch", **fields)
        self.assertEqual(fields, {"detail": {"a": 1}})


class LoggingTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="eval-test-")
        self.path = os.path.join(self.dir, "e.jsonl")

    def test_log_appends_line_with_ts(self):
        events.log("t1", "dispatch", path=self.path, project="p")
        events.log("t1", "close", path=self.path)
        with open(self.path, encoding="utf-8") as fh:
            rows = [json.loads(line) for line in fh]
        self.assertEqual(len(rows), 2)
        self.assertTrue(rows[0]["ts"].endswith("Z"))
        self.assertEqual(rows[0]["project"], "p")
        self.assertNotIn("ticket", rows[0])  # None 欄位不落地


class MetricsTest(unittest.TestCase):
    def _write(self, rows):
        path = os.path.join(tempfile.mkdtemp(prefix="eval-m-"), "e.jsonl")
        with open(path, "w", encoding="utf-8") as fh:
            for row in rows:
                fh.write(json.dumps(row) + "\n")
        return path

    def test_success_and_false_done_rates(self):
        rows = [
            # t1: dispatched, claimed, verified pass, closed → success
            {"task_id": "t1", "phase": "dispatch", "ts": "2026-09-01T00:00:00Z"},
            {"task_id": "t1", "phase": "claim", "ts": "2026-09-01T00:10:00Z"},
            {"task_id": "t1", "phase": "verify", "verdict": "pass", "ts": "2026-09-01T00:20:00Z"},
            {"task_id": "t1", "phase": "close", "ts": "2026-09-01T00:21:00Z"},
            # t2: claimed but verify fail → false-done, not closed
            {"task_id": "t2", "phase": "dispatch", "ts": "2026-09-01T01:00:00Z"},
            {"task_id": "t2", "phase": "claim", "ts": "2026-09-01T01:05:00Z"},
            {"task_id": "t2", "phase": "verify", "verdict": "fail", "ts": "2026-09-01T01:06:00Z"},
        ]
        events_list, corrupt = metrics.load_events(self._write(rows))
        result = metrics.compute(events_list)
        self.assertEqual(corrupt, 0)
        self.assertEqual(result["dispatched"], 2)
        self.assertEqual(result["succeeded"], 1)
        self.assertEqual(result["success_rate"], 0.5)
        self.assertEqual(result["claimed"], 2)
        self.assertEqual(result["false_done_rate"], 0.5)
        # t1 latency dispatch→verify(pass) = 20 min = 1200s
        self.assertEqual(result["latency_to_verify_pass_s"]["p50"], 1200.0)

    def test_corrupt_and_missing_lines_skipped(self):
        path = self._write([{"task_id": "t1", "phase": "dispatch", "ts": "2026-09-01T00:00:00Z"}])
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("not json\n")
            fh.write(json.dumps({"missing": "fields"}) + "\n")
        events_list, corrupt = metrics.load_events(path)
        self.assertEqual(len(events_list), 1)
        self.assertEqual(corrupt, 2)

    def test_missing_file_is_empty_not_error(self):
        events_list, corrupt = metrics.load_events("/no/such/file.jsonl")
        self.assertEqual((events_list, corrupt), ([], 0))

    def test_ansi_wrapped_ids_join_with_clean_ids(self):
        """launcher 從彩色輸出擷取的 id 夾 ANSI：寫入端與讀取端都要剝，dispatch 與 verify 才對得上。"""
        colored = "\x1b[36mab12cd34\x1b[39m"
        self.assertEqual(events.build_event(colored, "dispatch")["task_id"], "ab12cd34")
        rows = [{"task_id": colored, "phase": "dispatch", "ts": "2026-09-01T00:00:00Z"},
                {"task_id": "ab12cd34", "phase": "verify", "verdict": "pass", "ts": "2026-09-01T00:05:00Z"}]
        events_list, _ = metrics.load_events(self._write(rows))
        self.assertEqual({e["task_id"] for e in events_list}, {"ab12cd34"})
        self.assertEqual(metrics.compute(events_list)["dispatched"], 1)


if __name__ == "__main__":
    unittest.main()
