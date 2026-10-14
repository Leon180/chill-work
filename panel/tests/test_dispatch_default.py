"""F6（CUTOVER-PLAN §4）：沒設 DISPATCH_DIR 時，面板各處找的 dispatch 都是 repo 裡相鄰的 dispatch/。

2026-10-14 前 panel.py 已改成相鄰目錄，panel_restore_run.py 與 tracking_measure.py 還指著已安裝的
~/.claude/skills/dispatch——同一個面板的「喚醒」與「量測」會跑到另一份程式碼。
"""
import os
import re
import subprocess
import sys
import tempfile
import unittest

PANEL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ADJACENT = os.path.normpath(os.path.join(PANEL, os.pardir, "dispatch"))


def _value(module, attr, env_extra=None):
    env = {k: v for k, v in os.environ.items() if k not in ("DISPATCH_DIR", "PANEL_DISPATCH_SH")}
    env.update(env_extra or {})
    code = f"import sys; sys.path.insert(0, {PANEL!r}); import {module}; print({module}.{attr})"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env,
                         cwd=tempfile.gettempdir(), timeout=30)
    if out.returncode != 0:
        raise AssertionError(out.stderr)
    return out.stdout.strip()


class DispatchDefault(unittest.TestCase):
    def test_restore_run_uses_adjacent_dispatch(self):
        self.assertEqual(_value("panel_restore_run", "DISPATCH_SH"), os.path.join(ADJACENT, "dispatch.sh"))

    def test_tracking_measure_uses_adjacent_dispatch(self):
        self.assertEqual(_value("tracking_measure", "DISPATCH"), ADJACENT)

    def test_env_still_overrides(self):
        """對照組：DISPATCH_DIR 有設就照設定走（預設改了，覆寫的路沒斷）。"""
        self.assertEqual(_value("tracking_measure", "DISPATCH", {"DISPATCH_DIR": "/elsewhere"}), "/elsewhere")
        self.assertEqual(_value("panel_restore_run", "DISPATCH_SH", {"DISPATCH_DIR": "/elsewhere"}),
                         "/elsewhere/dispatch.sh")

    def test_no_installed_skill_path_as_default(self):
        """panel/ 底下的程式碼不再把 ~/.claude/skills/dispatch 當 DISPATCH 預設。"""
        pattern = re.compile(r"DISPATCH.*skills/dispatch")
        for name in sorted(os.listdir(PANEL)):
            if not name.endswith(".py"):
                continue
            with open(os.path.join(PANEL, name), encoding="utf-8") as handle:
                for number, line in enumerate(handle, 1):
                    code = line.split("#", 1)[0]
                    with self.subTest(file=name, line=number):
                        self.assertIsNone(pattern.search(code), f"{name}:{number}: {line.strip()}")


if __name__ == "__main__":
    unittest.main()
