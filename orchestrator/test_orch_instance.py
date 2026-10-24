#!/usr/bin/env python3
"""orch_instance.py：新實例的設定、登記檔、plist、預設主題、prompt。全在暫存 HOME，不 launchctl。

跑法：python3 -m unittest discover -s . -p test_orch_instance.py
"""
import io
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
DISPATCH = os.path.normpath(os.path.join(HERE, os.pardir, "dispatch"))
sys.path.insert(0, HERE)
import orch_instance  # noqa: E402


class OrchInstance(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp(prefix="orchinst-")
        env = {"HOME": self.home, "ORCH_DISPATCH_DIR": DISPATCH,
               "ORCH_INSTANCES_FILE": os.path.join(self.home, ".claude", "orch-instances.json"),
               "ORCH_JOBS_DIR": os.path.join(self.home, ".claude", "jobs"),
               "ORCH_PLIST_DIR": os.path.join(self.home, "LaunchAgents"),
               "PANEL_DEFAULT_PICK_PATH": os.path.join(self.home, ".cat-cafe-panel", "default-pick.json")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.makedirs(os.path.join(self.home, ".claude"))
        self.inst = orch_instance._instances()

    def entry(self, **extra):
        return {"name": "personal", "root_cwd": self.home, "panel_port": 8790, "term_port": 8791, **extra}

    def test_upsert_is_idempotent_and_needs_force_to_change(self):
        state, path = orch_instance.upsert_instance(self.entry())
        self.assertEqual(state, "created")
        self.assertEqual(orch_instance.upsert_instance(self.entry())[0], "unchanged")
        with self.assertRaises(SystemExit):
            orch_instance.upsert_instance(self.entry(panel_port=8792, term_port=8793))
        self.assertEqual(orch_instance.upsert_instance(self.entry(panel_port=8792, term_port=8793), force=True)[0],
                         "updated")
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["instances"][0]["panel_port"], 8792)

    def test_launch_argv_carries_the_orchestrator_model(self):
        """§5.5 第 8 項：實例的 models.orchestrator 覆寫 config；沒設就不帶 --model（沿用使用者層）。"""
        orch_instance.upsert_instance(self.entry())
        argv = orch_instance.launch_argv(self.inst.get("personal"), "hi")
        self.assertNotIn("--model", argv)
        orch_instance.upsert_instance(self.entry(models={"orchestrator": "claude-opus-5-5"}), force=True)
        argv = orch_instance.launch_argv(self.inst.get("personal"), "hi")
        self.assertEqual(argv[argv.index("--model") + 1], "claude-opus-5-5")
        self.assertEqual(argv[-1], "hi")

    def test_invalid_candidate_is_not_written(self):
        with self.assertRaises(SystemExit):
            orch_instance.upsert_instance(self.entry(panel_port=8787))   # collides with work
        self.assertFalse(os.path.exists(self.inst.config_path()))

    def test_registry_created_once_with_orchestrator_id(self):
        orch_instance.upsert_instance(self.entry())
        spec = self.inst.get("personal")
        self.assertEqual(orch_instance.ensure_registry(spec, "deadbeef"), "created")
        self.assertIn("deadbeef", self.inst.registry_ids(spec["registry"]))
        self.assertTrue(orch_instance.ensure_registry(spec, "cafebabe").startswith("exists"))

    def test_plists_carry_instance_env_and_round_trip(self):
        orch_instance.upsert_instance(self.entry())
        spec = self.inst.get("personal")
        wd, panel = orch_instance.watchdog_plist(spec), orch_instance.panel_plist(spec, python="/usr/bin/python3")
        self.assertEqual(wd["EnvironmentVariables"]["ORCH_INSTANCE"], "personal")
        self.assertEqual(panel["EnvironmentVariables"]["PANEL_PORT"], "8790")
        self.assertEqual(panel["EnvironmentVariables"]["PANEL_HEADLESS"], "1")
        self.assertTrue(panel["ProgramArguments"][1].endswith(os.path.join("panel", "panel.py")))
        self.assertEqual(plistlib.loads(plistlib.dumps(panel)), panel)

    def test_extra_panel_gets_own_ports_label_log_and_tracking(self):
        spec = self.inst.get("work")
        panel = orch_instance.panel_plist(spec, python="/usr/bin/python3", port=8799,
                                          label="com.leon.cat-panel.work-chill")
        env = panel["EnvironmentVariables"]
        self.assertEqual((env["PANEL_PORT"], env["PANEL_TERM_PORT"]), ("8799", "8800"))
        self.assertEqual(panel["Label"], "com.leon.cat-panel.work-chill")
        self.assertEqual(env["PANEL_ORCH_INSTANCE"], "work")
        self.assertTrue(panel["StandardOutPath"].endswith("panel-8799.log"))           # 不跟 8787 搶同一份 log
        self.assertTrue(env["PANEL_TRACKING_DIR"].endswith("tracking-8799"))           # 不跟 8787 搶追蹤鎖
        self.assertNotIn("DISPATCH_DIR", env)        # R4：面板用 realpath 找相鄰 dispatch，把行程釘在啟動那一版

    def test_plist_cli_prints_extra_panel(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            rc = orch_instance.main(["plist", "work", "panel", "--port", "8799", "--label", "com.x.work-chill"])
        self.assertEqual(rc, 0)
        data = plistlib.loads(out.getvalue().encode())
        self.assertEqual((data["Label"], data["EnvironmentVariables"]["PANEL_PORT"]), ("com.x.work-chill", "8799"))

    def test_default_pick_is_chiikawa_and_never_overwritten(self):
        self.assertEqual(orch_instance.ensure_default_pick(), "created")
        path = orch_instance.default_pick_path()
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle)["actor"], "chiikawa-motion-v1")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write('{"actor": "mine"}')
        self.assertEqual(orch_instance.ensure_default_pick(), "exists")
        with open(path, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), {"actor": "mine"})

    def test_prompt_template_fully_rendered(self):
        orch_instance.upsert_instance(self.entry())
        text = orch_instance.render_prompt(self.inst.get("personal"))
        self.assertIn("personal", text)
        self.assertIn("8790", text)
        self.assertNotRegex(text, r"\{(name|root_cwd|panel_port|registry|decisions_path|orch_dir)\}")
        self.assertNotIn("~/orchestrator/", text)                    # 引擎工具不再指向舊的 ~/orchestrator
        self.assertIn(os.path.join(orch_instance.V2_DIR, "orch_mail.py"), text)

    def test_prompt_orch_dir_in_release_uses_instance_link(self):
        chill = tempfile.mkdtemp(prefix="orchinst-chill-")
        self.addCleanup(shutil.rmtree, chill, ignore_errors=True)
        fake = os.path.join(chill, "releases", "0.5.1+abc", "orchestrator", "orch_instance.py")
        with mock.patch.object(orch_instance, "__file__", fake), mock.patch.dict(os.environ, {"CHILL_HOME": chill}):
            os.makedirs(os.path.dirname(fake))
            self.assertEqual(orch_instance.orch_dir_for("work"), os.path.join(chill, "current-work", "orchestrator"))


