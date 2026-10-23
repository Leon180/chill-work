#!/usr/bin/env python3
"""converge.py check：在暫存 HOME 搭一台「完全收斂」的機器，再一次弄壞一樣，看它回報 drift／deferred。

不碰真的 ~/.claude、~/.chill-work、LaunchAgents；launchctl 換成替身（CHILL_LAUNCHCTL）。
"""
import io
import json
import os
import plistlib
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import converge  # noqa: E402

RELEASE = "0.5.0+aaaaaaaaaaaa"
LAUNCHCTL_STUB = """#!/bin/bash
# launchctl print gui/<uid>/<label>：label 在 $LOADED（以空白分隔）裡才算載入
label="${2##*/}"
for l in $LOADED; do [ "$l" = "$label" ] && exit 0; done
exit 113
"""


class Machine(unittest.TestCase):
    def setUp(self):
        self.home = os.path.realpath(tempfile.mkdtemp(prefix="converge-"))
        self.addCleanup(shutil.rmtree, self.home, True)
        self.chill = os.path.join(self.home, ".chill-work")
        self.plists = os.path.join(self.home, "LaunchAgents")
        self.instances_file = os.path.join(self.home, ".claude", "orch-instances.json")
        stub = os.path.join(self.home, "launchctl")
        with open(stub, "w") as handle:
            handle.write(LAUNCHCTL_STUB)
        os.chmod(stub, 0o755)
        env = {"HOME": self.home, "CHILL_HOME": self.chill, "ORCH_PLIST_DIR": self.plists,
               "ORCH_INSTANCES_FILE": self.instances_file, "ORCH_DISPATCH_DIR": os.path.join(REPO, "dispatch"),
               "ORCH_JOBS_DIR": os.path.join(self.home, ".claude", "jobs"), "CHILL_LAUNCHCTL": stub,
               "PANEL_DEFAULT_PICK_PATH": os.path.join(self.home, ".cat-cafe-panel", "default-pick.json"),
               "LOADED": ""}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.converged()

    # ── 一台完全收斂的機器 ──
    def converged(self):
        os.makedirs(os.path.join(self.chill, "releases", RELEASE))
        with open(os.path.join(self.chill, "releases", RELEASE, "BUILD.json"), "w") as handle:
            json.dump({"name": RELEASE}, handle)
        self.write_instances([{"name": "work", "extra_panels": [{"port": 8799, "label": "com.leon.cat-panel.work-chill"}]},
                              {"name": "app", "root_cwd": self.home, "panel_port": 8802, "term_port": 8803}])
        for link in ("current", "current-work", "current-app"):
            os.symlink(os.path.join("releases", RELEASE), os.path.join(self.chill, link))
        self.write_shared("dispatch", {"state": {"prefix": "commeet"}, "repo": {"slug": "o/r", "root": "~/r", "gh_account": "me"},
                                       "next_action": {"repo_owners": ["o"], "pr_author": "me"},
                                       "panel": {"repo": "o/chill", "local_git_dir": "~/chill/.git"},
                                       "scope": {"me_clickup_id": "1"}})
        self.write_shared("orchestrator", {"state": {"prefix": "commeet"}, "default_project": "r", "projects": {"r": {}}})
        os.makedirs(self.plists)
        labels = []
        for want in converge.expected_plists():
            self.write_plist(want["path"], want["plist"])
            labels.append(want["plist"]["Label"])
        os.environ["LOADED"] = " ".join(labels)
        self.write_settings(converge.USER_SETTINGS_HOOKS)

    def write_instances(self, rows):
        os.makedirs(os.path.dirname(self.instances_file), exist_ok=True)
        with open(self.instances_file, "w") as handle:
            json.dump({"instances": rows}, handle)

    def write_shared(self, component, data):
        os.makedirs(os.path.join(self.chill, "shared", component), exist_ok=True)
        with open(os.path.join(self.chill, "shared", component, "config.json"), "w") as handle:
            json.dump(data, handle)

    def write_plist(self, path, data):
        with open(path, "wb") as handle:
            plistlib.dump(data, handle)

    def write_settings(self, hooks):
        commands = [{"type": "command", "command": h.replace("{home}", self.home)} for h in hooks]
        os.makedirs(os.path.join(self.home, ".claude"), exist_ok=True)
        with open(os.path.join(self.home, ".claude", "settings.json"), "w") as handle:
            json.dump({"hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": commands}]}}, handle)
        for h in hooks:
            path = h.replace("{home}", self.home)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as handle:
                handle.write("#!/bin/bash\n")

    def run_check(self):
        with mock.patch("sys.stdout", io.StringIO()):
            return converge.main(["check"])

    def drift(self):
        return [f for f in converge.check() if f["status"] == "drift"]

    # ── 案例 ──
    def test_converged_machine_has_no_drift(self):
        self.assertEqual(self.drift(), [])
        self.assertEqual(self.run_check(), 0)

    def test_missing_instance_link_is_drift(self):
        os.unlink(os.path.join(self.chill, "current-app"))
        self.assertIn("current-app", " ".join(f["item"] for f in self.drift()))
        self.assertEqual(self.run_check(), 1)

    def test_plist_with_wrong_port_is_drift_and_names_the_key(self):
        want = next(w for w in converge.expected_plists() if w["plist"]["Label"] == "com.leon.cat-panel.app")
        bad = {**want["plist"], "EnvironmentVariables": {**want["plist"]["EnvironmentVariables"], "PANEL_PORT": "9999"}}
        self.write_plist(want["path"], bad)
        found = [f for f in self.drift() if f["item"] == "com.leon.cat-panel.app"]
        self.assertTrue(found and "PANEL_PORT" in found[0]["detail"], found)

    def test_extra_panel_plist_missing_is_drift(self):
        os.unlink(os.path.join(self.plists, "com.leon.cat-panel.work-chill.plist"))
        self.assertIn("com.leon.cat-panel.work-chill", [f["item"] for f in self.drift()])

    def test_unloaded_label_is_drift(self):
        os.environ["LOADED"] = os.environ["LOADED"].replace("com.leon.cat-panel.app", "")
        self.assertTrue(any("launchd" in f["area"] and f["item"] == "com.leon.cat-panel.app" for f in self.drift()))

    def test_legacy_work_panel_is_deferred_not_drift(self):
        legacy = {"Label": "com.leon.cat-panel.work", "ProgramArguments": ["/usr/bin/python3",
                  os.path.join(self.home, "cat-cafe-panel", "panel.py")]}
        self.write_plist(os.path.join(self.plists, "com.leon.cat-panel.work.plist"), legacy)
        rows = [f for f in converge.check() if f["item"] == "com.leon.cat-panel.work"]
        self.assertEqual([f["status"] for f in rows if f["area"] == "plist"], ["deferred"])
        self.assertNotIn("drift", {f["status"] for f in rows})                        # 有載入：launchd 那列是 ok

    def test_placeholder_in_shared_config_is_drift(self):
        self.write_shared("dispatch", {"state": {"prefix": "commeet"}, "repo": {"slug": "example-org/example-repo"}})
        details = " ".join(f["detail"] for f in self.drift() if f["area"] == "private-config")
        self.assertIn("example-org", details)
        self.assertIn("panel.repo", details)                           # 必填 key 也一起報

    def test_v1_lib_dir_in_release_config_is_drift(self):
        self.write_shared("orchestrator", {"state": {"prefix": "commeet"}, "default_project": "r",
                                           "v1": {"lib_dir": "~/.claude/skills/dispatch"}})
        self.assertTrue(any("v1.lib_dir" in f["detail"] for f in self.drift()))

    def test_missing_user_hook_is_drift(self):
        self.write_settings(converge.USER_SETTINGS_HOOKS[1:])
        self.assertTrue(any(f["area"] == "user-settings" for f in self.drift()))

    def test_json_output_and_instance_filter(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            rc = converge.main(["check", "--instance", "app", "--json"])
        rows = json.loads(out.getvalue())
        self.assertEqual(rc, 0)
        self.assertTrue(rows and all(r.get("instance") in ("app", None) for r in rows))


if __name__ == "__main__":
    unittest.main()
