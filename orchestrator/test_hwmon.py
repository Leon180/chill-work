#!/usr/bin/env python3
"""hwmon 測試：全用 fixture／暫存目錄，不依賴真的系統狀態。

每個「不會響」的判定旁邊都有一個對照組（會響的案例），證明偵測器有射程。
跑法：python3 -m unittest test_hwmon test_hwmon_gate
"""
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import hwmon             # noqa: E402
import hwmon_notify as notify   # noqa: E402
import hwmon_parse as parse     # noqa: E402
import hwmon_rules as rules     # noqa: E402

FIX = os.path.join(HERE, "fixtures", "hwmon")
# repo 這份 dispatch（2026-10-14 前指 ~/.claude/skills/dispatch＝拿 live 的 instances.py 測 repo 的 hwmon）
DISPATCH_DIR = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "dispatch"))

# 2026-10-05 15:03 本機實際輸出
SWAP_REAL = "total = 12288.00M  used = 11395.94M  free = 892.06M  (encrypted)"
SLEEPTIME = "{ sec = 1791166882, usec = 322341 } Mon Oct  5 10:21:22 2026"
WAKETIME = "{ sec = 1791167747, usec = 810819 } Mon Oct  5 10:35:47 2026"
THERM_NONE = ("Note: No thermal warning level has been recorded\n"
              "Note: No performance warning level has been recorded\n"
              "Note: No CPU power status has been recorded\n")
THERM_THROTTLED = "CPU Power notify\n\tCPU_Scheduler_Limit \t= 100\n\tCPU_Available_CPUs \t= 10\n\tCPU_Speed_Limit \t= 70\n"   # 合成
FREE = "The system has 34359738368 (2097152 pages with a page size of 16384).\nSystem-wide memory free percentage: 48%\n"


