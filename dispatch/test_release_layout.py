#!/usr/bin/env python3
"""R1（DESIGN-release-deploy §4）：從唯讀 release 執行時，config 讀 ~/.chill-work/shared/<component>/、
worker-settings 渲染到那裡；從 checkout 執行時行為不變。dispatch 與 orchestrator 兩份 config.py 都驗。

全部在暫存目錄：假的 CHILL_HOME、假的 HOME，release 目錄 chmod 唯讀。
    python3 test_release_layout.py
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, os.pardir))
OVERLAY = {"permissions": {"allow": ["Bash(make sentinel-allow)"]}}


def _ro(path):
    for dirpath, _dirs, files in os.walk(path):
        for name in files:
            os.chmod(os.path.join(dirpath, name), stat.S_IRUSR | stat.S_IRGRP)
        os.chmod(dirpath, stat.S_IRUSR | stat.S_IXUSR | stat.S_IRGRP | stat.S_IXGRP)


def _rw(path):
    for dirpath, _dirs, files in os.walk(path):
        os.chmod(dirpath, stat.S_IRWXU)
        for name in files:
            os.chmod(os.path.join(dirpath, name), stat.S_IRUSR | stat.S_IWUSR)


class Layout(unittest.TestCase):
    def setUp(self):
        self.t = os.path.realpath(tempfile.mkdtemp(prefix="rel-layout-"))
        self.home = os.path.join(self.t, "home")
        self.chill = os.path.join(self.home, ".chill-work")
        self.rel = os.path.join(self.chill, "releases", "0.0.1+abc")
        for comp, files in (("dispatch", ("config.py", "settings_overlay.py", "worker-settings.template.json")),
                            ("orchestrator", ("config.py", "worker-settings.template.json"))):
            os.makedirs(os.path.join(self.rel, comp))
            for name in files:
                shutil.copy(os.path.join(ROOT, comp, name), os.path.join(self.rel, comp, name))
            shared = os.path.join(self.chill, "shared", comp)
            os.makedirs(shared)
            shutil.copy(os.path.join(ROOT, comp, "config.example.json"), os.path.join(shared, "config.json"))
            with open(os.path.join(shared, "worker-settings.local.json"), "w") as handle:
                json.dump(OVERLAY, handle)
        _ro(self.rel)
        self.addCleanup(lambda: (_rw(self.t), shutil.rmtree(self.t, ignore_errors=True)))

    def run_py(self, comp_dir, code, extra_env=None):
        env = {**os.environ, "HOME": self.home, "CHILL_HOME": self.chill, "PYTHONDONTWRITEBYTECODE": "1",
               "ORCH_V1_LIB": os.path.join(self.rel, "dispatch"), **(extra_env or {})}
        env.pop("CHILL_STATE_PREFIX", None)
        out = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {comp_dir!r}); import config; {code}"],
                             capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return out.stdout.strip()

    def test_release_reads_shared_and_renders_outside(self):
        for comp in ("dispatch", "orchestrator"):
            with self.subTest(comp=comp):
                cdir = os.path.join(self.rel, comp)
                shared = os.path.join(self.chill, "shared", comp)
                self.assertEqual(self.run_py(cdir, "print(config.in_release())"), "True")
                self.assertEqual(self.run_py(cdir, "print(config._PATH)"), os.path.join(shared, "config.json"))
                out = self.run_py(cdir, "print(config.render_worker_settings())")
                self.assertEqual(out, os.path.join(shared, "worker-settings.json"))
                with open(out, encoding="utf-8") as handle:
                    data = json.load(handle)
                self.assertIn("Bash(make sentinel-allow)", data["permissions"]["allow"])     # 疊加層讀 shared 的
                self.assertNotIn("{home}", json.dumps(data))
                self.assertFalse(os.path.exists(os.path.join(cdir, "worker-settings.json")))  # release 沒被寫

    def test_checkout_unchanged(self):
        """對照組：同樣的程式碼放在 releases 外面 → 一切在程式碼旁邊（跟以前一樣）。"""
        co = os.path.join(self.t, "checkout", "dispatch")
        shutil.copytree(os.path.join(self.rel, "dispatch"), co)
        _rw(co)
        shutil.copy(os.path.join(ROOT, "dispatch", "config.example.json"), os.path.join(co, "config.json"))
        self.assertEqual(self.run_py(co, "print(config.in_release())"), "False")
        self.assertEqual(self.run_py(co, "print(config.render_worker_settings())"), os.path.join(co, "worker-settings.json"))

    def test_symlinked_current_still_counts_as_release(self):
        """live 路徑是經由 current 連結進來的（~/.claude/skills/dispatch → ~/.chill-work/current/dispatch）。"""
        os.symlink(self.rel, os.path.join(self.chill, "current"))
        link = os.path.join(self.home, "skills-dispatch")
        os.symlink(os.path.join(self.chill, "current", "dispatch"), link)
        shared = os.path.join(self.chill, "shared", "dispatch")
        self.assertEqual(self.run_py(link, "print(config._PATH)"), os.path.join(shared, "config.json"))

    def test_state_prefix_from_shared_config(self):
        """遷移陷阱（§3）：shared config 設 state.prefix=commeet → 沿用 ~/.claude/commeet-*，不會分叉到 chill-*。"""
        path = os.path.join(self.chill, "shared", "dispatch", "config.json")
        _rw(os.path.dirname(path))
        with open(path, encoding="utf-8") as handle:
            cfg = json.load(handle)
        cfg["state"] = {"prefix": "commeet"}
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(cfg, handle)
        got = self.run_py(os.path.join(self.rel, "dispatch"), "print(config.state_path('board-events.jsonl'))")
        self.assertEqual(got, os.path.join(self.home, ".claude", "commeet-board-events.jsonl"))

    def add_files(self, comp, *names):
        _rw(self.rel)
        for name in names:
            shutil.copy(os.path.join(ROOT, comp, name), os.path.join(self.rel, comp, name))
        _ro(self.rel)

    def test_v1_lib_through_symlinked_engine_dir(self):
        """~/orchestrator 換成指向 release 的連結、又沒設 v1.lib_dir 時，V1_LIB 要是 release 裡真的 dispatch，不是 ~/dispatch。"""
        link = os.path.join(self.home, "orchestrator")
        os.symlink(os.path.join(self.rel, "orchestrator"), link)
        got = self.run_py(link, "print(config.V1_LIB)", {"ORCH_V1_LIB": ""})
        self.assertEqual(got, os.path.join(self.rel, "dispatch"))

    def test_handoff_read_from_private_dir(self):
        """HANDOFF-static.md 不進 repo：release 裡要讀 shared/<component>/ 那份。"""
        self.add_files("dispatch", "inbox.py")
        self.add_files("orchestrator", "_run.py")
        for comp in ("dispatch", "orchestrator"):
            shared = os.path.join(self.chill, "shared", comp)
            _rw(shared)
            with open(os.path.join(shared, "HANDOFF-static.md"), "w", encoding="utf-8") as handle:
                handle.write("{{BOARD}}\n")
        got = self.run_py(os.path.join(self.rel, "dispatch"), "import inbox; print(inbox.static_handoff())")
        self.assertEqual(got, os.path.join(self.chill, "shared", "dispatch", "HANDOFF-static.md"))
        got = self.run_py(os.path.join(self.rel, "orchestrator"), "import _run; print(_run._handoff_path())")
        self.assertEqual(got, os.path.join(self.chill, "shared", "orchestrator", "HANDOFF-static.md"))

    def test_handoff_falls_back_to_code_dir(self):
        """checkout（不在 release 裡）：跟以前一樣讀程式碼旁邊那份。"""
        co = os.path.join(self.t, "checkout", "dispatch")
        shutil.copytree(os.path.join(self.rel, "dispatch"), co)
        _rw(co)
        for name in ("config.example.json", "inbox.py"):
            shutil.copy(os.path.join(ROOT, "dispatch", name), os.path.join(co, "config.json" if name.endswith(".json") else name))
        with open(os.path.join(co, "HANDOFF-static.md"), "w", encoding="utf-8") as handle:
            handle.write("x\n")
        self.assertEqual(self.run_py(co, "import inbox; print(inbox.static_handoff())"), os.path.join(co, "HANDOFF-static.md"))


class DenyTest(unittest.TestCase):
    """R5：worker 不准寫 ~/.chill-work（release 與 shared 設定）。兩份樣板都要有，dispatch.sh／orch.sh 的驗證也要求。"""

    def test_templates_deny_chill_home(self):
        for comp in ("dispatch", "orchestrator"):
            with open(os.path.join(ROOT, comp, "worker-settings.template.json"), encoding="utf-8") as handle:
                deny = set(json.load(handle)["permissions"]["deny"])
            with self.subTest(comp=comp):
                self.assertTrue({"Write({home}/.chill-work/**)", "Edit({home}/.chill-work/**)"} <= deny)

    def test_validators_require_it(self):
        for rel in ("dispatch/dispatch.sh", "orchestrator/orch.sh"):
            with open(os.path.join(ROOT, rel), encoding="utf-8") as handle:
                self.assertIn('f"Write({home}/.chill-work/**)"', handle.read(), rel)


if __name__ == "__main__":
    unittest.main()
