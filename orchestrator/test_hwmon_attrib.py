"""hwmon 警示依實例投遞（hwmon_attrib.py；Leon 決策 da7ca40679b7）。全部用假資料與暫存目錄，不跑真的 ps。"""
import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import hwmon  # noqa: E402
import hwmon_attrib as attrib  # noqa: E402
from test_hwmon import DISPATCH_DIR, FakeRunner  # noqa: E402

START = "Wed Oct 14 08:00:00 2026"
PS = "\n".join([
    f"  100     1   0.5  20000 {START} /usr/local/bin/claude",          # work 的 session root
    f"  200     1   0.3  20000 {START} /usr/local/bin/claude",          # personal 的 session root
    f"  201   200 180.0 900000 {START} /usr/local/go/bin/go",           # personal 底下的 go test
    f"  202   201  60.0 100000 {START} /tmp/x.test",                    # 孫行程也算 personal
    f"  101   100  20.0  50000 {START} /usr/bin/python3",
    f"  300     1  15.0  10000 {START} /System/WindowServer",           # 不是 session 的
    "garbage line that ps would never print"])


def sessions_dir(tmp, rows):
    d = os.path.join(tmp, "sessions")
    os.makedirs(d, exist_ok=True)
    for pid, sid, start in rows:
        with open(os.path.join(d, f"{pid}.json"), "w") as handle:
            json.dump({"pid": pid, "sessionId": sid + "-0000-4000-8000-000000000000", "procStart": start}, handle)
    return d


class PureTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hwattr-")
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_parse_ps(self):
        rows = attrib.parse_ps(PS)
        self.assertEqual(len(rows), 6)
        self.assertEqual((rows[201]["ppid"], rows[201]["cpu"], rows[201]["comm"]), (200, 180.0, "go"))

    def test_attribute_walks_tree_and_rejects_pid_reuse(self):
        d = sessions_dir(self.tmp, [(100, "aaaa1111", START), (200, "bbbb2222", START)])
        got = attrib.attribute(attrib.parse_ps(PS), attrib.load_sessions(d))
        self.assertEqual(got["by_session"][0][:2], ("bbbb2222", 240.3))       # 子＋孫都算
        self.assertEqual(got["by_session"][1][:2], ("aaaa1111", 20.5))
        self.assertEqual(got["total_cpu"], 275.8)
        reused = sessions_dir(os.path.join(self.tmp, "r"), [(200, "bbbb2222", "Mon Oct 13 01:00:00 2026")])
        got = attrib.attribute(attrib.parse_ps(PS), attrib.load_sessions(reused))
        self.assertEqual(got["by_session"], [])                               # procStart 對不上＝PID 重用，不算

    def test_load_sessions_missing_dir_is_none(self):
        self.assertIsNone(attrib.load_sessions(os.path.join(self.tmp, "nope")))

    def test_route_rules(self):
        names = ["work", "personal"]
        found = {"by_session": [("bbbb2222", 240.3, 0, "go"), ("aaaa1111", 20.5, 0, "python3")],
                 "total_cpu": 275.8, "session_cpu": 260.8}
        resolve = {"aaaa1111": "work", "bbbb2222": "personal"}.get
        plan = attrib.route(["load", "pressure"], found, resolve, names)
        self.assertIn((names, ["pressure"], "機器層：送所有實例"), plan)          # 機器層：全部
        load = {tuple(p[0]): p[2] for p in plan if p[1] == ["load"]}
        self.assertEqual(set(load), {("personal",), ("work",)})               # 各自收到自己 session 的那份
        self.assertIn("bbbb2222", load[("personal",)])
        only_hot = attrib.route(["load"], found, resolve, names, min_cpu=50)
        self.assertEqual([p[0] for p in only_hot], [["personal"]])            # 低於 min_cpu 的不算進來

    def test_route_unattributed_goes_to_all_marked(self):
        names = ["work", "personal"]
        low = {"by_session": [("bbbb2222", 30.0, 0, "go")], "total_cpu": 400.0, "session_cpu": 30.0}
        for found, resolve in ((None, lambda s: None), (low, lambda s: "personal"),
                               ({"by_session": [("cccc3333", 300.0, 0, "x")], "total_cpu": 310.0, "session_cpu": 300.0},
                                lambda s: None)):
            plan = attrib.route(["load"], found, resolve, names)
            self.assertEqual(plan[0][0], names)
            self.assertTrue(plan[0][2].startswith("未歸屬"), plan)


