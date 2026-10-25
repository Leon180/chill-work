#!/usr/bin/env python3
"""結案紀錄（PLAN-P1 PR-3）：inbox.mark_closed 是所有結案路徑的共同出口，這裡寫 eval close（帶 attempt、理由）
與 task.closed；--reopen 寫 reopen，metrics 以最後一筆為準。紀錄失敗不擋結案。

跑法：python3 test_close_events.py
帳本、意向書、verify 目錄、eval 事件檔、匯流全部指到暫存，不碰真的 ~/.claude 與 ~/lab。
"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "eval"))
import auto_verify  # noqa: E402
import inbox  # noqa: E402
import metrics  # noqa: E402
import task as tk  # noqa: E402

SID = "5eed5eed"


class CloseEvents(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="close-events-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.events = os.path.join(self.tmp, "events.jsonl")
        env = {"DISPATCH_EVENTS_PATH": self.events, "EVENT_BUS_DB": os.path.join(self.tmp, "bus.sqlite3"),
               "TASK_SPOOL": os.path.join(self.tmp, "spool.jsonl")}
        for patcher in (mock.patch.dict(os.environ, env),
                        mock.patch.object(inbox, "CLOSED", os.path.join(self.tmp, "closed.json")),
                        mock.patch.object(inbox, "INTENT", os.path.join(self.tmp, "intent.json")),
                        mock.patch.object(auto_verify, "VERIFY_DIR", os.path.join(self.tmp, "verify"))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def intent(self, **obj):
        with open(inbox.INTENT, "w") as handle:
            json.dump({SID: obj}, handle)

    def logged(self):
        try:
            with open(self.events) as handle:
                return [json.loads(line) for line in handle]
        except FileNotFoundError:
            return []

    def new_task(self):
        return tk.create({"slug": "s", "name": "n", "expect": ["/abs/R.md"]})

    def test_close_writes_eval_event_with_attempt_and_reason(self):
        self.intent(attempt=f"s-{SID}.1")
        inbox.mark_closed("\x1b[36m5eed5eed\x1b[39m", "交件了")
        (ev,) = self.logged()
        self.assertEqual((ev["task_id"], ev["phase"], ev["detail"]),
                         (SID, "close", {"attempt": f"s-{SID}.1", "reason": "交件了"}))

    def test_close_without_intent_still_writes_close(self):
        inbox.mark_closed(SID)
        self.assertEqual([(e["phase"], e.get("detail")) for e in self.logged()], [("close", None)])

    def test_task_is_closed_done_when_verify_passed_else_abandoned(self):
        passed = self.new_task()
        self.intent(task=passed)
        auto_verify.write_record(SID, {"status": auto_verify.PASS, "detail": "", "trigger": "t"})
        inbox.mark_closed(SID, "ok")
        self.assertEqual(tk.show(passed)["end_state"], "done")
        failed = self.new_task()
        self.intent(task=failed)
        auto_verify.write_record(SID, {"status": "fail", "detail": "", "trigger": "t"})
        inbox.mark_closed(SID, "放棄")
        self.assertEqual(tk.show(failed)["end_state"], "abandoned")

    def test_terminal_task_is_left_alone(self):
        tid = self.new_task()
        tk.close(tid, "done")
        self.intent(task=tid)
        inbox.mark_closed(SID, "再結一次")
        self.assertEqual([e["kind"] for e in tk.show(tid)["events"]], ["task.created", "task.closed"])

    def test_reopen_writes_reopen_and_metrics_use_the_last_mark(self):
        self.intent()
        auto_verify.write_record(SID, {"status": auto_verify.PASS, "detail": "", "trigger": "t"})
        with open(self.events, "a") as handle:
            handle.write(json.dumps({"ts": "2026-10-25T00:00:00Z", "task_id": SID, "phase": "dispatch",
                                     "actor": "orchestrator"}) + "\n")
        inbox.mark_closed(SID)
        self.assertEqual(metrics.compute(self.logged())["succeeded"], 1)
        inbox.unmark_closed(SID)
        self.assertEqual([e["phase"] for e in self.logged()][-1], "reopen")
        self.assertEqual(metrics.compute(self.logged())["closed"], 0)          # 同一秒也分得出先後
        inbox.mark_closed(SID)
        self.assertEqual(metrics.compute(self.logged())["closed"], 1)

    def test_unknown_reopen_writes_nothing(self):
        self.assertIsNone(inbox.unmark_closed(SID))
        self.assertEqual(self.logged(), [])

    def test_recording_failure_never_blocks_the_close(self):
        with mock.patch.object(inbox, "_eval_events", side_effect=OSError("eval gone")), \
                mock.patch("sys.stderr") as err:
            got = inbox.mark_closed(SID, "x")
        self.assertEqual(got["reason"], "x")
        self.assertIn(SID, inbox.closed())
        self.assertTrue(any("沒寫成" in str(c) for c in err.write.call_args_list))


if __name__ == "__main__":
    unittest.main()
