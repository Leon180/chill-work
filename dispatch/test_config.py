#!/usr/bin/env python3
"""config.state_path：狀態檔前綴集中一處（cutover 時沿用舊檔的唯一開關）。

跑法：python3 test_config.py（需先有 config.json；CI 從 config.example.json 複製）
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config  # noqa: E402


class StatePath(unittest.TestCase):
    def test_default_prefix_from_config_or_chill(self):
        with mock.patch.dict(os.environ, {"CHILL_STATE_PREFIX": ""}):
            got = config.state_path("board.json")
        expected_prefix = config.get("state.prefix", "chill")
        self.assertEqual(got, os.path.join(os.path.expanduser("~"), ".claude", f"{expected_prefix}-board.json"))

    def test_env_overrides_config(self):
        with mock.patch.dict(os.environ, {"CHILL_STATE_PREFIX": "legacy"}):
            self.assertTrue(config.state_path("pool.json").endswith(os.path.join(".claude", "legacy-pool.json")))

    def test_rejects_path_traversal_prefix(self):
        for bad in ("../x", "a/b", "a b", "~"):
            with mock.patch.dict(os.environ, {"CHILL_STATE_PREFIX": bad}):
                with self.assertRaises(RuntimeError):
                    config.state_path("pool.json")

    def test_modules_share_one_prefix(self):
        """搬到 state_path 的模組不得再自己寫死檔名（防回歸：抽取時就是各自改名才散掉的）。"""
        here = os.path.dirname(os.path.abspath(__file__))
        for name in ("board.py", "pool.py", "questions.py", "reconcile.py", "token_audit.py",
                     os.path.join("hooks", "_common.py")):
            with open(os.path.join(here, name), encoding="utf-8") as handle:
                text = handle.read()
            self.assertIn("state_path(", text, name)
            self.assertNotIn("example-board", text, name)


if __name__ == "__main__":
    unittest.main(verbosity=1)
