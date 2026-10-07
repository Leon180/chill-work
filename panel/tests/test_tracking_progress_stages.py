"""任務進度：階段判定、整張單彙總、dev 部署（依 job 名稱）、prod 版本、事件、ClickUp／kubectl 只讀。

    python3 -m unittest tests/test_tracking_progress_stages.py -v
"""
import json
import os
import sys
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import progress_sources as ps    # noqa: E402
import progress_stages as stg    # noqa: E402
import tracking_sources as src   # noqa: E402
from test_tracking import FakeGhServer          # noqa: E402
from test_tracking_progress import Fixture      # noqa: E402

SLUG = "Acme/app"


def pr(number, base, merged_sha="", head_sha="", state="closed", merged=True, title="t", created="2026-09-15T00:00:00Z"):
    return {"number": number, "title": title, "state": state, "merged": merged, "merged_at": "2026-09-15T07:25:35Z" if merged else "",
            "base": base, "head": f"fix/{number}", "head_sha": head_sha, "merge_commit_sha": merged_sha, "created_at": created}


class StagesTest(Fixture):
    def env(self, prod=None, deploys=None):
        g = self.git
        return {"develop": self.ids["develop"], "main": self.ids["main"], "main_line_tags": g.tags_merged_into("refs/heads/main"),
                "dev_deploys": deploys if deploys is not None else [{"run": "9", "sha": self.ids["develop"], "at": "2026-09-15T09:00:00Z"}],
                "prod": prod if prod is not None else {"sha": self.ids["v1.0.1"], "version": "1.0.1", "from": "kubectl"}}

    def test_7315_shape(self):
        st = stg.pr_stages(pr(7315, "main", self.ids["S"]), self.env(), self.git)
        self.assertEqual((st["develop"]["state"], st["develop"]["detail"]), ("done", "內容已含（非祖先）"))
        self.assertEqual(st["main"]["state"], "done")
        self.assertEqual(st["dev"]["state"], "done")
        self.assertEqual(st["release"]["state"], "pending", "S 在 v1.1.0 之後，還沒有 tag")
        self.assertEqual(st["prod"]["state"], "pending", "prod（hotfix 線 1.0.1）不含 #7315")

    def test_cf1017_shape_main_line_and_hotfix_line(self):
        main_pr = stg.pr_stages(pr(7217, "main", self.ids["M2"]), self.env(), self.git)
        hot_pr = stg.pr_stages(pr(7308, "hotfix/v1.0.0", self.ids["H"]), self.env(), self.git)
        self.assertEqual(main_pr["release"]["detail"], "v1.1.0（main 線）")
        self.assertEqual(hot_pr["release"]["detail"], "v1.0.1（hotfix 線）")
        self.assertEqual(main_pr["prod"]["state"], "done", "main 線的 PR 由 hotfix 帶上 prod：內容比對算到")
        self.assertIn("內容已含", main_pr["prod"]["detail"])
        self.assertEqual(hot_pr["prod"]["state"], "done")

    def test_prod_unreadable_is_unknown_with_reason(self):
        st = stg.pr_stages(pr(7315, "main", self.ids["S"]), self.env(prod={"error": "kubectl rc=1：Unauthorized"}), self.git)
        self.assertEqual(st["prod"], {"state": "unknown", "at": "", "detail": "", "reason": "kubectl rc=1：Unauthorized"})

    def test_dev_needs_a_successful_deploy_after_develop_contains(self):
        old = [{"run": "1", "sha": self.ids["develop_before_feature"], "at": "2026-09-14T00:00:00Z"}]
        st = stg.pr_stages(pr(7400, "feature/x", self.ids["P"]), self.env(deploys=old), self.git)
        self.assertEqual(st["develop"]["state"], "done")
        self.assertEqual(st["dev"]["state"], "pending", "develop 有了，但唯一一次部署早於 feature 併進 develop")
        both = old + [{"run": "2", "sha": self.ids["develop"], "at": "2026-09-15T01:00:00Z"}]
        st = stg.pr_stages(pr(7400, "feature/x", self.ids["P"]), self.env(deploys=both), self.git)
        self.assertEqual((st["dev"]["state"], st["dev"]["at"]), ("done", "2026-09-15T01:00:00Z"), "對照組：之後有部署就算")
        self.assertEqual(st["release"]["state"], "na", "feature base 的 PR 不走 release")

    def test_open_pr_whose_head_is_already_in_base_is_not_reported_in_prod(self):
        st = stg.pr_stages(pr(11, "main", head_sha=self.ids["S"], state="open", merged=False), self.env(), self.git)
        self.assertEqual(st["prod"]["state"], "unknown", "空的變更放進哪裡都「已含」，不能報成已上 prod")
        self.assertIn("沒有可比對的差異", st["prod"]["reason"])

    def test_open_pr_absent_and_closed_pr(self):
        st = stg.pr_stages(pr(9, "main", head_sha=self.ids["X"], state="open", merged=False), self.env(), self.git)
        self.assertEqual((st["develop"]["state"], st["main"]["state"]), ("pending", "pending"))
        closed = stg.pr_stages(pr(10, "main", state="closed", merged=False), self.env(), self.git)
        self.assertEqual({v["state"] for v in closed.values()}, {"na"})


