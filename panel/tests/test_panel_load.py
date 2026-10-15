"""系統負載兩層＋工作狀態只數本實例（Leon 2026-10-15）。
驗收：personal 有 5 支在等人回覆時，work 面板的工作狀態與「目前 orchestrator」不變，只有「整台電腦」那一列變。

    python3 -m unittest tests/test_panel_load.py -v
"""
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import panel_load  # noqa: E402

OWNERS = {"w0000001": "work", "w0000002": "work", "p0000001": "personal", "p0000002": "personal",
          "p0000003": "personal", "p0000004": "personal", "p0000005": "personal"}
resolve = OWNERS.get


def snap(personal_waiting):
    """capacity.snapshot(instance='work') 的形狀：awaiting_human 是全機，instance_* 只數 work。"""
    return {"instance": "work", "load1": 3.2, "cores": 10, "load_ratio": 0.32, "occupied_count": 2 + personal_waiting,
            "awaiting_human": 1 + personal_waiting, "instance_awaiting_human": 1, "instance_max_awaiting_human": None,
            "instance_occupied": 2, "instance_quota": 3,
            "hw": {"admit": True, "metrics": {"pressure": "normal", "swap": {"used_mb": 512.0, "pct": 4.0}}}}


ATTRIB = {"w0000001": (40.0, 300 * 1024), "w0000002": (10.0, 100 * 1024), "p0000001": (90.0, 900 * 1024),
          "x0000009": (5.0, 1024)}


class TwoLayerTest(unittest.TestCase):
    def test_personal_waiting_moves_only_machine_row(self):
        quiet = panel_load.view(snap(0), "work", 4, 2, resolve, ATTRIB)
        busy = panel_load.view(snap(5), "work", 4, 2, resolve, ATTRIB)
        self.assertEqual(quiet["instance"], busy["instance"])                       # 目前 orchestrator：不變
        self.assertEqual(busy["instance"]["awaiting"], 1)
        self.assertNotEqual(quiet["machine"]["awaiting_all"], busy["machine"]["awaiting_all"])
        self.assertEqual(busy["machine"]["occupied"], 7)                            # 整台電腦：所有實例合計

    def test_instance_cpu_only_own_sessions(self):
        inst = panel_load.view(snap(0), "work", 4, 2, resolve, ATTRIB)["instance"]
        self.assertEqual((inst["cpu_pct"], inst["rss_mb"], inst["sessions"]), (50.0, 400, 2))
        self.assertEqual((inst["occupied"], inst["quota"], inst["max_awaiting"]), (2, 3, 2))   # 沒自訂上限 → 全域值

    def test_unknown_is_none_not_zero(self):
        with mock.patch.object(panel_load, "_attrib", return_value=None):
            inst = panel_load.view(snap(0), "work", 4, 2, resolve)["instance"]
        self.assertEqual((inst["cpu_pct"], inst["rss_mb"], inst["sessions"]), (None, None, None))

    def test_machine_row_fields(self):
        m = panel_load.view(snap(0), "work", 4, 2, resolve, ATTRIB)["machine"]
        self.assertEqual((m["load1"], m["cores"], m["pressure"], m["swap_pct"], m["max_active"]), (3.2, 10, "normal", 4.0, 4))

    def test_single_instance_install_has_no_instance_row(self):
        legacy = {k: v for k, v in snap(0).items() if not k.startswith("instance")}
        self.assertIsNone(panel_load.view(legacy, None, 4, 2, resolve, ATTRIB)["instance"])


if __name__ == "__main__":
    unittest.main()
