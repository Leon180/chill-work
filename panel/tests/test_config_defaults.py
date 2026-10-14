"""F4（CUTOVER-PLAN §4）：追蹤設定沒設時走安全預設，不靜悄悄地用範例 org；範本的巢狀結構與讀法一致。"""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
import progress                  # noqa: E402
import tracking_pins             # noqa: E402
from test_tracking_progress_engine import EngineBase   # noqa: E402

EXAMPLE = os.path.join(os.path.dirname(HERE), "config.example.json")


class ExampleConfigShape(unittest.TestCase):
    def setUp(self):
        with open(EXAMPLE, encoding="utf-8") as handle:
            self.cfg = json.load(handle)

    def test_progress_keys_are_nested_where_settings_reads_them(self):
        """2026-10-14 前範本把 slug 等放在頂層，但 progress.settings() 讀的是 config["progress"]。"""
        got = progress.settings(self.cfg)
        for key in ("slug", "clickup_team", "clickup_user", "namespace", "pod_prefix"):
            self.assertEqual(got[key], self.cfg["progress"][key], key)
            self.assertNotIn(key, self.cfg, f"{key} 不該在頂層（settings 不讀那裡）")
        self.assertEqual(progress.missing(got), [])

    def test_github_orgs_is_read_by_pins(self):
        self.assertEqual(tracking_pins.normalize_orgs(self.cfg["github_orgs"]), tuple(self.cfg["github_orgs"]))


class SafeDefaults(unittest.TestCase):
    def test_no_example_values_in_code_defaults(self):
        self.assertEqual(progress.missing(progress.settings({})), list(progress.REQUIRED))
        self.assertEqual(progress.settings({})["pod_prefix"], "")
        self.assertEqual(tracking_pins.DEFAULT_ORGS, ())

    def test_pins_without_orgs_reject_with_reason(self):
        pin, why = tracking_pins.parse_url("https://github.com/Acme/app/pull/1", tracking_pins.normalize_orgs(None))
        self.assertIsNone(pin)
        self.assertIn("github_orgs", why)

    def test_pins_with_orgs_accept(self):
        pin, why = tracking_pins.parse_url("https://github.com/Acme/app/pull/1", ("Acme",))
        self.assertEqual((pin["repo"], why), ("Acme/app", ""), "對照組：設了 org 就收")


class UnconfiguredProgressDoesNotPoll(EngineBase):
    def test_missing_slug_skips_round_and_says_why(self):
        self.t.config["progress"] = {}
        self.t.config["enabled"] = True
        p = progress.Progress(self.t, git=self.git, kubectl=self.kubectl, clock=self.h.clock)
        self.assertEqual(p.run_round(), 0)
        self.assertEqual((self.gh.calls, self.kube_calls), ([], []), "沒設就一個外部呼叫都不打")
        err = p.snapshot()["error"]
        for key in progress.REQUIRED:
            self.assertIn(f"progress.{key}", err)

    def test_configured_progress_does_poll(self):
        """對照組：同一個 fixture 設好就會打（上面那條的「沒打」不是因為 fixture 本來就不打）。"""
        self.t.config["enabled"] = True
        self.round()
        self.assertTrue(self.gh.calls)


if __name__ == "__main__":
    unittest.main()
