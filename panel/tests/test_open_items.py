"""未結案清單（open_items，A-1）。fixture 取自 2026-10-14 的真實卡點（PROPOSAL-panel-progress §2）：
Pipelines #235 的 dev 部署 403、#8162 freshness、#7990 交件待看、215be809 → #8190 lint 紅，
外加決策、工作中沒動、交件超過 48h 被藏起來的 worker。

    python3 -m unittest tests/test_open_items.py -v
"""
import datetime
import json
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import open_items as oi           # noqa: E402
import progress_deploys as pd     # noqa: E402

NOW = datetime.datetime(2026, 10, 14, 5, 36, tzinfo=datetime.timezone.utc).timestamp()
H = 3600

STATE = {
    "cats": [
        {"id": "ffb02c6e", "name": "#7990 review 草稿", "group": "delivered", "stale_h": 2.6},
        {"id": "215be809", "name": "#7622 重切", "group": "delivered", "stale_h": 1.0},
        {"id": "63f3da5c", "name": "工作中但沒動", "group": "working", "alive": {"transcript_idle_s": 48 * 60}},
        {"id": "9ac7b2b8", "name": "工作中、剛剛還在動", "group": "working", "alive": {"transcript_idle_s": 30}},
        {"id": "aaaa0001", "name": "等你回覆", "group": "waiting",
         "inbox": {"oldest_at": "2026-10-14T05:00:00+00:00"}},
        {"id": "bbbb0002", "name": "已結案", "group": "closed", "stale_h": 900},
    ],
    "groups": {"hidden": [{"id": "cccc0003", "name": "交件很久了", "stale_h": 60}]},
}
DECISIONS = [
    {"id": "0597f8f533ae", "status": "open", "title": "dev flag 怎麼開", "created_at": "2026-09-22T05:36:00+00:00"},
    {"id": "111111111111", "status": "answered", "title": "done", "created_at": "2026-10-01T00:00:00+00:00"},
]
PROGRESS = {
    "tickets": [
        {"id": "86zzdemo1", "prs": [
            {"number": 8162, "title": "freshness", "state": "open", "merged": False, "draft": True,
             "updated_at": "2026-10-14T03:13:54Z", "url": "https://github.com/o/r/pull/8162",
             "ci": {"verdict": "failure", "failed": ["Branch freshness check"]}},
            {"number": 8190, "title": "重切 7 commit", "state": "open", "merged": False, "draft": True,
             "updated_at": "2026-10-14T04:35:58Z", "url": "https://github.com/o/r/pull/8190",
             "ci": {"verdict": "failure", "failed": ["Run golangci-lint (new code only)"]}},
            {"number": 8151, "title": "merged", "state": "closed", "merged": True, "ci": {"verdict": "success"}},
            # 真實字彙（tracking_tree.ci_verdict）：failure／success／pending／none
            {"number": 7990, "title": "Ralf 的 PR", "state": "open", "merged": False, "draft": False,
             "updated_at": "2026-10-14T03:00:41Z", "ci": {"verdict": "success"}},
            {"number": 8199, "title": "跑中", "state": "open", "merged": False, "draft": False,
             "updated_at": "2026-10-14T05:30:00Z", "ci": {"verdict": "pending"}},
        ]},
        {"id": "dup", "prs": [{"number": 8190, "state": "open", "ci": {"verdict": "failure", "failed": ["x"]}}]},
    ],
    "env": {"deploy_failed": {"dev": {"run": "38517329942", "at": "2026-10-14T05:35:25Z",
                                       "url": "https://github.com/o/r/actions/runs/38517329942"}}},
}
VERIFY = {"ffb02c6e": {"status": "no_claims"}, "215be809": {"status": "fail"}}


def build():
    return oi.build(NOW, STATE, DECISIONS, PROGRESS, VERIFY)


def by_ref(result):
    return {i["ref"]: i for i in result["items"]}


