"""cd.yml 各環境部署（progress_deploys）＋ test／stg 階段與事件。GitHub 用 FakeGhServer（不打網路）。

    python3 -m unittest tests/test_progress_deploys.py -v
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import progress_deploys as pd    # noqa: E402
import progress_stages as stg    # noqa: E402
import tracking_sources as src   # noqa: E402
from test_tracking import FakeGhServer, RawText   # noqa: E402
from test_tracking_progress import Fixture       # noqa: E402

SLUG = "Acme/app"
RUNS = f"repos/{SLUG}/actions/workflows/cd.yml/runs?per_page=50"
# 🟢 2026-09-22 run 35685149612 的 validate_inputs log 原樣（節錄；前面的 step 腳本省略）
LOG_TAG = """2026-09-22T03:59:19.9094954Z [36;1m  echo "deploy_source=run_id" >> "$GITHUB_OUTPUT"[0m
2026-09-22T03:59:19.9110855Z   RUN_ID_INPUT:\x20
2026-09-22T03:59:19.9111164Z   IMAGE_TAG_INPUT: 3.0.0
2026-09-22T03:59:19.9474594Z Set output 'deploy_source'
"""


def jobs(env, ok=True, vid=900, at="2026-09-22T04:02:29Z"):
    return {"jobs": [{"id": vid, "name": "validate_inputs", "status": "completed", "conclusion": "success"},
                     {"id": 901, "name": "deploy_by_run_id", "status": "completed", "conclusion": "skipped"},
                     {"id": 902, "name": f"deploy_by_tag / 部署K8s / Deploy to {env} K8s", "status": "completed",
                      "conclusion": "success" if ok else "failure", "completed_at": at}]}


class ParseTest(unittest.TestCase):
    def test_real_log_shape(self):
        self.assertEqual(pd.parse_inputs(LOG_TAG), {"image_tag": "3.0.0"})

    def test_run_id_and_bad_inputs(self):
        run = LOG_TAG.replace("RUN_ID_INPUT:", "RUN_ID_INPUT: 35000000001").replace("IMAGE_TAG_INPUT: 3.0.0", "IMAGE_TAG_INPUT: ")
        self.assertEqual(pd.parse_inputs(run), {"ci_run": "35000000001"})
        both = LOG_TAG.replace("RUN_ID_INPUT:", "RUN_ID_INPUT: 1")
        self.assertIn("why", pd.parse_inputs(both), "兩個都有：不猜")
        self.assertIn("why", pd.parse_inputs(LOG_TAG.replace("3.0.0", "latest")), "image_tag 不是版本號")
        self.assertIn("why", pd.parse_inputs("no inputs here"), "log 過期／格式變了")
        self.assertIn("why", pd.parse_inputs(LOG_TAG.replace("RUN_ID_INPUT: \n", "")), "少一行也不猜")

    def test_script_echo_lines_do_not_count(self):
        # log 前段會印出 step 腳本本身（含 IMAGE_TAG_INPUT 字樣），只認「<時間> <空白>KEY: 值」整行
        noisy = '2026-09-22T03:59:19Z [36;1mIMAGE_TAG="$(printf \'%s\' "$IMAGE_TAG_INPUT" | xargs)"[0m\n' + LOG_TAG
        self.assertEqual(pd.parse_inputs(noisy), {"image_tag": "3.0.0"})

    def test_deploy_job_by_last_segment(self):
        self.assertEqual(pd.deploy_job(jobs("stg")["jobs"])[0], "stg")
        self.assertEqual(pd.deploy_job([{"name": "Deploy to stg K8s (manual)"}]), (None, None), "最後一段要完全相同")
        self.assertEqual(pd.deploy_job([{"name": "a / Deploy to qa K8s"}]), (None, None), "不認得的環境")
        two = [{"name": "x / Deploy to stg K8s"}, {"name": "y / Deploy to prod K8s"}]
        self.assertEqual(pd.deploy_job(two), (None, None), "一個 run 兩個環境：讀不出")


class UpdateTest(unittest.TestCase):
    def setUp(self):
        self.srv = FakeGhServer()
        self.gh = src.GitHubGh(runner=self.srv.run, sleeper=lambda s: None)

    def run_(self, rid, created, env, ok=True, log=LOG_TAG):
        return {"id": rid, "status": "completed", "created_at": created}, jobs(env, ok, vid=rid * 10, at=created), log

    def put(self, *runs):
        self.srv.put(RUNS, {"workflow_runs": [r for r, _, _ in runs]})
        for r, j, log in runs:
            self.srv.put(f"repos/{SLUG}/actions/runs/{r['id']}/jobs?per_page=100", j)
            self.srv.put(f"repos/{SLUG}/actions/jobs/{r['id'] * 10}/logs", RawText(log))

    def test_latest_per_env_and_cached(self):
        self.put(self.run_(1, "2026-09-20T00:00:00Z", "test", log=LOG_TAG.replace("3.0.0", "2.54.4")),
                 self.run_(2, "2026-09-21T00:00:00Z", "stg", log=LOG_TAG.replace("3.0.0", "2.51.7")),
                 self.run_(3, "2026-09-22T00:00:00Z", "test"))
        st = pd.update(self.gh, SLUG, {})
        self.assertEqual({k: v["image_tag"] for k, v in st["latest"].items()}, {"test": "3.0.0", "stg": "2.51.7"})
        n = len(self.srv.calls)
        st = pd.update(self.gh, SLUG, st)
        self.assertEqual(len(self.srv.calls) - n, 1, "查過的 run 不再查；列表帶 ETag")
        target = pd.env_target(st, "test", lambda t: "a" * 40 if t == "v3.0.0" else "")
        self.assertEqual((target["sha"], target["version"]), ("a" * 40, "3.0.0"))

    def test_failed_after_success_is_warned_not_used(self):
        self.put(self.run_(1, "2026-09-20T00:00:00Z", "stg"), self.run_(2, "2026-09-21T00:00:00Z", "stg", ok=False,
                                                                        log=LOG_TAG.replace("3.0.0", "3.0.1")))
        st = pd.update(self.gh, SLUG, {})
        target = pd.env_target(st, "stg", lambda t: "b" * 40)
        self.assertEqual(target["version"], "3.0.0", "失敗的部署不算")
        self.assertIn("之後 run 2 部署失敗", target["from"])

    def test_unknown_paths(self):
        self.assertIn("error", pd.env_target({}, "stg", lambda t: "x"))
        self.put(self.run_(1, "2026-09-20T00:00:00Z", "stg", log="expired"))
        st = pd.update(self.gh, SLUG, {})
        self.assertIn("讀不出版本", pd.env_target(st, "stg", lambda t: "x")["error"])
        self.put(self.run_(1, "2026-09-20T00:00:00Z", "stg"))
        st = pd.update(self.gh, SLUG, {})
        self.assertIn("找不到 tag v3.0.0", pd.env_target(st, "stg", lambda t: "")["error"])

    def test_log_404_is_cached_as_why_but_5xx_retries_next_round(self):
        run, j, _ = self.run_(1, "2026-09-20T00:00:00Z", "stg")
        self.srv.put(RUNS, {"workflow_runs": [run]})
        self.srv.put(f"repos/{SLUG}/actions/runs/1/jobs?per_page=100", j)
        st = pd.update(self.gh, SLUG, {})                  # log 路徑沒放：404
        self.assertIn("讀不到 validate_inputs 的 log", st["runs"]["1"]["info"]["why"])
        self.srv.fails[f"repos/{SLUG}/actions/jobs/10/logs"] = [502, "gh: HTTP 502", None]
        with self.assertRaises(src.SourceError):
            pd.update(self.gh, SLUG, {})

    def test_ci_run_source(self):
        log = LOG_TAG.replace("RUN_ID_INPUT:", "RUN_ID_INPUT: 77").replace("IMAGE_TAG_INPUT: 3.0.0", "IMAGE_TAG_INPUT: ")
        self.put(self.run_(1, "2026-09-20T00:00:00Z", "test", log=log))
        self.srv.put(f"repos/{SLUG}/actions/runs/77", {"head_sha": "c" * 40})
        st = pd.update(self.gh, SLUG, {})
        target = pd.env_target(st, "test", lambda t: "")
        self.assertEqual((target["sha"], target["version"]), ("c" * 40, "CI run 77（ccccccc）"))

    def test_only_reads(self):
        self.put(self.run_(1, "2026-09-20T00:00:00Z", "stg"))
        pd.update(self.gh, SLUG, {})
        self.assertTrue(all(c[:3] == ["gh", "api", "-i"] and len(c) in (4, 6) for c in self.srv.cmds), self.srv.cmds)


class EnvStageTest(Fixture):
    def test_test_stg_same_rule_as_prod(self):
        i = self.ids
        env = {"develop": i["develop"], "main": i["main"], "main_line_tags": self.git.tags_merged_into("refs/heads/main"),
               "dev_deploys": [], "test": {"sha": i["v1.1.0"], "version": "1.1.0"}, "stg": {"error": "讀不到 cd.yml"},
               "prod": {"sha": i["v1.0.1"], "version": "1.0.1"}}
        p = {"number": 1, "title": "t", "state": "closed", "merged": True, "merged_at": "2026-09-15T00:00:00Z", "base": "main",
             "head": "x", "head_sha": i["M2"], "merge_commit_sha": i["M2"], "created_at": ""}
        st = stg.pr_stages(p, env, self.git)
        self.assertEqual([s for s in stg.STAGES], ["develop", "dev", "main", "release", "test", "stg", "prod"])
        self.assertEqual((st["test"]["state"], st["stg"]["state"], st["prod"]["state"]), ("done", "unknown", "done"))
        self.assertEqual(st["stg"]["reason"], "讀不到 cd.yml", "讀不到是 unknown＋原因，不是 pending")
        st = stg.pr_stages(p, {k: v for k, v in env.items() if k != "test"}, self.git)
        self.assertEqual((st["test"]["state"], st["test"]["reason"]), ("unknown", "讀不到 test 版本"))


class EventsTest(unittest.TestCase):
    def snap(self, **stages):
        return {"baseline_iso": "2026-09-01T00:00:00Z",
                "prs": {"1": {"state": "merged", "base": "main", "created_at": "", "stages": {s: {"state": v} for s, v in stages.items()}}}}

    def test_new_stage_first_seen_is_baseline(self):
        old = self.snap(develop="done", prod="pending")                    # 舊版快照：沒有 test／stg
        new = self.snap(develop="done", test="done", stg="done", prod="pending")
        self.assertEqual(stg.diff_events("t", old, new, versions={"test": "3.0.0"}), [], "升級後第一輪不洗版")
        newer = self.snap(develop="done", test="done", stg="done", prod="done")
        self.assertEqual(stg.diff_events("t", new, newer, versions={"prod": "2.51.7"}),
                         [("prod:2.51.7", "2.51.7 上 prod", "含 #1")])

    def test_test_transition_and_key_safety(self):
        old = self.snap(test="pending")
        new = self.snap(test="done")
        self.assertEqual(stg.diff_events("t", old, new, versions={"test": "3.0.0"}), [("test:3.0.0", "3.0.0 上 test", "含 #1")])
        got = stg.diff_events("t", old, new, versions={"test": "CI run 77（ccccccc）"})
        self.assertEqual(got[0][0], "test:run77-ccccccc", "鍵只用 KEY_RE 認得的字元")
        self.assertEqual(stg.diff_events("t", old, new, versions={"test": "x y"})[0][0], "test:new")


if __name__ == "__main__":
    unittest.main()
