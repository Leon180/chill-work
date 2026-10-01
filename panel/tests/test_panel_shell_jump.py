#!/usr/bin/env python3
"""右欄 shell 分頁與「分頁第一次打開就自動連線」（2026-09-15）的伺服器端單元測試。

跑法：python3 -m unittest tests.test_panel_shell_jump

隔離同 tests/test_panel_orch.py：登記檔、便條、追蹤、jobs、sessions 全指到暫存；
**不跑 claude、不跑 ps**——判定的來源一律注入。每一組「應該擋下」都配一個「應該會過」的對照組。
"""
import os
import socket
import sys
import tempfile
import unittest
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="panel-shell-jump-test-",
                        dir=os.path.join(os.environ["CLAUDE_JOB_DIR"], "tmp")
                        if os.environ.get("CLAUDE_JOB_DIR") else None)
os.environ["PANEL_ORCH_REGISTRY"] = os.path.join(_TMP, "dispatch-orchestrators")
os.environ["PANEL_NOTES_PATH"] = os.path.join(_TMP, "notes", "panel-notes.json")
os.environ["PANEL_TRACKING_DIR"] = os.path.join(_TMP, "tracking")
os.environ["PANEL_PROJECTS_DIR"] = os.path.join(_TMP, "projects")
os.environ["PANEL_JOBS_DIR"] = os.path.join(_TMP, "jobs")
os.environ["PANEL_SESSIONS_DIR"] = os.path.join(_TMP, "sessions")
os.environ["PANEL_HEADLESS"] = "1"
with socket.socket() as _s:
    _s.bind(("127.0.0.1", 0))
    os.environ["PANEL_PORT"] = str(_s.getsockname()[1])
with open(os.environ["PANEL_ORCH_REGISTRY"], "w", encoding="utf-8") as _fh:
    _fh.write("0a1b2c3d  # orchestrator\n")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import panel            # noqa: E402
import panel_term_auto  # noqa: E402
import term             # noqa: E402
import term_pty         # noqa: E402

SID = "feedbeef"
UUID = "feedbeef-3456-4789-8abc-def012345678"
START = "Wed Sep  2 03:06:12 2026"


def ps_line(pid, args, start=START, ppid=1):
    return f"{pid:>6} {ppid:>5} {start}   0.0  12345   01:02:03 {args}"


SESSION = {"id": SID, "uuid": UUID, "registry": [{"pid": 4242, "proc_start": START}]}
RUNNING = ps_line(4242, "/Users/x/.local/bin/claude --bg-worker") + "\n"


class JudgeTest(unittest.TestCase):
    """「此刻有行程在跑」：不論在不在等權限。資料不足是 None，不是 False 也不是 True。"""

    def test_running_is_true(self):
        verdict, why = panel_term_auto.judge(SID, SESSION, RUNNING, "")
        self.assertIs(verdict, True, why)

    def test_process_gone_is_false_so_it_is_never_woken(self):
        """突變「拿掉行程在跑」要讓這條變紅：attach 會把停下的 session 叫回來。"""
        other = ps_line(9999, "/usr/bin/some-other-thing") + "\n"
        verdict, why = panel_term_auto.judge(SID, SESSION, other, "")
        self.assertIs(verdict, False)
        self.assertIn("叫醒", why)
        self.assertIs(panel_term_auto.judge(SID, dict(SESSION, registry=[]), RUNNING, "")[0], False,
                      "沒有 sessions 登記檔也沒有前景 --resume，不算在跑")

    def test_pid_reused_by_another_process_is_false(self):
        reused = ps_line(4242, "/Users/x/.local/bin/claude --bg-worker", start="Thu Sep  3 09:00:00 2026") + "\n"
        self.assertIs(panel_term_auto.judge(SID, SESSION, reused, "")[0], False)
        not_claude = ps_line(4242, "/bin/zsh -l") + "\n"
        self.assertIs(panel_term_auto.judge(SID, SESSION, not_claude, "")[0], False)

    def test_unreadable_ps_is_unknown(self):
        self.assertIsNone(panel_term_auto.judge(SID, SESSION, "", "ps failed (OSError)")[0])

    def test_foreground_resume_process_counts_as_running(self):
        resume = ps_line(5151, f"/Users/x/.local/bin/claude --resume {UUID} --print") + "\n"
        self.assertIs(panel_term_auto.judge(SID, dict(SESSION, registry=[]), resume, "")[0], True)


