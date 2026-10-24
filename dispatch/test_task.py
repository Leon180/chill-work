#!/usr/bin/env python3
"""task.py（第 1a 期寫入閘門）離線測試：匯流、spool、dispatch-verify 全部在暫存目錄。

對應 DESIGN-worker-task-model §14 第 1a 期驗收：(2) rebuild 位元組一致 (3) 漏列＝U、擴大 amend 沒決策被拒
(4) 匯流不可寫 → create 拒絕、attempt／verified 進 spool、恢復後重放不重複；以及可疑事件偵測與 shadow 比對。

    python3 test_task.py
"""
import json
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import task as tk  # noqa: E402

INTENT = {"slug": "x", "name": "測試任務", "why": "w", "ticket": "86abc", "expect": ["~/REPORT-x.md"],
          "after": [], "require": ["pr_state", "checks_green"]}


def doc(*rows, missing=()):
    return {"results": [dict(r) for r in rows], "missing": list(missing)}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = os.path.join(self.tmp.name, "bus.sqlite3")
        patcher = mock.patch.dict(os.environ, {"TASK_SPOOL": os.path.join(self.tmp.name, "spool.jsonl")})
        patcher.start()
        self.addCleanup(patcher.stop)

    def make(self):
        task = tk.create(dict(INTENT), path=self.db, now=1_790_000_000)
        tk.attempt(task, "abcd1234", "/wt/x", path=self.db, now=1_790_000_100)
        return task

    def verify(self, task, d, prs=()):
        with mock.patch.object(tk, "task_of_job", return_value=task):
            return tk.verified("abcd1234", d, prs, path=self.db, now=1_790_000_200)


class ContractTest(Base):
    def test_contract_from_intent(self):
        c = tk.contract_from_intent("t-20261014-abcdef", INTENT)
        self.assertEqual([d["id"] for d in c["dod"]], ["kind:pr_state", "kind:checks_green", "file:~/REPORT-x.md"])
        with self.assertRaises(tk.TaskError):
            tk.contract_from_intent("t-20261014-abcdef", {"expect": [], "require": []})

    def test_create_attempt_show(self):
        task = self.make()
        got = tk.show(task, self.db)
        self.assertEqual((got["state"], got["session"], got["attempt"], got["contract_version"]),
                         ("running", "abcd1234", 1, 1))
        self.assertEqual([e["kind"] for e in got["events"]], ["task.created", "task.attempt"])
        self.assertEqual([e["v"] for e in got["events"]], [1, 2])


class DedupTest(Base):
    """PLAN-P1 PR-2：同一件事（同實例、slug／標題、DoD）還沒結束 → 重用；否則另建。"""

    def intent(self, instance="work", **extra):
        return {**INTENT, "owner": {"instance": instance, "orchestrator": "33301f36", "parent": None}, **extra}

    def test_same_open_work_reuses_the_task(self):
        first = tk.create(self.intent(), path=self.db, dedup=True)
        self.assertEqual(tk.create(self.intent(), path=self.db, dedup=True), first)
        tk.attempt(first, "abcd1234", path=self.db)                        # 跑起來了也一樣：再派一次＝下一個 attempt
        self.assertEqual(tk.create(self.intent(), path=self.db, dedup=True), first)
        self.assertEqual(len(tk.show(path=self.db)), 1)

    def test_different_work_instance_or_closed_task_gets_a_new_one(self):
        first = tk.create(self.intent(), path=self.db, dedup=True)
        self.assertNotEqual(tk.create(self.intent(instance="personal"), path=self.db, dedup=True), first)
        self.assertNotEqual(tk.create(self.intent(expect=["~/OTHER.md"]), path=self.db, dedup=True), first)
        tk.close(first, "abandoned", path=self.db)
        self.assertNotEqual(tk.create(self.intent(), path=self.db, dedup=True), first)

    def test_without_flag_behaves_as_before(self):
        self.assertNotEqual(tk.create(self.intent(), path=self.db), tk.create(self.intent(), path=self.db))

    def test_cleanup_keeps_newest_per_work_and_only_adds_events(self):
        olds = [tk.create(self.intent(), path=self.db, now=1_790_000_000 + i) for i in range(3)]
        other = tk.create(self.intent(expect=["~/OTHER.md"]), path=self.db, now=1_790_000_010)
        ran = tk.create(self.intent(name="跑過的"), path=self.db, now=1_790_000_020)
        tk.attempt(ran, "abcd1234", path=self.db)
        self.assertIn("會寫", tk.cleanup(path=self.db))
        self.assertEqual({r["end_state"] for r in tk.show(path=self.db)}, {""})       # dry-run 什麼都沒寫
        self.assertIn("abandoned：2 個", tk.cleanup(apply=True, path=self.db))
        ends = {r["id"]: r["end_state"] for r in tk.show(path=self.db)}
        self.assertEqual((ends[olds[0]], ends[olds[1]], ends[olds[2]], ends[other], ends[ran]),
                         ("abandoned", "abandoned", "", "", ""))
        self.assertIn("abandoned：0 個", tk.cleanup(apply=True, path=self.db))       # 冪等


