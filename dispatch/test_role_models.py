#!/usr/bin/env python3
"""按角色的 model（DESIGN-stage-dag §5.5 第 8 項）：instances.model(角色, 實例)。

跑法：python3 test_role_models.py
順序：實例的 models 覆寫 → config models.<角色> → ""（不帶 --model，沿用使用者層）。
dispatch.sh 帶 --model 的端到端案例在 test_k2.py D9；orchestrator 那側在 orchestrator/test_orch_instance.py。
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import config  # noqa: E402
import instances  # noqa: E402


class RoleModels(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="models-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.file = os.path.join(self.tmp, "orch-instances.json")
        patcher = mock.patch.dict(os.environ, {"ORCH_INSTANCES_FILE": self.file, "HOME": self.tmp})
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, rows):
        with open(self.file, "w") as handle:
            json.dump({"instances": rows}, handle)

    def test_default_is_empty_so_no_flag(self):
        with mock.patch.object(config, "load", return_value={}):
            for role in instances.ROLES:
                self.assertEqual(instances.model(role), "")

    def test_config_value_then_instance_override(self):
        self.write([{"name": "work"}, {"name": "app", "root_cwd": self.tmp, "panel_port": 8802, "term_port": 8803,
                                       "models": {"worker": "claude-haiku-5-5"}}])
        cfg = {"models": {"worker": "claude-sonnet-5-5", "orchestrator": "claude-opus-5-5[1m]"}}
        with mock.patch.object(config, "load", return_value=cfg):
            self.assertEqual(instances.model("worker", "work"), "claude-sonnet-5-5")
            self.assertEqual(instances.model("worker", "app"), "claude-haiku-5-5")
            self.assertEqual(instances.model("orchestrator", "app"), "claude-opus-5-5[1m]")

    def test_unknown_role_is_an_error(self):
        with self.assertRaises(ValueError):
            instances.model("reviewer")

    def test_bad_values_are_rejected(self):
        self.write([{"name": "work", "models": {"worker": "x; rm -rf ~"}}])
        with self.assertRaises(instances.InstanceConfigError):
            instances.load()
        self.write([{"name": "work", "models": {"judge": "sonnet"}}])
        with self.assertRaises(instances.InstanceConfigError):
            instances.load()
        with mock.patch.object(config, "load", return_value={"models": {"worker": "--dangerously-skip"}}):
            with self.assertRaises(ValueError):
                instances.model("worker")


if __name__ == "__main__":
    unittest.main()
