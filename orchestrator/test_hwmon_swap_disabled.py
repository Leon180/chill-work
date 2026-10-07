"""2026-10-05：swap_pct=null 停用 swap 判斷，改看 memory pressure（Leon：「swap 改成看記憶體」）。

macOS 用掉的 swap 不會主動回收，靜態百分比門檻會讓閘門在記憶體壓力 normal 時長時間關著。
"""
import unittest

import hwmon_rules as rules

HIGH_SWAP = {"pct": 97.0, "used_mb": 11916.0, "total_mb": 12288.0}
NORMAL = {"level": 1, "name": "normal"}
WARN = {"level": 2, "name": "warn"}
DISABLED = {"thresholds": {"swap_pct": None, "pressure_level_block": 2}}


class SwapDisabledTest(unittest.TestCase):
    def test_gate_ignores_swap_when_disabled(self):
        ok, _ = rules.admission_gate({"swap": HIGH_SWAP, "pressure": NORMAL}, DISABLED)
        self.assertTrue(ok)

    def test_gate_blocks_on_pressure_warn(self):
        ok, why = rules.admission_gate({"swap": HIGH_SWAP, "pressure": WARN}, DISABLED)
        self.assertFalse(ok)
        self.assertIn("memory pressure", why)

    def test_no_swap_alert_when_disabled(self):
        out = rules.breaches({"swap": HIGH_SWAP, "pressure": NORMAL}, 0, DISABLED)
        self.assertNotIn("swap", out)

    def test_pressure_warn_alerts(self):
        out = rules.breaches({"swap": HIGH_SWAP, "pressure": WARN}, 0, DISABLED)
        self.assertIn("pressure", out)

    def test_swap_still_checked_when_threshold_set(self):
        ok, _ = rules.admission_gate({"swap": HIGH_SWAP, "pressure": NORMAL}, {"thresholds": {"swap_pct": 85}})
        self.assertFalse(ok)

    def test_missing_key_keeps_default(self):
        ok, _ = rules.admission_gate({"swap": HIGH_SWAP, "pressure": NORMAL}, {"thresholds": {}})
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