class SpoolTest(Base):
    def test_spool_follows_the_bus_it_replays_into(self):
        with mock.patch.dict(os.environ, {"TASK_SPOOL": ""}):
            self.assertEqual(tk.spool_path(self.db), self.db + ".spool.jsonl")

    def test_bad_spool_line_is_quarantined_not_fatal(self):
        spool = os.environ["TASK_SPOOL"]
        with open(spool, "w") as handle:
            handle.write("{not json\n")
        task = tk.create(dict(INTENT), path=self.db)                 # 以前：replay 丟例外 → create 拒派
        self.assertTrue(tk.show(task, self.db))
        with open(spool + ".bad") as handle:
            self.assertIn("{not json", handle.read())


class VerifiedTest(Base):
    def test_all_true_closes_done(self):
        task = self.make()
        res = self.verify(task, doc({"kind": "pr_state", "ok": True}, {"kind": "checks_green", "ok": True},
                                    {"kind": "file_exists", "path": "~/REPORT-x.md", "ok": True}))
        self.assertTrue(res["all_true"])
        got = tk.show(task, self.db)
        self.assertEqual((got["state"], got["end_state"]), ("done", "done"))
        self.assertEqual({c["s"] for c in got["conditions"].values()}, {"T"})

    def test_missing_required_is_unknown_not_done(self):
        """驗收 3：claims 少一個必備 kind → 該條件 U、state ≠ done。"""
        task = self.make()
        self.verify(task, doc({"kind": "pr_state", "ok": True}, {"kind": "file_exists", "path": "/x/REPORT-x.md", "ok": True}))
        got = tk.show(task, self.db)
        self.assertEqual(got["conditions"]["kind:checks_green"]["s"], "U")
        self.assertEqual(got["conditions"]["file:~/REPORT-x.md"]["s"], "T")       # basename 對得上
        self.assertNotEqual(got["state"], "done")
        self.assertEqual(got["end_state"], "")

    def test_false_and_ci_pending(self):
        task = self.make()
        self.verify(task, doc({"kind": "pr_state", "ok": False, "detail": "state=CLOSED"},
                              {"kind": "checks_green", "ok": False, "pr": 12}), prs=["12"])
        c = tk.show(task, self.db)["conditions"]
        self.assertEqual((c["kind:pr_state"]["s"], c["kind:checks_green"]["s"]), ("F", "U"))
        self.assertIn("CLOSED", c["kind:pr_state"]["why"])

    def test_no_task_in_intent_writes_nothing(self):
        """旗標關著派的（intent 沒有 task）：auto_verify 呼叫也零寫入。"""
        with mock.patch.object(tk, "task_of_job", return_value=""):
            self.assertIsNone(tk.verified("abcd1234", doc(), path=self.db))
        self.assertFalse(os.path.exists(self.db))

    def test_stale_version_counts_as_unknown(self):
        task = self.make()
        with mock.patch.object(tk, "task_of_job", return_value=task):
            tk.amend(task, remove=["kind:checks_green"], reason="縮小", path=self.db)
            # 舊版本的驗證事件（模擬 amend 前產生、晚到）：觀測版本 1 < 契約版本 2
            ev = tk._event(task, "task.verified", {"contract_version": 1, "jid": "abcd1234",
                                                   "conditions": {"kind:pr_state": {"s": "T"}}}, "auto_verify.hook")
            seq, _ = tk._write(ev, self.db)
            tk.apply_event(seq, self.db)
        self.assertEqual(tk.show(task, self.db)["state"], "verifying")


