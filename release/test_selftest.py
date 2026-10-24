#!/usr/bin/env python3
"""selftest.py 的 T1／T3（current 路徑）、T5（多埠）、T6（hwmon）、T7（引擎連結）：全部在暫存目錄裡搭替身。

不碰真的 ~/.claude、~/.chill-work、LaunchAgents；launchctl 換成替身（CHILL_LAUNCHCTL）。
"""
import http.server
import json
import os
import plistlib
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import selftest  # noqa: E402

RELEASE = "0.5.0+aaaaaaaaaaaa"
DISPATCH_CONFIG = """import os
_PATH = __file__
def state_path(name):
    return os.path.join(os.environ["OUT_DIR"], name)
def render_worker_settings():
    return _render(os.path.dirname(os.path.abspath(__file__)))
def _render(where):
    import json
    path = os.path.join(os.environ["OUT_DIR"], "ws-" + where.replace(os.sep, "_") + ".json")
    deny = [f"Write({os.path.expanduser('~')}/.chill-work/**)"]
    with open(path, "w") as handle:
        json.dump({"permissions": {"deny": deny}}, handle)
    return path
"""
ORCH_CONFIG = """import os
_PATH = __file__
V1_LIB = os.environ.get("ORCH_V1_LIB") or os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "dispatch"))
def render_worker_settings():
    import json
    path = os.path.join(os.environ["OUT_DIR"], "ws-orch-" + os.path.dirname(os.path.abspath(__file__)).replace(os.sep, "_") + ".json")
    with open(path, "w") as handle:
        json.dump({"permissions": {"deny": [f"Write({os.path.expanduser('~')}/.chill-work/**)"]}}, handle)
    return path
"""
LAUNCHCTL_STUB = "#!/bin/bash\necho 'pid = 4242'\n"


class Base(unittest.TestCase):
    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="selftest-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.chill = os.path.join(self.home, ".chill-work")
        self.rel = os.path.join(self.chill, "releases", RELEASE)
        self.out = os.path.join(self.home, "out")
        os.makedirs(self.out)
        for comp, text in (("dispatch", DISPATCH_CONFIG), ("orchestrator", ORCH_CONFIG)):
            self.write(os.path.join(self.rel, comp, "config.py"), text)
        os.symlink(os.path.join("releases", RELEASE), os.path.join(self.chill, "current"))
        self.current = os.path.join(self.chill, "current")
        patcher = mock.patch.dict(os.environ, {"HOME": self.home, "CHILL_HOME": self.chill, "OUT_DIR": self.out})
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, path, text="", mode=None):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        if mode:
            os.chmod(path, mode)
        return path


class CurrentPath(Base):
    def test_current_root_only_when_current_points_at_this_release(self):
        self.assertEqual(selftest.current_root(RELEASE, self.chill), self.current)
        self.assertIsNone(selftest.current_root("0.4.0+bbbbbbbbbbbb", self.chill))

    def test_t1_runs_from_current_too(self):
        ok, msg = selftest.t1_imports(rel=self.rel, current=self.current)
        self.assertTrue(ok, msg)
        self.assertIn("current", msg)

    def test_t1_fails_when_current_path_breaks(self):
        broken = os.path.join(self.home, "broken")
        self.write(os.path.join(broken, "dispatch", "config.py"), "raise ImportError('boom')\n")
        self.write(os.path.join(broken, "orchestrator", "config.py"), ORCH_CONFIG)
        ok, msg = selftest.t1_imports(rel=self.rel, current=broken)
        self.assertFalse(ok)
        self.assertIn(broken, msg)

    def test_t3_current_round_ignores_inherited_orch_v1_lib(self):
        with mock.patch.dict(os.environ, {"ORCH_V1_LIB": "/nonexistent/dispatch"}):
            ok, msg = selftest.t3_settings(rel=self.rel, current=self.current)
        self.assertTrue(ok, msg)
        self.assertIn("current", msg)

    def test_t3_fails_when_v1_lib_does_not_resolve_without_env(self):
        lonely = os.path.join(self.home, "lonely")                     # 沒設 ORCH_V1_LIB 就解析到不存在的地方
        self.write(os.path.join(lonely, "dispatch", "config.py"), DISPATCH_CONFIG)
        self.write(os.path.join(lonely, "orchestrator", "config.py"),
                   ORCH_CONFIG.replace('os.path.normpath(\n    os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "dispatch"))',
                                       '"/nonexistent/dispatch"'))
        ok, msg = selftest.t3_settings(rel=self.rel, current=lonely)
        self.assertFalse(ok)
        self.assertIn("V1_LIB=/nonexistent/dispatch", msg)


