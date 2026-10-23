#!/usr/bin/env python3
"""example 設定檔＝程式預設值（各元件 config.DEFAULTS），兩個元件共用的 key 也一致。

預設值以前散在 capacity.py／control.py／panel.py／branch_rules.py 各寫一次，example 又是另一套，
三方漂移到 load 上限 2.0 對 1.2、steer 開對關都有（2026-10-24 盤點）。現在只改 DEFAULTS 一處，這支擋分岔。
"""
import importlib.util
import json
import os
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
COMPONENTS = ("dispatch", "orchestrator")


def _load(component):
    spec = importlib.util.spec_from_file_location(f"{component}_config", os.path.join(ROOT, component, "config.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _walk(node, key):
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            raise KeyError(key)
        node = node[part]
    return node


def _plain(value):
    return list(value) if isinstance(value, (list, tuple)) else value


class ExampleMatchesDefaults(unittest.TestCase):
    def test_example_equals_defaults(self):
        for component in COMPONENTS:
            module = _load(component)
            with open(os.path.join(ROOT, component, "config.example.json"), encoding="utf-8") as handle:
                example = json.load(handle)
            for key, want in module.DEFAULTS.items():
                with self.subTest(component=component, key=key):
                    self.assertEqual(_plain(_walk(example, key)), _plain(want))

    def test_shared_keys_agree_across_components(self):
        dispatch, orchestrator = (_load(c).DEFAULTS for c in COMPONENTS)
        shared = set(dispatch) & set(orchestrator)
        self.assertTrue(shared)
        for key in shared:
            self.assertEqual(_plain(dispatch[key]), _plain(orchestrator[key]), key)

    def test_setting_falls_back_to_defaults(self):
        for component in COMPONENTS:
            module = _load(component)
            with mock.patch.object(module, "load", return_value={}):
                for key, want in module.DEFAULTS.items():
                    self.assertEqual(module.setting(key), want)
            with self.assertRaises(KeyError):
                module.setting("no.such.key")                         # 沒登記的 key 不准用 setting()

    def test_setting_prefers_config_value(self):
        module = _load("dispatch")
        with mock.patch.object(module, "load", return_value={"capacity": {"max_active_workers": 9}}):
            self.assertEqual(module.setting("capacity.max_active_workers"), 9)


if __name__ == "__main__":
    unittest.main()
