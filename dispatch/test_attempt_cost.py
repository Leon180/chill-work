#!/usr/bin/env python3
"""每個 attempt 的成本（PLAN-P1 PR-4）：transcript＋subagent 去重、只算 attempt 期間、5.5 世代價目、寫進匯流一次。

跑法：python3 test_attempt_cost.py
jobs、transcript、匯流、verify 目錄全部在暫存；不讀真的 ~/.claude。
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
import attempt_cost  # noqa: E402
import token_audit  # noqa: E402

JID, UUID = "5eed5eed", "5eed5eed-0000-4000-8000-000000000000"


def msg(mid, model="claude-opus-5-5", ts="2026-10-25T10:00:00Z", **usage):
    base = {"input_tokens": 0, "output_tokens": 0, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
    return {"type": "assistant", "timestamp": ts, "message": {"id": mid, "model": model, "role": "assistant",
                                                             "usage": {**base, **usage}}}


class AttemptCost(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="attempt-cost-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.jobs = os.path.join(self.tmp, "jobs")
        self.proj = os.path.join(self.tmp, "projects", "-x")
        os.makedirs(os.path.join(self.jobs, JID))
        os.makedirs(os.path.join(self.proj, UUID, "subagents"))
        self.main = os.path.join(self.proj, f"{UUID}.jsonl")
        with open(os.path.join(self.jobs, JID, "state.json"), "w") as handle:
            json.dump({"linkScanPath": self.main, "sessionId": UUID, "createdAt": "2026-10-25T09:00:00Z"}, handle)
        env = {"ORCH_JOBS_DIR": self.jobs, "EVENT_BUS_DB": os.path.join(self.tmp, "bus.sqlite3")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, path, *records):
        with open(path, "a") as handle:
            for rec in records:
                handle.write(json.dumps(rec) + "\n")

    def test_dedups_across_files_and_skips_history_and_synthetic(self):
        self.write(self.main, msg("m1", output_tokens=1_000_000), msg("m1", output_tokens=1_000_000),
                   msg("old", ts="2026-10-25T08:00:00Z", output_tokens=1_000_000),          # 分岔帶進來的舊歷史
                   msg("syn", model="<synthetic>", output_tokens=1_000_000))
        self.write(os.path.join(self.proj, UUID, "subagents", "agent-a.jsonl"),
                   msg("m1", output_tokens=1_000_000),                                     # 父訊息回顯
                   msg("s1", model="claude-haiku-5-5", output_tokens=1_000_000))
        got = attempt_cost.cost(JID)
        self.assertEqual((got["messages"], got["files"], got["tokens"]["output_tokens"]), (2, 2, 2_000_000))
        self.assertAlmostEqual(got["usd"], 20.0 + 0.5)
        self.assertEqual(got["unknown_models"], [])

    def test_no_transcript_is_none(self):
        os.remove(os.path.join(self.jobs, JID, "state.json"))
        self.assertIsNone(attempt_cost.cost(JID))

    def test_record_writes_once_per_snapshot(self):
        import sqlite3
        self.write(self.main, msg("m1", output_tokens=1000))
        with mock.patch("attempts.of_job", return_value="t-20261025-abcdef.2"):
            payload, why = attempt_cost.record(JID, "pass")
            attempt_cost.record(JID, "pass")                                                # 沒變：dedup
            self.write(self.main, msg("m2", output_tokens=1000))
            attempt_cost.record(JID, "pass")                                                # 變了：新快照
        self.assertEqual(why, "已寫")
        self.assertEqual((payload["attempt_id"], payload["task"], payload["verify_status"]),
                         ("t-20261025-abcdef.2", "t-20261025-abcdef", "pass"))
        db = sqlite3.connect(os.environ["EVENT_BUS_DB"])
        rows = db.execute("SELECT entity, kind FROM events ORDER BY seq").fetchall()
        db.close()
        self.assertEqual(rows, [("attempt:t-20261025-abcdef.2", "attempt.stopped")] * 2)

    def test_sweep_backfills_only_missing(self):
        import auto_verify
        self.write(self.main, msg("m1", output_tokens=10))
        with mock.patch.object(auto_verify, "records", return_value={JID: {"status": "fail", "at_epoch": 4e9},
                                                                      "aaaaaaa1": {"status": "pass", "at_epoch": 4e9}}), \
                mock.patch("attempts.of_job", return_value=""):
            self.assertEqual(attempt_cost.sweep(hours=24), 1)                               # aaaaaaa1 沒有 transcript
            self.assertEqual(attempt_cost.sweep(hours=24), 0)

    def test_cost_goes_to_the_owner_instances_bus(self):
        import sqlite3
        personal_bus = os.path.join(self.tmp, "personal.sqlite3")
        self.write(self.main, msg("m1", output_tokens=10))
        with mock.patch.object(attempt_cost, "_bus_for", return_value=personal_bus), \
                mock.patch("attempts.of_job", return_value=""):
            attempt_cost.record(JID, "pass")
        db = sqlite3.connect(personal_bus)
        self.assertEqual(db.execute("SELECT count(*) FROM events").fetchone()[0], 1)
        db.close()
        self.assertFalse(os.path.exists(os.environ["EVENT_BUS_DB"]))

    def test_sweep_instance_filter(self):
        import auto_verify
        self.write(self.main, msg("m1", output_tokens=10))
        with mock.patch.object(auto_verify, "records", return_value={JID: {"status": "pass", "at_epoch": 4e9}}), \
                mock.patch("attempts.of_job", return_value=""), \
                mock.patch.object(attempt_cost, "owner_instance", return_value="personal"), \
                mock.patch.object(attempt_cost, "_bus_for", return_value=None):
            self.assertEqual(attempt_cost.sweep(instance="work"), 0)
            self.assertEqual(attempt_cost.sweep(instance="personal"), 1)

    def test_verify_run_records_cost_and_never_raises(self):
        import auto_verify
        with mock.patch.object(attempt_cost, "record", side_effect=RuntimeError("bus gone")) as rec, \
                mock.patch("sys.stderr"):
            auto_verify._record_cost(JID, "pass")
        rec.assert_called_once_with(JID, "pass")


class Prices(unittest.TestCase):
    def test_current_generation_prices(self):
        m = 1_000_000
        self.assertAlmostEqual(token_audit.price_usd("claude-opus-5-5", {"input_tokens": m, "output_tokens": m}), 24.0)
        self.assertAlmostEqual(token_audit.price_usd("claude-opus-5-5", {"cache_read_input_tokens": m}), 0.20)
        self.assertAlmostEqual(token_audit.price_usd("claude-sonnet-5-5", {"input_tokens": m, "output_tokens": m}), 12.0)
        self.assertAlmostEqual(token_audit.price_usd("claude-fable-5-1", {"cache_read_input_tokens": m}), 0.25)

    def test_haiku_long_prompt_tier(self):
        short = token_audit.price_usd("claude-haiku-5-5", {"input_tokens": 50_000, "output_tokens": 1000})
        long_ = token_audit.price_usd("claude-haiku-5-5", {"input_tokens": 200_000, "output_tokens": 1000})
        self.assertAlmostEqual(short, (50_000 * 0.10 + 1000 * 0.50) / 1e6)
        self.assertAlmostEqual(long_, (200_000 * 0.50 + 1000 * 2.50) / 1e6)

    def test_older_models_unchanged(self):
        self.assertAlmostEqual(token_audit.price_usd("claude-opus-5", {"cache_read_input_tokens": 1_000_000}), 0.5)


if __name__ == "__main__":
    unittest.main()