class AmendTest(Base):
    def test_narrowing_bumps_version(self):
        task = self.make()
        new = tk.amend(task, remove=["kind:checks_green"], scope_out=["不改 CI"], reason="縮小", path=self.db)
        self.assertEqual(new["contract_version"], 2)
        self.assertEqual(tk.show(task, self.db)["contract_version"], 2)

    def test_widening_without_decision_rejected_and_logged(self):
        """驗收 3：不帶決策 id 的擴大 amend 被拒，並寫 task.rejected。"""
        task = self.make()
        with self.assertRaises(tk.TaskError):
            tk.amend(task, add=["no_unpushed"], reason="想多驗一項", path=self.db)
        got = tk.show(task, self.db)
        self.assertEqual(got["contract_version"], 1)
        self.assertEqual(got["events"][-1]["kind"], "task.rejected")
        new = tk.amend(task, add=["no_unpushed"], decision="0123456789ab", reason="Leon 同意", path=self.db)
        self.assertIn("kind:no_unpushed", [d["id"] for d in new["dod"]])          # 負對照：有決策就過

    def test_terminal_cannot_be_amended_or_left(self):
        task = self.make()
        tk.close(task, "abandoned", path=self.db)
        with self.assertRaises(tk.TaskError):
            tk.amend(task, remove=["kind:pr_state"], reason="x", path=self.db)
        tk.attempt(task, "ffff0000", path=self.db)                               # 終態後的事件不改投影
        self.assertEqual(tk.show(task, self.db)["state"], "abandoned")


class RebuildTest(Base):
    def test_rebuild_is_byte_identical(self):
        """驗收 2：刪掉投影、rebuild → 位元組一致。"""
        a = self.make()
        b = self.make()
        self.verify(a, doc({"kind": "pr_state", "ok": True}))
        tk.amend(b, remove=["kind:pr_state"], reason="x", path=self.db)
        tk.close(b, "split", children=["t-20261014-000001"], path=self.db)
        before = tk.dump(self.db)
        n = tk.rebuild(self.db)
        self.assertGreater(n, 0)
        self.assertEqual(tk.dump(self.db), before)


class DurabilityTest(Base):
    def broken(self):
        bad = os.path.join(self.tmp.name, "ro")
        os.makedirs(bad)
        os.chmod(bad, stat.S_IRUSR | stat.S_IXUSR)
        self.addCleanup(lambda: os.chmod(bad, stat.S_IRWXU))
        return os.path.join(bad, "bus.sqlite3")

    def test_create_fails_closed(self):
        """驗收 4：匯流不可寫 → create 拒絕（dispatch.sh 據此拒派）。"""
        with self.assertRaises(tk.TaskError):
            tk.create(dict(INTENT), path=self.broken())
        self.assertFalse(os.path.exists(os.environ["TASK_SPOOL"]))               # create 不 spool

    def test_after_dispatch_writes_spool_then_replay_no_duplicates(self):
        task = self.make()
        self.assertEqual(tk.attempt(task, "bbbb2222", path=self.broken())[1], "spooled")
        with open(os.environ["TASK_SPOOL"], encoding="utf-8") as handle:
            line = handle.read()
        self.assertEqual(tk.replay(self.db), 1)
        with open(os.environ["TASK_SPOOL"], "w", encoding="utf-8") as handle:   # 模擬「寫成功但清 spool 前當掉」
            handle.write(line)
        self.assertEqual(tk.replay(self.db), 1)
        kinds = [e["kind"] for e in tk.show(task, self.db)["events"]]
        self.assertEqual(kinds, ["task.created", "task.attempt", "task.attempt"])  # 只多一筆，沒有重複
        self.assertEqual(tk.show(task, self.db)["session"], "bbbb2222")


