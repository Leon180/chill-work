#!/usr/bin/env python3
"""scrub_scan：偵測器先證明射程（已知會命中的要命中、範例值不能誤報），再拿來下「零命中」結論。

跑法：python3 test_scrub_scan.py
"""
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import scrub_scan  # noqa: E402


class Scan(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="scrub-")
        self.patterns = os.path.join(self.root, "..", os.path.basename(self.root) + "-patterns.txt")

    def put(self, rel, text):
        path = os.path.join(self.root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)

    def run_scan(self, private=None):
        if private is not None:
            with open(self.patterns, "w", encoding="utf-8") as handle:
                handle.write(private)
        rules, _ = scrub_scan.private_rules(self.patterns)
        return scrub_scan.scan(self.root, scrub_scan.BUILTIN + rules, [])

    def test_builtin_rules_hit_known_positives(self):
        self.put("a.py", "p = '/Users/alice/work'\nmail = 'bob@corp.io'\nip = '10.1.2.3'\nt = 'CU-86abc123'\n")
        kinds = sorted({h[2] for h in self.run_scan()})
        self.assertEqual(kinds, ["clickup-id", "email", "home-path", "private-ipv4"])

    def test_placeholders_do_not_hit(self):
        self.put("b.md", "/Users/me/x  you@example.com  127.0.0.1  noreply@anthropic.com  /home/runner/w\n")
        self.assertEqual(self.run_scan(), [])

    def test_private_patterns_are_case_insensitive_and_reported(self):
        self.put("c.txt", "deployed by AcmeCorp\n")
        self.assertEqual(self.run_scan(), [])                       # 沒有私有規則：看不到
        hits = self.run_scan(private="# company\nacmecorp\n")
        self.assertEqual([(h[0], h[2]) for h in hits], [("c.txt", "private#2")])

    def test_rule_starting_with_hash_is_not_a_comment(self):
        """回歸：第一版把 `#[67]\\d{3}` 當註解跳過，issue 號規則從沒跑過、掃描卻報 0 筆。"""
        self.put("e.md", "see (#7315)\n")
        hits = self.run_scan(private="# issue numbers\n#[67]\\d{3}\\b\n")
        self.assertEqual([(h[0], h[3]) for h in hits], [("e.md", "#7315")])

    def test_bad_private_regex_fails_loudly(self):
        with open(self.patterns, "w", encoding="utf-8") as handle:
            handle.write("(unclosed\n")
        with self.assertRaises(SystemExit):
            scrub_scan.private_rules(self.patterns)

    def test_allow_list_suppresses_only_matching_path(self):
        self.put("docs/x.md", "ip 10.0.0.1\n")
        self.put("src/y.py", "ip 10.0.0.1\n")
        allows = [("docs/*", scrub_scan.re.compile(r"^10\.0\.0\.1$"))]
        hits = scrub_scan.scan(self.root, scrub_scan.BUILTIN, allows)
        self.assertEqual([h[0] for h in hits], ["src/y.py"])

    def test_exit_code(self):
        self.put("d.py", "x = '/Users/alice/a'\n")
        with mock.patch.dict(os.environ, {"SCRUB_PATTERNS_FILE": self.patterns}):
            self.assertEqual(scrub_scan.main([self.root]), 1)
            os.remove(os.path.join(self.root, "d.py"))
            self.assertEqual(scrub_scan.main([self.root]), 0)


if __name__ == "__main__":
    unittest.main(verbosity=1)