class AggregateTest(unittest.TestCase):
    def row(self, number, base, **states):
        p = pr(number, base, "x")
        return {**p, "stages": {s: {"state": states.get(s, "pending")} for s in stg.STAGES}}

    def test_all_vs_partial(self):
        a = self.row(1, "main", develop="done", main="done")
        b = self.row(2, "main", develop="done")
        out = stg.ticket_stages([a, b])
        self.assertEqual((out["develop"]["state"], out["develop"]["done"], out["develop"]["total"]), ("done", 2, 2))
        self.assertEqual((out["main"]["state"], out["main"]["done"]), ("partial", 1))
        self.assertEqual(out["prod"]["state"], "pending")

    def test_closed_prs_do_not_count(self):
        a = self.row(1, "main", develop="done")
        c = {**self.row(2, "main"), "merged": False, "state": "closed"}
        self.assertEqual(stg.ticket_stages([a, c])["develop"]["state"], "done")

    def test_hotfix_excluded_from_develop_but_covers_prod(self):
        m = self.row(1, "main", develop="done", prod="unknown")
        h = self.row(2, "hotfix/v2.46.3", develop="unknown", prod="done")
        out = stg.ticket_stages([m, h])
        self.assertEqual((out["develop"]["state"], out["develop"]["total"]), ("done", 1))
        self.assertEqual(out["prod"]["state"], "done", "main 線或 hotfix 線任一條包含即算")
        only_main = stg.ticket_stages([m])
        self.assertEqual(only_main["prod"]["state"], "unknown", "對照組：沒有 hotfix PR 時 unknown 照實顯示")

    def test_no_prs_is_na(self):
        self.assertEqual(stg.ticket_stages([])["prod"]["state"], "na")