class Interactive(unittest.TestCase):
    """T8：kind=interactive 的現任 orchestrator 有沒有 session。查不到只 WARN，從不 FAIL。"""
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="selftest-inter-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.sessions = os.path.join(self.tmp, "sessions")
        os.makedirs(self.sessions)
        self.reg = os.path.join(self.tmp, "reg-desk")
        self.regs = os.path.join(self.tmp, "regs.json")
        cfg = os.path.join(self.tmp, "inst.json")
        with open(cfg, "w") as handle:
            json.dump({"instances": [{"name": "desktop", "root_cwd": self.tmp, "registry": self.reg,
                                      "panel_port": 18799, "term_port": 18800}]}, handle)
        patcher = mock.patch.dict(os.environ, {"ORCH_INSTANCES_FILE": cfg, "ORCH_REGISTRATIONS_FILE": self.regs})
        patcher.start()
        self.addCleanup(patcher.stop)
        with open(self.reg, "w") as handle:
            handle.write("0d0d0d0d  # orchestrator\n")

    def kind(self, kind):
        with open(self.regs, "w") as handle:
            json.dump({"0d0d0d0d": {"id": "0d0d0d0d", "kind": kind, "instance": "desktop"}}, handle)

    def session(self, kind):
        with open(os.path.join(self.sessions, "1.json"), "w") as handle:
            json.dump({"sessionId": "0d0d0d0d-1111-2222-3333-444444444444", "kind": kind}, handle)

    def t8(self, want=("work", "desktop")):
        return selftest.t8_interactive(want, sessions_dir=self.sessions)

    def test_skip_when_current_is_bg_or_unregistered(self):
        self.assertIsNone(self.t8()[0])                 # 沒有紀錄＝bg
        self.kind("bg")
        self.assertIsNone(self.t8()[0])
        self.kind("interactive")
        self.assertIsNone(self.t8(("work",))[0])

    def test_warn_when_interactive_session_gone(self):
        self.kind("interactive")
        self.assertEqual(self.t8()[0], "warn")
        self.session("background")
        self.assertEqual(self.t8()[0], "warn")

    def test_pass_when_interactive_session_present(self):
        self.kind("interactive")
        self.session("interactive")
        self.assertIs(self.t8()[0], True)


class Ports(unittest.TestCase):
    def test_int_and_list_ports(self):
        st = {"ports": {"work": [8787, 8799], "personal": 8790, "app": 8802}}
        self.assertEqual(selftest.selftest_ports(st, ("work", "personal")), [8787, 8799, 8790])
        self.assertEqual(selftest.selftest_ports(st, ("personal",)), [8790])
        self.assertEqual(selftest.selftest_ports({}, ("work",)), [])

    def serve(self, sha):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps({"sha": sha}).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_args):
                pass
        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def test_t5_polls_every_port(self):
        good, other = self.serve("abc"), self.serve("old")
        self.assertTrue(selftest.t5_panel([good], "abc", wait_s=0)[0])
        ok, msg = selftest.t5_panel([good, other], "abc", wait_s=0)
        self.assertFalse(ok)
        self.assertIn(str(other), msg)


class Hwmon(Base):
    def setUp(self):
        super().setUp()
        self.plists = os.path.join(self.home, "LaunchAgents")
        os.makedirs(self.plists)
        stub = self.write(os.path.join(self.home, "launchctl"), LAUNCHCTL_STUB, 0o755)
        patcher = mock.patch.dict(os.environ, {"CHILL_LAUNCHCTL": stub})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.state = self.write(os.path.join(self.home, "orchestrator", "state", "hwmon", "state.json"), "{}")
        os.utime(self.state, (time.time() - 100, time.time() - 100))
        self.plist(os.path.join(self.current, "orchestrator", "hwmon.py"))

    def plist(self, script):
        with open(os.path.join(self.plists, "com.leon.hwmon.plist"), "wb") as handle:
            plistlib.dump({"Label": "com.leon.hwmon", "ProgramArguments": ["/usr/bin/python3", script, "run"]}, handle)

    def t6(self, wait_s=0, started=None):
        return selftest.t6_hwmon(["com.leon.cat-panel.work", "com.leon.hwmon"], rel=self.rel, chill=self.chill,
                                 plists=self.plists, state=self.state, wait_s=wait_s,
                                 started=time.time() + 1000 if started is None else started)

    def test_skip_when_not_restarting_hwmon(self):
        self.assertIsNone(selftest.t6_hwmon(["com.leon.cat-panel.work"])[0])

    def test_state_written_after_selftest_started_passes(self):
        ok, msg = self.t6(started=time.time() - 200)
        self.assertTrue(ok, msg)

    def test_state_advancing_within_window_passes(self):
        threading.Timer(0.5, lambda: os.utime(self.state, None)).start()
        ok, msg = self.t6(wait_s=3)
        self.assertTrue(ok, msg)

    def test_default_wait_covers_one_sample_interval(self):
        """固定 30 秒會漏掉 60 秒一次的寫入（B3 實測假失敗）：預設等 interval_s＋15。"""
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.assertEqual(selftest.hwmon_wait_s(repo), 75)

    def test_stale_state_fails(self):
        ok, msg = self.t6(wait_s=1)
        self.assertFalse(ok)
        self.assertIn("沒有更新", msg)

    def test_hwmon_running_live_orchestrator_fails(self):
        self.plist(os.path.join(self.home, "orchestrator", "hwmon.py"))
        ok, msg = self.t6(started=0)
        self.assertFalse(ok)
        self.assertIn("不在", msg)

    def test_state_file_comes_from_hwmon_config(self):
        cfg = self.write(os.path.join(self.home, "hwmon-config.json"),
                         json.dumps({"state_dir": os.path.join(self.home, "hw"), "thresholds": {}}))
        with mock.patch.dict(os.environ, {"HWMON_CONFIG": cfg}):
            self.assertEqual(selftest.hwmon_state_file(REPO), os.path.join(self.home, "hw", "state.json"))