class CheckTest(Base):
    def test_forged_verified_and_shadow_diff(self):
        task = self.make()
        res = self.verify(task, doc({"kind": "pr_state", "ok": True}))
        vdir = os.path.join(self.tmp.name, "verify")
        os.makedirs(vdir)
        rec = {"status": "fail", "task_event": {"dedup_key": res["dedup_key"], "hash": res["hash"]}}
        with open(os.path.join(vdir, "abcd1234.json"), "w", encoding="utf-8") as handle:
            json.dump(rec, handle)
        out = tk.check(self.db, vdir)
        self.assertEqual(out["suspicious"], [])
        self.assertEqual(out["diff"], [])
        self.assertEqual(len(out["explained"]), 1)                                # U vs fail＝漏列，已解釋
        # 偽造：直接寫一筆非驗證器 writer 的 task.verified
        ev = tk._event(task, "task.verified", {"contract_version": 1, "jid": "abcd1234",
                                               "conditions": {"kind:pr_state": {"s": "T"}}}, "worker")
        tk._write(ev, self.db)
        rec["task_event"]["hash"] = "0000"
        with open(os.path.join(vdir, "abcd1234.json"), "w", encoding="utf-8") as handle:
            json.dump(rec, handle)
        out = tk.check(self.db, vdir)
        self.assertEqual(len(out["suspicious"]), 2)                               # writer 不對＋雜湊對不上

    def test_unexplained_diff(self):
        task = self.make()
        self.verify(task, doc({"kind": "pr_state", "ok": False}, {"kind": "checks_green", "ok": True},
                              {"kind": "file_exists", "path": "~/REPORT-x.md", "ok": True}))
        vdir = os.path.join(self.tmp.name, "verify")
        os.makedirs(vdir)
        with open(os.path.join(vdir, "abcd1234.json"), "w", encoding="utf-8") as handle:
            json.dump({"status": "pass"}, handle)
        self.assertEqual(len(tk.check(self.db, vdir)["diff"]), 1)                # 投影 F vs pass：未解釋


class AutoVerifyHookTest(Base):
    """auto_verify._task_event：有 task → 寫 task.verified 並回 dedup_key／hash；沒有 → None；壞了 → 回 error、不丟例外。"""

    def test_writes_and_returns_key(self):
        import auto_verify
        task = self.make()
        with mock.patch.dict(os.environ, {"EVENT_BUS_DB": self.db}), \
                mock.patch.object(tk, "task_of_job", return_value=task):
            got = auto_verify._task_event("abcd1234", doc({"kind": "pr_state", "ok": True}), [{"pr": 3}])
        self.assertTrue(got["dedup_key"].startswith(f"task:{task}:task.verified:"))
        self.assertEqual(tk.show(task, self.db)["events"][-1]["writer"], "auto_verify.hook")

    def test_flag_off_and_failure_are_quiet(self):
        import auto_verify
        with mock.patch.object(tk, "task_of_job", return_value=""):
            self.assertIsNone(auto_verify._task_event("abcd1234", doc(), []))
        self.assertIsNone(auto_verify._task_event("abcd1234", None, []))
        with mock.patch.object(tk, "verified", side_effect=RuntimeError("boom")):
            self.assertIn("boom", auto_verify._task_event("abcd1234", doc(), [])["error"])


class CliTest(Base):
    def run_cli(self, *args):
        env = dict(os.environ, EVENT_BUS_DB=self.db)
        return subprocess.run([sys.executable, os.path.join(HERE, "task.py"), *args], capture_output=True, text=True,
                              env=env, timeout=30)

    def test_create_show_and_fail_closed_rc(self):
        got = self.run_cli("create", "--intent", json.dumps(INTENT))
        self.assertEqual(got.returncode, 0, got.stderr)
        task = got.stdout.strip()
        self.assertRegex(task, tk.TASK_RE)
        self.assertIn("created", self.run_cli("show", task).stdout)
        bad = self.run_cli("create", "--intent", json.dumps({"expect": []}))
        self.assertEqual(bad.returncode, 3)                                       # dispatch.sh 看 rc≠0 拒派
        self.assertEqual(self.run_cli("amend", task, "--add", "x", "--reason", "r").returncode, 2)


if __name__ == "__main__":
    unittest.main(verbosity=1)
