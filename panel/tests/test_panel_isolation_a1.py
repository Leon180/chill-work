"""A-1 的實例隔離（2026-10-15 Leon：「兩個實例還是沒隔離」）：嚴格歸屬、未歸屬一列、決策搬檔、過期的部署失敗。

全部在暫存目錄：實例設定、jobs 標記、登記檔、各實例的決策檔。

    python3 -m unittest tests/test_panel_isolation_a1.py -v
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, os.path.normpath(os.path.join(HERE, "..", "..", "dispatch")))
import open_items as oi  # noqa: E402
import panel_decisions_move as mv  # noqa: E402
import panel_instance  # noqa: E402
import progress_deploys as pdeploy  # noqa: E402

WORK_W, PERS_W, UNTAGGED = "aaaa1111", "bbbb2222", "eeee5555"


class Fixture(unittest.TestCase):
    def setUp(self):
        self.t = os.path.realpath(tempfile.mkdtemp(prefix="a1-iso-"))
        t = self.t
        self.dw, self.dp = os.path.join(t, "d-work.json"), os.path.join(t, "d-personal.json")
        cfg = {"instances": [
            {"name": "work", "registry": os.path.join(t, "reg-w"), "decisions_path": self.dw,
             "mail_dir": os.path.join(t, "m-w"), "bus_path": os.path.join(t, "b-w"), "user_dir": os.path.join(t, "u-w"),
             "root_cwd": t, "panel_port": 18787, "term_port": 18788},
            {"name": "personal", "registry": os.path.join(t, "reg-p"), "decisions_path": self.dp,
             "mail_dir": os.path.join(t, "m-p"), "bus_path": os.path.join(t, "b-p"), "user_dir": os.path.join(t, "u-p"),
             "root_cwd": t, "panel_port": 18790, "term_port": 18791}]}
        with open(os.path.join(t, "inst.json"), "w") as handle:
            json.dump(cfg, handle)
        for jid, name in ((WORK_W, "work"), (PERS_W, "personal")):
            os.makedirs(os.path.join(t, "jobs", jid))
            with open(os.path.join(t, "jobs", jid, "orch-instance"), "w") as handle:
                handle.write(name + "\n")
        env = {"ORCH_INSTANCES_FILE": os.path.join(t, "inst.json"), "ORCH_JOBS_DIR": os.path.join(t, "jobs"),
               "ORCH_INTENT_FILE": os.path.join(t, "intent.json"), "ORCH_SESSIONS_DIR": os.path.join(t, "sessions"),
               "ORCH_QUEUE_DIR": os.path.join(t, "queue"), "PANEL_ORCH_INSTANCE": "work"}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def decisions(self, path, rows):
        with open(path, "w") as handle:
            json.dump({"version": 1, "decisions": rows}, handle)

    def load(self, path):
        with open(path) as handle:
            return json.load(handle)["decisions"]


class SplitTest(Fixture):
    def test_strict_split(self):
        rows = [{"id": WORK_W, "name": "w"}, {"id": PERS_W, "name": "p"}, {"id": UNTAGGED, "name": "投資：階段1"}]
        mine, unknown, err = panel_instance.split_rows(rows)
        self.assertEqual(err, "")
        self.assertEqual([r["id"] for r in mine], [WORK_W])
        self.assertEqual([r["id"] for r in unknown], [UNTAGGED])                        # 不再默默算 work
        os.environ["PANEL_ORCH_INSTANCE"] = "personal"
        self.assertEqual([r["id"] for r in panel_instance.split_rows(rows)[0]], [PERS_W])

    def test_hidden_and_missing_split_by_instance(self):
        # orch-personal 2026-10-15：personal 面板的 hidden backlog 列出 work 的舊 session
        hidden = [{"id": WORK_W, "stale_h": 60}, {"id": PERS_W, "stale_h": 70}, {"id": UNTAGGED, "stale_h": 80}]
        os.environ["PANEL_ORCH_INSTANCE"] = "personal"
        rows, hid, missing, unattributed, err = panel_instance.split_groups(
            [{"id": WORK_W}], hidden, [WORK_W, PERS_W, UNTAGGED])
        self.assertEqual((rows, err), ([], ""))
        self.assertEqual([h["id"] for h in hid], [PERS_W])
        self.assertEqual(missing, [PERS_W])
        self.assertEqual([(u["id"], u["group"]) for u in unattributed], [(UNTAGGED, "hidden")])
        os.environ["PANEL_ORCH_INSTANCE"] = "work"
        self.assertEqual([h["id"] for h in panel_instance.split_groups([], hidden, [])[1]], [WORK_W])

    def test_decisions_other_instance_hidden_unknown_kept(self):
        rows = [{"id": "1" * 12, "session": WORK_W}, {"id": "2" * 12, "session": PERS_W},
                {"id": "3" * 12, "session": UNTAGGED}, {"id": "4" * 12, "session": ""}]
        kept, _ = panel_instance.filter_decisions(rows)
        self.assertEqual([r["id"][0] for r in kept], ["1", "3", "4"])                  # personal 的拿掉

    def test_unattributed_is_one_row(self):
        view = oi.build(1000.0, state={"cats": [], "groups": {"hidden": [], "unattributed": [
            {"id": UNTAGGED, "name": "投資：階段1 falsifier 追蹤"}, {"id": "ffff0000", "name": "x"}]}})
        rows = [i for i in view["items"] if i["kind"] == "unattributed"]
        self.assertEqual(len(rows), 1)
        self.assertIn("2 支 session 歸不到實例", rows[0]["title"])
        self.assertIn("untagged_report.py", rows[0]["next"])
        self.assertEqual(oi.build(1000.0, state={"cats": [], "groups": {}})["items"], [])   # 對照：沒有就不出現


class OwnerAcceptanceTest(Fixture):
    """驗收（Leon 2026-10-15）：「屬於 work 的 orchestrator assign 出去的 worker 應該只出現在那個對應的 panel」。
    沒有標記、只靠證據（orchestrator transcript 的 `backgrounded · <id>`、意向書的派工者）也要歸對；
    含等權限核可的列（權限 chip 從同一批列產生）。"""
    W_ORCH, P_ORCH = "0a0a0a0a", "0b0b0b0b"
    W_KID, P_KID, W_GRANDKID = "c1c1c1c1", "c2c2c2c2", "c3c3c3c3"

    def setUp(self):
        super().setUp()
        import instances
        import lineage
        lineage._files.clear()
        lineage._memo.update(key=None)
        instances._cache.clear()
        for reg, oid in (("reg-w", self.W_ORCH), ("reg-p", self.P_ORCH)):
            with open(os.path.join(self.t, reg), "w") as handle:
                handle.write(oid + "\n")
        d = os.path.join(self.t, "projects", "-x")
        os.makedirs(d)
        for orch, kid in ((self.W_ORCH, self.W_KID), (self.P_ORCH, self.P_KID)):
            with open(os.path.join(d, f"{orch}-0000.jsonl"), "w") as handle:
                handle.write(json.dumps({"content": f"backgrounded · \u001b[36m{kid}\u001b[39m"}) + "\n")
        with open(os.path.join(self.t, "intent.json"), "w") as handle:
            json.dump({self.W_GRANDKID: {"slug": "g", "dispatched_by_session": self.W_KID}}, handle)
        os.environ["ORCH_PROJECTS_DIR"] = os.path.join(self.t, "projects")
        self.rows = [{"id": i, "group": "waiting", "pending_tool": "Bash(rm x)"} for i in
                     (self.W_KID, self.P_KID, self.W_GRANDKID)]

    def ids(self, instance):
        os.environ["PANEL_ORCH_INSTANCE"] = instance
        mine, unknown, err = panel_instance.split_rows(self.rows)
        self.assertEqual(err, "")
        return [r["id"] for r in mine], [r["id"] for r in unknown]

    def test_each_worker_only_on_its_dispatchers_panel(self):
        self.assertEqual(self.ids("work"), ([self.W_KID, self.W_GRANDKID], []))      # 孫輩繼承：派它的是 work 的 worker
        self.assertEqual(self.ids("personal"), ([self.P_KID], []))
        self.assertNotIn(self.W_KID, self.ids("personal")[0] + self.ids("personal")[1])   # 連未歸屬也不出現

    def test_orchestrators_themselves_by_registry(self):
        import instances
        self.assertEqual(instances.attribute(self.W_ORCH)[0], "work")
        self.assertEqual(instances.attribute(self.P_ORCH)[0], "personal")


class MoveTest(Fixture):
    def setUp(self):
        super().setUp()
        self.decisions(self.dw, {"8defba3e3de2": {"title": "投資 schema A/B", "session": UNTAGGED, "status": "open"},
                                 "aaaaaaaaaaaa": {"title": "work 的", "session": WORK_W, "status": "open"},
                                 "bbbbbbbbbbbb": {"title": "personal 的放錯", "session": PERS_W, "status": "open"}})
        self.decisions(self.dp, {})

    def test_auto_plan_only_strict_other_instance(self):
        plan = mv.plan("work")
        self.assertEqual([(m["id"], m["to"]) for m in plan], [("bbbbbbbbbbbb", "personal")])

    def test_explicit_move_apply_and_rollback(self):
        log = os.path.join(self.t, "log.json")
        done, skipped = mv.apply(mv.plan("work", ["8defba3e3de2"], "personal"), log)
        self.assertEqual((len(done), skipped), (1, []))
        self.assertNotIn("8defba3e3de2", self.load(self.dw))
        self.assertEqual(self.load(self.dp)["8defba3e3de2"]["title"], "投資 schema A/B")
        self.assertEqual(mv.rollback(log), 1)
        self.assertIn("8defba3e3de2", self.load(self.dw))
        self.assertNotIn("8defba3e3de2", self.load(self.dp))

    def test_clash_refused_source_kept(self):
        self.decisions(self.dp, {"bbbbbbbbbbbb": {"title": "已經有了"}})
        done, skipped = mv.apply(mv.plan("work"), os.path.join(self.t, "log.json"))
        self.assertEqual(done, [])
        self.assertIn("不覆蓋", skipped[0][1])
        self.assertIn("bbbbbbbbbbbb", self.load(self.dw))                               # 來源沒被刪

    def test_dry_run_cli_changes_nothing(self):
        before = self.load(self.dw)
        self.assertEqual(mv.main(["--id", "8defba3e3de2", "--to", "personal"]), 0)
        self.assertEqual(self.load(self.dw), before)
        self.assertEqual(mv.main(["--id", "../x", "--to", "personal"]), 2)


class DeployTest(unittest.TestCase):
    STATE = {"latest": {"dev": {"at": "2026-10-13T08:41:56Z"}},
             "failed_after": {"dev": {"at": "2026-10-14T15:32:43Z", "run": "38590072441"}}}

    def test_later_success_from_other_source_clears(self):
        self.assertIn("dev", pdeploy.unresolved_failures(self.STATE, "o/r"))                        # 今天的樣子
        self.assertEqual(pdeploy.unresolved_failures(self.STATE, "o/r", later_ok={"dev": "2026-10-14T23:40:51Z"}), {})
        self.assertIn("dev", pdeploy.unresolved_failures(self.STATE, "o/r", later_ok={"dev": "2026-10-14T10:00:00Z"}))
        self.assertIn("dev", pdeploy.unresolved_failures(self.STATE, "o/r", later_ok={"stg": "2026-10-15T00:00:00Z"}))


if __name__ == "__main__":
    unittest.main()
