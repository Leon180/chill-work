#!/usr/bin/env python3
"""歸屬（owner）與推論順序（2026-10-15；Leon：「屬於 work 的 orchestrator assign 出去的 worker 應該只出現在那個對應的 panel」）。
全部在暫存目錄：實例設定、登記檔、jobs、意向書、orchestrator transcript。
    python3 test_owner.py
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import inbox  # noqa: E402
import instance_backfill as bf  # noqa: E402
import instances  # noqa: E402
import lineage  # noqa: E402

W_ORCH, P_ORCH, OLD_W = "0a0a0a0a", "0b0b0b0b", "0c0c0c0c"


class Base(unittest.TestCase):
    def setUp(self):
        self.t = os.path.realpath(tempfile.mkdtemp(prefix="owner-"))
        t = self.t
        for name, ids in (("reg-w", [OLD_W, W_ORCH]), ("reg-p", [P_ORCH])):
            with open(os.path.join(t, name), "w") as handle:
                handle.write("# 註解\n" + "\n".join(ids) + "\n")
        with open(os.path.join(t, "inst.json"), "w") as handle:
            json.dump({"instances": [
                {"name": "work", "registry": os.path.join(t, "reg-w"), "root_cwd": t, "panel_port": 18787, "term_port": 18788},
                {"name": "personal", "registry": os.path.join(t, "reg-p"), "root_cwd": t, "panel_port": 18790,
                 "term_port": 18791}]}, handle)
        self.intent_path = os.path.join(t, "intent.json")
        self.write_intents({})
        env = {"ORCH_INSTANCES_FILE": os.path.join(t, "inst.json"), "ORCH_JOBS_DIR": os.path.join(t, "jobs"),
               "ORCH_INTENT_FILE": self.intent_path, "ORCH_SESSIONS_DIR": os.path.join(t, "sessions"),
               "ORCH_QUEUE_DIR": os.path.join(t, "queue"), "ORCH_PROJECTS_DIR": os.path.join(t, "projects")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        for key in ("ORCH_INSTANCE", "CLAUDE_JOB_DIR", "CLAUDE_CODE_SESSION_ID"):
            os.environ.pop(key, None)
        lineage._files.clear()
        lineage._memo.update(key=None)
        instances._cache.clear()

    def write_intents(self, book):
        with open(self.intent_path, "w") as handle:
            json.dump(book, handle)
        instances._cache.clear()

    def transcript(self, orch, lines):
        d = os.path.join(self.t, "projects", "-Users-x-orchestrator")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, f"{orch}-1111-2222-3333-444444444444.jsonl"), "a") as handle:
            for line in lines:
                handle.write(json.dumps({"type": "user", "content": line}) + "\n")


class OwnerAtDispatchTest(Base):
    def test_orchestrator_parent_gives_its_instance(self):
        owner = instances.owner_for_caller({"CLAUDE_JOB_DIR": f"/x/jobs/{P_ORCH}"})
        self.assertEqual(owner, {"instance": "personal", "orchestrator": P_ORCH, "parent": P_ORCH})

    def test_child_inherits_parent_owner(self):
        instances.write_owner("aaaa0001", {"instance": "personal", "orchestrator": P_ORCH, "parent": P_ORCH})
        owner = instances.owner_for_caller({"CLAUDE_JOB_DIR": "/x/jobs/aaaa0001"})
        self.assertEqual(owner, {"instance": "personal", "orchestrator": P_ORCH, "parent": "aaaa0001"})

    def test_no_parent_uses_current_and_its_orchestrator(self):
        self.assertEqual(instances.owner_for_caller({}), {"instance": "work", "orchestrator": W_ORCH, "parent": ""})
        self.assertEqual(instances.owner_for_caller({"ORCH_INSTANCE": "personal"})["orchestrator"], P_ORCH)

    def test_own_writes_owner_and_tag(self):
        with mock.patch.dict(os.environ, {"CLAUDE_JOB_DIR": f"/x/jobs/{W_ORCH}"}):
            instances.own("bbbb0001")
        self.assertEqual(instances.read_owner("bbbb0001")["instance"], "work")
        self.assertEqual(instances.read_tag("bbbb0001"), "work")

    def test_intent_carries_owner(self):
        with mock.patch.object(inbox, "INTENT", self.intent_path), \
                mock.patch.dict(os.environ, {"CLAUDE_JOB_DIR": f"/x/jobs/{P_ORCH}"}):
            inbox.record_intent("cccc0001", {"slug": "s", "name": "n"})
        rec = json.load(open(self.intent_path))["cccc0001"]
        self.assertEqual((rec["instance"], rec["dispatched_by_session"], rec["owner"]["orchestrator"]),
                         ("personal", P_ORCH, P_ORCH))

    def test_manual_retag_moves_owner_too(self):
        instances.write_owner("dddd0001", {"instance": "work", "orchestrator": W_ORCH, "parent": W_ORCH})
        instances.tag("dddd0001", "personal")
        self.assertEqual(instances.attribute("dddd0001"), ("personal", "owner"))


class DesktopCallerTest(Base):
    """桌面 app 的互動 session 沒有 CLAUDE_JOB_DIR，身分改看 CLAUDE_CODE_SESSION_ID。"""
    DESK = "0d0d0d0d-1111-2222-3333-444444444444"

    def test_caller_id_prefers_job_dir_then_session_id(self):
        self.assertEqual(instances.caller_id({"CLAUDE_JOB_DIR": f"/x/jobs/{P_ORCH}", "CLAUDE_CODE_SESSION_ID": self.DESK}),
                         P_ORCH)
        self.assertEqual(instances.caller_id({"CLAUDE_CODE_SESSION_ID": self.DESK}), "0d0d0d0d")
        self.assertEqual(instances.caller_id({"CLAUDE_CODE_SESSION_ID": "not-hex"}), "")
        self.assertEqual(instances.caller_id({}), "")

    def test_adopted_desktop_session_owns_its_workers(self):
        with open(os.path.join(self.t, "reg-p"), "a") as handle:
            handle.write("0d0d0d0d  # desktop orchestrator\n")
        owner = instances.owner_for_caller({"CLAUDE_CODE_SESSION_ID": self.DESK})
        self.assertEqual(owner, {"instance": "personal", "orchestrator": "0d0d0d0d", "parent": "0d0d0d0d"})
        self.assertEqual(instances.current({"CLAUDE_CODE_SESSION_ID": self.DESK, "PWD": "/"}), "personal")

    def test_unadopted_desktop_session_still_goes_to_work(self):
        owner = instances.owner_for_caller({"CLAUDE_CODE_SESSION_ID": self.DESK})
        self.assertEqual(owner, {"instance": "work", "orchestrator": W_ORCH, "parent": "0d0d0d0d"})

    def test_intent_records_desktop_dispatcher(self):
        with mock.patch.object(inbox, "INTENT", self.intent_path), \
                mock.patch.dict(os.environ, {"CLAUDE_CODE_SESSION_ID": self.DESK}):
            inbox.record_intent("eeee0001", {"slug": "s", "name": "n"})
        self.assertEqual(json.load(open(self.intent_path))["eeee0001"]["dispatched_by_session"], "0d0d0d0d")

    def test_inbox_dir_jobs_first_then_chill_inbox(self):
        chill = os.path.join(self.t, "chill")
        with mock.patch.dict(os.environ, {"CHILL_INBOX_DIR": chill}):
            self.assertIsNone(instances.inbox_dir("0d0d0d0d"))
            os.makedirs(os.path.join(chill, "0d0d0d0d"))
            self.assertEqual(instances.inbox_dir("0d0d0d0d"), os.path.join(chill, "0d0d0d0d"))
            os.makedirs(os.path.join(self.t, "jobs", "0d0d0d0d"))
            self.assertEqual(instances.inbox_dir("0d0d0d0d"), os.path.join(self.t, "jobs", "0d0d0d0d", "inbox"))
            self.assertIsNone(instances.inbox_dir("../etc"))


class OrderTest(Base):
    def test_order_and_reasons(self):
        self.write_intents({"e0000001": {"slug": "a", "instance": "personal"},
                            "e0000002": {"slug": "b", "dispatched_by_session": "e0000099"},
                            "e0000003": {"slug": "shared"}, "e0000004": {"slug": "shared"}})
        instances.write_owner("e0000099", {"instance": "personal", "orchestrator": P_ORCH, "parent": P_ORCH})
        instances.tag("e0000004", "work")
        self.assertEqual(instances.attribute("e0000001"), ("personal", "intent"))
        self.assertEqual(instances.attribute(W_ORCH), ("work", "registry"))
        self.assertEqual(instances.attribute("e0000002"), ("personal", "dispatched_by"))
        self.assertEqual(instances.attribute("e0000004"), ("work", "tag"))
        self.assertEqual(instances.attribute("e0000003"), ("work", "slug"))
        self.assertEqual(instances.attribute("ffff0000"), (None, ""))                 # 沒有任何證據：不猜

    def test_launched_by_transcript_including_ansi(self):
        self.transcript(OLD_W, ["派出\nbackgrounded · \u001b[36mf1f1f1f1\u001b[39m\n"])
        self.transcript(P_ORCH, ["backgrounded · f2f2f2f2\n"])
        self.assertEqual(instances.attribute("f1f1f1f1"), ("work", "launched_by"))
        self.assertEqual(instances.attribute("f2f2f2f2"), ("personal", "launched_by"))

    def test_launched_by_two_instances_is_unknown(self):
        self.transcript(W_ORCH, ["backgrounded · f3f3f3f3\n"])
        self.transcript(P_ORCH, ["backgrounded · f3f3f3f3\n"])
        self.assertEqual(instances.attribute("f3f3f3f3"), (None, ""))

    def test_transcript_growth_is_read_incrementally(self):
        self.transcript(W_ORCH, ["backgrounded · f4f4f4f4\n"])
        self.assertIn("f4f4f4f4", lineage.launched_by(W_ORCH))
        self.transcript(W_ORCH, ["backgrounded · f5f5f5f5\n"])
        lineage._memo.update(key=None)
        self.assertEqual(lineage.launched_by(W_ORCH), {"f4f4f4f4", "f5f5f5f5"})


class AwaitingPerInstanceTest(Base):
    """隔離稽核 #3：personal 等 Leon 回覆，不能擋 work 派工。"""

    def test_count_only_own_instance(self):
        import capacity
        instances.write_owner("a0000001", {"instance": "personal", "orchestrator": P_ORCH, "parent": P_ORCH})
        instances.write_owner("a0000002", {"instance": "work", "orchestrator": W_ORCH, "parent": W_ORCH})
        rows = [{"id": "a0000001"}, {"id": "a0000002"}, {"id": "a0000003"}]           # 第三支歸不到：不算進任何實例
        with mock.patch.object(inbox, "collect", return_value=rows), mock.patch.object(inbox, "closed", return_value=set()):
            self.assertEqual(capacity._awaiting_human(), 3)
            self.assertEqual(capacity._awaiting_human("work"), 1)
            self.assertEqual(capacity._awaiting_human("personal"), 1)

    def snap(self, instance, mine, cap):
        return {"instance": instance, "instance_quota": None, "instance_occupied": 0, "instance_busy": [],
                "instance_awaiting_human": mine, "instance_max_awaiting_human": cap, "awaiting_human": 9,
                "busy_count": 0, "busy_workers": [], "occupied_count": 0, "quarantined": [], "load_ratio": 0.1,
                "load1": 1, "cores": 10, "hw": {"admit": True}}

    def test_gate_uses_own_count_and_cap(self):
        import capacity
        cfg = {"capacity.max_awaiting_human": 2, "capacity.max_active_workers": 4, "capacity.load_ratio_ceiling": 2}
        with mock.patch.object(capacity, "budget_ok", return_value=(True, "")), \
                mock.patch.object(capacity.config, "get", side_effect=lambda k, d=None: cfg.get(k, d)):
            self.assertTrue(capacity.admit(self.snap("work", 0, None))[0])             # 全機 9 支在等，但 work 自己 0
            ok, why, _ = capacity.admit(self.snap("personal", 2, None))
            self.assertFalse(ok)
            self.assertIn("等人回答", why)
            self.assertTrue(capacity.admit(self.snap("personal", 2, 5))[0])            # 實例自訂上限
            legacy = {k: v for k, v in self.snap("work", 0, None).items() if not k.startswith("instance")}
            self.assertFalse(capacity.admit(legacy)[0])                                # 不分實例：舊行為看全機


class BackfillTest(Base):
    def test_dry_run_apply_rollback(self):
        self.transcript(W_ORCH, ["backgrounded · a1a1a1a1\n"])
        self.write_intents({"a1a1a1a1": {"slug": "x"}, "a2a2a2a2": {"slug": "y"}})
        os.makedirs(os.path.join(self.t, "jobs", "a1a1a1a1"))
        rows, unknown = bf.plan()
        self.assertEqual([(r["id"], r["owner"], r["why"], r["tag"]) for r in rows],
                         [("a1a1a1a1", {"instance": "work", "orchestrator": W_ORCH, "parent": W_ORCH}, "launched_by", True)])
        self.assertEqual(unknown, ["a2a2a2a2"])
        self.assertIsNone(instances.read_owner("a1a1a1a1"))                          # dry-run 沒寫
        log = os.path.join(self.t, "log.json")
        self.assertEqual(len(bf.apply(rows, log)), 1)
        self.assertEqual(instances.read_tag("a1a1a1a1"), "work")
        self.assertEqual(bf.rollback(log), 1)
        self.assertIsNone(instances.read_owner("a1a1a1a1"))
        self.assertIsNone(instances.read_tag("a1a1a1a1"))


if __name__ == "__main__":
    unittest.main()
