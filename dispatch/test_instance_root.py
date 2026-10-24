#!/usr/bin/env python3
"""實例根目錄（DESIGN-instance-root；Leon 決策 790601746197）：路徑推導、CHILL_INSTANCE、orchestrator 的 memory 設定、面板 plist。
全部在暫存的 CHILL_HOME。
    python3 test_instance_root.py
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.normpath(os.path.join(HERE, os.pardir, "orchestrator")))
import instances  # noqa: E402
import orch_instance  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.t = os.path.realpath(tempfile.mkdtemp(prefix="inst-root-"))
        self.chill = os.path.join(self.t, ".chill-work")
        self.cfg = os.path.join(self.t, "inst.json")
        with open(self.cfg, "w") as handle:
            json.dump({"instances": [{"name": "personal", "root_cwd": self.t, "panel_port": 18790, "term_port": 18791}]},
                      handle)
        patcher = mock.patch.dict(os.environ, {"CHILL_HOME": self.chill, "ORCH_INSTANCES_FILE": self.cfg,
                                               "ORCH_JOBS_DIR": os.path.join(self.t, "jobs")})
        patcher.start()
        self.addCleanup(patcher.stop)
        for key in ("CHILL_INSTANCE", "ORCH_INSTANCE", "CLAUDE_JOB_DIR", "CLAUDE_CODE_SESSION_ID"):
            os.environ.pop(key, None)

    def make_root(self, name):
        root = instances.instance_root(name)
        os.makedirs(root)
        with open(os.path.join(root, instances.ROOT_MARKER), "w") as handle:
            json.dump({"name": name, "schema_version": 1}, handle)
        return root


class LayoutTest(Base):
    def test_without_root_legacy_paths(self):
        spec = instances.get("personal")
        self.assertIsNone(spec["root"])
        self.assertIsNone(spec["memory_dir"])
        self.assertTrue(spec["registry"].endswith("dispatch-orchestrators-personal"))

    def test_with_root_paths_under_root(self):
        root = self.make_root("personal")
        spec = instances.get("personal")
        self.assertEqual(spec["root"], root)
        for key, rel in (("registry", "data/registry"), ("decisions_path", "data/decisions.json"),
                         ("mail_dir", "data/orch-mail"), ("bus_path", "data/event-bus.sqlite3"),
                         ("memory_dir", "data/memory"), ("state_dir", "state")):
            self.assertEqual(spec[key], os.path.join(root, rel), key)
        self.assertEqual(spec["root_cwd"], self.t)                                     # 設定檔明示的仍優先

    def test_explicit_config_wins(self):
        self.make_root("personal")
        with open(self.cfg, "w") as handle:
            json.dump({"instances": [{"name": "personal", "root_cwd": self.t, "panel_port": 18790, "term_port": 18791,
                                      "mail_dir": os.path.join(self.t, "elsewhere")}]}, handle)
        self.assertEqual(instances.get("personal")["mail_dir"], os.path.join(self.t, "elsewhere"))


class CurrentTest(Base):
    def test_chill_instance_env(self):
        self.assertEqual(instances.current({"CHILL_INSTANCE": "personal"}), "personal")
        with self.assertRaises(instances.UnknownInstance):
            instances.current({"CHILL_INSTANCE": "nope"})

    def test_cwd_under_root(self):
        root = self.make_root("personal")
        with open(self.cfg, "w") as handle:                                             # root_cwd 不寫死：用根目錄
            json.dump({"instances": [{"name": "personal", "panel_port": 18790, "term_port": 18791}]}, handle)
        self.assertEqual(instances.current({"PWD": os.path.join(root, "state")}), "personal")
        self.assertEqual(instances.current({"PWD": self.t}), "work")


class SpawnTest(Base):
    def test_orchestrator_settings_point_memory_into_root(self):
        root = self.make_root("personal")
        argv = orch_instance.launch_argv(instances.get("personal"), "PROMPT")
        i = argv.index("--settings")
        with open(argv[i + 1]) as handle:
            self.assertEqual(json.load(handle), {"autoMemoryDirectory": os.path.join(root, "data", "memory")})
        self.assertTrue(os.path.isdir(os.path.join(root, "data", "memory")))
        self.assertEqual(argv[-1], "PROMPT")

    def test_no_root_no_settings(self):
        self.assertNotIn("--settings", orch_instance.launch_argv(instances.get("personal"), "P"))

    def test_panel_plist_carries_instance_paths(self):
        spec = instances.get("personal")
        env = orch_instance.panel_plist(spec, python="/py")["EnvironmentVariables"]
        self.assertEqual((env["CHILL_INSTANCE"], env["ORCH_MAIL_DIR"], env["EVENT_BUS_DB"]),
                         ("personal", spec["mail_dir"], spec["bus_path"]))


if __name__ == "__main__":
    unittest.main()
