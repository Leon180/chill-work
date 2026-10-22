#!/usr/bin/env python3
"""wake_queue（§5.7 步驟 c）：狀態判斷、合併、限流、已遞送略過、紀錄、通知 orchestrator、路徑跟著 jobs 走。全部暫存目錄。"""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import delivery as dl  # noqa: E402
import wake_queue as wq  # noqa: E402

ORCH, W1, W2, W3, W4 = "0c0c0c0c", "aaaa1111", "bbbb2222", "cccc3333", "dddd4444"
AGENTS = [{"id": W1, "sessionId": W1 + "-0000", "status": "idle", "state": "done", "name": "w1"},
          {"id": W2, "sessionId": W2 + "-0000", "status": "busy", "state": "working"},
          {"id": W3, "sessionId": W3 + "-0000", "state": "stopped"},
          {"id": W4, "sessionId": W4 + "-0000", "status": "waiting", "waitingFor": "permission prompt", "state": "blocked"}]


class Base(unittest.TestCase):
    def setUp(self):
        self.t = os.path.realpath(tempfile.mkdtemp(prefix="wake-"))
        self.jobs = os.path.join(self.t, "jobs")
        for sid in (ORCH, W1, W2, W3, W4):
            os.makedirs(os.path.join(self.jobs, sid, "inbox"))
        reg = os.path.join(self.t, "reg-w")
        with open(reg, "w") as handle:
            handle.write("ffff0000\n" + ORCH + "  # 現任\n")
        with open(os.path.join(self.t, "inst.json"), "w") as handle:
            json.dump({"instances": [{"name": "work", "registry": reg, "root_cwd": self.t, "panel_port": 18787,
                                      "term_port": 18788},
                                     {"name": "personal", "registry": os.path.join(self.t, "reg-p"), "root_cwd": self.t,
                                      "panel_port": 18790, "term_port": 18791}]}, handle)
        env = {"ORCH_JOBS_DIR": self.jobs, "ORCH_INSTANCES_FILE": os.path.join(self.t, "inst.json"),
               "ORCH_INSTANCE": "work", "ORCH_SESSIONS_DIR": os.path.join(self.t, "s"),
               "ORCH_QUEUE_DIR": os.path.join(self.t, "q"), "ORCH_INTENT_FILE": os.path.join(self.t, "intent.json")}
        env.pop("ORCH_MAIL_DIR", None)
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("ORCH_MAIL_DIR", None)

    def drop(self, sid, text):
        """模擬面板／orch_mail：寫 -int 檔再排叫醒。"""
        name = dl.write_inbox(self.jobs, sid, text, "mail-fyi", "mail", "interrupt")
        wq.request(sid, text, "leon", file=name)
        return name


class PlanTest(Base):
    def test_paths_follow_jobs_dir(self):
        queue, log = wq._paths(self.jobs, "work")
        self.assertTrue(queue.startswith(self.t) and log.startswith(self.t))
        self.assertEqual(os.path.basename(os.path.dirname(queue)), "orch-wake")

    def test_actions_by_state(self):
        for sid in (W1, W2, W3, W4, "eeee5555"):
            os.makedirs(os.path.join(self.jobs, sid, "inbox"), exist_ok=True)
            self.drop(sid, f"[mail 0123456789abcdef] 給 {sid}")
        rows = {r["to"]: r["action"] for r in wq.plan(AGENTS, jobs=self.jobs, instance="work")}
        self.assertEqual(rows, {W1: "send", W2: "hook", W3: "stopped", W4: "blocked", "eeee5555": "unknown"})

    def test_coalesce_one_line_per_recipient(self):
        self.drop(W1, "第一則")
        self.drop(W1, "第二則\n有換行")
        [row] = wq.plan(AGENTS, jobs=self.jobs, instance="work")
        self.assertEqual(len(row["ids"]), 2)
        self.assertNotIn("\n", row["text"])
        self.assertIn("2 則", row["text"])
        self.assertEqual((row["name"], row["session_id"]), ("w1", W1 + "-0000"))

    def test_rate_limit_then_release(self):
        self.drop(W1, "一")
        [row] = wq.plan(AGENTS, now=1000.0, jobs=self.jobs, instance="work")
        wq.record(W1, "delivered", row["ids"], now=1000.0, jobs=self.jobs)
        self.drop(W1, "二")
        [row2] = wq.plan(AGENTS, now=1010.0, jobs=self.jobs, instance="work")
        self.assertEqual((row2["action"], row2["wait_s"]), ("rate-limited", 20))
        self.assertEqual(len(row2["ids"]), 1)                                   # 已送的那則不再出現
        self.assertEqual(wq.plan(AGENTS, now=1031.0, jobs=self.jobs, instance="work")[0]["action"], "send")

    def test_hook_already_delivered_drops_out(self):
        name = self.drop(W2, "busy 的")
        os.rename(os.path.join(self.jobs, W2, "inbox", name), os.path.join(self.t, "taken"))   # hook 取走了
        self.assertEqual(wq.plan(AGENTS, jobs=self.jobs, instance="work"), [])

    def test_deferred_record_does_not_count_as_send(self):
        self.drop(W1, "一")
        [row] = wq.plan(AGENTS, now=1000.0, jobs=self.jobs, instance="work")
        rec = wq.record(W1, "held", row["ids"], note="被扣住", now=1000.0, jobs=self.jobs)
        self.assertEqual(rec["action"], "deferred")
        self.drop(W1, "二")
        self.assertEqual(wq.plan(AGENTS, now=1001.0, jobs=self.jobs, instance="work")[0]["action"], "send")
        with self.assertRaises(ValueError):
            wq.record(W1, "maybe", [], jobs=self.jobs)


class NotifyTest(Base):
    def test_first_request_notifies_orchestrator_once(self):
        self.drop(W1, "一")
        self.drop(W2, "二")                                                       # 佇列已非空：不再通知
        box = os.listdir(os.path.join(self.jobs, ORCH, "inbox"))
        self.assertEqual(len(box), 1)
        self.assertTrue(dl.is_interrupt(box[0]))
        with open(os.path.join(self.jobs, ORCH, "inbox", box[0]), encoding="utf-8") as handle:
            self.assertIn("wake_queue.py pending", handle.read())

    def test_request_to_orchestrator_itself_not_notified(self):
        wq.request(ORCH, "決策回覆", "leon")
        self.assertEqual(os.listdir(os.path.join(self.jobs, ORCH, "inbox")), [])

    def test_bad_session_rejected(self):
        with self.assertRaises(ValueError):
            wq.request("../x", "t", "leon")


class CliTest(Base):
    def test_pending_with_agents_file(self):
        self.drop(W1, "一")
        path = os.path.join(self.t, "agents.json")
        with open(path, "w") as handle:
            json.dump(AGENTS, handle)
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(wq.main(["pending", "--json", "--agents-file", path]), 0)
        rows = json.loads(out.getvalue())
        self.assertEqual([(r["to"], r["action"]) for r in rows], [(W1, "send")])

    def test_agents_unavailable_is_an_error_not_empty(self):
        with mock.patch.object(wq, "agents_now", return_value=None):
            self.assertEqual(wq.main(["pending"]), 3)


if __name__ == "__main__":
    unittest.main()
