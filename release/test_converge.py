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
PLUGIN_VERSION = "0.2.1"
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
        rel = os.path.join(self.chill, "releases", RELEASE)
        for sub in ("dispatch/hooks", "orchestrator", "mods/.claude-plugin", "mods/chill-guards/.claude-plugin"):
            os.makedirs(os.path.join(rel, sub))
        with open(os.path.join(rel, "mods", ".claude-plugin", "marketplace.json"), "w") as handle:
            json.dump({"name": "chill-work", "plugins": [{"name": "chill-guards", "source": "./chill-guards"}]}, handle)
        with open(os.path.join(rel, "mods", "chill-guards", ".claude-plugin", "plugin.json"), "w") as handle:
            json.dump({"name": "chill-guards", "version": PLUGIN_VERSION}, handle)
        with open(os.path.join(rel, "BUILD.json"), "w") as handle:
            json.dump({"name": RELEASE}, handle)
        for script in ("hwmon.py", "watchdog.sh"):
            open(os.path.join(rel, "orchestrator", script), "w").close()
        os.makedirs(os.path.join(self.home, ".claude", "skills"))
        os.symlink(os.path.join(self.chill, "current", "dispatch"), os.path.join(self.home, ".claude", "skills", "dispatch"))
        os.makedirs(os.path.join(self.home, "orchestrator", "state", "hwmon"))           # workspace：留著、但沒人跑它的程式碼
        self.write_instances([{"name": "work", "extra_panels": [{"port": 8799, "label": "com.leon.cat-panel.work-chill"}]},
                              {"name": "app", "root_cwd": self.home, "panel_port": 8802, "term_port": 8803}])
        for link in ("current", "current-work", "current-app"):
            os.symlink(os.path.join("releases", RELEASE), os.path.join(self.chill, link))
        self.write_shared("dispatch", {"state": {"prefix": "commeet"}, "repo": {"slug": "o/r", "root": "~/r", "gh_account": "me"},
                                       "next_action": {"repo_owners": ["o"], "pr_author": "me"},
                                       "panel": {"repo": "o/chill"},           # local_git_dir 不設＝沒有本機合併豁免（R2）
                                       "scope": {"me_clickup_id": "1"}})
        self.write_shared("orchestrator", {"state": {"prefix": "commeet"}, "default_project": "r", "projects": {"r": {}}})
        os.makedirs(self.plists)
        labels = []
        for want in converge.expected_plists():
            self.write_plist(want["path"], want["plist"])
            labels.append(want["plist"]["Label"])
        self.write_hwmon(os.path.join(self.chill, "current", "orchestrator", "hwmon.py"))
        os.environ["LOADED"] = " ".join(labels + [converge.HWMON_LABEL])
        self.write_settings(converge.USER_SETTINGS_HOOKS)
        self.write_plugins(os.path.join(self.chill, "current", "mods"), PLUGIN_VERSION)

    def write_plugins(self, mods, version):
        """known_marketplaces.json 與 installed_plugins.json 照 live 的形狀（settings 那半在 write_settings）。"""
        plugins = os.path.join(self.home, ".claude", "plugins")
        os.makedirs(plugins, exist_ok=True)
        with open(os.path.join(plugins, "known_marketplaces.json"), "w") as handle:
            json.dump({"chill-work": {"source": {"source": "directory", "path": mods}, "installLocation": mods}}, handle)
        with open(os.path.join(plugins, "installed_plugins.json"), "w") as handle:
            json.dump({"version": 2, "plugins": {"chill-guards@chill-work": [{"scope": "user", "version": version}]}}, handle)
        with open(os.path.join(self.home, ".claude", "settings.json")) as handle:
            settings = json.load(handle)
        settings["extraKnownMarketplaces"] = {"chill-work": {"source": {"source": "directory", "path": mods}}}
        with open(os.path.join(self.home, ".claude", "settings.json"), "w") as handle:
            json.dump(settings, handle)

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

    def write_hwmon(self, script):
        self.write_plist(os.path.join(self.plists, converge.HWMON_LABEL + ".plist"),
                         {"Label": converge.HWMON_LABEL, "ProgramArguments": ["/usr/bin/python3", script, "run"],
                          "StandardOutPath": os.path.join(self.home, "orchestrator", "state", "hwmon", "hwmon.out.log")})

    def write_settings(self, hooks, extra=()):
        """~/.claude/hooks/*.sh 照 live 的形狀：symlink 到 ~/.claude/skills/dispatch/hooks/（B3 後解析進 release）。"""
        paths = [h.replace("{home}", self.home) for h in hooks]
        commands = [{"type": "command", "command": c} for c in paths + list(extra)]
        os.makedirs(os.path.join(self.home, ".claude", "hooks"), exist_ok=True)
        path = os.path.join(self.home, ".claude", "settings.json")
        old = {}
        if os.path.exists(path):
            with open(path) as handle:
                old = json.load(handle)
        with open(path, "w") as handle:
            json.dump({**old, "hooks": {"PreToolUse": [{"matcher": "Bash", "hooks": commands}]},
                       "enabledPlugins": {"chill-guards@chill-work": True}}, handle)
        user_hooks = os.path.join(self.home, ".claude", "hooks")
        dispatch_hooks = os.path.join(self.home, ".claude", "skills", "dispatch", "hooks")
        for path in paths:
            real = os.path.join(dispatch_hooks, os.path.basename(path)) if os.path.dirname(path) == user_hooks else path
            os.makedirs(os.path.dirname(real), exist_ok=True)
            with open(real, "w") as handle:
                handle.write("#!/bin/bash\n")
            if real != path and not os.path.lexists(path):
                os.symlink(real, path)

    def engine_row(self, item):
        return next(r for r in converge.check() if r["area"] == "engine" and r["item"] == item)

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

    def test_legacy_work_panel_without_ports_is_deferred_not_drift(self):
        legacy = {"Label": "com.leon.cat-panel.work", "ProgramArguments": ["/usr/bin/python3",
                  os.path.join(self.home, "cat-cafe-panel", "panel.py")]}
        self.write_plist(os.path.join(self.plists, "com.leon.cat-panel.work.plist"), legacy)
        rows = [f for f in converge.check() if f["item"] == "com.leon.cat-panel.work"]
        self.assertEqual([f["status"] for f in rows if f["area"] == "plist"], ["deferred"])
        self.assertNotIn("drift", {f["status"] for f in rows})                        # 有載入：launchd 那列是 ok

    def test_legacy_work_panel_with_ports_set_is_drift(self):
        self.write_instances([{"name": "work", "panel_port": 8787, "term_port": 8788,
                               "extra_panels": [{"port": 8799, "label": "com.leon.cat-panel.work-chill"}]},
                              {"name": "app", "root_cwd": self.home, "panel_port": 8802, "term_port": 8803}])
        self.assertEqual(self.drift(), [])                                             # 期望值本來就是 release 的 8787
        legacy = {"Label": "com.leon.cat-panel.work", "ProgramArguments": ["/usr/bin/python3",
                  os.path.join(self.home, "cat-cafe-panel", "panel.py")]}
        self.write_plist(os.path.join(self.plists, "com.leon.cat-panel.work.plist"), legacy)
        self.assertIn("com.leon.cat-panel.work", [f["item"] for f in self.drift() if f["area"] == "plist"])

    def test_watchdog_on_live_orchestrator_is_drift(self):
        want = next(w for w in converge.expected_plists() if w["kind"] == "watchdog" and w["instance"] == "app")
        live = {**want["plist"], "ProgramArguments": ["/bin/bash", os.path.join(self.home, "orchestrator", "watchdog.sh")]}
        self.write_plist(want["path"], live)
        items = [(f["area"], f["item"]) for f in self.drift()]
        self.assertIn(("plist", want["plist"]["Label"]), items)
        self.assertIn(("engine", "~/orchestrator"), items)

    def test_hwmon_on_live_orchestrator_is_drift(self):
        self.write_hwmon(os.path.join(self.home, "orchestrator", "hwmon.py"))
        found = [f for f in self.drift() if f["item"] == converge.HWMON_LABEL]
        self.assertTrue(found and "ProgramArguments" in found[0]["detail"], found)
        self.assertIn("com.leon.hwmon.plist", self.engine_row("~/orchestrator")["detail"])

    def test_missing_hwmon_plist_is_drift(self):
        os.unlink(os.path.join(self.plists, converge.HWMON_LABEL + ".plist"))
        self.assertIn(converge.HWMON_LABEL, [f["item"] for f in self.drift()])

    def test_orchestrator_workspace_without_references_is_ok(self):
        row = self.engine_row("~/orchestrator")
        self.assertEqual(row["status"], "ok")
        self.assertIn("workspace", row["detail"])

    def test_live_skills_dispatch_directory_is_drift(self):
        link = os.path.join(self.home, ".claude", "skills", "dispatch")
        os.unlink(link)
        shutil.copytree(os.path.join(self.chill, "releases", RELEASE, "dispatch"), link)
        self.assertEqual(self.engine_row("~/.claude/skills/dispatch")["status"], "drift")
        # ~/.claude/hooks/*.sh 的 symlink 與 settings 的 hook 現在都解析到 live 的 skills/dispatch
        detail = self.engine_row("~/orchestrator")["detail"]
        self.assertIn("hooks/block-cd.sh", detail)
        self.assertIn("settings.json", detail)
        self.assertIn("非 release 的 skills/dispatch", detail)

    def test_settings_hook_running_orchestrator_code_is_drift(self):
        self.write_settings(converge.USER_SETTINGS_HOOKS, extra=["python3 $HOME/orchestrator/askguard.py"])
        row = self.engine_row("~/orchestrator")
        self.assertEqual(row["status"], "drift")
        self.assertIn("askguard.py", row["detail"])

    def test_hook_symlink_into_other_skills_dispatch_is_drift(self):
        other = os.path.join(self.home, "project", "x", ".claude", "skills", "dispatch", "hooks")
        os.makedirs(other)
        open(os.path.join(other, "extra.sh"), "w").close()
        os.symlink(os.path.join(other, "extra.sh"), os.path.join(self.home, ".claude", "hooks", "extra.sh"))
        self.assertIn("hooks/extra.sh", self.engine_row("~/orchestrator")["detail"])

    def test_unrelated_launch_agent_running_orchestrator_code_is_drift(self):
        self.write_plist(os.path.join(self.plists, "com.leon.tech-radar.plist"),
                         {"Label": "com.leon.tech-radar",
                          "ProgramArguments": ["/bin/bash", "-c", f"python3 {self.home}/orchestrator/radar.py --once"]})
        self.assertIn("com.leon.tech-radar.plist", self.engine_row("~/orchestrator")["detail"])

    def test_placeholder_in_shared_config_is_drift(self):
        self.write_shared("dispatch", {"state": {"prefix": "commeet"}, "repo": {"slug": "example-org/example-repo"}})
        details = " ".join(f["detail"] for f in self.drift() if f["area"] == "private-config")
        self.assertIn("example-org", details)
        self.assertIn("panel.repo", details)                           # 必填 key 也一起報

    def test_unset_local_git_dir_is_not_drift(self):
        """R2：豁免登記表維持空的是刻意的，converge 不能把它當成漏設。"""
        self.assertFalse([f for f in self.drift() if f["area"] == "private-config"])

    def test_v1_lib_dir_in_release_config_is_drift(self):
        self.write_shared("orchestrator", {"state": {"prefix": "commeet"}, "default_project": "r",
                                           "v1": {"lib_dir": "~/.claude/skills/dispatch"}})
        self.assertTrue(any("v1.lib_dir" in f["detail"] for f in self.drift()))

    def test_missing_user_hook_is_drift(self):
        self.write_settings(converge.USER_SETTINGS_HOOKS[1:])
        self.assertTrue(any(f["area"] == "user-settings" for f in self.drift()))

    def test_marketplace_on_checkout_is_drift_with_logical_path_fix(self):
        """以前是 deferred；現在要指 current/mods（邏輯路徑），而不是 releases/<名>/mods 或主 checkout。"""
        for where in (os.path.join(self.home, "project", "chill-work", "mods"),
                      os.path.join(self.chill, "releases", RELEASE, "mods")):
            self.write_plugins(where, PLUGIN_VERSION)
            row = next(f for f in self.drift() if f["item"] == "chill-guards marketplace")
            self.assertEqual(row["fix"], {"op": "marketplace", "path": os.path.join(self.chill, "current", "mods")})

    def test_stale_plugin_cache_is_drift(self):
        self.write_plugins(os.path.join(self.chill, "current", "mods"), "0.2.0")
        row = next(f for f in self.drift() if f["item"] == "chill-guards plugin")
        self.assertIn("0.2.0", row["detail"])
        self.assertEqual(row["fix"]["op"], "plugin")

    def test_disabled_plugin_is_drift_with_enable_fix(self):
        with open(os.path.join(self.home, ".claude", "settings.json")) as handle:
            settings = json.load(handle)
        with open(os.path.join(self.home, ".claude", "settings.json"), "w") as handle:
            json.dump({**settings, "enabledPlugins": {}}, handle)
        row = next(f for f in self.drift() if f["item"] == "chill-guards plugin")
        self.assertEqual(row["fix"]["op"], "plugin_enable")

    def test_missing_bus_maintenance_plist_is_a_machine_wide_drift_with_a_fix(self):
        """PLAN-P1 PR-6：bus-maintenance 一直沒裝（§2.4 第 3 項）；converge 期望它在，apply 會裝上。"""
        os.unlink(os.path.join(self.plists, converge.BUS_MAINT_LABEL + ".plist"))
        row = next(f for f in self.drift() if f["item"] == converge.BUS_MAINT_LABEL)
        self.assertEqual((row["instance"], row["fix"]["op"]), (None, "plist"))
        self.assertTrue(row["fix"]["plist"]["ProgramArguments"][1].endswith("current/orchestrator/bus-maintenance.sh"))
        self.assertEqual(row["fix"]["plist"]["StartInterval"], 3600)

    def test_json_output_and_instance_filter(self):
        out = io.StringIO()
        with mock.patch("sys.stdout", out):
            rc = converge.main(["check", "--instance", "app", "--json"])
        rows = json.loads(out.getvalue())
        self.assertEqual(rc, 0)
        self.assertTrue(rows and all(r.get("instance") in ("app", None) for r in rows))


if __name__ == "__main__":
    unittest.main()
