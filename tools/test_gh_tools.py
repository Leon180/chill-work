#!/usr/bin/env python3
"""tools/gh/*.sh：用假的 gh 跑一遍，確認守門條件與設定來源（DESIGN-stage-dag §5.2「tools/ 搬進 repo」）。

  python3 tools/test_gh_tools.py

假 gh 依 argv 比對回應表（FAKE_GH_TABLE：[[必含的字串…], 輸出, rc]，第一筆符合的勝出），每次呼叫記進 FAKE_GH_LOG。
-q 的 jq 運算由真的 gh 做，這裡直接回運算後的結果。設定用 CHILL_GH_CONFIG 指到暫存 JSON，不讀真的私有設定。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
GH = os.path.join(HERE, "gh")
FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ["FAKE_GH_LOG"], "a") as handle:
    handle.write(json.dumps(args) + "\\n")
for needles, out, rc in json.load(open(os.environ["FAKE_GH_TABLE"])):
    if all(n in args for n in needles):
        sys.stdout.write(out)
        sys.exit(rc)
sys.exit(0)
"""


class GhTools(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="ghtools-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        bin_dir = os.path.join(self.tmp, "bin")
        os.makedirs(bin_dir)
        with open(os.path.join(bin_dir, "gh"), "w") as handle:
            handle.write(FAKE_GH)
        os.chmod(os.path.join(bin_dir, "gh"), 0o755)
        self.log = os.path.join(self.tmp, "gh.log")
        self.table = os.path.join(self.tmp, "table.json")
        self.config = os.path.join(self.tmp, "config.json")
        self.write_config({"repo": {"slug": "acme/app"}})
        self.env = {**os.environ, "PATH": bin_dir + os.pathsep + os.environ["PATH"], "FAKE_GH_LOG": self.log,
                    "FAKE_GH_TABLE": self.table, "CHILL_GH_CONFIG": self.config, "CHILL_HOME": self.tmp}
        for key in ("CHILL_GH_REPO", "CHILL_GH_MERGE_BASE"):
            self.env.pop(key, None)

    def write_config(self, data):
        with open(self.config, "w") as handle:
            json.dump(data, handle)

    def answers(self, rows):
        with open(self.table, "w") as handle:
            json.dump(rows, handle)

    def run_tool(self, name, *args):
        proc = subprocess.run(["bash", os.path.join(GH, name), *args], capture_output=True, text=True, env=self.env)
        return proc.returncode, proc.stdout + proc.stderr

    def calls(self):
        try:
            with open(self.log) as handle:
                return [json.loads(line) for line in handle]
        except FileNotFoundError:
            return []

    def merged(self):
        return [c for c in self.calls() if c[:2] == ["pr", "merge"]]

    # ── ghconf ──
    def conf(self, key):
        proc = subprocess.run([sys.executable, os.path.join(GH, "ghconf.py"), key], capture_output=True, text=True,
                              env=self.env)
        return proc.returncode, proc.stdout.strip()

    def test_repo_comes_from_tools_then_repo_slug_then_env(self):
        self.assertEqual(self.conf("repo"), (0, "acme/app"))
        self.write_config({"repo": {"slug": "acme/app"}, "tools": {"gh": {"repo": "acme/other"}}})
        self.assertEqual(self.conf("repo"), (0, "acme/other"))
        self.env["CHILL_GH_REPO"] = "me/fork"
        self.assertEqual(self.conf("repo"), (0, "me/fork"))

    def test_missing_repo_is_an_error(self):
        self.write_config({})
        self.assertNotEqual(self.conf("repo")[0], 0)

    def test_patterns_default_to_generic_and_config_overrides(self):
        rc, out = self.conf("infra_patterns")
        self.assertIn("exit code 137", out)
        self.write_config({"repo": {"slug": "a/b"}, "tools": {"ci": {"infra_patterns": ["disk below watermark"]}}})
        self.assertEqual(self.conf("infra_patterns"), (0, "disk below watermark"))

    # ── merge-guarded ──
    def pr_view(self, base="develop", draft="false", mergeable="MERGEABLE", state="CLEAN", bad="0"):
        self.answers([[["pr", "view"], f"{base} {draft} {mergeable} {state} abcdef1234567890\n", 0],
                      [["pr", "checks"], f"{bad}\n", 0], [["pr", "merge"], "", 0]])

    def test_merge_when_every_condition_holds(self):
        self.pr_view()
        rc, out = self.run_tool("merge-guarded.sh", "42")
        self.assertEqual(rc, 0, out)
        (call,) = self.merged()
        self.assertEqual(call[call.index("-R") + 1], "acme/app")
        self.assertEqual(call[call.index("--match-head-commit") + 1], "abcdef1234567890")

    def test_merge_refusals(self):
        cases = {"wrong base": dict(base="main"), "draft": dict(draft="true"), "dirty": dict(state="BLOCKED"),
                 "conflict": dict(mergeable="CONFLICTING"), "checks": dict(bad="2")}
        for why, kwargs in cases.items():
            with self.subTest(why):
                self.pr_view(**kwargs)
                rc, out = self.run_tool("merge-guarded.sh", "42")
                self.assertEqual(rc, 3, out)
                self.assertIn("拒絕", out)
        self.assertEqual(self.merged(), [])

    def test_merge_base_from_config(self):
        self.write_config({"repo": {"slug": "acme/app"}, "tools": {"gh": {"merge_base": "main"}}})
        self.pr_view(base="main")
        self.assertEqual(self.run_tool("merge-guarded.sh", "42")[0], 0)

    def test_merge_rejects_non_numeric_pr(self):
        self.assertEqual(self.run_tool("merge-guarded.sh", "42;rm")[0], 2)

    # ── rerun-infra ──
    def run_log(self, text):
        self.answers([[["run", "view"], text, 0], [["run", "rerun"], "", 0]])

    def reruns(self):
        return [c for c in self.calls() if c[:2] == ["run", "rerun"]]

    def test_rerun_only_for_infra_failures(self):
        self.run_log("step x\nProcess completed with exit code 137.\n")
        rc, out = self.run_tool("rerun-infra.sh", "777")
        self.assertEqual(rc, 0, out)
        self.assertEqual(len(self.reruns()), 1)

    def test_rerun_refused_when_code_also_failed(self):
        self.run_log("exit code 137\n--- FAIL: TestX\n")
        self.assertEqual(self.run_tool("rerun-infra.sh", "777")[0], 3)
        self.run_log("--- FAIL: TestX\n")
        self.assertEqual(self.run_tool("rerun-infra.sh", "777")[0], 3)
        self.run_log("")
        self.assertEqual(self.run_tool("rerun-infra.sh", "777")[0], 3)
        self.assertEqual(self.reruns(), [])

    def test_rerun_uses_project_patterns_from_config(self):
        self.write_config({"repo": {"slug": "acme/app"},
                           "tools": {"ci": {"infra_patterns": ["disk below watermark"], "code_patterns": ["E[0-9]{4}:"]}}})
        self.run_log("disk below watermark\n")
        self.assertEqual(self.run_tool("rerun-infra.sh", "777")[0], 0)
        self.run_log("disk below watermark\nE1234: bad\n")
        self.assertEqual(self.run_tool("rerun-infra.sh", "777")[0], 3)

    # ── 只讀工具 ──
    def test_pr_ready_grades_prs(self):
        self.answers([[["pr", "list"], "1\n2\n3\n", 0],
                      [["pr", "view", "1"], "develop|MERGEABLE/CLEAN|false|ready one\n", 0],
                      [["pr", "view", "2"], "develop|MERGEABLE/CLEAN|false|failing\n", 0],
                      [["pr", "view", "3"], "develop|CONFLICTING/DIRTY|false|conflict\n", 0],
                      [["pr", "checks", "1"], "a\tpass\nb\tskipping\n", 0],
                      [["pr", "checks", "2"], "a\tfail\n", 0], [["pr", "checks", "3"], "a\tpass\n", 0]])
        rc, out = self.run_tool("pr-ready.sh", "--since", "3")
        self.assertEqual(rc, 0, out)
        lines = out.splitlines()[1:]
        self.assertTrue(lines[0].endswith("[READY]") and lines[1].endswith("[FAIL]") and lines[2].endswith("[CONFLICT]"),
                        out)

    def test_watch_prs_once_prints_only_changes(self):
        self.test_pr_ready_grades_prs()
        rc, first = self.run_tool("watch-prs.sh", "--once")
        rc, second = self.run_tool("watch-prs.sh", "--once")
        self.assertEqual(first.count("start ->"), 3, first)
        self.assertEqual(second.strip(), "")
        self.assertTrue(os.path.isdir(os.path.join(self.tmp, "state", "gh", "pr-state")))

    def test_wait_ci_returns_when_runs_finish(self):
        self.answers([[["run", "list"], "CI=completed/success\n", 0]])
        rc, out = self.run_tool("wait-ci.sh", "abcdef1", "--interval", "0", "--tries", "2")
        self.assertEqual((rc, out.strip()), (0, "abcdef1: CI=completed/success"))
        self.answers([[["run", "list"], "CI=in_progress/\n", 0]])
        rc, out = self.run_tool("wait-ci.sh", "abcdef1", "--interval", "0", "--tries", "2")
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.run_tool("wait-ci.sh", "not-a-sha")[0], 2)


if __name__ == "__main__":
    unittest.main()
