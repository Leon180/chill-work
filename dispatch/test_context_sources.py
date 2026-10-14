"""context_sources（token_audit --session）的離線測試：合成 transcript，涵蓋每個類別。

  python3 test_context_sources.py
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import context_sources as cs  # noqa: E402

SID = "ab12cd34-0000-4000-8000-000000000001"


def user(text, meta=False):
    return {"type": "user", "isMeta": meta, "message": {"role": "user", "content": text}}


def tool_use(tid, name, data):
    return {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tid, "name": name, "input": data}]}}


def tool_result(tid, text):
    return {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tid,
                                                      "content": [{"type": "text", "text": text}]}]}}


INBOX = ("Stop hook feedback:\n[/x/.claude/hooks/deliver-inbox.sh]: 你的 inbox 有 2 則新訊息：\n\n"
         "───────── hwmon-20261014T0100Z-sleep_wake.md ─────────\n" + "h" * 300 + "\n"
         "───────── 20261014T031247Z-orchestrator.md ─────────\n" + "o" * 100 + "\n")

ENTRIES = [
    user("真的使用者問題"),
    {"type": "assistant", "message": {"content": [{"type": "text", "text": "a" * 50},
                                                  {"type": "thinking", "thinking": "t" * 20}]}},
    tool_use("b1", "Bash", {"command": "cat big.txt"}),
    tool_result("b1", "x" * 1000),
    tool_use("b2", "Bash", {"command": "ls"}),
    tool_result("b2", "y" * 10),
    tool_use("w1", "Write", {"file_path": "/f", "content": "w" * 70}),
    tool_use("e1", "Edit", {"old_string": "o" * 3, "new_string": "n" * 4}),
    tool_use("ag", "Agent", {"prompt": "p"}),
    tool_result("ag", "r" * 200),
    tool_use("rd", "Read", {"file_path": "/f"}),
    tool_result("rd", "z" * 33),
    user("## Context Usage\n" + "c" * 80, meta=True),
    user("\n\n<pasted_content id=\"c1\">" + "p" * 60 + "</pasted_content>"),
    user("<task-notification>\n<task-id>x</task-id>" + "n" * 40),
    user("Another Claude session sent a message:\n<agent-message from=\"a1\">" + "s" * 90, meta=True),
    user("Another Claude session sent a message:\n<cross-session-message from=\"x\">" + "m" * 30, meta=True),
    user(INBOX, meta=True),
    user("Stop hook feedback:\naskguard：這則回覆…", meta=True),
    user("<bash-input>ls</bash-input>"),
    {"type": "attachment", "attachment": {"type": "skill_listing", "content": "k" * 20}},
    {"type": "attachment", "attachment": {"type": "prompt_snapshot", "systemPrompt": ["s" * 500]}},
    {"type": "attachment", "attachment": {"type": "queued_command", "prompt": "<task-notification>q</task-notification>"}},
]


class ClassifyTest(unittest.TestCase):
    def setUp(self):
        self.result = cs.tally(ENTRIES)
        self.chars = self.result.chars

    def test_every_requested_category_is_detected(self):
        for category in ("bash_result", "bash_command", "assistant_text", "context_output", "pasted",
                         "subagent_report", "hwmon", "inbox", "task_notification", "write_content", "user_input"):
            with self.subTest(category=category):
                self.assertGreater(self.chars[category], 0, category)

    def test_exact_counts(self):
        self.assertEqual(self.chars["bash_result"], 1010)
        self.assertEqual(self.chars["bash_command"], len("cat big.txt") + len("ls"))
        self.assertEqual(self.chars["write_content"], 70 + 3 + 4)
        self.assertEqual(self.chars["assistant_thinking"], 20)
        self.assertEqual(self.chars["tool_result:Read"], 33)
        self.assertEqual(self.chars["user_input"], len("真的使用者問題"))

    def test_subagent_is_tool_result_plus_handback(self):
        handback = len(ENTRIES[15]["message"]["content"])
        self.assertEqual(self.chars["subagent_report"], 200 + handback)

    def test_inbox_split_by_section(self):
        self.assertGreater(self.chars["hwmon"], 300)
        self.assertLess(self.chars["hwmon"], 400)
        self.assertEqual(self.chars["hwmon"] + self.chars["inbox"],
                         len(INBOX) + len(ENTRIES[16]["message"]["content"]))

    def test_other_hook_feedback_and_user_shell_not_mixed_into_input(self):
        self.assertGreater(self.chars["hook_feedback"], 0)
        self.assertGreater(self.chars["user_shell"], 0)

    def test_snapshot_excluded_by_default_and_queued_task_notification(self):
        self.assertNotIn("attachment:prompt_snapshot", self.chars)
        self.assertIn("attachment:prompt_snapshot", cs.tally(ENTRIES, with_snapshots=True).chars)
        self.assertNotIn("attachment:queued_command", self.chars)
        self.assertGreater(self.chars["attachment:skill_listing"], 0)

    def test_top_bash_sorted_with_command(self):
        text = cs.render(self.result, "/t.jsonl", 1, "整份")
        self.assertIn("1,000  cat big.txt", text)
        self.assertNotIn("  ls", text.split("最大的")[1])


class ScopeTest(unittest.TestCase):
    def test_after_last_compact(self):
        boundary = {"type": "system", "subtype": "compact_boundary"}
        entries = [user("old"), boundary, user("mid"), boundary, user("new")]
        self.assertEqual(cs.after_last_compact(entries), [user("new")])
        self.assertEqual(cs.after_last_compact([user("a")]), [user("a")])


class CliTest(unittest.TestCase):
    def test_find_and_report_via_token_audit(self):
        with tempfile.TemporaryDirectory() as home:
            proj = os.path.join(home, ".claude", "projects", "-x")
            os.makedirs(os.path.join(proj, SID, "subagents"))
            with open(os.path.join(proj, SID + ".jsonl"), "w", encoding="utf-8") as handle:
                handle.write("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in ENTRIES) + "{壞行\n")
            with open(os.path.join(proj, SID, "subagents", "agent-1.jsonl"), "w", encoding="utf-8") as handle:
                handle.write(json.dumps(user("不該被算")) + "\n")
            env = dict(os.environ, HOME=home)
            run = subprocess.run([sys.executable, os.path.join(HERE, "token_audit.py"), "--session", SID[:8]],
                                 capture_output=True, text=True, env=env, timeout=60)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn("Bash 結果", run.stdout)
            self.assertIn("cat big.txt", run.stdout)
            missing = subprocess.run([sys.executable, os.path.join(HERE, "token_audit.py"), "--session", "ffffffff"],
                                     capture_output=True, text=True, env=env, timeout=60)
            self.assertEqual(missing.returncode, 2)
            self.assertIn("找到 0 份", missing.stderr)


if __name__ == "__main__":
    unittest.main()