class SourcesTest(unittest.TestCase):
    def test_registry_uuid_or_job_uuid_is_used(self):
        class S:
            registry = staticmethod(lambda: {})
            job = staticmethod(lambda sid: {"sessionId": UUID})
            ps = staticmethod(lambda: (ps_line(5151, f"claude --resume {UUID}") + "\n", ""))
        self.assertIs(panel_term_auto.process_live(SID, S)[0], True, "沒有登記檔時用 job 的 sessionId 找前景 --resume")

        class R(S):
            registry = staticmethod(lambda: {SID: {"uuid": UUID, "registry": SESSION["registry"]}})
            ps = staticmethod(lambda: (RUNNING, ""))
        self.assertIs(panel_term_auto.process_live(SID, R)[0], True)

        class Gone(R):
            ps = staticmethod(lambda: ("", ""))
        self.assertIs(panel_term_auto.process_live(SID, Gone)[0], False, "對照組：行程表裡沒有它")


class PanelGateTest(unittest.TestCase):
    """panel._term_process_live：放行清單以外、orchestrator 一律 False，而且不去讀行程表。"""

    def test_only_allowed_workers_are_judged(self):
        judged = []

        def fake(sid, sources):
            judged.append(sid)
            return True, "fixture"
        # 登記檔路徑在 panel_orch import 時就定了（discover 時先 import 的測試模組說了算），所以直接 mock 集合
        with mock.patch.object(panel, "_term_allowed_ids", return_value={SID, "0a1b2c3d"}), \
             mock.patch.object(panel, "_term_orchestrator_ids", return_value=frozenset({"0a1b2c3d"})), \
             mock.patch.object(panel_term_auto, "process_live", fake):
            self.assertIs(panel._term_process_live(SID), True, "對照組：放行清單內的 worker")
            self.assertIs(panel._term_process_live("12345678"), False, "不在放行清單")
            self.assertIs(panel._term_process_live("0a1b2c3d"), False, "orchestrator 走自己的常駐那條")
        self.assertEqual(judged, [SID])

    def test_unknown_is_not_autoconnect(self):
        with mock.patch.object(panel, "_term_allowed_ids", return_value={SID}), \
             mock.patch.object(panel, "_term_orchestrator_ids", return_value=frozenset()), \
             mock.patch.object(panel_term_auto, "process_live", lambda sid, s: (None, "不知道")):
            self.assertIs(panel._term_process_live(SID), False)

    def test_page_carries_shell_max_from_term_pty(self):
        for n in (1, 2, 3):
            with mock.patch.object(panel, "TERM_ENABLED", True), mock.patch.object(term.term_pty, "SHELL_MAX", n):
                self.assertIn(f'const SHELL_MAX = Number("{n}");', panel.page("local"))


class ShellEnvTest(unittest.TestCase):
    """shell 子行程的 env 由 term_pty 自己組：白名單之外一個都不帶，面板 env 裡的秘密進不去。"""

    def test_env_is_exactly_the_allowlist_and_ignores_panel_env(self):
        dirty = {"SHELL": "/bin/sh", "LANG": "zh_TW.UTF-8", "PANEL_TOKEN": "s3cret", "GITHUB_TOKEN": "ghp_x",
                 "HOME": "/tmp/not-home", "PATH": "/evil/bin", "LD_PRELOAD": "/tmp/x.so"}
        env = term_pty.shell_env(dirty)
        self.assertEqual(sorted(env), sorted(term_pty.SHELL_ENV_KEYS))
        self.assertNotIn("s3cret", str(env))
        self.assertNotIn("ghp_x", str(env))
        self.assertNotEqual(env["HOME"], "/tmp/not-home", "HOME 取帳號資料庫，不取面板的 env")
        self.assertEqual(env["PATH"], term_pty.SHELL_BASE_PATH)
        self.assertEqual(env["LANG"], "zh_TW.UTF-8", "對照組：合法的 LANG 沿用")

    def test_bad_lang_falls_back(self):
        for bad in ("", "zh_TW.UTF-8; rm -rf /", "$(id)", "x" * 80):
            self.assertEqual(term_pty.shell_env({"LANG": bad})["LANG"], "en_US.UTF-8", bad)

    def test_login_shell_falls_back_to_zsh(self):
        self.assertEqual(term_pty.login_shell({"SHELL": "/bin/sh"}), "/bin/sh", "對照組")
        for bad in ("", "zsh", "/no/such/shell", "/etc/hosts", "../bin/sh"):
            self.assertEqual(term_pty.login_shell({"SHELL": bad}), term_pty.FALLBACK_SHELL, bad)


if __name__ == "__main__":
    unittest.main()
