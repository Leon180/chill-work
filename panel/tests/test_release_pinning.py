"""R3／R4（DESIGN-release-deploy §4）：面板經由連結（~/.chill-work/current-<實例>/panel）啟動時，
dispatch 路徑、HTML、終端機子程序都釘在連結**解析後**的那一版，不跟著之後的切換跑。

做法：在暫存目錄放一個只連到 panel/ 的連結。用 abspath 的話 dispatch 會被算成 <暫存>/dispatch（不存在 → 面板拒絕啟動）；
用 realpath 才會落在真正的 repo。
    python3 -m unittest tests/test_release_pinning.py -v
"""
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PANEL = os.path.realpath(os.path.join(HERE, os.pardir))
REPO = os.path.dirname(PANEL)

PROBE = """
import os, sys
sys.path.insert(0, {link!r})
import panel, term_pty
print(panel.DISPATCH)
print(panel.HTML_PATH)
print(os.path.realpath(term_pty.__file__))
"""


class PinningTest(unittest.TestCase):
    def test_paths_resolve_through_the_link(self):
        t = os.path.realpath(tempfile.mkdtemp(prefix="pin-"))
        link = os.path.join(t, "current-work", "panel")
        os.makedirs(os.path.dirname(link))
        os.symlink(PANEL, link)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PANEL_", "DISPATCH_DIR", "ORCH_"))}
        env.update({"PANEL_HEADLESS": "1", "PANEL_USER_DIR": os.path.join(t, "u"), "PANEL_JOBS_DIR": os.path.join(t, "j"),
                    "PANEL_DECISIONS_PATH": os.path.join(t, "d.json"), "PANEL_TRACKING_DIR": os.path.join(t, "trk"),
                    "PANEL_ORCH_REGISTRY": os.path.join(t, "reg"), "ORCH_MAIL_DIR": os.path.join(t, "m"),
                    "PANEL_NOTES_PATH": os.path.join(t, "n.json"), "PANEL_VERIFY_DIR": os.path.join(t, "v"),
                    "PANEL_PROJECTS_DIR": os.path.join(t, "p"), "PYTHONDONTWRITEBYTECODE": "1"})
        out = subprocess.run([sys.executable, "-c", PROBE.format(link=link)], capture_output=True, text=True,
                             env=env, cwd=t, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        dispatch, html, term = out.stdout.strip().splitlines()[-3:]
        self.assertEqual(os.path.realpath(dispatch), os.path.join(REPO, "dispatch"))
        self.assertEqual(os.path.dirname(html), PANEL)
        self.assertEqual(os.path.dirname(term), PANEL)


if __name__ == "__main__":
    unittest.main()