class DeployTest(unittest.TestCase):
    def test_job_name_decides_not_run_title(self):
        self.assertTrue(ps.job_matches("deploy / 部署K8s / Deploy to dev K8s", "dev"))
        self.assertTrue(ps.job_matches("Deploy to prod K8s", "prod"))
        self.assertFalse(ps.job_matches("deploy / 部署K8s / Deploy to stg K8s", "prod"))
        self.assertFalse(ps.job_matches("Deploy to dev K8s (skipped copy)", "dev"))

    def test_update_deploys_uses_jobs_and_caches_completed_runs(self):
        gh = FakeGhServer()
        runs = f"repos/{SLUG}/actions/workflows/ci.yml/runs?per_page=20&branch=develop&event=push"
        gh.put(runs, {"workflow_runs": [
            {"id": 1, "head_sha": "a" * 40, "head_branch": "develop", "status": "completed", "created_at": "2026-09-15T01:00:00Z",
             "display_title": "Deploy to dev K8s"},
            {"id": 2, "head_sha": "b" * 40, "head_branch": "develop", "status": "completed", "created_at": "2026-09-15T02:00:00Z",
             "display_title": "chore"}]})
        gh.put(f"repos/{SLUG}/actions/runs/1/jobs?per_page=100", {"jobs": [
            {"name": "build_image / build_push_image", "status": "completed", "conclusion": "success", "completed_at": "x"}]})
        gh.put(f"repos/{SLUG}/actions/runs/2/jobs?per_page=100", {"jobs": [
            {"name": "deploy / 部署K8s / Deploy to dev K8s", "status": "completed", "conclusion": "success",
             "completed_at": "2026-09-15T02:10:00Z"}]})
        client = src.GitHubGh(runner=gh.run, sleeper=lambda s: None)
        state = ps.update_deploys(client, SLUG, "ci.yml", "dev", {}, branch="develop")
        self.assertEqual(ps.successful_deploys(state), [{"run": "2", "sha": "b" * 40, "branch": "develop", "at": "2026-09-15T02:10:00Z"}],
                         "run 1 的標題叫 Deploy to dev K8s 但沒有那個 job：不算")
        n = len(gh.calls)
        ps.update_deploys(client, SLUG, "ci.yml", "dev", state, branch="develop")
        self.assertEqual([p for p, _ in gh.calls[n:]], [runs], "完成的 run 不再查 jobs；runs 清單帶 ETag")
        self.assertIsNotNone(gh.calls[-1][1])


class ProdVersionTest(unittest.TestCase):
    def pods(self, *images):
        return {"items": [{"metadata": {"name": f"example-server-ap-{i}"}, "spec": {"containers": [{"image": img}]}}
                          for i, img in enumerate(images)] + [
            {"metadata": {"name": "other-api-1"}, "spec": {"containers": [{"image": "x/other:9.9.9"}]}}]}

    def runner(self, rc=0, data=None, err=""):
        calls = []

        def run(cmd, **kw):
            calls.append(cmd)
            return types.SimpleNamespace(returncode=rc, stdout=json.dumps(data) if data is not None else "", stderr=err)
        return run, calls

    def test_reads_image_tag(self):
        run, calls = self.runner(data=self.pods("asia-east1-docker.pkg.dev/example-proj/images/example-server:2.46.4",
                                                "asia-east1-docker.pkg.dev/example-proj/images/example-server:2.46.4"))
        self.assertEqual(ps.read_prod_version(run, "backend", "example-server-ap-")[0], "2.46.4")
        self.assertEqual(calls, [["kubectl", "get", "pods", "-n", "backend", "-o", "json"]])

    def test_mixed_versions_and_failure_are_unknown(self):
        run, _ = self.runner(data=self.pods("r/example-server:2.46.4", "r/example-server:2.46.3"))
        v, why = ps.read_prod_version(run, "backend", "example-server-ap-")
        self.assertEqual(v, "")
        self.assertIn("不一致", why)
        run, _ = self.runner(rc=1, err="error: You must be logged in to the server (Unauthorized)")
        v, why = ps.read_prod_version(run, "backend", "example-server-ap-")
        self.assertEqual((v, why), ("", "kubectl rc=1：error: You must be logged in to the server (Unauthorized)"))

    def test_kubectl_guard(self):
        for bad in (["kubectl", "delete", "pods", "-n", "backend", "-o", "json"], ["kubectl", "exec", "x", "-n", "backend", "-o", "json"],
                    ["kubectl", "get", "secrets", "-n", "backend", "-o", "json"], ["kubectl", "get", "pods", "-n", "backend;rm", "-o", "json"]):
            with self.assertRaises(src.SourceError):
                ps.assert_kubectl_read_only(bad)

    def test_fallback_only_when_triggered_from_tag(self):
        state = {"runs": {"7": {"sha": "d" * 40, "branch": "main", "created_at": "1", "job": {"at": "2026-09-15T04:16:17Z", "ok": True}}}}
        v, why = ps.prod_from_deploys(state)
        self.assertEqual(v, "")
        self.assertIn("看不出部署的是哪一版", why)
        state["runs"]["8"] = {"sha": "e" * 40, "branch": "v2.46.4", "created_at": "2", "job": {"at": "2026-09-15T05:00:00Z", "ok": True}}
        self.assertEqual(ps.prod_from_deploys(state)[0], "2.46.4")