class ResolverTest(unittest.TestCase):
    def test_old_instances_module_degrades_to_unattributed(self):
        """live 還是舊版 instances.py（沒有 instance_of_strict）→ 不能炸，一律歸不到（＝送全部、標未歸屬）。"""
        import types
        import hwmon_notify as notify
        old = types.ModuleType("instances")
        with mock.patch.dict(sys.modules, {"instances": old}):
            self.assertIsNone(notify.resolver([])("bbbb2222"))


class NotifyTest(unittest.TestCase):
    """端到端（假 ps）：personal 的 session 把 load 撐高 → 只有 personal 的 orchestrator 收到 load；pressure 兩邊都收到。"""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="hwattr-n-")
        self.addCleanup(shutil.rmtree, self.tmp)
        t = self.tmp
        for name, orch in (("work", "11110000"), ("personal", "22220000")):
            with open(os.path.join(t, f"reg-{name}"), "w") as handle:
                handle.write(orch + "\n")
        with open(os.path.join(t, "instances.json"), "w") as handle:
            json.dump({"instances": [
                {"name": "work", "registry": os.path.join(t, "reg-work")},
                {"name": "personal", "registry": os.path.join(t, "reg-personal"), "panel_port": 18790,
                 "term_port": 18791, "root_cwd": t}]}, handle)
        jobs = os.path.join(t, "jobs")
        for jid, name in (("aaaa1111", "work"), ("bbbb2222", "personal")):
            os.makedirs(os.path.join(jobs, jid))
            with open(os.path.join(jobs, jid, "orch-instance"), "w") as handle:
                handle.write(name + "\n")
        self.cfg = {"notify": {"instances_file": os.path.join(t, "instances.json"), "jobs_dir": jobs,
                               "dispatch_dir": DISPATCH_DIR, "sessions_dir": sessions_dir(t, [(100, "aaaa1111", START),
                                                                                              (200, "bbbb2222", START)])}}
        patcher = mock.patch.dict(os.environ, {"ORCH_JOBS_DIR": jobs})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.smp = hwmon.sample(FakeRunner(), now=1791170000.0)

    def inbox(self, orch):
        box = os.path.join(self.tmp, "jobs", orch, "inbox")
        out = {}
        for name in sorted(os.listdir(box)) if os.path.isdir(box) else []:
            with open(os.path.join(box, name), encoding="utf-8") as handle:
                out[name.split("Z-", 1)[1]] = handle.read()
        return out

    def notify(self, categories, ps_text):
        def attribution(cfg):
            return attrib.snapshot(lambda args: ps_text, cfg["notify"]["sessions_dir"])
        return hwmon._notify(self.cfg, categories, self.smp, {c: c for c in categories}, None, attribution=attribution)

    def test_load_goes_only_to_owning_instance(self):
        ps = PS.replace("  101   100  20.0", "  101   100   1.0")                 # work 的 session 幾乎沒在跑
        self.notify(["load", "pressure"], ps)
        work, personal = self.inbox("11110000"), self.inbox("22220000")
        self.assertEqual(set(work), {"pressure.md"})                            # work 只收到機器層的
        self.assertEqual(set(personal), {"pressure.md", "load.md"})
        self.assertIn("歸因：bbbb2222", personal["load.md"])
        self.assertIn("機器層", work["pressure.md"])

    def test_unattributed_load_goes_to_all_marked(self):
        quiet = "\n".join([f"  100     1   0.5  20000 {START} claude", f"  300     1 350.0  10000 {START} WindowServer"])
        self.notify(["load"], quiet)
        for orch in ("11110000", "22220000"):
            self.assertIn("未歸屬", self.inbox(orch)["load.md"])

    def test_ps_unreadable_is_unattributed_not_dropped(self):
        self.notify(["load"], "")
        for orch in ("11110000", "22220000"):
            self.assertIn("未歸屬", self.inbox(orch)["load.md"])


if __name__ == "__main__":
    unittest.main()
