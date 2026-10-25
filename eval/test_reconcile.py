#!/usr/bin/env python3
"""對帳（PLAN-P1 PR-5）：每一種不一致都抓得到、對得上時是空清單；success 兩邊同分子分母；成本差距門檻；metrics --by attempt。

跑法：python3 -m unittest discover -s eval -p test_reconcile.py
意向書、帳本、verify、jobs、eval 事件、匯流全部在暫存；token_audit 用替身，不掃真的 transcript。
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "dispatch")]
import auto_verify  # noqa: E402
import inbox  # noqa: E402
import metrics  # noqa: E402
import reconcile  # noqa: E402
import task as tk  # noqa: E402


class Reconcile(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="reconcile-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bus = os.path.join(self.tmp, "bus.sqlite3")
        self.events = os.path.join(self.tmp, "events.jsonl")
        env = {"ORCH_JOBS_DIR": os.path.join(self.tmp, "jobs"), "EVENT_BUS_DB": self.bus,
               "TASK_SPOOL": os.path.join(self.tmp, "spool.jsonl"), "DISPATCH_EVENTS_PATH": self.events,
               "ORCH_INSTANCES_FILE": os.path.join(self.tmp, "none.json")}
        for patcher in (mock.patch.dict(os.environ, env),
                        mock.patch.object(inbox, "CLOSED", os.path.join(self.tmp, "closed.json")),
                        mock.patch.object(inbox, "INTENT", os.path.join(self.tmp, "intent.json")),
                        mock.patch.object(auto_verify, "VERIFY_DIR", os.path.join(self.tmp, "verify")),
                        mock.patch.object(auto_verify.subprocess, "run")):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.intents = {}

    def attempt(self, sid, verify=None, close=False, with_task=False):
        task = tk.create({"slug": sid, "name": sid, "expect": ["/abs/R.md"]}) if with_task else ""
        aid = f"{task}.1" if task else f"s-{sid}.1"
        self.intents[sid] = {"attempt": aid, "instance": "work", "task": task}
        with open(inbox.INTENT, "w") as handle:
            json.dump(self.intents, handle)
        os.makedirs(os.path.join(self.tmp, "jobs", sid), exist_ok=True)
        with open(os.path.join(self.tmp, "jobs", sid, "state.json"), "w") as handle:
            json.dump({"state": "done", "createdAt": "2099-01-01T00:00:00Z"}, handle)
        self.log(sid, "dispatch", attempt=aid)
        if verify:
            auto_verify.write_record(sid, {"status": verify, "detail": "", "trigger": "t", "attempt": aid})
            self.log(sid, "verify", attempt=aid, verdict=verify)
        if close:
            inbox.mark_closed(sid, "done")
        return aid, task

    def log(self, sid, phase, attempt, verdict=None):
        ev = {"ts": "2099-01-01T00:00:00Z", "task_id": sid, "phase": phase, "actor": "orchestrator",
              "detail": {"attempt": attempt}}
        if verdict:
            ev["verdict"] = verdict
        with open(self.events, "a") as handle:
            handle.write(json.dumps(ev) + "\n")

    def run_reconcile(self):
        return reconcile.reconcile(hours=24 * 365 * 200, with_cost=False)

    def test_consistent_records_reconcile_cleanly(self):
        self.attempt("aaaaaaa1", verify="pass", close=True, with_task=True)
        self.attempt("bbbbbbb2", verify="fail")
        report = self.run_reconcile()
        self.assertEqual(report["mismatches"], [])
        self.assertEqual(report["success"], {"eval": {"succeeded": 1, "dispatched": 2},
                                             "reconciled": {"succeeded": 1, "dispatched": 2}, "equal": True})
        self.assertTrue(report["ok"])

    def test_each_kind_of_mismatch_is_reported(self):
        self.attempt("aaaaaaa1", verify="pass")
        with mock.patch.object(inbox, "_record_close"):                    # 帳本結案了，eval 沒有 close
            inbox.mark_closed("aaaaaaa1", "x")
        self.attempt("bbbbbbb2")
        auto_verify.write_record("bbbbbbb2", {"status": "pass", "detail": "", "trigger": "t"})   # eval 沒有 verify
        self.attempt("ccccccc3", verify="fail", with_task=True)
        tk.close(self.intents["ccccccc3"]["task"], "done")                    # task done 卻沒 pass
        report = self.run_reconcile()
        problems = {m["session"]: " ".join(m["problems"]) for m in report["mismatches"]}
        self.assertIn("結案", problems["aaaaaaa1"])
        self.assertIn("verify", problems["bbbbbbb2"])
        self.assertIn("task", problems["ccccccc3"])
        self.assertFalse(report["ok"])

    def test_cost_gap_threshold(self):
        rows = [{"session_id": "aaaaaaa1", "usd": 1.0}]
        bucket = mock.Mock(usd=1.04)
        fake = {"sessions": {"u": bucket}, "meta": {"u": {"path": "/t/u.jsonl"}}}
        with mock.patch("attempt_cost.transcripts", return_value=("/t/u.jsonl", [])), \
                mock.patch("token_audit.collect", return_value=fake):
            self.assertTrue(reconcile.cost_gap(rows, since=0)["ok"])
            bucket.usd = 1.2
            self.assertFalse(reconcile.cost_gap(rows, since=0)["ok"])


class MetricsByAttempt(unittest.TestCase):
    def test_by_attempt_splits_two_attempts_of_one_session_id(self):
        evs = [{"ts": "1", "task_id": "s1", "phase": "dispatch", "detail": {"attempt": "t-1.1"}},
               {"ts": "2", "task_id": "s1", "phase": "dispatch", "detail": {"attempt": "t-1.2"}},
               {"ts": "3", "task_id": "s1", "phase": "verify", "verdict": "pass", "detail": {"attempt": "t-1.2"}},
               {"ts": "4", "task_id": "s1", "phase": "close", "detail": {"attempt": "t-1.2"}}]
        self.assertEqual(metrics.compute(evs)["dispatched"], 1)
        by = metrics.compute(evs, by="attempt")
        self.assertEqual((by["dispatched"], by["succeeded"]), (2, 1))

    def test_events_without_attempt_fall_back_to_task_id(self):
        evs = [{"ts": "1", "task_id": "s1", "phase": "dispatch"}]
        self.assertEqual(metrics.compute(evs, by="attempt")["tasks"], 1)


if __name__ == "__main__":
    unittest.main()
