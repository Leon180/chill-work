"""任務進度引擎：開關與單一寫者鎖、基準線、事件進任務動態、ETag、kubectl 讀不到、上限、釘選反查、回應不含本機路徑。

**不打任何網路**：ClickUp／gh 用假的，kubectl 用假的 runner，git 對暫存 fixture repo 建的 mirror。

    python3 -m unittest tests/test_tracking_progress_engine.py -v
"""
import json
import os
import shutil
import sys
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import progress                  # noqa: E402
import progress_git as pg        # noqa: E402
import tracking                  # noqa: E402
from test_tracking import FakeClickUp, Harness    # noqa: E402
from test_tracking_progress import build_fixture  # noqa: E402

SLUG = "Acme/app"
PULLS = f"repos/{SLUG}/pulls?state=all&sort=updated&direction=desc&per_page=100&page=1"
DEV_RUNS = f"repos/{SLUG}/actions/workflows/ci.yml/runs?per_page=20&branch=develop&event=push"
PROD_RUNS = f"repos/{SLUG}/actions/workflows/cd.yml/runs?per_page=50"      # cd.yml：test／stg／prod 共用（progress_deploys）


class TeamClickUp(FakeClickUp):
    tasks = []

    def get(self, path):
        if path.startswith("/team/"):
            self.meter.append({"path": path, "status": 200, "bytes": 10, "ms": 1})
            return {"tasks": list(TeamClickUp.tasks), "last_page": True}
        return super().get(path)


def task(tid, name, updated, status="fixing"):
    return {"id": tid, "name": name, "status": {"status": status, "type": "custom"}, "date_updated": str(updated),
            "assignees": [{"username": "leon"}]}


def gh_pr(number, title, base, state="open", merged_sha="", head_sha="", created="2026-09-20T00:00:00Z", updated="2026-09-20T00:00:00Z"):
    return {"number": number, "title": title, "state": state, "merged_at": "2026-09-20T01:00:00Z" if merged_sha else None,
            "base": {"ref": base}, "head": {"ref": f"fix/{number}", "sha": head_sha}, "merge_commit_sha": merged_sha,
            "created_at": created, "updated_at": updated}


class EngineBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="progress-engine-")
        cls.work, cls.ids = build_fixture(cls.tmp)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        FakeClickUp.pages = {}
        TeamClickUp.tasks = [task("86zz00015", "[1445] 供應商匯出 <img src=x onerror=1>", 3000), task("86zz00013", "[CF1017]", 2000)]
        self.h = Harness(self, cats=[{"id": "aaaa1111", "name": "worker", "group": "working"}], intents={})
        self.t = self.h.tracker
        self.t.c["clickup"] = TeamClickUp
        self.t.config["progress"] = {"slug": SLUG, "clickup_team": "11", "clickup_user": "22",
                                     "pod_prefix": "example-server-ap-"}
        self.t.bindings = {"by_cat": {"aaaa1111": {"name": "worker", "group": "working", "started": None, "targets": ["cu:86zz00015"]}},
                           "targets": {"cu:86zz00015": {"source": "clickup", "ref": "86zz00015", "kind": "task", "label": "CU-86zz00015",
                                                        "url": "https://app.clickup.com/t/86zz00015", "cats": ["aaaa1111"],
                                                        "why": {}, "via": {}}}, "at": 0, "notes": []}
        self.gh = self.h.gh
        self.kube_calls, self.kube_rc = [], 0
        self.mirror = os.path.join(self.h.dir, "mirror", "app.git")
        self.git = pg.GitMirror(self.mirror, self.work, self.work, clock=self.h.clock)
        self.p = progress.Progress(self.t, git=self.git, kubectl=self.kubectl, clock=self.h.clock)
        self.gh.put(PULLS, [gh_pr(7315, "fix(supplier): [CU-86zz00015] 繁中", "main", head_sha=self.ids["X"]),
                            gh_pr(7308, "fix hotfix [CU-86zz00013]", "hotfix/v1.0.0", "closed", self.ids["H"], self.ids["H"])])
        self.gh.put(DEV_RUNS, {"workflow_runs": [{"id": 5, "head_sha": self.ids["develop"], "head_branch": "develop",
                                                  "status": "completed", "created_at": "2026-09-20T00:00:00Z"}]})
        self.gh.put(f"repos/{SLUG}/actions/runs/5/jobs?per_page=100", {"jobs": [
            {"name": "deploy / 部署K8s / Deploy to dev K8s", "status": "completed", "conclusion": "success", "completed_at": "2026-09-20T00:10:00Z"}]})
        self.gh.put(PROD_RUNS, {"workflow_runs": []})
        self.checks(self.ids["X"], "failure")
        self.checks(self.ids["H"], "success")

    def checks(self, sha, conclusion):
        self.gh.put(f"repos/{SLUG}/commits/{sha}/check-runs?per_page=100",
                    {"check_runs": [{"name": "unit-test", "status": "completed", "conclusion": conclusion}]})

    def kubectl(self, cmd, **kw):
        self.kube_calls.append(cmd)
        if self.kube_rc:
            return types.SimpleNamespace(returncode=1, stdout="", stderr="error: Unauthorized")
        pods = {"items": [{"metadata": {"name": "example-server-ap-1"}, "spec": {"containers": [{"image": "r/example-server:1.0.1"}]}}]}
        return types.SimpleNamespace(returncode=0, stdout=json.dumps(pods), stderr="")

    def round(self, advance=400):
        self.h.clock.t += advance
        self.t.config["enabled"] = True
        return self.p.run_round()

    def row(self, tid):
        return next(r for r in self.p.snapshot()["tickets"] if r["id"] == tid)


