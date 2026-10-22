#!/usr/bin/env python3
"""untagged_report：歸不到實例的 session 列表與建議（只看同 project 已標記的；不一致或沒 project 就不建議）。"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import untagged_report as ur  # noqa: E402


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp(prefix="untag-")
        with open(os.path.join(self.t, "inst.json"), "w") as handle:
            json.dump({"instances": [{"name": "personal", "registry": os.path.join(self.t, "reg-p"), "root_cwd": self.t,
                                      "panel_port": 18790, "term_port": 18791}]}, handle)
        patcher = mock.patch.dict(os.environ, {"ORCH_INSTANCES_FILE": os.path.join(self.t, "inst.json"),
                                               "ORCH_JOBS_DIR": os.path.join(self.t, "jobs"),
                                               "ORCH_SESSIONS_DIR": os.path.join(self.t, "s"),
                                               "ORCH_QUEUE_DIR": os.path.join(self.t, "q")})
        patcher.start()
        self.addCleanup(patcher.stop)
        for jid, name in (("aaaa0001", "work"), ("aaaa0002", "personal"), ("aaaa0003", "work")):
            os.makedirs(os.path.join(self.t, "jobs", jid))
            with open(os.path.join(self.t, "jobs", jid, "orch-instance"), "w") as handle:
                handle.write(name + "\n")
        self.intents = {"aaaa0001": {"slug": "w1", "project": "panel"}, "aaaa0002": {"slug": "p1", "project": "invest"},
                        "aaaa0003": {"slug": "w2", "project": "mixed"}, "aaaa0004": {"slug": "m1", "project": "mixed"},
                        "bbbb0001": {"slug": "x1", "project": "panel"}, "bbbb0002": {"slug": "x2", "project": "invest"},
                        "bbbb0003": {"slug": "x3"}, "bbbb0004": {"slug": "x4", "project": "panel"}}
        os.makedirs(os.path.join(self.t, "jobs", "aaaa0004"))
        with open(os.path.join(self.t, "jobs", "aaaa0004", "orch-instance"), "w") as handle:
            handle.write("personal\n")

    def test_suggestions(self):
        rows = {r["id"]: r for r in ur.report(intents=self.intents, closed=["bbbb0004"])}
        self.assertEqual(set(rows), {"bbbb0001", "bbbb0002", "bbbb0003"})               # 已標記的與已結案的不列
        self.assertEqual(rows["bbbb0001"]["suggest"], "work")
        self.assertEqual(rows["bbbb0002"]["suggest"], "personal")
        self.assertIsNone(rows["bbbb0003"]["suggest"])                                    # 沒 project：不猜
        self.assertIn("bbbb0004", {r["id"] for r in ur.report(True, intents=self.intents, closed=["bbbb0004"])})

    def test_mixed_project_no_suggestion(self):
        intents = {**self.intents, "bbbb0005": {"slug": "x5", "project": "mixed"}}
        row = next(r for r in ur.report(intents=intents, closed=[]) if r["id"] == "bbbb0005")
        self.assertIsNone(row["suggest"])
        self.assertEqual(row["evidence"], {"work": 1, "personal": 1})


if __name__ == "__main__":
    unittest.main()
