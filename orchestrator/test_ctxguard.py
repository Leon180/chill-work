"""ctxguard 的離線測試：登記檔、狀態檔、log、transcript 全在暫存目錄（不碰真的 ~/.claude）。"""
import datetime
import json
import os
import subprocess
import sys
import tempfile
import unittest

import ctxguard

ORCH = "261c2659"
ORCH_SID = ORCH + "-2a4f-48ca-9d78-f94b8555ab0b"
PERSONAL = "725326cf"
WORKER_SID = "5cc14e87-0000-0000-0000-000000000000"
NOW = datetime.datetime(2026, 10, 13, 12, 0, 0)
EMPTY = {"toasted": [], "blocked": []}


def assistant(tokens, model="claude-opus-5-5"):
    usage = {"input_tokens": 10, "cache_read_input_tokens": tokens - 110, "cache_creation_input_tokens": 100}
    return {"type": "assistant", "message": {"model": model, "usage": usage, "content": [{"type": "text", "text": "x"}]}}


class PlanTest(unittest.TestCase):
    def test_toast_levels_once_each_and_jump_toasts_once(self):
        self.assertEqual(ctxguard.plan(49, EMPTY, False)[0], "none")
        action, level, mark = ctxguard.plan(52, EMPTY, False)
        self.assertEqual((action, level), ("toast", 50))
        self.assertEqual(ctxguard.plan(55, mark, False)[0], "none")
        self.assertEqual(ctxguard.plan(61, mark, False)[:2], ("toast", 60))
        self.assertEqual(ctxguard.plan(65, EMPTY, False)[2]["toasted"], [50, 60])

    def test_block_once_per_band(self):
        action, band, mark = ctxguard.plan(72, EMPTY, False)
        self.assertEqual((action, band), ("block", 70))
        self.assertEqual(ctxguard.plan(74, mark, False)[0], "none")
        self.assertEqual(ctxguard.plan(75, mark, False)[:2], ("block", 75))

    def test_fresh_handover_only_toasts_once_per_band(self):
        action, band, mark = ctxguard.plan(83, EMPTY, True)
        self.assertEqual((action, band), ("toast", 80))
        self.assertEqual(ctxguard.plan(84, mark, True)[0], "none")

    def test_compaction_resets(self):
        mark = {"toasted": [50, 60], "blocked": [70]}
        self.assertEqual(ctxguard.plan(30, mark, False), ("none", None, EMPTY))


class FiguresTest(unittest.TestCase):
    def test_tokens_from_last_assistant_usage(self):
        entries = [assistant(100_000), {"type": "user", "message": {"content": "x"}}, assistant(520_000)]
        self.assertEqual(ctxguard.context_tokens(entries), (520_000, "claude-opus-5-5"))
        self.assertEqual(ctxguard.context_tokens([{"type": "user"}]), (None, ""))

    def test_window(self):
        self.assertEqual(ctxguard.window_for("claude-opus-5-5", 10), 1_000_000)
        self.assertEqual(ctxguard.window_for("claude-haiku-4", 10), 200_000)
        self.assertEqual(ctxguard.window_for("claude-haiku-4", 300_000), 1_000_000)
        self.assertEqual(ctxguard.window_for("claude-opus-5-5", 10, "200000"), 200_000)
        self.assertEqual(ctxguard.percent(834_999, 1_000_000), 83)

    def test_handover_path_per_instance(self):
        self.assertTrue(ctxguard.handover_path("work", NOW).endswith("/orchestrator-HANDOVER-2026-10-13.md"))
        self.assertTrue(ctxguard.handover_path("personal", NOW).endswith("/orchestrator-HANDOVER-personal-2026-10-13.md"))


class RunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        work = self._write("reg-work", f"# c\n23ba5310  # 前任\n{ORCH}  # 現任\n")
        personal = self._write("reg-personal", f"{PERSONAL}  # personal\n")
        saved = (ctxguard.STATE_PATH, ctxguard.LOG_PATH, ctxguard.HOME, os.environ.get("CTXGUARD_REGISTRIES"))
        ctxguard.STATE_PATH = os.path.join(self.tmp.name, "state.json")
        ctxguard.LOG_PATH = os.path.join(self.tmp.name, "ctxguard.log")
        ctxguard.HOME = self.tmp.name
        os.environ["CTXGUARD_REGISTRIES"] = json.dumps([["work", work], ["personal", personal]])
        self.addCleanup(self._restore, saved)

    def _restore(self, saved):
        ctxguard.STATE_PATH, ctxguard.LOG_PATH, ctxguard.HOME, reg = saved
        if reg is None:
            os.environ.pop("CTXGUARD_REGISTRIES", None)
        else:
            os.environ["CTXGUARD_REGISTRIES"] = reg

    def _write(self, name, text):
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        return path

    def _run(self, tokens, sid=ORCH_SID, **extra):
        path = self._write("t.jsonl", json.dumps(assistant(tokens)) + "\n{壞行\n")
        out = ctxguard.run(json.dumps({"session_id": sid, "transcript_path": path, **extra}), now=NOW)
        return json.loads(out) if out else {}

    def test_block_then_same_band_passes_then_next_band_blocks(self):
        first = self._run(720_000)
        self.assertEqual(first["decision"], "block")
        self.assertIn("orchestrator-HANDOVER-2026-10-13.md", first["reason"])
        self.assertEqual(self._run(720_000, stop_hook_active=True), {})
        self.assertEqual(self._run(740_000), {})
        self.assertIn("76%", self._run(760_000)["reason"])

    def test_50_toasts_as_system_message(self):
        self.assertIn("55%", self._run(550_000)["systemMessage"])
        self.assertEqual(self._run(560_000), {})

    def test_fresh_handover_does_not_block(self):
        self._write("orchestrator-HANDOVER-2026-10-13.md", "x")
        os.utime(os.path.join(self.tmp.name, "orchestrator-HANDOVER-2026-10-13.md"),
                 (NOW.timestamp() - 600, NOW.timestamp() - 600))
        self.assertIn("systemMessage", self._run(830_000))

    def test_personal_orchestrator_also_guarded(self):
        out = self._run(900_000, sid=PERSONAL + "-0000")
        self.assertIn("orchestrator-HANDOVER-personal-2026-10-13.md", out["reason"])

    def test_worker_and_former_orchestrator_untouched(self):
        self.assertEqual(self._run(950_000, sid=WORKER_SID), {})
        self.assertEqual(self._run(950_000, sid="23ba5310-0000"), {})
        self.assertFalse(os.path.exists(ctxguard.STATE_PATH))

    def test_fail_open(self):
        self.assertEqual(ctxguard.run("not json", now=NOW), "")
        out = ctxguard.run(json.dumps({"session_id": ORCH_SID, "transcript_path": "/nonexistent"}), now=NOW)
        self.assertEqual(out, "")
        with open(ctxguard.LOG_PATH, encoding="utf-8") as handle:
            self.assertIn("fail-open", handle.read())

    def test_print_hook_uses_realpath(self):
        with tempfile.TemporaryDirectory() as tmp:
            link = os.path.join(tmp, "orchestrator")
            os.symlink(ctxguard.HERE, link)
            proc = subprocess.run([sys.executable, os.path.join(link, "ctxguard.py"), "--print-hook"],
                                  capture_output=True, text=True, check=True)
            cmd = json.loads(proc.stdout)["hooks"][0]["command"]
            real = os.path.join(ctxguard.HERE, "ctxguard.py")
            self.assertEqual(cmd, f"test -f {real} && python3 {real}; exit 0")


class HookCommandRcTest(unittest.TestCase):
    """Stop hook rc=2 會擋下所有 session 的結束：用 sh -c 真的跑渲染出來的指令，任何情況都必須 rc=0。"""

    def _sh(self, command, stdin, **env):
        merged = {k: v for k, v in dict(os.environ, **env).items() if v is not None}
        return subprocess.run(["/bin/sh", "-c", command], input=stdin, capture_output=True, text=True,
                              env=merged, timeout=30)

    def test_missing_file_rc0(self):
        """2026-10-14 的事故：hook 指向還不存在的路徑，python 回 rc=2。"""
        cmd = ctxguard.hook_command("/nonexistent/orchestrator/ctxguard.py")
        self.assertEqual(subprocess.run(["python3", "/nonexistent/orchestrator/ctxguard.py"],
                                        capture_output=True).returncode, 2, "對照組：裸 python3 確實 rc=2")
        proc = self._sh(cmd, "{}")
        self.assertEqual((proc.returncode, proc.stdout), (0, ""))

    def test_unexpected_exception_rc0(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"CTXGUARD_REGISTRIES": "[[1]]", "CTXGUARD_LOG": os.path.join(tmp, "log"),
                   "CTXGUARD_STATE": os.path.join(tmp, "state.json")}
            proc = self._sh(ctxguard.hook_command(), json.dumps({"session_id": ORCH_SID, "transcript_path": "/x"}), **env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            with open(env["CTXGUARD_LOG"], encoding="utf-8") as handle:
                self.assertIn("fail-open", handle.read())

    def test_block_still_delivered_with_rc0(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = os.path.join(tmp, "reg")
            transcript = os.path.join(tmp, "t.jsonl")
            with open(reg, "w", encoding="utf-8") as handle:
                handle.write(ORCH + "\n")
            with open(transcript, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(assistant(900_000)) + "\n")
            env = {"CTXGUARD_REGISTRIES": json.dumps([["work", reg]]), "HOME": tmp,
                   "CTXGUARD_LOG": os.path.join(tmp, "log"), "CTXGUARD_STATE": os.path.join(tmp, "state.json")}
            proc = self._sh(ctxguard.hook_command(), json.dumps({"session_id": ORCH_SID, "transcript_path": transcript}), **env)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertEqual(json.loads(proc.stdout)["decision"], "block")


if __name__ == "__main__":
    unittest.main()