class Engine(Base):
    def setUp(self):
        super().setUp()
        hooks = os.path.join(self.rel, "dispatch", "hooks")
        for name in ("block-cd.sh", "stop.py"):
            self.write(os.path.join(hooks, name), "#!/bin/bash\n")
        self.doctor("echo '  v1 lib    /x/dispatch'")
        skills = os.path.join(self.home, ".claude", "skills")
        os.makedirs(skills)
        os.symlink(os.path.join(self.current, "dispatch"), os.path.join(skills, "dispatch"))
        self.user_hooks = os.path.join(self.home, ".claude", "hooks")
        os.makedirs(self.user_hooks)
        os.symlink(os.path.join(skills, "dispatch", "hooks", "block-cd.sh"), os.path.join(self.user_hooks, "block-cd.sh"))
        self.write(os.path.join(self.user_hooks, "guard-content-farm-env.py"), "# 別的專案的，不歸 chill 管\n")
        self.write(os.path.join(self.user_hooks, "legacy.sh"), "#!/bin/bash\n")          # 實體 .sh 也不看
        self.settings(["python3 ~/.claude/skills/dispatch/hooks/stop.py", f"{self.user_hooks}/block-cd.sh",
                       "/usr/bin/python3 $HOME/.claude/hooks/guard-content-farm-env.py"])

    def doctor(self, body):
        self.write(os.path.join(self.rel, "orchestrator", "orch.sh"), f"#!/bin/bash\n{body}\n")

    def settings(self, commands):
        hooks = [{"type": "command", "command": c} for c in commands]
        self.write(os.path.join(self.home, ".claude", "settings.json"),
                   json.dumps({"hooks": {"Stop": [{"hooks": hooks}]}}))

    def t7(self):
        return selftest.t7_engine(rel=self.rel, home=self.home, chill=self.chill)

    def test_everything_in_release_passes(self):
        ok, msg = self.t7()
        self.assertTrue(ok, msg)
        self.assertIn("1 個 hook symlink", msg)

    def test_hook_symlink_outside_release_fails(self):
        live = self.write(os.path.join(self.home, "orchestrator", "hooks", "deliver-inbox.sh"), "#!/bin/bash\n")
        os.symlink(live, os.path.join(self.user_hooks, "deliver-inbox.sh"))
        ok, msg = self.t7()
        self.assertFalse(ok)
        self.assertIn("deliver-inbox.sh", msg)

    def test_dangling_hook_symlink_fails(self):
        os.symlink(os.path.join(self.rel, "dispatch", "hooks", "gone.sh"), os.path.join(self.user_hooks, "gone.sh"))
        self.assertFalse(self.t7()[0])

    def test_settings_hook_into_live_dispatch_fails(self):
        live = os.path.join(self.home, "live", "skills", "dispatch", "hooks")
        self.write(os.path.join(live, "notification.py"))
        self.settings([f"python3 {live}/notification.py"])
        ok, msg = self.t7()
        self.assertFalse(ok)
        self.assertIn("notification.py", msg)

    def test_doctor_reporting_missing_fails(self):
        self.doctor("echo '  v1 lib    /x/dispatch   ⚠️ 不存在'")
        ok, msg = self.t7()
        self.assertFalse(ok)
        self.assertIn("doctor", msg)


if __name__ == "__main__":
    unittest.main()
