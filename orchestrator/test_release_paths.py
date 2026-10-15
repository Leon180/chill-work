#!/usr/bin/env python3
"""R2（DESIGN-release-deploy §4）：askguard／ctxguard 印給 settings.json 的 hook 指令不能釘在某一版 release，
要指 ~/.chill-work/current/…；不在 release 裡就原樣（跟以前一樣）。"""
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import askguard  # noqa: E402
import ctxguard  # noqa: E402


class StablePathTest(unittest.TestCase):
    def setUp(self):
        self.t = os.path.realpath(tempfile.mkdtemp(prefix="rel-paths-"))
        self.chill = os.path.join(self.t, ".chill-work")
        self.script = os.path.join(self.chill, "releases", "0.3.0+abc", "orchestrator", "ctxguard.py")
        os.makedirs(os.path.dirname(self.script))
        open(self.script, "w").close()
        patcher = mock.patch.dict(os.environ, {"CHILL_HOME": self.chill})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_release_path_becomes_current(self):
        want = os.path.join(self.chill, "current", "orchestrator", "ctxguard.py")
        self.assertEqual(askguard.stable_path(self.script), want)
        os.symlink(os.path.join(self.chill, "releases", "0.3.0+abc"), os.path.join(self.chill, "current"))
        self.assertEqual(askguard.stable_path(want), want)            # 經由 current 進來的也一樣

    def test_outside_release_unchanged(self):
        other = os.path.join(self.t, "checkout", "orchestrator", "ctxguard.py")
        self.assertEqual(askguard.stable_path(other), other)

    def test_printed_hooks_never_pin_a_release(self):
        with mock.patch.object(ctxguard, "SCRIPT", self.script), mock.patch.object(askguard, "SCRIPT", self.script):
            for cmd in (ctxguard.hook_entry()["hooks"][0]["command"], askguard.hook_entry()["hooks"][0]["command"]):
                with self.subTest(cmd=cmd):
                    self.assertNotIn("/releases/", cmd)
                    self.assertIn("/current/orchestrator/", cmd)
                    self.assertTrue(cmd.endswith("; exit 0"))           # 包裝不變：檔案不在就跳過


if __name__ == "__main__":
    unittest.main()