class TodayCasesTest(unittest.TestCase):
    def test_dev_deploy_failure_appears_red_with_link(self):
        item = by_ref(build())["dev:run 38517329942"]
        self.assertEqual((item["kind"], item["owner"], item["severity"]), ("deploy", "ci", "red"))
        self.assertIn("38517329942", item["url"])
        self.assertAlmostEqual(item["age_s"], 35, delta=1)

    def test_freshness_is_on_you_to_rebase(self):
        item = by_ref(build())["#8162"]
        self.assertEqual((item["owner"], item["severity"]), ("you", "red"))
        self.assertIn("rebase", item["next"])

    def test_lint_failure_is_on_the_worker_and_pr_listed_once(self):
        result = build()
        items = [i for i in result["items"] if i["ref"] == "#8190"]
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["owner"], "worker")
        self.assertIn("golangci-lint", items[0]["next"])

    def test_delivered_uses_auto_verify(self):
        refs = by_ref(build())
        self.assertIn("no_claims", refs["ffb02c6e"]["next"])
        self.assertEqual(refs["ffb02c6e"]["severity"], "orange")          # 2.6h > 2h
        self.assertEqual((refs["215be809"]["owner"], refs["215be809"]["severity"]), ("you", "red"))
        self.assertIn("不符", refs["215be809"]["next"])


class KindsTest(unittest.TestCase):
    def test_reports_pending_counts_only_attached_open_decisions(self):
        """報告不是回覆請求：只有掛在未回覆決策上的才算（answered 的決策就算有報告也不算）。"""
        decisions = [{"id": "aaaaaaaaaaaa", "status": "open", "title": "有報告", "mail": "0123456789abcdef"},
                     {"id": "bbbbbbbbbbbb", "status": "answered", "title": "答過", "mail": "fedcba9876543210"},
                     {"id": "cccccccccccc", "status": "open", "title": "沒報告", "mail": None}]
        result = oi.build(0, decisions=decisions)
        self.assertEqual(result["counts"]["reports_pending"], 1)
        self.assertEqual([i["ref"] for i in result["items"] if i.get("has_report")], ["aaaaaaaaaaaa"])

    def test_decision_open_only_and_red_after_a_day(self):
        refs = by_ref(build())
        self.assertEqual(refs["0597f8f533ae"]["severity"], "red")
        self.assertNotIn("111111111111", refs)

    def test_working_listed_with_idle_and_colored(self):
        refs = by_ref(build())
        self.assertEqual((refs["63f3da5c"]["owner"], refs["63f3da5c"]["severity"]), ("worker", "yellow"))
        self.assertEqual(refs["9ac7b2b8"]["severity"], "none")

    def test_hidden_delivered_is_one_backlog_row_not_one_per_session(self):
        refs = by_ref(build())
        self.assertNotIn("cccc0003", refs)
        item = refs["hidden-delivered×1"]
        self.assertEqual((item["kind"], item["action"]["kind"], item["severity"]), ("backlog", "close-sweep", "red"))
        many = oi.build(NOW, {"groups": {"hidden": [{"id": f"{i:08x}", "stale_h": 50 + i} for i in range(32)]}})
        self.assertEqual(len(many["items"]), 1, "32 支舊交件只佔一列")
        self.assertAlmostEqual(many["items"][0]["age_s"], 81 * H, delta=1)

    def test_green_open_pr_waits_on_you_and_pending_is_ci(self):
        refs = by_ref(build())
        self.assertEqual(refs["#7990"]["owner"], "you")
        self.assertIn("review", refs["#7990"]["next"])
        self.assertEqual((refs["#8199"]["owner"], refs["#8199"]["severity"]), ("ci", "none"))

    def test_old_fail_spelling_would_have_matched_nothing(self):
        """對照組：第一版比對 "fail"，live 的 "failure" 一筆都沒對到。"""
        wrong = {"tickets": [{"prs": [{"number": 1, "state": "open", "ci": {"verdict": "fail", "failed": ["x"]}}]}]}
        self.assertNotEqual(by_ref(oi.build(NOW, progress=wrong))["#1"]["severity"], "red")

    def test_closed_and_merged_excluded(self):
        refs = by_ref(build())
        self.assertNotIn("bbbb0002", refs)
        self.assertNotIn("#8151", refs)

    def test_order_you_first_then_ci_then_worker_oldest_first(self):
        result = build()
        owners = [i["owner"] for i in result["items"]]
        self.assertEqual(owners, sorted(owners, key=oi.OWNER_ORDER.get))
        you = [i for i in result["items"] if i["owner"] == "you" and i["severity"] == "red"]
        self.assertEqual([i["since"] for i in you], sorted(i["since"] for i in you))
        # you：決策、ffb02c6e、215be809、aaaa0001、backlog、#8162、#7990；worker：63f3、9ac7、#8190；ci：dev 部署、#8199
        self.assertEqual(result["counts"], {"you": 7, "ci": 2, "worker": 3, "external": 0, "reports_pending": 0})

    def test_gaps_are_declared_not_guessed(self):
        self.assertEqual(len(build()["gaps"]), 2)


