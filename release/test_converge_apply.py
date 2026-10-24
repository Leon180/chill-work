#!/usr/bin/env python3
"""converge.py apply：沿用 test_converge 的暫存機器，弄壞幾樣，確認 --dry-run 不動手、apply 修好、第二次是 0 個動作。

launchctl 換成有狀態的替身：bootstrap／bootout 會改「已載入」清單（$LOADED_FILE），print 照清單回答。
繼承的 check 案例會在這個替身下再跑一次。
"""
import argparse
import io
import json
import os
import plistlib
import shutil
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import converge  # noqa: E402
import converge_apply  # noqa: E402
import test_converge  # noqa: E402

STATEFUL_LAUNCHCTL = """#!/bin/bash
state="$LOADED_FILE"
echo "$*" >> "$LAUNCHCTL_LOG"
case "$1" in
  print) grep -qx "${2##*/}" "$state" && exit 0; exit 113 ;;
  bootout) grep -vx "${2##*/}" "$state" > "$state.tmp"; mv "$state.tmp" "$state"; exit 0 ;;
  bootstrap) [ -n "$FAIL_BOOTSTRAP" ] && { echo "Bootstrap failed: 5" >&2; exit 5; }
             basename "$3" .plist >> "$state"; exit 0 ;;
esac
exit 1
"""


CLAUDE_STUB = """#!/bin/bash
# claude plugin update <id>：把 installed_plugins.json 的版本改成 $NEW_VERSION；其他子指令只記 log
echo "$*" >> "$CLAUDE_LOG"
[ -n "$FAIL_CLAUDE" ] && { echo "boom" >&2; exit 1; }
if [ "$1 $2" = "plugin update" ]; then
  python3 - "$HOME/.claude/plugins/installed_plugins.json" "$3" "$NEW_VERSION" <<'PY'
import json, sys
path, plugin, version = sys.argv[1:]
data = json.load(open(path))
data["plugins"][plugin][0]["version"] = version
json.dump(data, open(path, "w"))
PY
fi
exit 0
"""


