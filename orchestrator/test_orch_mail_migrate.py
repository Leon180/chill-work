"""orch_mail_migrate（共用倉 → 各實例的倉）離線測試：實例設定、jobs 標記、登記檔、各倉全在暫存目錄。"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import orch_mail as om  # noqa: E402
import orch_mail_migrate as mig  # noqa: E402

WORK_W, PERS_W, PERS_ORCH = "aaaa1111", "bbbb2222", "cccc3333"


class MigrateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = os.path.realpath(self.tmp.name)
        self.work, self.pers, self.hold = (os.path.join(t, n) for n in ("mail-work", "mail-personal", "mail-hold"))
        cfg = {"instances": [
            {"name": "work", "registry": os.path.join(t, "reg-w"), "decisions_path": os.path.join(t, "d-w.json"),
             "mail_dir": self.work, "user_dir": os.path.join(t, "u-w"), "root_cwd": t, "panel_port": 18787, "term_port": 18788},
            {"name": "personal", "registry": os.path.join(t, "reg-p"), "decisions_path": os.path.join(t, "d-p.json"),
             "mail_dir": self.pers, "user_dir": os.path.join(t, "u-p"), "root_cwd": t, "panel_port": 18790, "term_port": 18791}]}
        with open(os.path.join(t, "inst.json"), "w") as handle:
            json.dump(cfg, handle)
        with open(os.path.join(t, "reg-p"), "w") as handle:
            handle.write(PERS_ORCH + "\n")
        with open(os.path.join(t, "d-p.json"), "w") as handle:
            json.dump({"version": 1, "decisions": {"0123456789ab": {}}}, handle)
        for jid, name in ((WORK_W, "work"), (PERS_W, "personal")):
            os.makedirs(os.path.join(t, "jobs", jid))
            with open(os.path.join(t, "jobs", jid, "orch-instance"), "w") as handle:
                handle.write(name + "\n")
        patcher = mock.patch.dict(os.environ, {
            "ORCH_INSTANCES_FILE": os.path.join(t, "inst.json"), "ORCH_JOBS_DIR": os.path.join(t, "jobs"),
            "ORCH_MAIL_UNASSIGNED_DIR": self.hold, "ORCH_INSTANCES_LIB": os.path.join(HERE, os.pardir, "dispatch"),
            "ORCH_INTENT_FILE": os.path.join(t, "intent.json"), "ORCH_SESSIONS_DIR": os.path.join(t, "sessions"),
            "ORCH_QUEUE_DIR": os.path.join(t, "queue")})
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("ORCH_MAIL_DIR", None)
        with open(os.path.join(t, "intent.json"), "w") as handle:      # rv8046＝work worker 的派工 slug（2026-10-15 實例）
            json.dump({WORK_W: {"slug": "rv8046"}}, handle)
        # 舊的共用倉＝work 的倉：全部用 root 放進去（模擬實例隔離之前）
        put = lambda body, kind, frm, to, ref="": om.put(body, kind, frm, to, "s", ref=ref, root=self.work)[0]["id"]  # noqa: E731
        self.m_work = put("work 報告\n", "report", WORK_W, "main")
        self.m_pers = put("personal 報告\n", "report", PERS_W, "main")
        self.m_dec = put("給 personal orchestrator 的決策通知\n第二行\n", "decision", "panel", PERS_ORCH)
        self.m_name = put("寫給 orch-work\n", "report", "rachelview", "orch-work")
        self.m_ref = put("決策附件\n", "report", "decision", "leon", ref="0123456789ab")
        self.m_hw = put("硬體\n第二行\n", "fyi", "hwmon", "x")
        self.m_lost = put("誰寫的\n", "report", "someone", "someone-else")
        self.m_rev = put("評論\n", "review", "leon", PERS_W, ref=self.m_pers)
        self.m_slug = put("rv8046 的 review\n", "review", "rv8046", "main", ref="ffffffffffffffff")
        om.set_state(self.m_pers, "relayed", "x", root=self.work)
        om.ack(self.m_pers, "orch", root=self.work)

    def targets(self):
        _src, moves = mig.plan(self.work)
        return {m["id"]: m["target"] for m in moves}

    def test_classification(self):
        got = self.targets()
        self.assertEqual(got[self.m_work], "（原地）")
        self.assertEqual(got[self.m_pers], "personal")
        self.assertEqual(got[self.m_dec], "personal")                 # 收件者是 personal 的 orchestrator
        self.assertEqual(got[self.m_name], "（原地）")                 # to=orch-work → work
        self.assertEqual(got[self.m_ref], "personal")                 # ref 是 personal 決策檔裡的決策
        self.assertEqual(got[self.m_hw], "（原地）")                   # 硬體：原地
        self.assertIsNone(got[self.m_lost])                           # 歸不到 → 待歸屬
        self.assertEqual(got[self.m_rev], "personal")                 # review 跟著報告
        self.assertEqual(got[self.m_slug], "（原地）")                 # 寄件者是派工 slug → 意向書 → work

    def test_dry_run_moves_nothing(self):
        before = sorted(os.listdir(self.work))
        self.assertEqual(mig.main(["--src", self.work]), 0)
        self.assertEqual(sorted(os.listdir(self.work)), before)
        self.assertFalse(os.path.exists(self.pers))

    def test_apply_moves_sidecars_and_rollback(self):
        _src, moves = mig.plan(self.work)
        log = os.path.join(self.tmp.name, "log.json")
        done, skipped = mig.apply(moves, log)
        self.assertEqual(skipped, [])
        for rel in (f"{self.m_pers}.md", f"states/{self.m_pers}.jsonl", f"{self.m_rev}.md"):
            self.assertTrue(os.path.exists(os.path.join(self.pers, rel)), rel)
            self.assertFalse(os.path.exists(os.path.join(self.work, rel)), rel)
        self.assertTrue(any(n.startswith(self.m_pers) for n in os.listdir(os.path.join(self.pers, "acks"))))
        self.assertTrue(os.path.exists(os.path.join(self.hold, f"{self.m_lost}.md")))
        self.assertTrue(os.path.exists(os.path.join(self.work, f"{self.m_work}.md")))       # 原地的沒動
        self.assertEqual(om.get_state(self.m_pers, self.pers)["state"], "relayed")          # 狀態跟著走
        self.assertEqual(mig.rollback(log), len(done))
        self.assertTrue(os.path.exists(os.path.join(self.work, f"{self.m_pers}.md")))
        self.assertFalse(os.path.exists(os.path.join(self.pers, f"{self.m_pers}.md")))

    def test_assign_from_holding(self):
        _src, moves = mig.plan(self.work)
        mig.apply(moves, os.path.join(self.tmp.name, "log.json"))
        self.assertEqual([m["id"] for m, _ in mig.holding()], [self.m_lost])
        log = os.path.join(self.tmp.name, "assign.json")
        done, err = mig.assign(self.m_lost, "personal", log)
        self.assertEqual(err, "")
        self.assertTrue(os.path.exists(os.path.join(self.pers, f"{self.m_lost}.md")))
        self.assertEqual(mig.holding(), [])
        self.assertEqual(mig.assign(self.m_lost, "personal", log)[1].endswith("已經在 personal 的倉"), True)
        self.assertIn("沒有這個實例", mig.assign(self.m_work, "nope", log)[1])
        self.assertIn("找不到信", mig.assign("ffffffffffffffff", "work", log)[1])
        self.assertEqual(mig.rollback(log), len(done))                                     # 指定也能回退
        self.assertTrue(os.path.exists(os.path.join(self.hold, f"{self.m_lost}.md")))

    def test_assign_cli(self):
        _src, moves = mig.plan(self.work)
        mig.apply(moves, os.path.join(self.tmp.name, "log.json"))
        self.assertEqual(mig.main(["--assign", self.m_lost, "--to", "work"]), 0)
        self.assertTrue(os.path.exists(os.path.join(self.work, f"{self.m_lost}.md")))
        self.assertEqual(mig.main(["--assign", self.m_lost]), 2)                             # 沒 --to

    def test_clash_is_skipped_not_overwritten(self):
        os.makedirs(self.pers)
        with open(os.path.join(self.pers, f"{self.m_pers}.md"), "w") as handle:
            handle.write("已經有一份")
        _src, moves = mig.plan(self.work)
        _done, skipped = mig.apply(moves, os.path.join(self.tmp.name, "log.json"))
        self.assertIn(self.m_pers, [s[0] for s in skipped])
        with open(os.path.join(self.pers, f"{self.m_pers}.md")) as handle:
            self.assertEqual(handle.read(), "已經有一份")


if __name__ == "__main__":
    unittest.main()
