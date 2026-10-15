#!/usr/bin/env python3
"""F1（CUTOVER-PLAN §4）：用**執行者真實的 $HOME** 渲染樣板，dispatch.sh／orch.sh 內嵌的 deny 驗證器必須放行。

k2 harness 用的是暫存 HOME；這裡補「換成本機真實家目錄也成立」那一半——2026-10-14 前驗證器
寫死 /Users/me，而 harness 把樣板也渲染成 /Users/me，兩邊一起錯所以測試是綠的。
只渲染到暫存檔、只以子行程跑驗證器那一段 Python，不碰 ~/.claude。

跑法：python3 test_validator_home.py
"""
import os
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
ORCH = os.path.join(REPO, "orchestrator")


def _read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def _validator(script):
    """取出 <<'VALIDATE' … VALIDATE 之間的 Python（就是派工時實際跑的那段）。"""
    lines = _read(script).splitlines()
    start = next(i for i, l in enumerate(lines) if "<<'VALIDATE'" in l)
    end = next(i for i in range(start + 1, len(lines)) if lines[i].strip() == "VALIDATE")
    return "\n".join(lines[start + 1:end]) + "\n"


def _run_validator(script, template, render_home, env_home):
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as out:
        out.write(_read(template).replace("{home}", render_home))
    try:
        env = {**os.environ, "HOME": env_home}
        return subprocess.run(["python3", "-", out.name], input=_validator(script), text=True,
                              capture_output=True, env=env, timeout=30)
    finally:
        os.unlink(out.name)


class ValidatorAcceptsRealHome(unittest.TestCase):
    CASES = (
        (os.path.join(HERE, "dispatch.sh"), os.path.join(HERE, "worker-settings.template.json")),
        (os.path.join(ORCH, "orch.sh"), os.path.join(ORCH, "worker-settings.template.json")),
    )

    def setUp(self):
        self.home = os.path.expanduser("~")      # 執行者真實的家目錄（Leon 的機器上就是他的 $HOME）

    def test_real_home_render_passes(self):
        for script, template in self.CASES:
            with self.subTest(script=os.path.relpath(script, REPO)):
                r = _run_validator(script, template, self.home, self.home)
                self.assertEqual(r.returncode, 0, r.stderr)

    def test_mismatched_home_is_rejected(self):
        """對照組：驗證器真的在比對家目錄（不然上面那條綠燈沒有意義）。"""
        other = os.path.join(tempfile.gettempdir(), "not-this-home")
        for script, template in self.CASES:
            with self.subTest(script=os.path.relpath(script, REPO)):
                r = _run_validator(script, template, other, self.home)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("deny 規則缺少", r.stderr)


if __name__ == "__main__":
    unittest.main()
