"""hwmon 同類警示批次摘要：純函式＋經由 hwmon.tick 的整合（注入 deliver，不碰真的 inbox）。"""
import json
import os
import shutil
import tempfile
import unittest

import hwmon
import hwmon_digest as digest
from test_hwmon import FakeRunner, base_cfg

OPTS = {"quiet_s": 6 * 3600, "flush_s": 6 * 3600}
H = 3600.0
# 2026-10-14 01:25→10:31 live events.jsonl 的 12 則 sleep_wake（本機時間換成相對秒）
NIGHT = [0, 35 * 60, 125 * 60, 172 * 60, 221 * 60, 254 * 60, 287 * 60, 321 * 60, 388 * 60, 506 * 60, 546 * 60]


class PureTest(unittest.TestCase):
    def test_disabled_sends_everything(self):
        self.assertEqual(digest.split(["pressure"], {}, 0, "t", {}, None), (["pressure"], {}))
        self.assertEqual(digest.flush({"x": {"pending": {"first": 0}}}, 1e9, None)[0], {})

    def test_first_immediate_repeats_buffered(self):
        send, state = digest.split(["sleep_wake"], {"sleep_wake": "a"}, 0, "t0", {}, OPTS)
        self.assertEqual(send, ["sleep_wake"])
        send, state = digest.split(["sleep_wake"], {"sleep_wake": "b"}, H, "t1", state, OPTS)
        self.assertEqual(send, [])
        self.assertEqual(state["sleep_wake"]["pending"]["count"], 1)

    def test_urgent_bypasses_buffer(self):
        _, state = digest.split(["sleep_wake"], {}, 0, "t0", {}, OPTS)
        send, _ = digest.split(["sleep_wake"], {}, H, "t1", state, OPTS, urgent=("sleep_wake",))
        self.assertEqual(send, ["sleep_wake"])

    def test_after_quiet_period_immediate_again(self):
        _, state = digest.split(["load"], {}, 0, "t0", {}, OPTS)
        send, _ = digest.split(["load"], {}, 7 * H, "t1", state, OPTS)
        self.assertEqual(send, ["load"])

    def test_flush_on_age_and_on_quiet(self):
        _, state = digest.split(["p"], {"p": "n0"}, 0, "t0", {}, OPTS)
        _, state = digest.split(["p"], {"p": "n1"}, H, "t1", state, OPTS)
        self.assertEqual(digest.flush(state, 2 * H, OPTS)[0], {})
        ready, after = digest.flush(state, 7 * H + 1, OPTS)
        self.assertEqual(ready["p"]["count"], 1)
        self.assertIsNone(after["p"]["pending"])

    def test_notes_capped_and_render(self):
        state = {}
        for i in range(8):
            _, state = digest.split(["p"], {"p": f"note{i}"}, i * 60.0, f"t{i}", state, OPTS)
        pending = state["p"]["pending"]
        self.assertEqual(pending["count"], 7)
        self.assertEqual(pending["notes"], [f"note{i}" for i in range(3, 8)])
        body = digest.render({"p": pending}, "load 1/1", "hint")
        self.assertIn("p ×7", body)
        self.assertIn("只列最近 5 則", body)
        self.assertIn("t1 → t7", body)

    def test_real_night_collapses(self):
        """對照組：沒有摘要時 11 則；有摘要時 ≤3 則（1 即時＋摘要）。"""
        state, sent = {}, 0
        for offset in NIGHT:
            send, state = digest.split(["sleep_wake"], {"sleep_wake": "x"}, offset, "t", state, OPTS)
            ready, state = digest.flush(state, offset, OPTS)
            sent += len(send) + len(ready)
        ready, state = digest.flush(state, NIGHT[-1] + 7 * H, OPTS)
        sent += len(ready)
        self.assertEqual(len(NIGHT), 11)
        self.assertLessEqual(sent, 3)


class TickTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        self.cfg = {**base_cfg(self.tmp), "digest": {"enabled": True, **OPTS}, "debounce_s": 60}
        self.sent, self.digests, self.stuck_answer = [], [], False

    def deliver(self, cfg, due, smp, breach, sleep_start):
        self.sent.append(list(due))
        return [("23ba5310", "ok")], []

    def deliver_digest(self, cfg, ready, smp):
        self.digests.append({cat: p["count"] for cat, p in ready.items()})
        return [("23ba5310", "ok")]

    def tick(self, state, now):
        return hwmon.tick(self.cfg, state, FakeRunner(), now=now, deliver=self.deliver,
                          stuck=lambda *a: self.stuck_answer, deliver_digest=self.deliver_digest)

    def _events(self):
        with open(os.path.join(self.tmp, "state", "events.jsonl"), encoding="utf-8") as handle:
            return [json.loads(line) for line in handle]

    def test_repeated_sleep_wake_buffered_then_one_digest(self):
        base = 1791170000.0
        state = self.tick({}, base)
        for i in range(1, 6):                       # 每次間隔 10 分鐘（> 3×interval → 視為睡眠）
            state = self.tick(state, base + i * 600)
        self.assertEqual(sum("sleep_wake" in due for due in self.sent), 1, self.sent)
        self.assertEqual(self.digests, [])
        self.assertIn("digest_buffer", {e["type"] for e in self._events()})
        state = self.tick(state, base + 6 * 600 + 6 * H)
        self.assertEqual(self.digests[-1].get("sleep_wake"), 4)
        self.assertIn("notify_digest", {e["type"] for e in self._events()})

    def test_stuck_worker_is_immediate(self):
        base = 1791170000.0
        state = self.tick({}, base)
        state = self.tick(state, base + 600)
        self.stuck_answer = True
        self.tick(state, base + 1200)
        self.assertEqual(sum("sleep_wake" in due for due in self.sent), 2, self.sent)

    def test_without_digest_config_behaves_as_before(self):
        self.cfg = {k: v for k, v in self.cfg.items() if k != "digest"}
        base = 1791170000.0
        state = self.tick({}, base)
        for i in range(1, 4):
            state = self.tick(state, base + i * 600)
        self.assertEqual(sum("sleep_wake" in due for due in self.sent), 3, self.sent)
        self.assertEqual(self.digests, [])


if __name__ == "__main__":
    unittest.main()
