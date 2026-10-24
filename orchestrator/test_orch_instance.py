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


class DesktopKind(unittest.TestCase):
    """--kind desktop 與 adopt：orchestrator 是桌面 app 的互動 session（沒有 jobs 目錄、信箱在 chill-inbox）。"""
    SID = "cafef00d-1111-2222-3333-444444444444"

    def setUp(self):
        OrchInstance.setUp(self)
        self.sessions = os.path.join(self.home, ".claude", "sessions")
        self.chill = os.path.join(self.home, ".claude", "chill-inbox")
        os.makedirs(self.sessions)
        extra = {"ORCH_SESSIONS_DIR": self.sessions, "CHILL_INBOX_DIR": self.chill,
                 "CLAUDE_CODE_SESSION_ID": self.SID, "CLAUDE_PID": "4242"}
        patcher = mock.patch.dict(os.environ, extra)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("CLAUDE_JOB_DIR", None)
        self.session_file(kind="interactive")
        with mock.patch("sys.stdout", io.StringIO()):
            orch_instance.main(["new", "desktop", "--root", self.home, "--port", "18799", "--kind", "desktop"])

    def session_file(self, **fields):
        rec = {"pid": 4242, "sessionId": self.SID, "name": "桌面 orchestrator", "hostSessionId": "local_abc", **fields}
        with open(os.path.join(self.sessions, "4242.json"), "w", encoding="utf-8") as handle:
            json.dump(rec, handle)

    def adopt(self, name="desktop"):
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            orch_instance.main(["adopt", name])
        return out.getvalue()

    def test_new_desktop_writes_kind_and_panel_but_no_watchdog(self):
        spec = self.inst.get("desktop")
        self.assertEqual(spec["orchestrator_kind"], "desktop")
        paths = orch_instance.plist_paths(spec)
        self.assertTrue(os.path.exists(paths["panel"]))
        self.assertFalse(os.path.exists(paths["watchdog"]))
        self.assertEqual(self.inst.get("work")["orchestrator_kind"], "bg")

    def test_spawn_refuses_desktop(self):
        with self.assertRaises(SystemExit):
            orch_instance.main(["spawn", "desktop", "--dry-run"])

    def test_adopt_registers_self_and_creates_chill_inbox_only(self):
        out = self.adopt()
        self.assertEqual(self.inst.current_orchestrator("desktop"), "cafef00d")
        self.assertTrue(os.path.isdir(os.path.join(self.chill, "cafef00d")))
        self.assertFalse(os.path.exists(os.path.join(self.home, ".claude", "jobs", "cafef00d")))
        self.assertIn("claude://claude.ai/epitaxy/local_abc", out)
        self.assertEqual(self.inst.inbox_dir("cafef00d"), os.path.join(self.chill, "cafef00d"))
        owner = self.inst.owner_for_caller({"CLAUDE_CODE_SESSION_ID": self.SID, "PWD": "/"})
        self.assertEqual(owner, {"instance": "desktop", "orchestrator": "cafef00d", "parent": "cafef00d"})

    def test_adopt_twice_does_not_duplicate(self):
        self.adopt()
        self.assertIn("已經是", self.adopt())
        with open(self.inst.get("desktop")["registry"], encoding="utf-8") as handle:
            self.assertEqual(handle.read().count("cafef00d"), 1)

    def test_adopt_refuses_bg_instance(self):
        with self.assertRaises(SystemExit):
            self.adopt("work")
        self.assertNotIn("cafef00d", self.inst.registry_ids(self.inst.get("work")["registry"]))

    def test_adopt_refuses_non_interactive_session(self):
        self.session_file(kind="background")
        with self.assertRaises(SystemExit):
            self.adopt()

    def test_adopt_refuses_bg_job_env(self):
        with mock.patch.dict(os.environ, {"CLAUDE_JOB_DIR": os.path.join(self.home, "jobs", "cafef00d")}):
            with self.assertRaises(SystemExit):
                self.adopt()

    def test_adopt_refuses_without_session_env(self):
        os.environ.pop("CLAUDE_CODE_SESSION_ID")
        with self.assertRaises(SystemExit):
            self.adopt()

    def test_adopt_finds_session_file_without_pid(self):
        os.environ.pop("CLAUDE_PID")
        os.rename(os.path.join(self.sessions, "4242.json"), os.path.join(self.sessions, "9999.json"))
        self.adopt()
        self.assertEqual(self.inst.current_orchestrator("desktop"), "cafef00d")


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
