#!/usr/bin/env python3
"""資料路徑改由設定提供（DESIGN-stage-dag §5.2「eval 路徑寫死 ~/lab」）。

跑法：python3 test_config_paths.py
- config.path() 展開 ~、清單回 tuple；設定值優先於 DEFAULTS
- 派工路徑呼叫的是同一個 release（或 checkout）裡的 eval/events.py，不是 ~/lab 那份凍結的舊程式
- broken_promises 的歸檔地讀 paths.archive_dirs
"""
import os
import re
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import config  # noqa: E402

LAB_CODE = re.compile(r"(~|\$HOME|expanduser\(\"~)/lab/orch-tools/eval")


class ConfigPaths(unittest.TestCase):
    def test_path_expands_and_returns_tuples(self):
        with mock.patch.object(config, "load", return_value={}):
            self.assertEqual(config.path("paths.eval_events"),
                             os.path.expanduser("~/lab/orch-tools/state/dispatch_events.jsonl"))
            self.assertEqual(config.path("paths.archive_dirs"), (os.path.expanduser("~/lab"),))
        with mock.patch.object(config, "load", return_value={"paths": {"archive_dirs": ["~/a", "/b"]}}):
            self.assertEqual(config.path("paths.archive_dirs"), (os.path.expanduser("~/a"), "/b"))

    def test_launchers_call_the_eval_next_to_them(self):
        hits = []
        for rel in ("dispatch/dispatch.sh", "orchestrator/orch.sh", "dispatch/auto_verify.py"):
            with open(os.path.join(REPO, rel), encoding="utf-8") as handle:
                hits += [f"{rel}:{n}" for n, line in enumerate(handle, 1) if LAB_CODE.search(line)]
        self.assertEqual(hits, [])

    def test_auto_verify_events_py_is_this_trees_eval(self):
        import auto_verify
        self.assertEqual(os.path.realpath(auto_verify.EVENTS_PY), os.path.join(os.path.realpath(REPO), "eval", "events.py"))
        self.assertTrue(os.path.isfile(auto_verify.EVENTS_PY))

    def test_broken_promises_archive_dirs_come_from_config(self):
        import inbox
        with mock.patch.object(config, "load", return_value={"paths": {"archive_dirs": ["~/reports"]}}):
            self.assertEqual(inbox._archive_dirs(), (os.path.expanduser("~/reports"),))


if __name__ == "__main__":
    unittest.main()
