#!/usr/bin/env python3
"""attempt id（PLAN-P1 PR-1）：格式、序號、讀不到匯流時的退路、verify 記錄與 eval 事件帶上它；順手修的 tasks.owner。

跑法：python3 test_attempts.py
匯流、spool、意向書、verify 目錄全部指到暫存，不碰真的 ~/.claude。端到端（dispatch.sh／orch.sh）在 test_k2.py D10、
orchestrator/test_k2_orch.py O9。
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


class Attempts(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="attempts-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = {"HOME": self.tmp, "EVENT_BUS_DB": os.path.join(self.tmp, "bus.sqlite3"),
               "TASK_SPOOL": os.path.join(self.tmp, "spool.jsonl"), "CHILL_INSTANCE": "work",
               "ORCH_INSTANCES_FILE": os.path.join(self.tmp, "none.json")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.makedirs(os.path.join(self.tmp, ".claude"))
        import attempts
        import task
        self.attempts, self.task = attempts, task

    def new_task(self):
        return self.task.create({"slug": "s", "name": "n", "expect": ["/abs/R.md"]})

    def test_formats(self):
        self.assertEqual(self.attempts.mint("\x1b[36m5eed5eed\x1b[39m"), "s-5eed5eed.1")
        tid = self.new_task()
        self.assertEqual(self.attempts.mint("5eed5eed", tid), f"{tid}.1")
        for good in (f"{tid}.1", f"{tid}.12", f"{tid}.s5eed5eed", "s-5eed5eed.1"):
            self.assertTrue(self.attempts.ATTEMPT_RE.match(good), good)
        for bad in ("s-5eed5eed.2", f"{tid}.0", "t-1.1", "5eed5eed"):
            self.assertFalse(self.attempts.ATTEMPT_RE.match(bad), bad)
        with self.assertRaises(ValueError):
            self.attempts.mint("not-a-session")

    def test_sequence_counts_attempts_in_the_bus(self):
        tid = self.new_task()
        self.task.attempt(tid, "aaaaaaa1", attempt_id=f"{tid}.1", launcher="dispatch.sh")
        self.assertEqual(self.attempts.mint("bbbbbbb2", tid), f"{tid}.2")

    def test_unreadable_bus_falls_back_to_session_suffix(self):
        tid = self.new_task()
        with mock.patch.object(self.task, "show", side_effect=OSError("bus gone")):
            self.assertEqual(self.attempts.mint("5eed5eed", tid), f"{tid}.s5eed5eed")

    def test_attempt_payload_carries_id_and_launcher_only_when_given(self):
        import sqlite3
        tid = self.new_task()
        self.task.attempt(tid, "aaaaaaa1")
        self.task.attempt(tid, "bbbbbbb2", attempt_id=f"{tid}.2", launcher="orch.sh")
        db = sqlite3.connect(os.environ["EVENT_BUS_DB"])
        payloads = [json.loads(p) for (p,) in db.execute(
            "SELECT payload FROM events WHERE kind='task.attempt' ORDER BY seq")]
        db.close()
        self.assertEqual(payloads[0], {"session": "aaaaaaa1", "worktree": ""})
        self.assertEqual((payloads[1]["attempt_id"], payloads[1]["launcher"]), (f"{tid}.2", "orch.sh"))

    def test_owner_column_is_the_instance_not_the_writer(self):
        tid = self.task.create({"slug": "s", "name": "n", "expect": ["/abs/R.md"],
                                "owner": {"instance": "personal", "orchestrator": "f713c4e5", "parent": None}})
        self.assertEqual(self.task.show(tid)["owner"], "personal")

    def test_of_job_reads_the_intent(self):
        import inbox
        with mock.patch.object(inbox, "intents", return_value={"5eed5eed": {"attempt": "s-5eed5eed.1"},
                                                                "aaaaaaa1": {"attempt": "junk"}}):
            self.assertEqual(self.attempts.of_job("5eed5eed"), "s-5eed5eed.1")
            self.assertEqual(self.attempts.of_job("aaaaaaa1"), "")             # 格式不對＝當成沒有
            self.assertEqual(self.attempts.of_job("ccccccc3"), "")

    def test_verify_record_and_eval_events_carry_the_attempt(self):
        import auto_verify
        calls = []
        with mock.patch.object(auto_verify, "VERIFY_DIR", os.path.join(self.tmp, "verify")), \
                mock.patch.object(auto_verify, "_attempt_of", return_value="s-5eed5eed.1"), \
                mock.patch.object(auto_verify.subprocess, "run", side_effect=lambda args, **kw: calls.append(args)):
            rec = auto_verify.write_record("5eed5eed", {"status": auto_verify.PASS, "detail": "ok", "trigger": "t"})
            with open(os.path.join(self.tmp, "verify", "log.jsonl")) as handle:
                line = json.loads(handle.readline())
        self.assertEqual(rec["attempt"], "s-5eed5eed.1")
        self.assertEqual(line["attempt"], "s-5eed5eed.1")
        phases = [(a[3], json.loads(a[a.index("--detail") + 1])["attempt"]) for a in calls]
        self.assertEqual(phases, [("claim", "s-5eed5eed.1"), ("verify", "s-5eed5eed.1")])

    def test_verify_record_without_attempt_is_unchanged(self):
        import auto_verify
        with mock.patch.object(auto_verify, "VERIFY_DIR", os.path.join(self.tmp, "verify")), \
                mock.patch.object(auto_verify, "_attempt_of", return_value=""), \
                mock.patch.object(auto_verify.subprocess, "run"):
            rec = auto_verify.write_record("5eed5eed", {"status": "running", "detail": "", "trigger": "t"})
        self.assertNotIn("attempt", rec)


if __name__ == "__main__":
    unittest.main()
