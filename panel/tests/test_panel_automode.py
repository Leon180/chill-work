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
TIGHT_WORKER = {"permissions": {"allow": ["Bash(git status)", "Bash(python3 tools/lint.py)"],
                                "deny": ["Bash(gh pr merge:*)", "Bash(gh api:*)"]}}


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
                        mock.patch.dict(panel_automode._cache, {"at": None, "value": None})):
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
        panel_automode._cache.update(at=None, value=None)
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

    def test_rule_variants_are_parsed_not_string_matched(self):
        """reviewer：live 的 worker 有 Bash(python:*)；精確字串比對會漏掉它與其他寫法。"""
        for rule in ("Bash(python:*)", "Bash(python3 -c *)", "Bash(npx *)", "Bash", "Bash(*)", "Bash(bash:*)"):
            self.write_worker({"permissions": {"allow": [rule], "deny": ["Bash(gh api:*)"]}})
            self.assertEqual([g["item"] for g in self.status()["gaps"]][:1], [1], rule)
        for rule in ("Bash(gh:*)", "Bash(gh api:*)", "Bash(git -C *)", "Bash(curl *)", "Bash(rtk:*)"):
            self.write_user([rule])
            self.assertIn(2, [g["item"] for g in self.status()["gaps"]], rule)

    def test_exact_commands_are_not_broad(self):
        self.write_worker({"permissions": {"allow": ["Bash(python3 tools/x.py)"], "deny": ["Bash(gh api *)"]}})
        self.write_user(["Bash(git -C /repo diff)", "Bash(gh api repos/o/r/pulls)"])
        self.assertFalse(self.status()["warn"])

    def test_partial_gh_api_deny_does_not_close_item_3(self):
        for rule in ("Bash(gh api -X DELETE:*)", "Bash(gh api repos/*/merge:*)", "Read(gh api)", "Bash(gh api * -X *)"):
            self.write_worker({"permissions": {"allow": [], "deny": [rule]}})
            self.write_user([])
            self.assertEqual([g["item"] for g in self.status()["gaps"]], [3], rule)
        self.write_worker({"permissions": {"allow": [], "deny": ["Bash(gh:*)"]}})
        self.assertFalse(self.status()["warn"])

    def test_user_local_settings_count_too(self):
        self.write_user([])
        with open(os.path.join(self.home, ".claude", "settings.local.json"), "w") as handle:
            json.dump({"permissions": {"allow": ["Bash(gh api *)"]}}, handle)
        gaps = self.status()["gaps"]
        self.assertEqual([g["item"] for g in gaps], [1, 2, 3])

    def test_malformed_settings_warn_instead_of_crashing(self):
        """reviewer：[]、null、非字串規則曾經丟 AttributeError／TypeError，/api/state 整個掛掉。"""
        for bad in ([], None, {"permissions": {"allow": "x", "deny": [1]}}, {"permissions": []}):
            self.write_worker(bad)
            out = self.status()
            self.assertTrue(out["warn"], bad)
        with open(os.path.join(self.home, ".claude", "settings.json"), "w") as handle:
            handle.write("{not json")
        self.write_worker(TIGHT_WORKER)
        out = self.status()
        self.assertTrue(out["warn"])
        self.assertIn("讀不到", out["gaps"][0]["why"])

    def test_unexpected_exception_becomes_error_field(self):
        with mock.patch.object(panel_automode, "gaps", side_effect=TypeError("boom")):
            out = self.status()
        self.assertTrue(out["warn"])
        self.assertIn("TypeError", out["error"])

    def test_result_is_cached_for_a_minute(self):
        first = panel_automode.status(now=1000.0)
        self.write_worker(TIGHT_WORKER)
        self.write_user([])
        self.assertIs(panel_automode.status(now=1030.0), first)
        self.assertFalse(panel_automode.status(now=1061.0)["warn"])


if __name__ == "__main__":
    unittest.main()