class HelpersTest(unittest.TestCase):
    def test_classify_ci(self):
        self.assertEqual(oi.classify_ci(["runner disk guard"])[0], "ci")
        self.assertEqual(oi.classify_ci(["Branch freshness check"])[0], "you")
        self.assertEqual(oi.classify_ci(["unit tests"])[0], "worker")

    def test_epoch_parses_iso_ms_and_rejects_garbage(self):
        self.assertEqual(oi._epoch("2026-10-14T05:36:00Z"), NOW)
        self.assertEqual(oi._epoch(NOW * 1000), NOW)
        self.assertIsNone(oi._epoch("not a date"))
        self.assertIsNone(oi._epoch(None))

    def test_empty_inputs(self):
        self.assertEqual(oi.build(NOW)["items"], [])


class DeployFailuresTest(unittest.TestCase):
    def test_only_failures_newer_than_last_success(self):
        state = {"latest": {"dev": {"at": "2026-10-14T05:00:00Z"}, "stg": {"at": "2026-10-14T06:00:00Z"}},
                 "failed_after": {"dev": {"run": "1", "at": "2026-10-14T05:35:25Z"},
                                  "stg": {"run": "2", "at": "2026-10-14T05:00:00Z"},
                                  "prod": {"run": "3", "at": "2026-10-13T00:00:00Z"}}}
        out = pd.unresolved_failures(state, "o/r")
        self.assertEqual(sorted(out), ["dev", "prod"])
        self.assertEqual(out["dev"]["url"], "https://github.com/o/r/actions/runs/1")
        self.assertEqual(pd.unresolved_failures(None, "o/r"), {})


class EndpointViewTest(unittest.TestCase):
    """panel.open_items_view() 真的把四個來源接起來（來源本身 mock；不開 server、不碰真的 ~/.claude）。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="panel-open-items-test-")
        for key, sub in (("PANEL_ORCH_REGISTRY", "dispatch-orchestrators"), ("PANEL_DECISIONS_PATH", "d.json"),
                         ("PANEL_TRACKING_DIR", "tracking"), ("PANEL_JOBS_DIR", "jobs"), ("PANEL_PROJECTS_DIR", "projects"),
                         ("PANEL_NOTES_PATH", "notes.json"), ("PANEL_VERIFY_DIR", "verify"),
                         # 2026-10-14：沒設這兩個時，open_items_view 讀到 live 的事件匯流（並觸發 schema 遷移）與指標倉
                         ("EVENT_BUS_DB", "event-bus.sqlite3"), ("ORCH_MAIL_DIR", "orch-mail")):
            os.environ.setdefault(key, os.path.join(cls.tmp, sub))
        os.environ["EVENT_BUS_DB"] = os.path.join(cls.tmp, "event-bus.sqlite3")   # 一律暫存（不吃外面的設定）
        os.environ["ORCH_MAIL_DIR"] = os.path.join(cls.tmp, "orch-mail")
        os.environ["PANEL_HEADLESS"] = "1"
        import panel                      # noqa: E402  環境變數先設好才 import（模組層會讀）
        cls.panel = panel
        os.makedirs(panel.VERIFY_DIR, exist_ok=True)
        with open(os.path.join(panel.VERIFY_DIR, "215be809.json"), "w", encoding="utf-8") as handle:
            json.dump({"status": "fail", "at": "2026-10-14T13:00:00"}, handle)
        with open(os.path.join(panel.VERIFY_DIR, "ffb02c6e.json"), "w", encoding="utf-8") as handle:
            handle.write("{broken")

    def test_view_joins_sources_and_tolerates_bad_verify_file(self):
        from unittest import mock
        p = self.panel
        with mock.patch.object(p, "state", return_value=STATE), \
                mock.patch.object(p.progress, "snapshot", return_value=PROGRESS), \
                mock.patch.object(p.panel_decisions, "listing", return_value=DECISIONS), \
                mock.patch.object(p.panel_instance, "filter_decisions", side_effect=lambda rows: (rows, "")):
            view = p.open_items_view()
        refs = {i["ref"]: i for i in view["items"]}
        self.assertIn("不符", refs["215be809"]["next"])            # 從 verify 檔讀到
        self.assertEqual(refs["ffb02c6e"]["next"], "驗收交件")      # 壞檔被略過，不是整個失敗
        self.assertIn("dev:run 38517329942", refs)
        json.dumps(view, ensure_ascii=False)                         # 可以序列化成 API 回應


if __name__ == "__main__":
    unittest.main()
