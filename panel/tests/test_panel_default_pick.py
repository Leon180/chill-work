#!/usr/bin/env python3
"""伺服端預設角色組合（panel_default_pick.py）、它送進 panel.html 的 <meta>、
以及 PANEL_WORLDS_DIR（實例共用角色素材）。

跑法：python3 -m unittest discover -s tests -p 'test_panel_default_pick.py'
全部暫存路徑；import panel 延後到測試裡（理由見 test_panel_instance.py 開頭）。
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_TMP = tempfile.mkdtemp(prefix="panel-default-pick-test-",
                        dir=os.path.join(os.environ["CLAUDE_JOB_DIR"], "tmp")
                        if os.environ.get("CLAUDE_JOB_DIR") else None)
for _key, _value in {"PANEL_ORCH_REGISTRY": os.path.join(_TMP, "dispatch-orchestrators"),
                     "PANEL_NOTES_PATH": os.path.join(_TMP, "notes", "panel-notes.json"),
                     "PANEL_TRACKING_DIR": os.path.join(_TMP, "tracking"),
                     "PANEL_PROJECTS_DIR": os.path.join(_TMP, "projects"),
                     "PANEL_JOBS_DIR": os.path.join(_TMP, "jobs"),
                     "PANEL_HEADLESS": "1"}.items():
    os.environ.setdefault(_key, _value)
if "PANEL_PORT" not in os.environ:
    with socket.socket() as _s:
        _s.bind(("127.0.0.1", 0))
        os.environ["PANEL_PORT"] = str(_s.getsockname()[1])
sys.path.insert(0, ROOT)
import panel_default_pick as dp  # noqa: E402

PICK_FILE = os.path.join(_TMP, "default-pick.json")


class _Env(unittest.TestCase):
    def setUp(self):
        # 角色素材目錄指到暫存：不然機器上真的匯入過吉伊卡娃，「沒有檔案」的預設就跟著變
        self.worlds = tempfile.mkdtemp(prefix="worlds-", dir=_TMP)
        patcher = mock.patch.dict(os.environ, {"PANEL_DEFAULT_PICK_PATH": PICK_FILE,
                                               "PANEL_WORLDS_DIR": self.worlds})
        patcher.start()
        self.addCleanup(patcher.stop)
        if os.path.exists(PICK_FILE):
            os.remove(PICK_FILE)

    def write(self, data):
        with open(PICK_FILE, "w", encoding="utf-8") as handle:
            handle.write(data if isinstance(data, str) else json.dumps(data))


class LoadTest(_Env):
    def test_missing_file_means_no_server_default(self):
        self.assertEqual(dp.load(), ({}, ""))

    def test_missing_file_with_chiikawa_assets_defaults_to_chiikawa(self):
        for actor in dp.CHIIKAWA["actorPool"]:
            os.makedirs(os.path.join(self.worlds, "actors", actor))
        self.assertEqual(dp.load(), (dp.CHIIKAWA, ""))

    def test_partial_assets_do_not_default(self):
        os.makedirs(os.path.join(self.worlds, "actors", dp.CHIIKAWA["actorPool"][0]))
        self.assertEqual(dp.load(), ({}, ""))

    def test_builtin_default_returns_copy(self):
        for actor in dp.CHIIKAWA["actorPool"]:
            os.makedirs(os.path.join(self.worlds, "actors", actor))
        got = dp.builtin_default()
        got["actorPool"].append("x")
        self.assertEqual(len(dp.CHIIKAWA["actorPool"]), 3)

    def test_chiikawa_roundtrip(self):
        self.write(dp.CHIIKAWA)
        self.assertEqual(dp.load(), (dp.CHIIKAWA, ""))

    def test_invalid_is_ignored_with_error(self):
        cases = ["{broken", [1], {"actor": "<script>"}, {"evil": "x"}, {"actorMode": "all"},
                 {"actorPool": []}, {"actorPool": ["ok"] * 13}, {"actor": 3}]
        for data in cases:
            with self.subTest(data=str(data)[:40]):
                self.write(data)
                pick, err = dp.load()
                self.assertEqual(pick, {})
                self.assertTrue(err)

    def test_meta_value_is_escaped_json(self):
        self.write(dp.CHIIKAWA)
        value = dp.meta_value()
        self.assertNotIn('"', value)
        self.assertIn("&quot;actor&quot;", value)


class PageTest(_Env):
    def test_page_injects_meta_both_layers(self):
        import panel
        self.write(dp.CHIIKAWA)
        for layer in ("local", "remote"):
            html_text = panel.page(layer)
            self.assertNotIn("__DEFAULT_PICK__", html_text)
            self.assertIn('<meta name="default-pick" content="{&quot;actor&quot;: &quot;chiikawa-motion-v1&quot;', html_text)

    def test_page_without_file_injects_empty_object(self):
        import panel
        self.assertIn('<meta name="default-pick" content="{}">', panel.page("local"))


class WorldsDirTest(unittest.TestCase):
    """USER_WORLDS_DIR 是模組常數，用子行程分別載入，才不會互相污染。"""
    def worlds_dir(self, env):
        code = "import panel_import; print(panel_import.USER_WORLDS_DIR)"
        full = {k: v for k, v in os.environ.items() if k not in ("PANEL_WORLDS_DIR", "PANEL_USER_DIR")}
        out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env={**full, **env},
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.strip()

    def test_default_is_user_dir_worlds(self):
        self.assertEqual(self.worlds_dir({"PANEL_USER_DIR": os.path.join(_TMP, "u")}),
                         os.path.join(_TMP, "u", "worlds"))

    def test_shared_worlds_dir_overrides(self):
        shared = os.path.join(_TMP, "shared-worlds")
        self.assertEqual(self.worlds_dir({"PANEL_USER_DIR": os.path.join(_TMP, "u"),
                                          "PANEL_WORLDS_DIR": shared}), shared)


if __name__ == "__main__":
    unittest.main()
