#!/usr/bin/env python3
"""chill-release 的完整演練（DESIGN-release-deploy §10 第 3 步）：假的 CHILL_HOME、拋棄式 git repo、
launchctl 與自我測試都換成替身。不碰 live。

    python3 test_release.py
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)
import rel_build  # noqa: E402
import chill_release  # noqa: E402
import rel_layout  # noqa: E402
import rel_normdiff  # noqa: E402
import rel_switch  # noqa: E402

STUB_SELFTEST = """import os, sys
name = sys.argv[sys.argv.index("--release") + 1]
open(os.environ["STUB_LOG"], "a").write(f"selftest {name}\\n")
sys.exit(1 if name in os.environ.get("STUB_FAIL", "").split(",") else 0)
"""
STUB_LAUNCHCTL = """#!/bin/bash
echo "launchctl $*" >> "$STUB_LOG"
"""


def _git(repo, *args):
    subprocess.run(["git", "-C", repo, *args], check=True, capture_output=True,
                   env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@x", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@x"})


def _rw(path):
    for dirpath, _dirs, _files in os.walk(path):
        os.chmod(dirpath, stat.S_IRWXU)
        for name in _files:
            p = os.path.join(dirpath, name)
            if not os.path.islink(p):
                os.chmod(p, stat.S_IRUSR | stat.S_IWUSR)


class Rehearsal(unittest.TestCase):
    def setUp(self):
        self.t = os.path.realpath(tempfile.mkdtemp(prefix="chill-rel-"))
        self.addCleanup(lambda: (_rw(self.t), shutil.rmtree(self.t, ignore_errors=True)))
        self.home = os.path.join(self.t, ".chill-work")
        self.repo = os.path.join(self.t, "repo")
        self.log = os.path.join(self.t, "stub.log")
        os.makedirs(os.path.join(self.home, "shared"))
        with open(os.path.join(self.home, "shared", "release.json"), "w") as handle:
            json.dump({"restart": {"personal": ["com.x.panel.personal"], "work": ["com.x.panel.work", "com.x.hwmon"]},
                       "keep": 2}, handle)
        stub = os.path.join(self.t, "selftest_stub.py")
        with open(stub, "w") as handle:
            handle.write(STUB_SELFTEST)
        lc = os.path.join(self.t, "launchctl")
        with open(lc, "w") as handle:
            handle.write(STUB_LAUNCHCTL)
        os.chmod(lc, 0o755)
        env = {"CHILL_HOME": self.home, "CHILL_SELFTEST": stub, "CHILL_LAUNCHCTL": lc, "STUB_LOG": self.log,
               "STUB_FAIL": "", "ORCH_INSTANCES_FILE": os.path.join(self.t, "no-instances.json")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.makedirs(self.repo)
        _git(self.repo, "init", "-q", "-b", "main")
        self.commit({"dispatch/x.py": "X = 1\n", "panel/js/a.js": "var a = 1;\n", "hooks/h.sh": "exit 0\n"}, "first")

    def commit(self, files, msg):
        for rel, text in files.items():
            path = os.path.join(self.repo, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as handle:
                handle.write(text)
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-q", "-m", msg)
        return subprocess.run(["git", "-C", self.repo, "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()

    def stub_log(self):
        try:
            return open(self.log).read().splitlines()
        except OSError:
            return []

    def test_full_cycle(self):
        v1 = rel_build.build(self.repo, "HEAD", "0.1.0")
        rel = rel_layout.release_path(v1)
        self.assertEqual(rel_build.verify(v1), [])
        self.assertEqual(rel_layout.build_info(v1)["kind"], "control")                 # 沒有上一版
        with self.assertRaises(PermissionError):
            open(os.path.join(rel, "dispatch", "x.py"), "w")                        # 唯讀
        self.assertEqual(rel_build.build(self.repo, "HEAD", "0.1.0"), v1)               # 同名不重建

        r = rel_switch.switch(v1, "all")
        self.assertTrue(r["ok"], r)
        self.assertEqual(rel_layout.links(), {"current": v1, "current-work": v1, "current-personal": v1})
        self.assertFalse(os.path.isabs(os.readlink(os.path.join(self.home, "current"))))   # 相對連結
        self.assertIn(f"launchctl kickstart -k gui/{os.getuid()}/com.x.hwmon", self.stub_log())

        self.commit({"panel/js/a.js": "var a = 2;\n"}, "ui only")
        v2 = rel_build.build(self.repo, "HEAD", "0.2.0")
        info = rel_layout.build_info(v2)
        self.assertEqual((info["kind"], info["previous"], info["changed"]), ("ui", v1, ["panel/js/a.js"]))
        self.assertIn("ui only", info["log"][0])

        self.assertTrue(rel_switch.switch(v2, "personal")["ok"])                        # canary：只換 personal
        self.assertEqual(rel_layout.links(), {"current": v1, "current-work": v1, "current-personal": v2})

        self.commit({"dispatch/x.py": "X = 2\n"}, "control change")
        v3 = rel_build.build(self.repo, "HEAD", "0.3.0")
        self.assertEqual(rel_layout.build_info(v3)["kind"], "control")
        os.environ["STUB_FAIL"] = v3
        r = rel_switch.switch(v3, "work")
        self.assertFalse(r["ok"])
        self.assertEqual(r["rolled_back_to"], v1)
        self.assertNotIn("stuck", r)
        self.assertEqual(rel_layout.links(), {"current": v1, "current-work": v1, "current-personal": v2})   # 自動回退
        self.assertIn(v3, rel_layout.bad())
        refused = rel_switch.switch(v3, "work")
        self.assertFalse(refused["ok"])
        self.assertIn("--force-retry", refused["problems"][0])
        self.assertEqual([r["action"] for r in rel_layout.revisions()],
                         ["switch", "selftest-pass", "switch", "selftest-pass", "switch", "auto-rollback"])

        rb = rel_switch.rollback("personal")
        self.assertTrue(rb["ok"], rb)
        self.assertEqual(rel_layout.link_target("current-personal"), v1)

        self.assertEqual(rel_switch.prune(), [])                                        # keep=2（shared/release.json）：v2、v3 最新，v1 有連結
        self.assertEqual(rel_switch.prune(keep=1), [v2])                                # 只留最新 1 份：v1 有連結、v3 最新 → v2 可刪

    def test_linked_state_dir_points_to_shared(self):
        """release 唯讀，但 hwmon 寫 ~/orchestrator/state/hwmon：建置時 orchestrator/state 換成指向 shared 的連結。"""
        self.commit({"orchestrator/hwmon.py": "x = 1\n", "orchestrator/state/.gitkeep": ""}, "with state dir")
        v = rel_build.build(self.repo, "HEAD", "0.5.0")
        link = os.path.join(rel_layout.release_path(v), "orchestrator", "state")
        self.assertTrue(os.path.islink(link))
        self.assertEqual(os.readlink(link), os.path.join(self.home, "shared", "orchestrator", "state"))
        with open(os.path.join(link, "probe.json"), "w") as handle:                 # 經由連結寫得進去
            handle.write("{}")
        self.assertEqual(rel_build.verify(v), [])                                      # 寫進 shared 不影響 MANIFEST

    def test_linked_worker_settings_point_to_shared(self):
        """舊 worker 的 respawnFlags 釘著 <引擎目錄>/worker-settings.json：release 裡要是指向 shared 那份的連結。"""
        self.commit({"dispatch/dispatch.sh": "true\n", "orchestrator/orch.sh": "true\n"}, "two engines")
        v = rel_build.build(self.repo, "HEAD", "0.5.1")
        for comp in ("dispatch", "orchestrator"):
            with self.subTest(comp=comp):
                link = os.path.join(rel_layout.release_path(v), comp, "worker-settings.json")
                self.assertTrue(os.path.islink(link))
                self.assertEqual(os.readlink(link), os.path.join(self.home, "shared", comp, "worker-settings.json"))
        self.assertEqual(rel_build.verify(v), [])

    def test_tampered_release_refused(self):
        v1 = rel_build.build(self.repo, "HEAD", "0.1.0")
        path = os.path.join(rel_layout.release_path(v1), "dispatch", "x.py")
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
        os.chmod(os.path.dirname(path), stat.S_IRWXU)
        with open(path, "w") as handle:
            handle.write("X = 'evil'\n")
        r = rel_switch.switch(v1, "all")
        self.assertFalse(r["ok"])
        self.assertTrue(any("dispatch/x.py" in p for p in r["problems"]))
        self.assertEqual(rel_layout.links()["current"], "")                              # 什麼都沒換
        self.assertEqual(self.stub_log(), [])

    def write_instances(self, *names):
        path = os.path.join(self.t, "orch-instances.json")
        with open(path, "w") as handle:
            json.dump({"instances": [{"name": n} for n in names]}, handle)
        os.environ["ORCH_INSTANCES_FILE"] = path

    def test_missing_registry_keeps_work_and_personal(self):
        self.assertEqual(sorted(rel_layout.target_links()), ["all", "personal", "work"])
        self.assertEqual(rel_layout.target_links()["work"], ("current-work", "current"))

    def test_targets_follow_instance_registry(self):
        self.write_instances("personal", "app")                                          # work 沒列也一定在
        targets = rel_layout.target_links()
        self.assertEqual(targets["app"], ("current-app",))
        self.assertEqual(set(targets["all"]), {"current", "current-work", "current-personal", "current-app"})
        self.assertEqual(set(rel_layout.links()), {"current", "current-work", "current-personal", "current-app"})

    def test_bad_registry_fails_closed(self):
        path = os.path.join(self.t, "orch-instances.json")
        with open(path, "w") as handle:
            json.dump({"instances": [{"name": "../evil"}]}, handle)
        os.environ["ORCH_INSTANCES_FILE"] = path
        with self.assertRaises(ValueError):
            rel_layout.target_links()

    def test_switch_app_moves_only_its_link(self):
        self.write_instances("work", "personal", "app")
        v1 = rel_build.build(self.repo, "HEAD", "0.1.0")
        self.assertTrue(rel_switch.switch(v1, "app")["ok"])
        self.assertEqual(rel_layout.link_target("current-app"), v1)
        self.assertEqual(rel_layout.link_target("current-personal"), "")
        self.assertEqual(rel_layout.link_target("current"), "")
        self.assertFalse(rel_switch.rollback("app")["ok"])                                # 第一次切換：沒有上一版

    def test_dry_run_changes_nothing(self):
        v1 = rel_build.build(self.repo, "HEAD", "0.1.0")
        r = rel_switch.switch(v1, "work", dry_run=True)
        self.assertTrue(r["ok"] and r["dry_run"])
        self.assertEqual([c["link"] for c in r["changes"]], ["current-work", "current"])
        self.assertEqual(rel_layout.links()["current"], "")
        self.assertFalse(os.path.exists(os.path.join(self.home, "revisions.log")))

    def test_first_switch_failure_is_stuck_with_manual_steps(self):
        v1 = rel_build.build(self.repo, "HEAD", "0.1.0")
        os.environ["STUB_FAIL"] = v1
        r = rel_switch.switch(v1, "all")
        self.assertFalse(r["ok"])
        self.assertTrue(r["stuck"])
        self.assertTrue(r["manual"])

    def test_only_main_commits(self):
        _git(self.repo, "checkout", "-q", "-b", "feature")
        self.commit({"dispatch/y.py": "Y = 1\n"}, "not on main")
        with self.assertRaises(rel_build.BuildError):
            rel_build.build(self.repo, "HEAD", "0.9.0")
        self.assertTrue(rel_build.build(self.repo, "HEAD", "0.9.0", allow_any=True))

    def test_prune_removes_old_unlinked(self):
        names = []
        for i in range(4):
            self.commit({"dispatch/x.py": f"X = {i + 10}\n"}, f"c{i}")
            names.append(rel_build.build(self.repo, "HEAD", f"0.{i + 1}.0"))
        rel_switch.switch(names[3], "all")
        doomed = rel_switch.prune(keep=2)
        self.assertEqual(doomed, names[:2])
        rel_switch.prune(keep=2, apply=True)
        self.assertEqual([n for n, _ in rel_layout.all_releases()], names[2:])

    def test_cli_status_and_bad_name(self):
        rel_build.build(self.repo, "HEAD", "0.1.0")
        self.assertEqual(chill_release.main(["status", "--json"]), 0)
        self.assertEqual(chill_release.main(["switch", "../etc+passwd", "--target", "all"]), 2)


class KindsTest(unittest.TestCase):
    def test_classify(self):
        self.assertEqual(rel_build.classify(["panel/js/a.js", "panel/panel.html"]), "ui")
        self.assertEqual(rel_build.classify(["panel/js/a.js", "panel/panel.py"]), "control")
        self.assertEqual(rel_build.classify([]), "control")
        self.assertEqual(rel_build.classify(["hooks/deliver-inbox.sh"]), "control")

    def test_ui_patterns_never_cover_code(self):
        for pat in rel_build.ui_patterns():
            self.assertFalse(pat.endswith((".py", ".sh", ".json")) or pat.endswith("*") and "panel/" not in pat, pat)
        for path in ("panel/panel.py", "panel/tracking.py", "dispatch/dispatch.sh", "orchestrator/x.py",
                     "panel/js/../panel.py"):
            self.assertEqual(rel_build.classify([path]), "control", path)


class NormDiffTest(unittest.TestCase):
    def test_map_expected_and_one_sided(self):
        t = tempfile.mkdtemp(prefix="normdiff-")
        a, b = os.path.join(t, "rel"), os.path.join(t, "live")
        for d in (a, b):
            os.makedirs(os.path.join(d, "__pycache__"))
        open(os.path.join(a, "same.py"), "w").write("p = '/Users/me/x'\n")
        open(os.path.join(b, "same.py"), "w").write("p = '/Users/you/x'\n")
        open(os.path.join(a, "diff.py"), "w").write("a = 1\nb = 2\n")
        open(os.path.join(b, "diff.py"), "w").write("a = 1\nb = 3\n")
        open(os.path.join(b, "x.py.bak-2026"), "w").write("junk\n")
        open(os.path.join(b, "only_live.py"), "w").write("y\n")
        m = os.path.join(t, "map.json")
        json.dump([["/Users/me", "/Users/you"]], open(m, "w"))
        r = rel_normdiff.compare(a, b, m)
        self.assertEqual(len(r["unexpected_keys"]), 1)
        self.assertTrue(r["unexpected_keys"][0].startswith("diff.py#"))
        self.assertEqual(r["only_other"], ["only_live.py"])                         # .bak 不列
        exp = os.path.join(t, "expected.txt")
        open(exp, "w").write(r["unexpected_keys"][0] + "  # Leon 審過：b 改成 3\n")
        r2 = rel_normdiff.compare(a, b, m, exp)
        self.assertEqual((r2["unexpected_keys"], r2["expected"]), ([], 1))


if __name__ == "__main__":
    unittest.main()
