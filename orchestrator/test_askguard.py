"""askguard 的離線測試：不碰真的登記檔、面板與 transcript（全用暫存檔／stub）。"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

import askguard

ORCH = "261c2659"
ORCH_SID = ORCH + "-2a4f-48ca-9d78-f94b8555ab0b"
WORKER_SID = "5cc14e87-0000-0000-0000-000000000000"
REGISTRY = f"# 註解\n# 355af22c  # 前任\n8e45a158  # 舊\n{ORCH}  # 現任\n"
KNOWN = "ff057160803f"
RULES = askguard.compile_rules(askguard.RULES)


def user(text):
    return {"type": "user", "message": {"role": "user", "content": text}}


def tool_result():
    return {"type": "user", "message": {"role": "user", "content": [{"type": "tool_result", "content": "x"}]}}


def say(text):
    return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "text", "text": text}]}}


def tool_use():
    return {"type": "assistant", "message": {"role": "assistant", "content": [{"type": "tool_use", "name": "Bash"}]}}


def known_ids():
    return {KNOWN}


def evaluate(entries, sid=ORCH_SID, list_ids=known_ids):
    return askguard.evaluate(sid, entries, REGISTRY, list_ids, RULES)[0]


class QuestionDetectionTest(unittest.TestCase):
    def test_positive_zh(self):
        for text in ("PR 已綠，要我合併嗎？", "這兩個方案要不要先做 A", "你決定就好", "等你回覆再動",
                     "A 或 B，選哪個？", "這樣可以嗎？", "哪一個比較好", "要嗎？"):
            with self.subTest(text=text):
                self.assertTrue(askguard.find_questions(text, RULES), text)

    def test_positive_en(self):
        for text in ("Should I merge it?", "Do you want me to rerun CI?", "Which option do you prefer?",
                     "Let me know.", "Waiting for your answer."):
            with self.subTest(text=text):
                self.assertTrue(askguard.find_questions(text, RULES), text)

    def test_statement_is_not_question(self):
        for text in ("PR #8077 已合併，CI 全綠。", "已派工給 5cc14e87，預計一小時。", "我已經 rebase 完成。"):
            with self.subTest(text=text):
                self.assertEqual(askguard.find_questions(text, RULES), [], text)

    def test_quoted_user_words_ignored(self):
        self.assertEqual(askguard.find_questions("Leon 原話：「要不要先停掉？」已照做。", RULES), [])
        self.assertEqual(askguard.find_questions("> 要我合併嗎？\n\n已合併。", RULES), [])

    def test_table_rows_ignored(self):
        text = "| 動作 | 要不要先問你 |\n|---|---|\n| 合併 | 否 |\n\n分工如上。"
        self.assertEqual(askguard.find_questions(text, RULES), [])

    def test_code_ignored(self):
        text = "改了 prompt：\n```\n要我合併嗎？ should I?\n```\n已提交。另見 `你決定` 字串。"
        self.assertEqual(askguard.find_questions(text, RULES), [])


class EvaluateTest(unittest.TestCase):
    def test_blocks_question_without_id(self):
        self.assertEqual(evaluate([user("進度？"), tool_use(), tool_result(), say("要我合併 #8077 嗎？")]), "block")

    def test_allows_statement(self):
        self.assertEqual(evaluate([user("進度？"), say("#8077 已合併。")]), "allow")

    def test_allows_with_existing_id_same_message(self):
        self.assertEqual(evaluate([user("x"), say(f"已開決策 {KNOWN}：要我合併嗎？")]), "allow")

    def test_allows_with_existing_id_earlier_in_turn(self):
        entries = [user("x"), say(f"開好決策 `{KNOWN}`。"), tool_use(), tool_result(), say("要我先合併嗎？")]
        self.assertEqual(evaluate(entries), "allow")

    def test_id_from_previous_turn_does_not_count(self):
        entries = [user("x"), say(f"決策 {KNOWN}"), user("好"), say("要我合併嗎？")]
        self.assertEqual(evaluate(entries), "block")

    def test_unknown_id_still_blocks(self):
        code, reason = askguard.evaluate(ORCH_SID, [user("x"), say("決策 0123456789ab：要我合併嗎？")],
                                         REGISTRY, known_ids, RULES)
        self.assertEqual(code, "block")
        self.assertIn("0123456789ab", reason)

    def test_only_last_message_is_checked_for_question(self):
        entries = [user("x"), say("要我合併嗎？"), tool_use(), tool_result(), say("算了，我直接合併了。")]
        self.assertEqual(evaluate(entries), "allow")

    def test_non_orchestrator_allowed(self):
        self.assertEqual(evaluate([user("x"), say("要我合併嗎？")], sid=WORKER_SID), "allow")

    def test_commented_former_orchestrator_allowed(self):
        self.assertEqual(evaluate([user("x"), say("要我合併嗎？")], sid="355af22c-0000"), "allow")
        self.assertEqual(evaluate([user("x"), say("要我合併嗎？")], sid="8e45a158-0000"), "allow")

    def test_meta_user_is_not_turn_boundary(self):
        meta = {"type": "user", "isMeta": True, "message": {"content": "<system-reminder>"}}
        entries = [user("x"), say(f"決策 {KNOWN}"), meta, say("要我合併嗎？")]
        self.assertEqual(evaluate(entries), "allow")

    def test_list_not_called_without_ids(self):
        def boom():
            raise AssertionError("沒有 id 不該查面板")
        self.assertEqual(evaluate([user("x"), say("要我合併嗎？")], list_ids=boom), "block")


class RunTest(unittest.TestCase):
    """run() 的 I/O 與 fail-open。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.registry = self._write("orch", REGISTRY)
        self.saved = (askguard.ORCH_FILE, askguard.LOG_PATH, askguard.list_panel_ids)
        askguard.ORCH_FILE = self.registry
        askguard.LOG_PATH = os.path.join(self.tmp.name, "logs", "askguard.log")
        askguard.list_panel_ids = known_ids
        self.addCleanup(self._restore)

    def _restore(self):
        askguard.ORCH_FILE, askguard.LOG_PATH, askguard.list_panel_ids = self.saved

    def _write(self, name, text):
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def _transcript(self, entries):
        return self._write("t.jsonl", "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries) + "{壞行\n")

    def _run(self, entries=None, sid=ORCH_SID, **extra):
        path = self._transcript(entries or [user("x"), say("要我合併嗎？")])
        return askguard.run(json.dumps({"session_id": sid, "transcript_path": path, **extra}))

    def _log(self):
        with open(askguard.LOG_PATH, encoding="utf-8") as fh:
            return fh.read()

    def test_block_output_format(self):
        out = json.loads(self._run())
        self.assertEqual(out["decision"], "block")
        self.assertIn("panel_decisions.py add", out["reason"])

    def test_allow_prints_nothing(self):
        self.assertEqual(self._run([user("x"), say(f"{KNOWN} 要我合併嗎？")]), "")

    def test_missing_transcript_fail_open(self):
        out = askguard.run(json.dumps({"session_id": ORCH_SID, "transcript_path": "/nonexistent/t.jsonl"}))
        self.assertEqual(out, "")
        self.assertIn("fail-open", self._log())

    def test_bad_stdin_fail_open(self):
        self.assertEqual(askguard.run("not json"), "")
        self.assertIn("fail-open", self._log())

    def test_missing_registry_fail_open(self):
        askguard.ORCH_FILE = os.path.join(self.tmp.name, "nope")
        self.assertEqual(self._run(), "")
        self.assertIn("fail-open", self._log())

    def test_panel_failure_fail_open(self):
        def broken():
            raise RuntimeError("panel list rc=1")
        askguard.list_panel_ids = broken
        self.assertEqual(self._run([user("x"), say("0123456789ab 要我合併嗎？")]), "")
        self.assertIn("面板 list 失敗", self._log())

    def test_stop_hook_active_allows(self):
        self.assertEqual(self._run(stop_hook_active=True), "")
        self.assertIn("stop_hook_active", self._log())

    def test_worker_not_read_not_logged(self):
        out = askguard.run(json.dumps({"session_id": WORKER_SID, "transcript_path": "/nonexistent"}))
        self.assertEqual(out, "")
        self.assertFalse(os.path.exists(askguard.LOG_PATH))


class CliTest(unittest.TestCase):
    """真的以子行程跑 CLI：環境變數、面板指令 stub、stdout 格式。"""

    def test_cli_block_and_allow(self):
        with tempfile.TemporaryDirectory() as tmp:
            reg = os.path.join(tmp, "orch")
            with open(reg, "w", encoding="utf-8") as fh:
                fh.write(REGISTRY)
            transcript = os.path.join(tmp, "t.jsonl")
            fake_list = json.dumps([sys.executable, "-c", f"print('[{{\"id\": \"{KNOWN}\"}}]')"])
            env = dict(os.environ, ASKGUARD_ORCH_FILE=reg, ASKGUARD_LOG=os.path.join(tmp, "log"),
                       ASKGUARD_PANEL_CMD=fake_list)
            script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "askguard.py")
            for text, expect_block in (("要我合併嗎？", True), (f"決策 {KNOWN}：要我合併嗎？", False)):
                with open(transcript, "w", encoding="utf-8") as fh:
                    fh.write(json.dumps(user("x")) + "\n" + json.dumps(say(text), ensure_ascii=False) + "\n")
                stdin = json.dumps({"session_id": ORCH_SID, "transcript_path": transcript})
                proc = subprocess.run([sys.executable, script], input=stdin, capture_output=True,
                                      text=True, env=env, check=False)
                self.assertEqual(proc.returncode, 0)
                if expect_block:
                    self.assertEqual(json.loads(proc.stdout)["decision"], "block")
                else:
                    self.assertEqual(proc.stdout, "")


class PathTest(unittest.TestCase):
    """chill-work：面板路徑跟著 sibling `../panel` 走、hook 指令不寫死 home，經過 symlink 也一樣。"""
    HERE = os.path.dirname(os.path.realpath(__file__))

    def _py(self, code, cwd_link, **env):
        proc = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {cwd_link!r}); {code}"],
                              capture_output=True, text=True, check=True,
                              env={k: v for k, v in dict(os.environ, **env).items() if v is not None})
        return proc.stdout.strip()

    def test_default_panel_is_sibling_and_exists(self):
        expect = os.path.join(os.path.dirname(self.HERE), "panel", "panel_decisions.py")
        self.assertEqual(askguard.PANEL_DECISIONS, expect)
        self.assertTrue(os.path.isfile(expect), expect)
        self.assertEqual(askguard.DEFAULT_PANEL_CMD[1:], [expect, "list"])

    def test_block_reason_names_resolved_panel(self):
        self.assertIn(f"python3 {askguard.PANEL_DECISIONS} add", askguard.block_reason(["要嗎"], []))
        self.assertNotIn("cat-cafe-panel", askguard.block_reason(["要嗎"], []))

    def test_symlinked_orchestrator_resolves_real_paths(self):
        """cutover 方案 A：~/orchestrator → chill-work/orchestrator。abspath 會解成 ~/panel（不存在）。"""
        with tempfile.TemporaryDirectory() as tmp:
            link = os.path.join(tmp, "orchestrator")
            os.symlink(self.HERE, link)
            got = self._py("import askguard; print(askguard.PANEL_DECISIONS)", link, ASKGUARD_PANEL_DIR=None)
            self.assertEqual(got, os.path.join(os.path.dirname(self.HERE), "panel", "panel_decisions.py"))
            hook = json.loads(subprocess.run([sys.executable, os.path.join(link, "askguard.py"), "--print-hook"],
                                             capture_output=True, text=True, check=True).stdout)
            real = os.path.join(self.HERE, "askguard.py")
            self.assertEqual(hook["hooks"][0]["command"], f"test -f {real} && python3 {real}; exit 0")

    def test_panel_dir_override(self):
        got = self._py("import askguard; print(askguard.DEFAULT_PANEL_CMD[1])", self.HERE, ASKGUARD_PANEL_DIR="/x/p")
        self.assertEqual(got, "/x/p/panel_decisions.py")

    def test_print_hook_shape(self):
        entry = askguard.hook_entry("/abs/askguard.py")
        self.assertEqual(entry, {"hooks": [{"type": "command", "timeout": 15,
                                            "command": "test -f /abs/askguard.py && python3 /abs/askguard.py; exit 0"}]})

    def test_missing_file_hook_exits_0(self):
        """對照組：裸 python3 對不存在的檔 rc=2（Stop hook rc=2＝擋下所有 session）；包過的指令 rc=0。"""
        missing = "/nonexistent/orchestrator/askguard.py"
        self.assertEqual(subprocess.run(["python3", missing], capture_output=True).returncode, 2)
        cmd = askguard.hook_entry(missing)["hooks"][0]["command"]
        proc = subprocess.run(["/bin/sh", "-c", cmd], input="{}", capture_output=True, text=True, timeout=30)
        self.assertEqual((proc.returncode, proc.stdout), (0, ""))


