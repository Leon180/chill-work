"""settings_hooks.py：退場／復原冪等、只動 guard 條目、壞 JSON 不動檔。全用暫存檔。

  python3 mods/test_settings_hooks.py
"""
import glob
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import settings_hooks as sh  # noqa: E402

LIVE_LIKE = {
    "permissions": {"allow": ["Bash(ls:*)"]},
    "hooks": {
        "Stop": [
            {"hooks": [{"type": "command", "command": "bash ~/.claude/hooks/deliver-inbox.sh", "timeout": 8000}]},
            {"hooks": [{"type": "command", "command": "python3 /Users/x/orchestrator/askguard.py", "timeout": 15}]},
            {"hooks": [{"type": "command", "command": "test -f /o/ctxguard.py && python3 /o/ctxguard.py; exit 0"},
                       {"type": "command", "command": "echo keep-me"}]},
        ],
        "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "x"}]}],
    },
}


class SettingsHooksTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = os.path.join(self.tmp.name, "settings.json")
        self._write(LIVE_LIKE)

    def _write(self, data):
        with open(self.path, "w", encoding="utf-8") as handle:
            json.dump(data, handle)

    def _read(self):
        with open(self.path, encoding="utf-8") as handle:
            return json.load(handle)

    def _backups(self):
        return glob.glob(self.path + ".bak-chill-guards-*")

    def test_retire_removes_only_guards_and_is_idempotent(self):
        self.assertEqual(sh.main(["retire", "--settings", self.path]), 0)
        after = self._read()
        commands = [h["command"] for g in after["hooks"]["Stop"] for h in g["hooks"]]
        self.assertEqual(commands, ["bash ~/.claude/hooks/deliver-inbox.sh", "echo keep-me"])
        self.assertEqual(after["permissions"], LIVE_LIKE["permissions"])
        self.assertEqual(after["hooks"]["UserPromptSubmit"], LIVE_LIKE["hooks"]["UserPromptSubmit"])
        self.assertEqual(len(self._backups()), 1)
        self.assertEqual(sh.main(["retire", "--settings", self.path]), 0)   # 重跑：不變、不再備份
        self.assertEqual(self._read(), after)
        self.assertEqual(len(self._backups()), 1)

    def test_restore_adds_guarded_once(self):
        sh.main(["retire", "--settings", self.path])
        self.assertEqual(sh.main(["restore", "--settings", self.path, "--script", "/Users/x/orchestrator/askguard.py"]), 0)
        self.assertEqual(sh.main(["restore", "--settings", self.path, "--script", "/Users/x/orchestrator/askguard.py"]), 0)
        backups = sorted(self._backups())
        self.assertEqual(len(backups), 2, "retire 與 restore 各留一份，不互相覆寫")
        with open(backups[0], encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), LIVE_LIKE, "最早的備份＝原始 settings")
        found = sh.find(self._read())
        self.assertEqual([cmd for _, cmd in found],
                         ["test -f /Users/x/orchestrator/askguard.py && python3 /Users/x/orchestrator/askguard.py; exit 0"])

    def test_restore_requires_absolute_script(self):
        self.assertEqual(sh.main(["restore", "--settings", self.path, "--script", "askguard.py"]), 2)
        self.assertEqual(self._read(), LIVE_LIKE)

    def test_bad_json_untouched(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("{broken")
        self.assertEqual(sh.main(["retire", "--settings", self.path]), 2)
        with open(self.path, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "{broken")
        self.assertEqual(self._backups(), [])

    def test_no_hooks_section_is_noop(self):
        self._write({"permissions": {}})
        self.assertEqual(sh.main(["retire", "--settings", self.path]), 0)
        self.assertEqual(self._read(), {"permissions": {}})
        self.assertEqual(self._backups(), [])


if __name__ == "__main__":
    unittest.main()