class Registration(unittest.TestCase):
    """spawn 起好的 bg job 走 orchestrators.register；register／unregister 子指令轉呼叫 orchestrators.py。"""
    SID = "cafef00d-1111-2222-3333-444444444444"

    def setUp(self):
        OrchInstance.setUp(self)
        self.sessions = os.path.join(self.home, ".claude", "sessions")
        os.makedirs(self.sessions)
        extra = {"ORCH_SESSIONS_DIR": self.sessions, "CHILL_INBOX_DIR": os.path.join(self.home, ".claude", "chill-inbox"),
                 "ORCH_REGISTRATIONS_FILE": os.path.join(self.home, ".claude", "orch-registrations.json")}
        patcher = mock.patch.dict(os.environ, extra)
        patcher.start()
        self.addCleanup(patcher.stop)
        for key in ("CLAUDE_JOB_DIR", "CLAUDE_CODE_SESSION_ID", "CLAUDE_PID"):
            os.environ.pop(key, None)
        orch_instance.upsert_instance({"name": "desktop", "root_cwd": self.home, "panel_port": 18799, "term_port": 18800})
        self.orch = orch_instance._orchestrators()

    def test_spawn_registers_bg(self):
        with mock.patch.object(orch_instance, "_launch_orchestrator", return_value="0e0e0e0e"), \
                mock.patch.object(orch_instance, "_agent_state", return_value=None), \
                mock.patch("sys.stdout", io.StringIO()):
            orch_instance.main(["spawn", "desktop"])
        self.assertEqual(self.inst.current_orchestrator("desktop"), "0e0e0e0e")
        self.assertEqual(self.orch.record("0e0e0e0e")["kind"], "bg")
        self.assertEqual(self.inst.read_tag("0e0e0e0e"), "desktop")

    def test_register_subcommand_from_desktop_session(self):
        with open(os.path.join(self.sessions, f"{os.getpid()}.json"), "w") as handle:
            json.dump({"pid": os.getpid(), "sessionId": self.SID, "kind": "interactive", "name": "桌面"}, handle)
        os.environ.update({"CLAUDE_CODE_SESSION_ID": self.SID, "CLAUDE_PID": str(os.getpid())})
        with mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(orch_instance.main(["register", "desktop"]), 0)
            self.assertEqual(self.orch.kind_of("cafef00d"), "interactive")
            self.assertEqual(orch_instance.main(["unregister"]), 0)
        self.assertEqual(self.inst.current_orchestrator("desktop"), "")


class SymlinkedInstall(unittest.TestCase):
    """F5：方案 A 下 ~/orchestrator 是指向 repo 的 symlink。面板路徑要落在 repo 的 panel/，不是 symlink 旁邊。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="orchinst-link-")
        self.link = os.path.join(self.tmp, "orchestrator")
        os.symlink(HERE, self.link)
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.env = {k: v for k, v in os.environ.items() if k != "ORCH_PANEL_DIR"}
        self.real_panel = os.path.normpath(os.path.join(os.path.realpath(HERE), os.pardir, "panel"))

    def test_panel_dir_resolves_through_symlink(self):
        code = "import sys; sys.path.insert(0, sys.argv[1]); import orch_instance; print(orch_instance.PANEL_DIR)"
        out = subprocess.run([sys.executable, "-c", code, self.link], capture_output=True, text=True,
                             env=self.env, cwd=self.tmp, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), self.real_panel)
        # 對照：舊寫法（abspath）會得到 symlink 旁邊的 <tmp>/panel，那裡什麼都沒有
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "panel")))
        self.assertTrue(os.path.isfile(os.path.join(self.real_panel, "panel.py")))

    def test_wrapper_hands_python_the_physical_path(self):
        bindir = os.path.join(self.tmp, "bin")
        os.makedirs(bindir)
        stub = os.path.join(bindir, "python3")
        with open(stub, "w") as handle:
            handle.write('#!/bin/bash\nprintf "%s\\n" "$1"\n')
        os.chmod(stub, 0o755)
        env = {**self.env, "PATH": f"{bindir}:/usr/bin:/bin"}
        out = subprocess.run(["bash", os.path.join(self.link, "orch-instance"), "list"], capture_output=True,
                             text=True, env=env, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.strip(), os.path.join(os.path.realpath(HERE), "orch_instance.py"))


if __name__ == "__main__":
    unittest.main(verbosity=1)
