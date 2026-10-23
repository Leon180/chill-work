#!/usr/bin/env python3
"""dispatch capacity 的硬體閘門測試（chill-work：閘門已內建在 dispatch/capacity.py，不再走 patch）。

capacity.py 只複製到暫存目錄、不改原檔；它 import 的 config 換成暫存目錄裡的 stub（全部回預設值）。
"""
import ast
import importlib
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SOURCE = os.path.expanduser(os.environ.get("HWGATE_CAPACITY_SRC") or
                            os.path.join(HERE, os.pardir, "dispatch", "capacity.py"))



def _real_defaults():
    """dispatch/config.py 的 DEFAULTS（只解析、不執行）：替身的「預設值」要跟真的一模一樣。"""
    path = os.path.join(os.path.dirname(SOURCE), "config.py")
    with open(path, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "DEFAULTS" for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError(f"{path} 沒有 DEFAULTS")


STUB_CONFIG = ("def get(path, default=None):\n    return default\n"
               f"DEFAULTS = {_real_defaults()!r}\n"
               "def setting(path):\n    return DEFAULTS[path]\n")


def normal_snap(**over):
    return {"busy_count": 0, "busy_workers": [], "load1": 2.0, "cores": 10, "load_ratio": 0.2,
            "quarantined": [], "occupied_count": 0, "excluded_closed": [], "excluded_orchestrator": [],
            "awaiting_human": None, **over}


class PatchedCapacityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="hwgate-")
        shutil.copy(SOURCE, os.path.join(cls.tmp, "capacity.py"))
        with open(os.path.join(cls.tmp, "config.py"), "w", encoding="utf-8") as handle:
            handle.write(STUB_CONFIG)
        sys.path.insert(0, cls.tmp)
        for name in ("capacity", "config"):
            sys.modules.pop(name, None)
        cls.capacity = importlib.import_module("capacity")
        # 這裡測的是硬體閘門。核心預算（budget_ok）依機器核數：GitHub macOS runner 只有 3 核，預設值會被判「設定超賣」
        # 而在硬體閘門之前就拒派（2026-10-15 PR #3 CI 紅的原因）。預算另有自己的測試，這裡固定放行。
        cls.capacity.budget_ok = lambda: (True, "stub：預算不在這支測試的範圍")

    @classmethod
    def tearDownClass(cls):
        sys.path.remove(cls.tmp)
        for name in ("capacity", "config"):
            sys.modules.pop(name, None)
        shutil.rmtree(cls.tmp)

    def test_gate_is_integrated(self):
        self.assertTrue(callable(getattr(self.capacity, "_hw_gate", None)))

    def test_load_ok_but_swap_high_is_queued(self):
        hw = {"admit": False, "reason": "硬體閘門：swap 92.7% > 85%（11396M/12288M）——即使 load 正常也先排隊", "metrics": {}}
        ok, why, _ = self.capacity.admit(snap=normal_snap(hw=hw))
        self.assertFalse(ok)
        self.assertIn("swap 92.7% > 85%", why)

    def test_hw_ok_admits(self):   # 上面拒派的對照組
        ok, why, _ = self.capacity.admit(snap=normal_snap(hw={"admit": True, "reason": "", "metrics": {}}))
        self.assertTrue(ok, why)
        self.assertNotIn("硬體閘門", why)

    def test_unreadable_metric_admits_with_note(self):
        hw = {"admit": True, "reason": "硬體閘門未讀到：swap 讀不到", "metrics": {}}
        ok, why, _ = self.capacity.admit(snap=normal_snap(hw=hw))
        self.assertTrue(ok)
        self.assertIn("swap 讀不到", why)

    def test_high_load_reason_still_wins(self):
        hw = {"admit": False, "reason": "硬體閘門：swap", "metrics": {}}
        ok, why, _ = self.capacity.admit(snap=normal_snap(load1=15.0, load_ratio=1.5, hw=hw))
        self.assertFalse(ok)
        self.assertIn("load 15.0", why)

    def test_old_snapshot_without_hw_unchanged(self):
        ok, _why, _ = self.capacity.admit(snap=normal_snap())
        self.assertTrue(ok)

    def test_hw_gate_uses_shared_config(self):
        cfg_path = os.path.join(self.tmp, "hwmon-config.json")
        with open(os.path.join(HERE, "hwmon-config.json"), encoding="utf-8") as handle:
            cfg = json.load(handle)
        # 門檻 -1%：任何 swap 讀數都越線 ⇒ 證明 admission() 讀的是 HWMON_CONFIG 這一份（capacity 呼叫的就是它）
        cfg["thresholds"]["swap_pct"] = -1
        with open(cfg_path, "w", encoding="utf-8") as handle:
            json.dump(cfg, handle)
        old = os.environ.get("HWMON_CONFIG")
        os.environ["HWMON_CONFIG"] = cfg_path
        old_py = self.capacity._HWMON_PY
        self.capacity._HWMON_PY = os.path.join(HERE, "hwmon.py")
        try:
            module = self._load_hwmon()
            ok, why, _ = module.admission(runner=lambda args, timeout=20: {
                "vm.swapusage": "total = 100.00M  used = 1.00M  free = 99.00M",
                "kern.memorystatus_vm_pressure_level": "1"}.get(args[-1]))
            self.assertFalse(ok)
            self.assertIn("> -1%", why)
        finally:
            self.capacity._HWMON_PY = old_py
            if old is None:
                os.environ.pop("HWMON_CONFIG", None)
            else:
                os.environ["HWMON_CONFIG"] = old

    def _load_hwmon(self):
        spec = importlib.util.spec_from_file_location("hwmon_under_test", os.path.join(HERE, "hwmon.py"))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_missing_hwmon_refuses_visibly(self):
        old_py = self.capacity._HWMON_PY
        self.capacity._HWMON_PY = os.path.join(self.tmp, "does-not-exist.py")
        try:
            hw = self.capacity._hw_gate()
        finally:
            self.capacity._HWMON_PY = old_py
        self.assertFalse(hw["admit"])
        self.assertIn("硬體閘門載入失敗", hw["reason"])
        ok, why, _ = self.capacity.admit(snap=normal_snap(hw=hw))
        self.assertFalse(ok)
        self.assertIn("載入失敗", why)


if __name__ == "__main__":
    unittest.main()
