"""panel_release（DESIGN-release-deploy §7、R6）：版本、release 清單、兩段式切換（計畫→一次性確認碼→背景切換）、
限流、auto_ui 只在純 UI 新版時才動。CHILL_HOME 全在暫存目錄；背景切換的行程用替身。

    python3 -m unittest tests/test_panel_release.py -v
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import panel_release as pr  # noqa: E402
import rel_build  # noqa: E402  （panel_release 已把 <repo>/release 加進 sys.path）
import rel_layout  # noqa: E402

V1, V2, V3 = "0.1.0+" + "a" * 12, "0.2.0+" + "b" * 12, "0.3.0+" + "c" * 12


class Base(unittest.TestCase):
    def setUp(self):
        self.t = os.path.realpath(tempfile.mkdtemp(prefix="panel-rel-"))
        self.home = os.path.join(self.t, ".chill-work")
        patcher = mock.patch.dict(os.environ, {"CHILL_HOME": self.home, "PANEL_ORCH_INSTANCE": "personal",
                                                  "ORCH_INSTANCES_FILE": os.path.join(self.home, "no-instances.json")})
        patcher.start()
        self.addCleanup(patcher.stop)
        for name, at, kind in ((V1, "2026-10-15T10:00:00", "control"), (V2, "2026-10-15T11:00:00", "ui"),
                               (V3, "2026-10-15T12:00:00", "ui")):
            d = rel_layout.release_path(name)
            os.makedirs(os.path.join(d, "panel"))
            with open(os.path.join(d, "BUILD.json"), "w") as handle:
                json.dump({"name": name, "sha": name[-12:] * 3, "version": name.split("+")[0], "built_at": at,
                           "kind": kind, "log": [f"{name} 的變更"], "changed": ["panel/js/a.js"]}, handle)
            with open(os.path.join(d, "MANIFEST.sha256"), "w") as handle:
                handle.write(rel_build.manifest(d))
        rel_layout.swap("current-personal", V1)
        pr._pending.clear()
        pr._last_switch.update(at=0.0, log="", release="", target="")
        self.spawned = []
        sp = mock.patch.object(pr, "_spawn", side_effect=lambda n, t: self.spawned.append((n, t)) or "/x.log")
        sp.start()
        self.addCleanup(sp.stop)

    def config(self, **cfg):
        os.makedirs(os.path.join(self.home, "shared"), exist_ok=True)
        with open(os.path.join(self.home, "shared", "release.json"), "w") as handle:
            json.dump(cfg, handle)


class VersionTest(Base):
    def test_checkout_mode_reports_git_sha(self):
        v = pr.version()
        self.assertFalse(v["in_release"])
        self.assertRegex(v["sha"], r"^[0-9a-f]{40}$")
        self.assertEqual(v["instance"], "personal")

    def test_release_listing(self):
        data = pr.releases()
        self.assertEqual([r["name"] for r in data["releases"]], [V1, V2, V3])
        self.assertEqual(data["links"]["current-personal"], V1)
        self.assertFalse(data["auto_ui"])
        self.assertEqual(data["error"], "")


class SwitchTest(Base):
    def test_two_step_with_single_use_token(self):
        code, first = pr.request_switch({"release": V2, "target": "personal"}, now=1000.0)
        self.assertEqual(code, 200, first)
        self.assertEqual(first["plan"]["changes"], [{"link": "current-personal", "from": V1, "to": V2}])
        self.assertEqual(self.spawned, [])                                         # 計畫不切
        code, second = pr.request_switch({"release": V2, "target": "personal", "confirm_token": first["confirm_token"]},
                                         now=1001.0)
        self.assertEqual(code, 202, second)
        self.assertEqual(self.spawned, [(V2, "personal")])
        code, _ = pr.request_switch({"release": V2, "target": "personal", "confirm_token": first["confirm_token"]},
                                    now=1100.0)
        self.assertEqual(code, 409)                                                # 確認碼只能用一次

    def test_token_bound_to_release_and_target_and_expires(self):
        _c, plan = pr.request_switch({"release": V2, "target": "personal"}, now=1000.0)
        tok = plan["confirm_token"]
        self.assertEqual(pr.request_switch({"release": V3, "target": "personal", "confirm_token": tok}, now=1001.0)[0], 409)
        _c, plan = pr.request_switch({"release": V2, "target": "personal"}, now=2000.0)
        self.assertEqual(pr.request_switch({"release": V2, "target": "personal", "confirm_token": plan["confirm_token"]},
                                           now=2000.0 + pr.TOKEN_TTL_S + 1)[0], 409)
        self.assertEqual(self.spawned, [])

    def test_rate_limited(self):
        for at in (1000.0, 1010.0):
            _c, plan = pr.request_switch({"release": V2, "target": "personal"}, now=at)
            code, _ = pr.request_switch({"release": V2, "target": "personal", "confirm_token": plan["confirm_token"]}, now=at)
        self.assertEqual(code, 429)
        self.assertEqual(len(self.spawned), 1)

    def test_registry_instance_is_a_target(self):
        path = os.path.join(self.home, "orch-instances.json")
        with open(path, "w") as handle:
            json.dump({"instances": [{"name": "work"}, {"name": "app"}]}, handle)
        with mock.patch.dict(os.environ, {"ORCH_INSTANCES_FILE": path}):
            code, plan = pr.request_switch({"release": V2, "target": "app"}, now=1000.0)
            self.assertEqual(code, 200)
            self.assertEqual(plan["plan"]["changes"], [{"link": "current-app", "from": "", "to": V2}])
            self.assertEqual(pr.request_switch({"release": V2, "target": "personal"}, now=1000.0)[0], 400)

    def test_bad_input_and_problems(self):
        for body in ({"release": "../x", "target": "all"}, {"release": V2, "target": "prod"}, [], None):
            self.assertEqual(pr.request_switch(body)[0], 400)
        rel_layout.mark_bad(V2, "selftest failed")
        code, payload = pr.request_switch({"release": V2, "target": "personal"})
        self.assertEqual(code, 409)
        self.assertIn("--force-retry", payload["message"])


class AutoUiTest(Base):
    def in_release(self, name):
        return mock.patch.object(pr, "_build_json", return_value=rel_layout.build_info(name))

    def test_off_by_default(self):
        with self.in_release(V1):
            self.assertIsNone(pr.auto_ui_candidate())
            self.assertIsNone(pr.auto_ui_tick(now=5000.0))
        self.assertEqual(self.spawned, [])

    def test_on_picks_newest_ui(self):
        self.config(auto_ui=True)
        with self.in_release(V2):
            self.assertEqual(pr.auto_ui_candidate(), V3)
            self.assertEqual(pr.auto_ui_tick(now=5000.0), V3)
        self.assertEqual(self.spawned, [(V3, "personal")])

    def test_on_but_any_control_in_between_blocks(self):
        self.config(auto_ui=True)
        with self.in_release(V1):                                                  # 往後 V2、V3 都 ui → 可以
            self.assertEqual(pr.auto_ui_candidate(), V3)
        info = rel_layout.build_info(V3)
        path = os.path.join(rel_layout.release_path(V3), "BUILD.json")
        with open(path, "w") as handle:
            json.dump({**info, "kind": "control"}, handle)
        with self.in_release(V1):
            self.assertIsNone(pr.auto_ui_candidate())                              # 有一版是 control → 不自動
        rel_layout.mark_bad(V3, "x")
        with self.in_release(V1):
            self.assertEqual(pr.auto_ui_candidate(), V2)                           # bad 的不算；只剩 V2（ui）

    def test_checkout_never_auto(self):
        self.config(auto_ui=True)
        self.assertIsNone(pr.auto_ui_candidate())


class OpenItemsRowTest(Base):
    def test_row_for_newest_unlinked_release(self):
        import open_items as oi
        rows = oi.from_releases(pr.releases(), 1_792_000_000.0)
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["kind"], row["owner"], row["ref"]), ("release", "you", V3))
        self.assertEqual(row["action"], {"kind": "release", "name": V3, "target": "personal"})
        self.assertIn("只動面板畫面", row["title"])

    def test_no_row_when_linked_or_bad(self):
        import open_items as oi
        rel_layout.swap("current-personal", V3)
        self.assertEqual(oi.from_releases(pr.releases(), 1.0), [])                 # 已經在最新版
        rel_layout.swap("current-personal", V1)
        rel_layout.mark_bad(V3, "x")
        rel_layout.mark_bad(V2, "x")
        self.assertEqual(oi.from_releases(pr.releases(), 1.0), [])                 # 比較新的都是 bad
        self.assertEqual(oi.from_releases(None, 1.0), [])
        self.assertEqual(oi.from_releases({"releases": [{"name": "../x", "newer": True}]}, 1.0), [])


class RouteGuardTest(unittest.TestCase):
    def test_switch_is_local_only_post(self):
        """讀原始碼，不 import panel（import 會讀預設的 live 路徑）。"""
        import ast
        with open(os.path.join(HERE, "..", "panel.py"), encoding="utf-8") as handle:
            tree = ast.parse(handle.read())
        found = next(n for n in tree.body if isinstance(n, ast.Assign)
                     and getattr(n.targets[0], "id", "") == "LOCAL_ONLY_POSTS")
        values = {c.value for c in ast.walk(found.value) if isinstance(c, ast.Constant)}
        self.assertIn("/api/releases/switch", values)


if __name__ == "__main__":
    unittest.main()