class EventsTest(unittest.TestCase):
    def snap(self, **prs):
        return {"baseline_iso": "2026-09-15T00:00:00Z", "prs": prs}

    def p(self, state="merged", base="main", ci="success", sha="s1", created="2026-09-14T00:00:00Z", **stages):
        return {"state": state, "base": base, "title": "t", "created_at": created, "ci": ci, "ci_sha": sha,
                "stages": {s: {"state": stages.get(s, "pending"), "detail": "v2.50.2（main 線）" if s == "release" else
                               ("run 99（abc）" if s == "dev" else "")} for s in stg.STAGES}}

    def test_baseline_is_silent(self):
        self.assertEqual(stg.diff_events("t", None, self.snap(**{"7315": self.p(develop="done")})), [])

    def test_stage_transitions(self):
        old = self.snap(**{"7315": self.p(state="open", ci="failure")})
        new = self.snap(**{"7315": self.p(main="done", develop="done", dev="done", release="done", prod="done", ci="success")},
                        **{"7316": self.p(state="open", created="2026-09-15T08:00:00Z")})
        found = stg.diff_events("t", old, new, "2.50.2")
        heads = [h for _, h, _ in found]
        self.assertEqual(heads, ["#7315 合進 main", "#7315 進 develop", "#7315 進 v2.50.2（main 線）", "#7315 CI 由失敗轉通過",
                                 "PR 開了 #7316", "dev 部署完成", "2.50.2 上 prod"])
        import tracking_actions
        for tail, _, _ in found:     # 標已讀會把鍵送回來：鍵必須過得了 KEY_RE（真資料曾出現 `dev:run 3494…` 帶空白）
            self.assertRegex(f"cu:86zz00015:progress:{tail}", tracking_actions.KEY_RE)
        self.assertIn("dev:run99", [t for t, _, _ in found])

    def test_ci_only_on_verdict_change(self):
        old = self.snap(**{"1": self.p(ci="success", sha="a")})
        self.assertEqual(stg.diff_events("t", old, self.snap(**{"1": self.p(ci="success", sha="b")})), [], "同結論新 commit 不發")
        self.assertEqual(len(stg.diff_events("t", old, self.snap(**{"1": self.p(ci="failure", sha="b")}))), 1)
        self.assertEqual(stg.decisive_ci("failure", "pending"), "failure", "跑中不蓋掉上一次的結論")
        self.assertEqual(stg.decisive_ci("failure", "success"), "success")

    def test_old_pr_first_seen_is_not_announced_as_opened(self):
        old = self.snap()
        new = self.snap(**{"7080": self.p(created="2026-09-01T00:00:00Z")})
        self.assertEqual(stg.diff_events("t", old, new), [], "基準線之前就開的 PR 被索引到，不算「PR 開了」")


class ClickUpReadOnlyTest(unittest.TestCase):
    def test_only_get_requests_and_done_types_filtered(self):
        sent = []

        class Resp:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return self.body

        def opener(req, timeout):
            sent.append((req.get_method(), req.full_url, req.data))
            tasks = [{"id": "86zz00015", "name": "a", "status": {"status": "fixing", "type": "custom"}, "date_updated": "2"},
                     {"id": "86zz00009", "name": "b", "status": {"status": "Closed", "type": "done"}, "date_updated": "1"}]
            return Resp(json.dumps({"tasks": tasks, "last_page": True}).encode())

        cu = src.ClickUpREST("pk_1_" + "a" * 20, opener=opener)
        tasks, truncated = ps.fetch_assigned(cu, "00000000", "00000000", 1000)
        self.assertEqual([t["id"] for t in tasks], ["86zz00015"], "status type done 的單不列")
        self.assertFalse(truncated)
        self.assertEqual([(m, d) for m, _, d in sent], [("GET", None)])
        self.assertIn("assignees%5B%5D=00000000", sent[0][1])
        with self.assertRaises(src.SourceError):
            ps.assert_clickup_get("/task/x\r\nX-Evil: 1")
