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
import orch_instance  # noqa: E402


class _Base(unittest.TestCase):
    def setUp(self):
        self.t = os.path.realpath(tempfile.mkdtemp(prefix="rel-paths-"))
        self.chill = os.path.join(self.t, ".chill-work")
        self.script = os.path.join(self.chill, "releases", "0.3.0+abc", "orchestrator", "ctxguard.py")
        os.makedirs(os.path.dirname(self.script))
        open(self.script, "w").close()
        patcher = mock.patch.dict(os.environ, {"CHILL_HOME": self.chill})
        patcher.start()
        self.addCleanup(patcher.stop)


class StablePathTest(_Base):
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


class PlistPathTest(_Base):
    """R7：從 release 產生的 plist 指 current／current-<實例> 連結，切換版本不用重產。checkout 產生的照舊。"""
    SPEC = {"name": "personal", "registry": "/r", "decisions_path": "/d", "user_dir": "/u", "worlds_dir": "/w",
            "mail_dir": "/m", "bus_path": "/b",
            "panel_port": 18790, "term_port": 18791, "panel_label": "com.x.panel", "watchdog_label": "com.x.wd"}

    def test_release_plists_use_links(self):
        fake = os.path.join(self.chill, "releases", "0.3.0+abc", "orchestrator", "orch_instance.py")
        with mock.patch.object(orch_instance, "__file__", fake), mock.patch.dict(os.environ, {"ORCH_PANEL_DIR": ""}):
            os.environ.pop("ORCH_PANEL_DIR")
            panel = orch_instance.panel_plist(self.SPEC, python="/py")
            wd = orch_instance.watchdog_plist(self.SPEC)
        self.assertEqual(panel["ProgramArguments"][1], os.path.join(self.chill, "current-personal", "panel", "panel.py"))
        self.assertEqual(panel["WorkingDirectory"], os.path.join(self.chill, "current-personal", "panel"))
        self.assertEqual(wd["ProgramArguments"][1], os.path.join(self.chill, "current", "orchestrator", "watchdog.sh"))

    def test_checkout_plists_unchanged(self):
        panel = orch_instance.panel_plist(self.SPEC, python="/py")
        self.assertNotIn(".chill-work", panel["ProgramArguments"][1])
        self.assertEqual(orch_instance.watchdog_plist(self.SPEC)["ProgramArguments"][1],
                         os.path.join(orch_instance.V2_DIR, "watchdog.sh"))


class HwmonOverlayTest(_Base):
    """repo 的 hwmon-config.json 只放預設值；本機的門檻放 shared 的 hwmon-config.local.json（release 唯讀）。"""

    def test_shared_overlay_merges_into_default_config(self):
        import json
        import hwmon
        shared = os.path.join(self.chill, "shared", "orchestrator")
        os.makedirs(shared)
        with open(os.path.join(shared, "hwmon-config.local.json"), "w") as handle:
            json.dump({"thresholds": {"swap_pct": 77}, "state_dir": "/elsewhere"}, handle)
        with mock.patch.dict(os.environ, {"HWMON_CONFIG": ""}):
            os.environ.pop("HWMON_CONFIG")
            os.environ.pop("HWMON_CONFIG_LOCAL", None)
            cfg = hwmon.load_config()
            base = hwmon.load_config(hwmon.config_path())                              # 明示路徑：不套覆寫
        self.assertEqual(cfg["thresholds"]["swap_pct"], 77)
        self.assertEqual(cfg["state_dir"], "/elsewhere")
        self.assertEqual(set(base["thresholds"]) - set(cfg["thresholds"]), set())     # 其他門檻還在（深層合併）
        self.assertNotEqual(base.get("state_dir"), "/elsewhere")


if __name__ == "__main__":
    unittest.main()
