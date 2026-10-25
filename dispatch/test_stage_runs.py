#!/usr/bin/env python3
"""stage_runs（PLAN-P1 PR-4）：outcome／fail_reason 對應、從意向書＋verify＋結案帳本＋成本事件組出每個 attempt 一列、
投影可以重跑、覆蓋率（結束條件 1）。

跑法：python3 test_stage_runs.py
意向書、帳本、verify、jobs、匯流全部在暫存；不碰真的 ~/.claude。
"""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import attempt_cost  # noqa: E402
import auto_verify  # noqa: E402
import inbox  # noqa: E402
import stage_runs  # noqa: E402


class Outcome(unittest.TestCase):
    def test_mapping(self):
        cases = {("pass", False, "done"): ("passed", ""), ("pass", True, "done"): ("passed", ""),
                 ("fail", True, "done"): ("abandoned", "human_abandon"), ("", True, "working"): ("abandoned", "human_abandon"),
                 ("fail", False, "done"): ("failed", "guard_F:verify"),
                 ("no_claims", False, "done"): ("failed", "guard_F:no_claims"),
                 ("unverifiable", False, "done"): ("failed", "unknown"),
                 ("", False, "stopped"): ("abandoned", "lease_expired"),
                 ("", False, "working"): ("", ""), ("awaiting_ci", False, "done"): ("", ""),
                 ("deferred", False, "done"): ("", "")}
        for args, want in cases.items():
            self.assertEqual(stage_runs.outcome(*args), want, args)


class Rows(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="stage-runs-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.bus = os.path.join(self.tmp, "bus.sqlite3")
        for patcher in (mock.patch.dict(os.environ, {"ORCH_JOBS_DIR": os.path.join(self.tmp, "jobs"),
                                                     "EVENT_BUS_DB": self.bus}),
                        mock.patch.object(inbox, "CLOSED", os.path.join(self.tmp, "closed.json")),
                        mock.patch.object(inbox, "INTENT", os.path.join(self.tmp, "intent.json")),
                        mock.patch.object(auto_verify, "VERIFY_DIR", os.path.join(self.tmp, "verify"))):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.intents = {}

    def session(self, sid, attempt, instance="work", state="done", verify=None, closed=None, usd=None):
        self.intents[sid] = {"attempt": attempt, "instance": instance, "task": attempt.split(".")[0]}
        with open(inbox.INTENT, "w") as handle:
            json.dump(self.intents, handle)
        os.makedirs(os.path.join(self.tmp, "jobs", sid), exist_ok=True)
        with open(os.path.join(self.tmp, "jobs", sid, "state.json"), "w") as handle:
            json.dump({"state": state, "createdAt": "2026-10-25T09:00:00Z"}, handle)
        if verify:
            with mock.patch.object(auto_verify, "_attempt_of", return_value=attempt), \
                    mock.patch.object(auto_verify.subprocess, "run"):
                auto_verify.write_record(sid, {"status": verify, "detail": "", "trigger": "t"})
        if closed is not None:
            with mock.patch.object(inbox, "_record_close"):
                inbox.mark_closed(sid, closed)
        if usd is not None:
            ev = {"source": "attempt", "entity": f"attempt:{attempt}", "kind": "attempt.stopped", "ts": 1.0,
                  "dedup_key": f"{attempt}-{usd}", "summary": "x",
                  "payload": {"attempt_id": attempt, "usd": usd, "tokens": {"output_tokens": 7}, "unknown_models": []}}
            attempt_cost._bus().append([ev], self.bus)

    def test_rows_join_all_sources(self):
        self.session("aaaaaaa1", "t-20261025-aaaaaa.1", verify="pass", usd=1.5)
        self.session("bbbbbbb2", "s-bbbbbbb2.1", verify="fail", closed="放棄", usd=0.5)
        self.session("ccccccc3", "s-ccccccc3.1", state="working")
        self.session("ddddddd4", "s-ddddddd4.1", instance="personal", verify="pass", usd=2.0)
        self.intents["eeeeeee5"] = {"instance": "work"}                    # P1 之前派的：沒有 attempt，不算
        got = {r["session_id"]: r for r in stage_runs.rows("work", self.bus)}
        self.assertEqual(set(got), {"aaaaaaa1", "bbbbbbb2", "ccccccc3"})
        self.assertEqual((got["aaaaaaa1"]["outcome"], got["aaaaaaa1"]["usd"], got["aaaaaaa1"]["tokens_out"]),
                         ("passed", 1.5, 7))
        self.assertEqual((got["bbbbbbb2"]["outcome"], got["bbbbbbb2"]["fail_reason"], got["bbbbbbb2"]["close_reason"]),
                         ("abandoned", "human_abandon", "放棄"))
        self.assertEqual(got["ccccccc3"]["outcome"], "")

    def test_rebuild_is_repeatable_and_per_instance(self):
        self.session("aaaaaaa1", "s-aaaaaaa1.1", verify="pass", usd=1.0)
        self.assertEqual(stage_runs.rebuild("work", self.bus), 1)
        self.assertEqual(stage_runs.rebuild("work", self.bus), 1)
        db = sqlite3.connect(self.bus)
        rows = db.execute("SELECT attempt_id, outcome, usd FROM stage_runs").fetchall()
        db.close()
        self.assertEqual(rows, [("s-aaaaaaa1.1", "passed", 1.0)])

    def test_coverage_counts_ended_attempts_only(self):
        self.session("aaaaaaa1", "s-aaaaaaa1.1", verify="pass", usd=1.0)
        self.session("bbbbbbb2", "s-bbbbbbb2.1", verify="fail")                # 結束了但沒有成本
        self.session("ccccccc3", "s-ccccccc3.1", state="working")              # 還在跑
        cov = stage_runs.coverage(stage_runs.rows("work", self.bus), since=0)
        self.assertEqual((cov["ended"], cov["complete"], cov["running"], cov["missing_usd"]),
                         (2, 1, 1, ["s-bbbbbbb2.1"]))


if __name__ == "__main__":
    unittest.main()