class InstanceRegistryTest(unittest.TestCase):
    """隔離稽核 #5（2026-10-15）：personal 的 orchestrator 也要受保護，而且查的是 personal 的決策檔。"""

    def setUp(self):
        import tempfile
        from unittest import mock
        self.t = tempfile.mkdtemp(prefix="askguard-inst-")
        for name, oid in (("reg-w", "aaaa0001"), ("reg-p", "bbbb0002")):
            with open(os.path.join(self.t, name), "w") as fh:
                fh.write("# 註解\n" + oid + "\n")
        with open(os.path.join(self.t, "inst.json"), "w") as fh:
            json.dump({"instances": [
                {"name": "work", "registry": os.path.join(self.t, "reg-w"), "decisions_path": os.path.join(self.t, "d-w.json"),
                 "root_cwd": self.t, "panel_port": 18787, "term_port": 18788},
                {"name": "personal", "registry": os.path.join(self.t, "reg-p"),
                 "decisions_path": os.path.join(self.t, "d-p.json"), "root_cwd": self.t, "panel_port": 18790,
                 "term_port": 18791}]}, fh)
        here = os.path.dirname(os.path.abspath(__file__))
        env = {"ORCH_INSTANCES_FILE": os.path.join(self.t, "inst.json"),
               "ORCH_INSTANCES_LIB": os.path.normpath(os.path.join(here, os.pardir, "dispatch")),
               "ORCH_JOBS_DIR": os.path.join(self.t, "jobs")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("ASKGUARD_ORCH_FILE", None)
        p2 = mock.patch.object(askguard, "ORCH_FILE", askguard.DEFAULT_ORCH_FILE)
        p2.start()
        self.addCleanup(p2.stop)

    def test_personal_orchestrator_uses_personal_files(self):
        text, path = askguard.registry_for("bbbb0002-xxxx")
        self.assertEqual(askguard.current_orchestrator(text), "bbbb0002")
        self.assertEqual(path, os.path.join(self.t, "d-p.json"))
        text, path = askguard.registry_for("aaaa0001-xxxx")
        self.assertEqual(path, os.path.join(self.t, "d-w.json"))

    def test_panel_decisions_cli_defaults_to_instance(self):
        import importlib
        import sys as _sys
        _sys.path.insert(0, os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "panel")))
        import panel_decisions
        os.environ.pop("PANEL_DECISIONS_PATH", None)
        os.environ["PANEL_ORCH_INSTANCE"] = "personal"
        self.assertEqual(panel_decisions._default_path(), os.path.join(self.t, "d-p.json"))
        os.environ["PANEL_DECISIONS_PATH"] = os.path.join(self.t, "explicit.json")
        self.assertEqual(panel_decisions._default_path(), os.path.join(self.t, "explicit.json"))   # 明示優先
        os.environ.pop("PANEL_DECISIONS_PATH")
        os.environ.pop("PANEL_ORCH_INSTANCE")
        importlib.reload(panel_decisions)


if __name__ == "__main__":
    unittest.main()
