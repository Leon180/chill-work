#!/usr/bin/env python3
"""settings_overlay：私有疊加層只能加 allow，不能動 deny；格式不對就拒絕。

跑法：python3 test_settings_overlay.py
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import settings_overlay  # noqa: E402

BASE = json.dumps({"permissions": {"allow": ["Bash(git status)"], "deny": ["Bash(rm:*)"]},
                   "env": {"GOMAXPROCS": "2"}})


class Overlay(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="overlay-")

    def _local(self, data):
        with open(os.path.join(self.dir, settings_overlay.LOCAL_NAME), "w", encoding="utf-8") as handle:
            handle.write(data if isinstance(data, str) else json.dumps(data))

    def test_no_local_file_is_identity(self):
        self.assertEqual(settings_overlay.apply(BASE, self.dir, "/h"), BASE)

    def test_adds_allow_dedup_and_expands_home(self):
        self._local({"permissions": {"allow": ["Bash(make wire)", "Bash(git status)", "Read({home}/x)"]}})
        out = json.loads(settings_overlay.apply(BASE, self.dir, "/h"))
        self.assertEqual(out["permissions"]["allow"], ["Bash(git status)", "Bash(make wire)", "Read(/h/x)"])
        self.assertEqual(out["permissions"]["deny"], ["Bash(rm:*)"])
        self.assertEqual(out["env"], {"GOMAXPROCS": "2"})

    def test_input_not_mutated(self):
        self._local({"permissions": {"allow": ["Bash(make wire)"]}})
        before = BASE
        settings_overlay.apply(BASE, self.dir, "/h")
        self.assertEqual(BASE, before)

    def test_rejects_deny_and_other_keys(self):
        for bad in ({"permissions": {"deny": []}},
                    {"permissions": {"allow": [], "deny": []}},
                    {"env": {"X": "1"}},
                    {"permissions": {"allow": "Bash(x)"}},
                    {"permissions": {"allow": [""]}},
                    [1, 2]):
            self._local(bad)
            with self.assertRaises(ValueError, msg=bad):
                settings_overlay.apply(BASE, self.dir, "/h")

    def test_broken_json_raises(self):
        self._local("{not json")
        with self.assertRaises(ValueError):
            settings_overlay.apply(BASE, self.dir, "/h")


if __name__ == "__main__":
    unittest.main(verbosity=1)
