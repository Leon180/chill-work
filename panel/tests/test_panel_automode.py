#!/usr/bin/env python3
"""auto 權限模式的提醒（panel_automode.py）：§5.1 第 1–3 項各自判斷，全補好才消失；讀不到就照樣提醒。

跑法：python3 -m unittest tests/test_panel_automode.py
dispatch 的 config 用假模組；HOME 指到暫存，不讀真的 ~/.claude/settings.json。
"""
import json
import os
import shutil
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import panel_automode   # noqa: E402

LOOSE_WORKER = {"permissions": {"allow": ["Bash(python3:*)", "Bash(node *)", "Bash(git status)"],
                                "deny": ["Bash(gh pr merge:*)"]}}
TIGHT_WORKER = {"permissions": {"allow": ["Bash(git status)"], "deny": ["Bash(gh pr merge:*)", "Bash(gh api * -X *)"]}}


class Automode(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="automode-")
        self.addCleanup(shutil.rmtree, self.home, True)
        os.makedirs(os.path.join(self.home, ".claude"))
        self.private = os.path.join(self.home, "shared", "dispatch")
        os.makedirs(self.private)
        self.mode = "auto"
        fake = types.SimpleNamespace(private_dir=lambda: self.private, permission_mode=self.permission_mode)
        for patcher in (mock.patch.dict(os.environ, {"HOME": self.home}),
                        mock.patch.object(panel_automode, "_config", lambda: fake),
                        mock.patch.dict(panel_automode._cache, {"at": 0.0, "value": None})):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.write_user(["Bash(gh api *)", "Bash(ls)"])
        self.write_worker(LOOSE_WORKER)

    def permission_mode(self):
        if self.mode == "bad":
            raise ValueError("permission_mode 只能是 acceptEdits 或 auto：'yolo'")
        return self.mode

    def write_worker(self, data):
        with open(os.path.join(self.private, "worker-settings.json"), "w") as handle:
            json.dump(data, handle)

    def write_user(self, allow):
        with open(os.path.join(self.home, ".claude", "settings.json"), "w") as handle:
            json.dump({"permissions": {"allow": allow}}, handle)

    def status(self):
        panel_automode._cache.update(at=0.0, value=None)
        return panel_automode.status()

    def test_live_shape_warns_with_all_three_reasons(self):
        out = self.status()
        self.assertTrue(out["warn"])
        self.assertIn("gh api", out["message"])
        self.assertEqual([g["item"] for g in out["gaps"]], [1, 2, 3])
        self.assertIn("Bash(python3:*)", out["gaps"][0]["why"])

    def test_all_three_closed_hides_banner(self):
        self.write_worker(TIGHT_WORKER)
        self.write_user(["Bash(ls)", "Bash(gh api repos/o/r/pulls)"])      # 具體的 gh api 不算大範圍
        out = self.status()
        self.assertFalse(out["warn"])
        self.assertEqual(out["gaps"], [])

    def test_one_gap_left_still_warns(self):
        self.write_worker(TIGHT_WORKER)
        out = self.status()
        self.assertTrue(out["warn"])
        self.assertEqual([g["item"] for g in out["gaps"]], [2])

    def test_accept_edits_mode_does_not_warn(self):
        self.mode = "acceptEdits"
        self.assertFalse(self.status()["warn"])

    def test_unreadable_worker_settings_warns(self):
        os.unlink(os.path.join(self.private, "worker-settings.json"))
        out = self.status()
        self.assertTrue(out["warn"])
        self.assertIn("讀不到", out["gaps"][0]["why"])

    def test_bad_mode_value_warns_with_error(self):
        self.mode = "bad"
        out = self.status()
        self.assertTrue(out["warn"])
        self.assertIn("yolo", out["error"])

    def test_result_is_cached_for_a_minute(self):
        first = panel_automode.status(now=1000.0)
        self.write_worker(TIGHT_WORKER)
        self.write_user([])
        self.assertIs(panel_automode.status(now=1030.0), first)
        self.assertFalse(panel_automode.status(now=1061.0)["warn"])


if __name__ == "__main__":
    unittest.main()