def fixture(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as handle:
        return handle.read()


def base_cfg(tmp):
    with open(os.path.join(HERE, "hwmon-config.json"), encoding="utf-8") as handle:
        cfg = json.load(handle)
    # 這組測試驗的是「swap 判斷啟用時」的行為；正式設定自 2026-10-05 起停用 swap（swap_pct=null），
    # 所以這裡明確釘回舊門檻，與 live 設定脫鉤。停用後的行為見 test_hwmon_swap_disabled.py。
    thresholds = {**cfg.get("thresholds", {}), "swap_pct": 85, "pressure_level_block": 4}
    return {**cfg, "thresholds": thresholds, "state_dir": os.path.join(tmp, "state"),
            "notify": {"instances_file": os.path.join(tmp, "instances.json"),
                       "jobs_dir": os.path.join(tmp, "jobs"), "dispatch_dir": DISPATCH_DIR}}


class FakeRunner:
    """指令 → 輸出。記下呼叫過的指令，用來證明 pmset -g log 只在睡眠後被讀。"""

    def __init__(self, **over):
        self.out = {"vm.swapusage": SWAP_REAL, "kern.memorystatus_vm_pressure_level": "1\n",
                    "kern.sleeptime": SLEEPTIME, "kern.waketime": WAKETIME, "therm": THERM_NONE,
                    "assertions": fixture("assertions.txt"), "-Q": FREE, "log": fixture("pmset_log.txt"),
                    **over}
        self.calls = []

    def __call__(self, args, timeout=20):
        self.calls.append(tuple(args))
        return self.out.get(args[-1])


class ParseTest(unittest.TestCase):
    def test_swap_real_and_edge(self):
        got = parse.swap(SWAP_REAL)
        self.assertEqual(got["pct"], 92.7)
        self.assertEqual(got["total_mb"], 12288.0)
        self.assertEqual(parse.swap("total = 0.00M  used = 0.00M  free = 0.00M")["pct"], 0.0)
        self.assertEqual(parse.swap("total = 2.00G  used = 512.00M  free = 1.5G")["pct"], 25.0)
        self.assertIsNone(parse.swap("garbage"))

    def test_pressure(self):
        self.assertEqual(parse.pressure_level("1\n"), {"level": 1, "name": "normal"})
        self.assertEqual(parse.pressure_level("4"), {"level": 4, "name": "critical"})
        self.assertIsNone(parse.pressure_level(""))

    def test_timeval_and_free(self):
        self.assertAlmostEqual(parse.timeval(WAKETIME), 1791167747.810819, places=3)
        self.assertIsNone(parse.timeval("{ sec = 0, usec = 0 }"))
        self.assertEqual(parse.free_pct(FREE), 48)

    def test_therm(self):
        self.assertEqual(parse.therm(THERM_NONE), {"speed_limit": None, "thermal_level": None, "performance_level": None})
        self.assertEqual(parse.therm(THERM_THROTTLED)["speed_limit"], 70)    # 對照組

    def test_assertions_marks_only_own_caffeinate(self):
        rows = parse.assertions(fixture("assertions.txt"), own_pid=58202)
        summary = parse.caffeinate_summary(rows)
        self.assertEqual(summary["caffeinate_pids"], [56864, 58202, 58395, 58434])
        self.assertEqual(summary["caffeinate_others"], 3)
        self.assertEqual([r["pid"] for r in rows if r["mine"]], [58202])
        self.assertIn("Google Chrome", {r["proc"] for r in rows})

    def test_pmset_log_only_event_columns(self):
        events = parse.pmset_log_events(fixture("pmset_log.txt"))
        self.assertEqual([e["kind"] for e in events], ["DarkWake", "Sleep", "DarkWake", "Sleep", "Wake"])
        # 「Wake Requests」與 Assertions 列（內文有 Wake Lock）都不算
        self.assertFalse(any("Requests" in e["detail"] or "Video Wake Lock" in e["detail"] for e in events))
        after = parse.pmset_log_events(fixture("pmset_log.txt"), after="2026-10-05 10:21:19 +0800")
        self.assertEqual([(e["at"], e["kind"]) for e in after], [("2026-10-05 10:35:47 +0800", "Wake")])

    def test_busy_workers_excludes_orchestrators(self):
        rows = [{"id": "aaaaaaaa", "kind": "background", "state": "working"},
                {"id": "bbbbbbbb", "kind": "background", "status": "busy"},
                {"id": "23ba5310", "kind": "background", "state": "working"},
                {"id": "cccccccc", "kind": "background", "state": "idle"},
                {"id": "dddddddd", "kind": "interactive", "state": "working"}]
        self.assertEqual(parse.busy_workers(rows, {"23ba5310"}), ["aaaaaaaa", "bbbbbbbb"])

    def test_registry_current_is_last_uncommented(self):
        text = "# header\n8e45a158  # old\n# ee546d5d  # commented\n23ba5310  # current\n"
        self.assertEqual(parse.registry_current(text), "23ba5310")
        self.assertIsNone(parse.registry_current("# only comments\n"))


class RulesTest(unittest.TestCase):
    cfg = {"thresholds": {"swap_pct": 85, "load_ratio": 1.5, "load_consecutive": 5,
                          "pressure_level_block": 4, "thermal_speed_limit_below": None}}

    def smp(self, **over):
        return {"load1": 3.0, "cores": 10, "swap": parse.swap("total = 100M used = 10M"),
                "pressure": {"level": 1, "name": "normal"}, "therm": {"speed_limit": 70}, **over}

    def test_quiet_sample_has_no_breach(self):
        self.assertEqual(rules.breaches(self.smp(), 0, self.cfg), {})

    def test_each_category_fires(self):   # 上面「沒有越線」的對照組
        got = rules.breaches(self.smp(swap=parse.swap(SWAP_REAL), pressure={"level": 4, "name": "critical"}),
                             5, self.cfg, "kern.waketime 變了")
        self.assertEqual(sorted(got), ["load", "pressure", "sleep_wake", "swap"])
        self.assertNotIn("thermal", got)   # 門檻 null ＝只記錄

    def test_thermal_only_when_configured(self):
        cfg = {"thresholds": {**self.cfg["thresholds"], "thermal_speed_limit_below": 100}}
        self.assertIn("thermal", rules.breaches(self.smp(), 0, cfg))

    def test_load_needs_five_consecutive(self):
        streak = 0
        for _ in range(4):
            streak = rules.load_streak(streak, self.smp(load1=16.0), self.cfg)
        self.assertNotIn("load", rules.breaches(self.smp(load1=16.0), streak, self.cfg))
        streak = rules.load_streak(streak, self.smp(load1=16.0), self.cfg)
        self.assertIn("load", rules.breaches(self.smp(load1=16.0), streak, self.cfg))
        self.assertEqual(rules.load_streak(streak, self.smp(load1=14.9), self.cfg), 0)
        self.assertEqual(rules.load_streak(7, self.smp(load1=None), self.cfg), 0)

    def test_debounce_per_category(self):
        due, sent = rules.debounce({"swap": "x"}, {}, 1000.0, 1800)
        self.assertEqual(due, ["swap"])
        due, sent2 = rules.debounce({"swap": "x", "load": "y"}, sent, 1000.0 + 1799, 1800)
        self.assertEqual(due, ["load"])
        due, _ = rules.debounce({"swap": "x"}, sent2, 1000.0 + 1800, 1800)
        self.assertEqual(due, ["swap"])
        self.assertEqual(sent, {"swap": 1000.0})   # 不改傳入的

    def test_admission_gate(self):
        ok, why = rules.admission_gate({"swap": parse.swap(SWAP_REAL), "pressure": {"level": 1, "name": "normal"}}, self.cfg)
        self.assertFalse(ok)
        self.assertIn("swap 92.7% > 85%", why)
        ok, why = rules.admission_gate({"swap": parse.swap("total = 100M used = 10M"),
                                        "pressure": {"level": 4, "name": "critical"}}, self.cfg)
        self.assertFalse(ok)
        self.assertIn("critical", why)
        ok, why = rules.admission_gate({"swap": parse.swap("total = 100M used = 10M"),
                                        "pressure": {"level": 2, "name": "warn"}}, self.cfg)
        self.assertEqual((ok, why), (True, ""))
        ok, why = rules.admission_gate({"swap": None, "pressure": None}, self.cfg)
        self.assertTrue(ok)
        self.assertIn("swap 讀不到", why)


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(text)


class NotifyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hwmon-test-")
        self.jobs = os.path.join(self.tmp, "jobs")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def timeline(self, jid, rows):
        write(os.path.join(self.jobs, jid, "timeline.jsonl"), "".join(json.dumps(r) + "\n" for r in rows))

    def test_interrupted_workers(self):
        err = "API Error: Your computer went to sleep mid-response. The response above may be incomplete."
        self.timeline("aaaaaaaa", [{"at": "2026-10-05T02:00:00.000Z", "state": "running", "detail": "x"},
                                   {"at": "2026-10-05T02:35:50.000Z", "state": "blocked", "detail": err}])
        self.timeline("bbbbbbbb", [{"at": "2026-10-05T02:35:51.000Z", "state": "blocked", "detail": err},
                                   {"at": "2026-10-05T02:40:00.000Z", "state": "running", "detail": "continue"}])
        # 叫回訊息本身也含「went to sleep」——不是 API Error 開頭，不能算（真實 timeline 的形狀）
        self.timeline("cccccccc", [{"at": "2026-10-05T02:36:00.000Z", "state": "running",
                                    "detail": f"orchestrator：你上一輪因為電腦睡眠中斷（{err}）。請從中斷處繼續"}])
        self.timeline("dddddddd", [{"at": "2026-10-04T02:00:00.000Z", "state": "blocked", "detail": err}])   # 太舊
        self.timeline("23ba5310", [{"at": "2026-10-05T02:35:52.000Z", "state": "blocked", "detail": err}])
        since = 1791166882 - 300      # 2026-10-05T02:16:22Z
        rows = notify.interrupted(self.jobs, since, ["went to sleep"], {"23ba5310"})
        self.assertEqual([(r["id"], r["recovered"], r["orchestrator"]) for r in rows],
                         [("aaaaaaaa", False, False), ("bbbbbbbb", True, False), ("23ba5310", False, True)])

    def test_recipients_per_instance_current(self):
        write(os.path.join(self.tmp, "reg-work"), "# c\n8e45a158  # old\n23ba5310  # now\n")
        write(os.path.join(self.tmp, "reg-personal"), "725326cf  # personal\n")
        write(os.path.join(self.tmp, "instances.json"), json.dumps({"instances": [
            {"name": "work", "registry": os.path.join(self.tmp, "reg-work")},
            {"name": "personal", "registry": os.path.join(self.tmp, "reg-personal"),
             "root_cwd": self.tmp, "panel_port": 8790, "term_port": 8791,
             "decisions_path": os.path.join(self.tmp, "d.json"), "user_dir": os.path.join(self.tmp, "u")}]}))
        specs, err = notify.instance_specs({"instances_file": os.path.join(self.tmp, "instances.json"),
                                            "dispatch_dir": DISPATCH_DIR})
        self.assertIsNone(err)
        self.assertEqual(notify.recipients(specs), [("work", "23ba5310"), ("personal", "725326cf")])
        self.assertEqual(notify.all_orchestrators(specs), {"8e45a158", "23ba5310", "725326cf"})

    def test_broken_instances_file_still_reports(self):
        write(os.path.join(self.tmp, "instances.json"), "{not json")
        specs, err = notify.instance_specs({"instances_file": os.path.join(self.tmp, "instances.json"),
                                            "dispatch_dir": DISPATCH_DIR})
        self.assertEqual([s["name"] for s in specs], ["work"])
        self.assertIn("InstanceConfigError", err)

    def test_deliver_creates_inbox(self):
        sent = notify.deliver(self.jobs, [("personal", "725326cf"), ("x", "bad")], "body\n", "swap", now=0)
        self.assertTrue(sent[0][1].endswith("/725326cf/inbox/hwmon-19700101T000000Z-swap.md"))
        with open(sent[0][1], encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "body\n")
        self.assertTrue(sent[1][1].startswith("error"))
        self.assertEqual(os.listdir(os.path.join(self.jobs, "725326cf", "inbox")), ["hwmon-19700101T000000Z-swap.md"])

    def test_deliver_to_desktop_orchestrator_uses_chill_inbox(self):
        chill = os.path.join(self.tmp, "chill")
        os.makedirs(os.path.join(chill, "0d0d0d0d"))
        with mock.patch.dict(os.environ, {"CHILL_INBOX_DIR": chill}):
            sent = notify.deliver(self.jobs, [("desktop", "0d0d0d0d")], "body\n", "swap", now=0)
        self.assertEqual(sent[0][1], os.path.join(chill, "0d0d0d0d", "hwmon-19700101T000000Z-swap.md"))
        self.assertFalse(os.path.exists(os.path.join(self.jobs, "0d0d0d0d")))


class TickTest(unittest.TestCase):
    OLD = {"kern.sleeptime": "{ sec = 1791160000, usec = 0 }", "kern.waketime": "{ sec = 1791160500, usec = 0 }"}

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hwmon-tick-")
        self.cfg = base_cfg(self.tmp)
        self.sent = []
        # pmset fixture 的時間是 +0800；游標起點用本地時間產生，所以把時區固定住
        self.old_tz = os.environ.get("TZ")
        os.environ["TZ"] = "Asia/Taipei"
        time.tzset()

    def tearDown(self):
        shutil.rmtree(self.tmp)
        if self.old_tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self.old_tz
        time.tzset()

    def deliver(self, cfg, due, smp, breach, sleep_start):
        self.sent.append((list(due), sleep_start))
        return [("23ba5310", "ok")], []

    def tick(self, state, runner, now):
        return hwmon.tick(self.cfg, state, runner, now=now, deliver=self.deliver)

    def test_first_tick_no_sleep_then_wake_then_debounce(self):
        runner = FakeRunner(**self.OLD)
        state = self.tick({}, runner, now=1791166000.0)
        self.assertEqual(self.sent, [(["swap"], None)])          # 真實 swap 92.7% 就越線
        self.assertNotIn(("pmset", "-g", "log"), runner.calls)   # 第一次只記基準

        later = FakeRunner()                                      # 真實 sleeptime 10:21:22／waketime 10:35:47
        state = self.tick(state, later, now=1791166060.0)
        self.assertEqual(self.sent[-1][0], ["sleep_wake"])        # swap 在去抖動窗內，不重送
        self.assertAlmostEqual(self.sent[-1][1], 1791166882.32, places=1)
        self.assertIn(("pmset", "-g", "log"), later.calls)
        self.assertEqual(state["pmset_cursor"], "2026-10-05 10:35:47 +0800")
        with open(os.path.join(self.tmp, "state", "events.jsonl"), encoding="utf-8") as handle:
            kinds = [json.loads(line).get("kind") for line in handle if '"pmset"' in line]
        self.assertEqual(kinds, ["DarkWake", "Sleep", "Wake"])   # 只取睡眠開始前 1 個 interval 之後的增量

        quiet = FakeRunner()
        self.tick(state, quiet, now=1791166120.0)
        self.assertEqual(len(self.sent), 2)
        self.assertNotIn(("pmset", "-g", "log"), quiet.calls)

    def test_gap_without_sysctl_change_counts_as_sleep(self):
        state = self.tick({}, FakeRunner(), now=1791170000.0)
        self.tick(state, FakeRunner(), now=1791170000.0 + 120)
        self.assertEqual(len(self.sent), 1)                       # 對照組：正常間隔不算
        self.tick(state, FakeRunner(), now=1791170000.0 + 600)
        self.assertEqual(self.sent[-1][0], ["sleep_wake"])

    def test_samples_written_and_rotated(self):
        cfg = {**self.cfg, "log_max_bytes": 1500, "log_keep": 2}
        state = {}
        for i in range(12):
            state = hwmon.tick(cfg, state, FakeRunner(), now=1791170000.0 + 60 * i, deliver=self.deliver)
        names = sorted(os.listdir(os.path.join(self.tmp, "state")))
        self.assertEqual([n for n in names if n.startswith("samples")],
                         ["samples.jsonl", "samples.jsonl.1", "samples.jsonl.2"])

    def test_real_notify_writes_each_instance_inbox(self):
        write(os.path.join(self.tmp, "reg-work"), "23ba5310  # work 現任\n")
        write(os.path.join(self.tmp, "instances.json"), json.dumps({"instances": [
            {"name": "work", "registry": os.path.join(self.tmp, "reg-work")}]}))
        err = "API Error: Your computer went to sleep mid-response."
        write(os.path.join(self.tmp, "jobs", "aaaaaaaa", "timeline.jsonl"),
              json.dumps({"at": "2026-10-05T02:35:50.000Z", "state": "blocked", "detail": err}) + "\n")
        state = hwmon.tick(self.cfg, {}, FakeRunner(**self.OLD), now=1791166000.0)
        hwmon.tick(self.cfg, state, FakeRunner(), now=1791166060.0)
        box = os.path.join(self.tmp, "jobs", "23ba5310", "inbox")
        names = sorted(os.listdir(box))
        self.assertEqual(sorted(n.split("Z-", 1)[1] for n in names), ["sleep_wake.md", "swap.md"])
        wake = next(n for n in names if n.endswith("sleep_wake.md"))
        with open(os.path.join(box, wake), encoding="utf-8") as handle:
            body = handle.read()
        self.assertIn("`aaaaaaaa`", body)
        self.assertIn("仍停在錯誤", body)
        self.assertIn("不自動 wake", body)

    def test_state_roundtrip(self):
        hwmon.write_state(self.cfg, {"load_streak": 3})
        self.assertEqual(hwmon.read_state(self.cfg), {"load_streak": 3})


class CaffeinateTest(unittest.TestCase):
    ME = 4242

    def ps(self, args_by_pid):
        def runner(args, timeout=20):
            return args_by_pid.get(args[-1])
        return runner

    def test_hold_when_busy(self):
        spawned = []

        class Proc:
            pid = 999

        def spawn(args, **_kw):
            spawned.append(args)
            return Proc()

        fields, note = hwmon.manage_caffeinate({}, 2, self.ps({}), spawn=spawn, me=self.ME)
        self.assertEqual(fields, {"caffeinate_pid": 999})
        self.assertEqual(spawned, [["caffeinate", "-i", "-w", "4242"]])
        self.assertIn("2 支", note)

    def test_release_only_own(self):
        killed = []
        runner = self.ps({"999": "caffeinate -i -w 4242\n"})
        fields, _ = hwmon.manage_caffeinate({"caffeinate_pid": 999}, 0, runner,
                                            kill=lambda pid, sig: killed.append(pid), me=self.ME)
        self.assertEqual((fields, killed), ({"caffeinate_pid": None}, [999]))

    def test_pid_reused_is_not_killed(self):
        killed = []
        runner = self.ps({"999": "caffeinate -i -t 300\n"})   # 別人的 caffeinate 剛好拿到同一個 pid
        fields, _ = hwmon.manage_caffeinate({"caffeinate_pid": 999}, 0, runner,
                                            kill=lambda pid, sig: killed.append(pid), me=self.ME)
        self.assertEqual((fields, killed), ({"caffeinate_pid": None}, []))

    def test_unknown_worker_count_keeps_status_quo(self):
        runner = self.ps({"999": "caffeinate -i -w 4242\n"})
        fields, note = hwmon.manage_caffeinate({"caffeinate_pid": 999}, None, runner,
                                               kill=lambda *_: self.fail("不該殺"), me=self.ME)
        self.assertEqual((fields, note), ({"caffeinate_pid": 999}, None))

    def test_count_busy_workers(self):
        rows = json.dumps([{"id": "aaaaaaaa", "kind": "background", "state": "working"},
                           {"id": "23ba5310", "kind": "background", "state": "working"}])
        self.assertEqual(hwmon.count_busy_workers(lambda *a, **k: rows, {"23ba5310"}), 1)
        self.assertIsNone(hwmon.count_busy_workers(lambda *a, **k: None, set()))
        self.assertIsNone(hwmon.count_busy_workers(lambda *a, **k: "not json", set()))


if __name__ == "__main__":
    unittest.main()
