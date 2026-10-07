#!/usr/bin/env python3
"""orch_instance.py：新實例的設定、登記檔、plist、預設主題、prompt。全在暫存 HOME，不 launchctl。

跑法：python3 -m unittest discover -s . -p test_orch_instance.py
"""
import json
import os
import plistlib
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
DISPATCH = os.path.normpath(os.path.join(HERE, os.pardir, "dispatch"))
sys.path.insert(0, HERE)
import orch_instance  # noqa: E402


class OrchInstance(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="orchinst-")
        env = {"HOME": self.home, "ORCH_DISPATCH_DIR": DISPATCH,
               "ORCH_INSTANCES_FILE": os.path.join(self.home, ".claude", "orch-instances.json"),
               "ORCH_JOBS_DIR": os.path.join(self.home, ".claude", "jobs"),
               "ORCH_PLIST_DIR": os.path.join(self.home, "LaunchAgents"),
               "PANEL_DEFAULT_PICK_PATH": os.path.join(self.home, ".cat-cafe-panel", "default-pick.json")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.makedirs(os.path.join(self.home, ".claude"))
        self.inst = orch_instance._instances()

    def entry(self, **extra):
        return {"name": "personal", "root_cwd": self.home, "panel_port": 8790, "term_port": 8791, **extra}

    def test_upsert_is_idempotent_and_needs_force_to_change(self):
        state, path = orch_instance.upsert_instance(self.entry())
        self.assertEqual(state, "created")
        self.assertEqual(orch_instance.upsert_instance(self.entry())[0], "unchanged")
        with self.assertRaises(SystemExit):
            orch_instance.upsert_instance(self.entry(panel_port=8792, term_port=8793))
        self.assertEqual(orch_instance.upsert_instance(self.entry(panel_port=8792, term_port=8793), force=True)[0],
                         "updated")
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["instances"][0]["panel_port"], 8792)

    def test_invalid_candidate_is_not_written(self):
        with self.assertRaises(SystemExit):
            orch_instance.upsert_instance(self.entry(panel_port=8787))   # collides with work
        self.assertFalse(os.path.exists(self.inst.config_path()))

    def test_registry_created_once_with_orchestrator_id(self):
        orch_instance.upsert_instance(self.entry())
        spec = self.inst.get("personal")
        self.assertEqual(orch_instance.ensure_registry(spec, "deadbeef"), "created")
        self.assertIn("deadbeef", self.inst.registry_ids(spec["registry"]))
        self.assertTrue(orch_instance.ensure_registry(spec, "cafebabe").startswith("exists"))

    def test_plists_carry_instance_env_and_round_trip(self):
        orch_instance.upsert_instance(self.entry())
        spec = self.inst.get("personal")
        wd, panel = orch_instance.watchdog_plist(spec), orch_instance.panel_plist(spec, python="/usr/bin/python3")
        self.assertEqual(wd["EnvironmentVariables"]["ORCH_INSTANCE"], "personal")
        self.assertEqual(panel["EnvironmentVariables"]["PANEL_PORT"], "8790")
        self.assertEqual(panel["EnvironmentVariables"]["PANEL_HEADLESS"], "1")
        self.assertTrue(panel["ProgramArguments"][1].endswith(os.path.join("panel", "panel.py")))
        self.assertEqual(plistlib.loads(plistlib.dumps(panel)), panel)

    def test_default_pick_is_chiikawa_and_never_overwritten(self):
        self.assertEqual(orch_instance.ensure_default_pick(), "created")
        path = orch_instance.default_pick_path()
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["actor"], "chiikawa-motion-v1")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write('{"actor": "mine"}')
        self.assertEqual(orch_instance.ensure_default_pick(), "exists")
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"actor": "mine"})

    def test_prompt_template_fully_rendered(self):
        orch_instance.upsert_instance(self.entry())
        text = orch_instance.render_prompt(self.inst.get("personal"))
        self.assertIn("personal", text)
        self.assertIn("8790", text)
        self.assertNotRegex(text, r"\{(name|root_cwd|panel_port|registry|decisions_path)\}")


if __name__ == "__main__":
    unittest.main(verbosity=1)