class Apply(test_converge.Machine):
    def setUp(self):
        super().setUp()
        self.state = os.path.join(self.home, "loaded.txt")
        self.log = os.path.join(self.home, "launchctl.log")
        with open(self.state, "w") as handle:
            handle.write("\n".join(os.environ["LOADED"].split()) + "\n")
        stub = os.path.join(self.home, "launchctl-stateful")
        with open(stub, "w") as handle:
            handle.write(STATEFUL_LAUNCHCTL)
        os.chmod(stub, 0o755)
        claude = os.path.join(self.home, "claude-stub")
        with open(claude, "w") as handle:
            handle.write(CLAUDE_STUB)
        os.chmod(claude, 0o755)
        self.claude_log = os.path.join(self.home, "claude.log")
        os.environ.update({"CHILL_LAUNCHCTL": stub, "LOADED_FILE": self.state, "LAUNCHCTL_LOG": self.log,
                           "CHILL_CLAUDE": claude, "CLAUDE_LOG": self.claude_log,
                           "NEW_VERSION": test_converge.PLUGIN_VERSION})
        mock.patch.object(converge_apply.time, "sleep", lambda _s: None).start()
        self.addCleanup(mock.patch.stopall)

    def apply(self, *flags):
        args = argparse.Namespace(instance=None, dry_run="--dry-run" in flags, json=False)
        with mock.patch("sys.stdout", io.StringIO()) as out:
            rc = converge_apply.main(args)
        return rc, out.getvalue()

    def loaded(self):
        with open(self.state) as handle:
            return handle.read()

    def ops(self, instance=None):
        return [fix["op"] for _, fix in converge_apply.plan(instance)]

    def watchdog(self, instance):
        return next(w for w in converge.expected_plists() if w["kind"] == "watchdog" and w["instance"] == instance)

    def break_machine(self):
        """一次弄壞五樣：都是 apply 能自己修的。"""
        os.unlink(os.path.join(self.chill, "current-app"))
        app = next(w for w in converge.expected_plists() if w["plist"]["Label"] == "com.leon.cat-panel.app")
        bad = {**app["plist"], "EnvironmentVariables": {**app["plist"]["EnvironmentVariables"], "PANEL_PORT": "9999"}}
        bad["ProgramArguments"] = ["/opt/homebrew/bin/python3", *app["plist"]["ProgramArguments"][1:]]
        self.write_plist(app["path"], bad)
        with open(self.state, "w") as handle:      # work 的 watchdog 沒載入
            handle.write("\n".join(l for l in os.environ["LOADED"].split()
                                   if l != self.watchdog("work")["plist"]["Label"]) + "\n")
        self.write_hwmon(os.path.join(self.home, "orchestrator", "hwmon.py"))
        os.unlink(os.path.join(self.home, ".claude", "hooks", "block-cd.sh"))
        return app

    def test_unloaded_label_is_drift(self):
        """繼承的版本改 $LOADED；有狀態的替身看的是 $LOADED_FILE。"""
        with open(self.state, "w") as handle:
            handle.write("\n".join(l for l in os.environ["LOADED"].split() if l != "com.leon.cat-panel.app") + "\n")
        self.assertTrue(any(f["area"] == "launchd" and f["item"] == "com.leon.cat-panel.app" for f in self.drift()))

    # ── 案例 ──
    def test_converged_machine_needs_no_actions(self):
        self.assertEqual(converge_apply.plan(), [])
        self.assertEqual(self.apply("--dry-run")[0], 0)

    def test_dry_run_lists_actions_and_changes_nothing(self):
        self.break_machine()
        before = sorted(os.listdir(self.chill)), self.loaded()
        rc, out = self.apply("--dry-run")
        self.assertEqual(rc, 1)
        # manual：hwmon 跑 ~/orchestrator 也讓 engine 列 drift；hwmon 的 plist 修好後它自己就消失
        self.assertEqual(self.ops(), ["link", "link", "plist", "plist", "load", "manual"])
        self.assertIn("current-app", out)
        self.assertEqual((sorted(os.listdir(self.chill)), self.loaded()), before)
        self.assertFalse(os.path.exists(os.path.join(self.chill, "backups")))

    def test_apply_fixes_everything_and_is_idempotent(self):
        app = self.break_machine()
        rc, out = self.apply()
        self.assertEqual(rc, 0, out)
        self.assertEqual([r for r in converge.check() if r["status"] == "drift"], [])
        self.assertEqual(converge_apply.plan(), [])                       # 第二次：0 個動作
        self.assertEqual(self.apply()[0], 0)
        with open(app["path"], "rb") as handle:
            self.assertEqual(plistlib.load(handle)["ProgramArguments"][0], "/opt/homebrew/bin/python3")
        self.assertEqual(os.readlink(os.path.join(self.chill, "current-app")), os.path.join("releases", test_converge.RELEASE))

    def test_apply_backs_up_what_it_touches(self):
        app = self.break_machine()
        self.apply()
        backups = os.path.join(self.chill, "backups")
        (stamp,) = os.listdir(backups)
        root = os.path.join(backups, stamp)
        self.assertTrue(os.path.isfile(os.path.join(root, "files", app["path"].lstrip(os.sep))))
        with open(os.path.join(root, "links.tsv")) as handle:
            self.assertIn("current-app\t（不存在）", handle.read())
        self.assertTrue(os.path.isfile(os.path.join(root, "actions.json")))

    def test_rewritten_plist_is_reloaded_not_double_loaded(self):
        app = self.break_machine()
        self.apply()
        with open(self.log) as handle:
            calls = [l.split()[0] for l in handle if app["plist"]["Label"] in l or app["path"] in l]
        self.assertEqual([c for c in calls if c != "print"], ["bootout", "bootstrap"])

    def test_skills_dispatch_symlink_elsewhere_is_relinked(self):
        link = os.path.join(self.home, ".claude", "skills", "dispatch")
        other = os.path.join(self.home, "old-dispatch")
        shutil.copytree(os.path.join(self.chill, "releases", test_converge.RELEASE, "dispatch"), other)
        os.unlink(link)
        os.symlink(other, link)
        self.assertIn("link", self.ops())
        self.apply()
        self.assertEqual(os.readlink(link), os.path.join(self.chill, "current", "dispatch"))

    def test_real_directory_is_never_overwritten(self):
        link = os.path.join(self.home, ".claude", "skills", "dispatch")
        os.unlink(link)
        shutil.copytree(os.path.join(self.chill, "releases", test_converge.RELEASE, "dispatch"), link)
        steps = converge_apply.plan()
        self.assertTrue(any(f["op"] == "manual" and "實體目錄" in f["hint"] for _, f in steps), steps)
        self.assertEqual(self.apply()[0], 1)
        self.assertTrue(os.path.isdir(link) and not os.path.islink(link))

    def test_private_config_gap_is_manual_only(self):
        self.write_shared("dispatch", {"state": {"prefix": "commeet"}, "repo": {"slug": "example-org/example-repo"}})
        self.assertEqual(self.ops(), ["manual"])
        rc, out = self.apply()
        self.assertEqual(rc, 1)
        self.assertIn("REPORT-cutover-prereqs", out)
        self.assertFalse(os.path.exists(os.path.join(self.chill, "backups")))

    def test_instance_filter_keeps_only_that_instance(self):
        self.break_machine()
        items = [row["item"] for row, _ in converge_apply.plan("app")]
        self.assertIn("current-app", items)
        self.assertNotIn(self.watchdog("work")["plist"]["Label"], items)

    def test_failed_bootstrap_exits_2(self):
        os.unlink(self.watchdog("app")["path"])
        os.environ["FAIL_BOOTSTRAP"] = "1"
        self.addCleanup(os.environ.pop, "FAIL_BOOTSTRAP", None)
        rc, out = self.apply()
        self.assertEqual(rc, 2)
        self.assertIn("bootstrap", out)

    def test_marketplace_on_checkout_is_repointed_and_plugin_refreshed(self):
        checkout = os.path.join(self.home, "project", "chill-work", "mods")
        self.write_plugins(checkout, "0.2.0")
        self.assertEqual(self.ops(), ["marketplace", "plugin"])
        rc, out = self.apply()
        self.assertEqual(rc, 0, out)
        want = os.path.join(self.chill, "current", "mods")
        with open(os.path.join(self.home, ".claude", "settings.json")) as handle:
            settings = json.load(handle)
        self.assertEqual(settings["extraKnownMarketplaces"]["chill-work"]["source"]["path"], want)
        self.assertIn("hooks", settings)                                   # 其他欄位原樣保留
        with open(os.path.join(self.home, ".claude", "plugins", "known_marketplaces.json")) as handle:
            self.assertEqual(json.load(handle)["chill-work"]["installLocation"], want)
        with open(self.claude_log) as handle:
            self.assertEqual(handle.read().splitlines(),
                             ["plugin marketplace update chill-work", "plugin update chill-guards@chill-work"])
        self.assertEqual(converge_apply.plan(), [])
        (stamp,) = os.listdir(os.path.join(self.chill, "backups"))
        files = os.path.join(self.chill, "backups", stamp, "files", self.home.lstrip(os.sep), ".claude")
        self.assertTrue(os.path.isfile(os.path.join(files, "settings.json")))
        self.assertTrue(os.path.isfile(os.path.join(files, "plugins", "known_marketplaces.json")))

    def test_claude_cli_failure_exits_2(self):
        self.write_plugins(os.path.join(self.chill, "current", "mods"), "0.2.0")
        os.environ["FAIL_CLAUDE"] = "1"
        self.addCleanup(os.environ.pop, "FAIL_CLAUDE", None)
        rc, out = self.apply()
        self.assertEqual(rc, 2)
        self.assertIn("boom", out)

    def test_cli_routes_apply(self):
        with mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(converge.main(["apply", "--dry-run"]), 0)


if __name__ == "__main__":
    unittest.main()
