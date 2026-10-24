#!/usr/bin/env python3
"""`orch.sh --doctor`：借用的 v1 模組在 v2 的 sys.path 下都要 import 得起來。

跑法：python3 -m unittest discover -s . -p 'test_doctor.py'

v2 的 `_run.py` 把 orchestrator/ 放在 sys.path 最前面，v1 模組裡的 `import config`
拿到的是 v2 的 config。2026-10-24 --doctor 有 5 個模組紅：record／board／pool／questions
要 `config.state_path`（v2 沒有），reconcile 在 `import config` 之前就用了它（NameError）。
inbox 的工作脈絡／分岔檢視會在執行期 lazy import reconcile／board，所以這不只是 doctor 的事。
"""
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
V1_LIB = os.path.join(os.path.dirname(HERE), "dispatch")

sys.path.insert(0, HERE)
import config  # noqa: E402


class DoctorImports(unittest.TestCase):
    def test_every_borrowed_module_imports_under_v2(self):
        out = subprocess.run([sys.executable, os.path.join(HERE, "_run.py"), "--doctor"],
                             capture_output=True, text=True, timeout=120,
                             env={**os.environ, "ORCH_V1_LIB": V1_LIB})
        errors = [line.strip() for line in out.stdout.splitlines() if "錯誤" in line]
        self.assertEqual(errors, [], out.stdout + out.stderr)


class StatePath(unittest.TestCase):
    def test_matches_dispatch_rule(self):
        """v1 與 v2 必須指到同一批狀態檔：env → state.prefix → "chill"。"""
        os.environ["CHILL_STATE_PREFIX"] = "commeet"
        try:
            self.assertEqual(config.state_path("board.json"),
                             os.path.join(os.path.expanduser("~"), ".claude", "commeet-board.json"))
        finally:
            del os.environ["CHILL_STATE_PREFIX"]

    def test_rejects_unsafe_prefix(self):
        os.environ["CHILL_STATE_PREFIX"] = "../x"
        try:
            with self.assertRaises(RuntimeError):
                config.state_path("board.json")
        finally:
            del os.environ["CHILL_STATE_PREFIX"]


if __name__ == "__main__":
    unittest.main()