class SwitchTest(EngineBase):
    def test_disabled_makes_zero_calls(self):
        self.t.config["enabled"] = False
        self.assertEqual(self.p.run_round(), 0)
        self.assertEqual((self.gh.calls, self.kube_calls, self.git.calls, len(TeamClickUp.instances) if hasattr(TeamClickUp, "instances") else 0),
                         ([], [], 0, len(TeamClickUp.instances)))
        self.assertFalse(os.path.exists(self.mirror), "關閉時連 mirror 都不建")
        self.round()
        self.assertTrue(self.gh.calls, "對照組：開啟後會打")

    def test_passive_panel_does_not_poll(self):
        self.t.lock.claim()
        other = tracking.Tracker(self.h.dir, self.t.p, self.t.c, sleeper=lambda s: None, token_dir=self.h.dir, clock=self.h.clock)
        other.config["enabled"] = True
        p2 = progress.Progress(other, git=pg.GitMirror(self.mirror + "2", self.work, self.work), kubectl=self.kubectl)
        self.assertEqual(p2.run_round(), 0)
        self.assertTrue(p2.snapshot()["passive"])
        self.assertEqual((self.gh.calls, self.kube_calls), ([], []))


class FlowTest(EngineBase):
    def test_baseline_then_events_into_tracking_store(self):
        self.assertEqual(self.round(), 0, "第一次看到只建基準線")
        row = self.row("86zz00015")
        self.assertEqual([p["number"] for p in row["prs"]], [7315])
        self.assertEqual(row["cats"], ["aaaa1111"])
        self.assertEqual(sorted(row["origins"]), ["assigned", "session"])
        self.assertEqual(row["stages"]["prod"]["state"], "pending", "prod 1.0.1 不含 #7315")
        self.assertEqual(self.row("86zz00013")["stages"]["release"]["state"], "done")
        self.assertEqual([e for e in self.t.events if e.get("kind") == "progress"], [])
        # #7315 合併、CI 轉綠
        self.gh.put(PULLS, [gh_pr(7315, "fix(supplier): [CU-86zz00015] 繁中", "main", "closed", self.ids["S"], self.ids["S"],
                                  updated="2026-09-21T00:00:00Z")])
        self.checks(self.ids["S"], "success")
        fresh = self.round()
        heads = [e["head"] for e in self.t.events if e.get("kind") == "progress"]
        # 第一輪 head 是 X（develop 沒有）；合併後的 S 已由 cherry-pick 進 develop、develop tip 有成功的 dev 部署
        self.assertEqual(sorted(heads), ["#7315 CI 由失敗轉通過", "#7315 合進 main", "#7315 進 develop", "dev 部署完成"])
        self.assertEqual(fresh, 4)
        ev = next(e for e in self.t.events if e["head"] == "#7315 合進 main")
        self.assertEqual((ev["cats"], ev["via"], ev["label"]), (["aaaa1111"], ["progress"], "CU-86zz00015"))
        self.assertEqual(ev["key"], "cu:86zz00015:progress:pr7315:merged")
        self.assertEqual(ev["link"], f"https://github.com/{SLUG}/pull/7315")
        dev = next(e for e in self.t.events if e["head"] == "dev 部署完成")
        self.assertEqual((dev["key"], dev["text"]), ("cu:86zz00015:progress:dev:run5", "含 #7315"))
        self.assertEqual(self.t.snapshot()["unread_by_cat"], {"aaaa1111": 4}, "貓身上的牌子算得到")
        self.assertEqual(self.round(), 0, "沒變就不再發")
        ok, msg = self.t.handle_post("read", {"keys": [e["key"] for e in self.t.events if e.get("kind") == "progress"]})
        self.assertEqual((ok, msg), (True, "已標記 4 則為已讀"), "任務進度的事件鍵要能標已讀")

    def test_pulls_first_page_uses_etag(self):
        self.round()
        self.round()
        sent = [tag for path, tag in self.gh.calls if path == PULLS]
        self.assertEqual((sent[0], bool(sent[-1])), (None, True))

    def test_kubectl_unreadable_is_unknown_and_tries_fallback(self):
        self.kube_rc = 1
        self.round()
        st = self.row("86zz00015")["stages"]["prod"]
        self.assertEqual(st["state"], "unknown")
        self.assertIn("Unauthorized", self.row("86zz00015")["prs"][0]["stages"]["prod"]["reason"])
        self.assertIn("退路也不行", self.row("86zz00015")["prs"][0]["stages"]["prod"]["reason"], "退到 cd.yml 也沒有 prod 部署")

    def test_test_env_from_cd_log_and_flow_in_snapshot(self):
        from test_tracking import RawText
        self.gh.put(PROD_RUNS, {"workflow_runs": [{"id": 8, "status": "completed", "created_at": "2026-09-20T02:00:00Z"}]})
        self.gh.put(f"repos/{SLUG}/actions/runs/8/jobs?per_page=100", {"jobs": [
            {"id": 80, "name": "validate_inputs", "status": "completed", "conclusion": "success"},
            {"id": 81, "name": "deploy_by_tag / 部署K8s / Deploy to test K8s", "status": "completed", "conclusion": "success",
             "completed_at": "2026-09-20T02:05:00Z"}]})
        self.gh.put(f"repos/{SLUG}/actions/jobs/80/logs", RawText("2026-09-20T02:00:01Z   RUN_ID_INPUT: \n2026-09-20T02:00:01Z   IMAGE_TAG_INPUT: 1.1.0\n"))
        self.round()
        snap = self.p.snapshot()
        self.assertEqual(snap["env"]["envs"]["test"]["version"], "1.1.0")
        self.assertIn("Deploy to stg K8s", snap["env"]["envs"]["stg"]["error"], "stg 沒部署紀錄：寫原因")
        hot = next(p for p in self.row("86zz00013")["prs"] if p["number"] == 7308)
        self.assertEqual(hot["stages"]["test"]["state"], "done", "H 的內容 main 線 v1.1.0 本來就有（M2）")
        self.assertEqual(hot["stages"]["stg"]["state"], "unknown")
        flow = snap["flow"]
        self.assertEqual((flow["days"], flow["lag_hours"]), (30, 24))
        self.assertIn(7308, [r["number"] for r in flow["B"]], "hotfix 線 PR 進了 v1.0.1，stg 讀不到 → 列在 B")
        self.assertEqual(snap["sources"]["flow"]["error"], "")

    def test_flow_settings_validated(self):
        self.t.config["progress"] = {"slug": SLUG, "flow_days": 7, "flow_lag_hours": True}
        cfg = progress.settings(self.t.config)
        self.assertEqual((cfg["flow_days"], cfg["flow_lag_hours"]), (7, 24), "bool 不算數字：用預設")
        self.assertEqual(progress.settings({"progress": {"flow_days": 9999}})["flow_days"], 30, "超出範圍：用預設")

    def test_ticket_cap_reports_more(self):
        TeamClickUp.tasks = [task(f"86eyaaa{i:02d}", f"t{i}", 100 + i) for i in range(5)]
        old = progress.TICKET_CAP
        progress.TICKET_CAP = 3
        self.addCleanup(setattr, progress, "TICKET_CAP", old)
        self.round()
        snap = self.p.snapshot()
        self.assertEqual((len(snap["tickets"]), snap["more"]), (3, 3), "5 張清單＋1 張綁定，列 3 張，還有 3 張")
        self.assertEqual(snap["tickets"][0]["id"], "86eyaaa04", "依更新時間取最新")

    def test_pinned_pr_reverse_lookup(self):
        TeamClickUp.tasks = []
        self.t.bindings = {"targets": {}}
        ok, _ = self.t.pins.add(f"https://github.com/{SLUG}/pull/7308", ("Acme",), 1)
        self.assertTrue(ok)
        self.round()
        row = self.row("86zz00013")
        self.assertEqual(row["origins"], ["pinned"])
        self.assertEqual([p["number"] for p in row["prs"]], [7308])

    def test_snapshot_has_no_local_paths(self):
        self.round()
        dump = json.dumps(self.p.snapshot(), ensure_ascii=False)
        for needle in (self.h.dir, self.tmp, self.mirror, os.path.expanduser("~")):
            self.assertNotIn(needle, dump)
        self.assertEqual(progress.scrub(f"fatal: {self.mirror}/objects: bad", (self.mirror,)), "fatal: <mirror>/objects: bad")
        self.assertNotIn("/Users/", progress.scrub("fatal: /Users/me/x.git 壞了"))


if __name__ == "__main__":
    unittest.main()
