#!/usr/bin/env python3
"""delivery.py（§5.7）：預設值、誰能打斷、inbox 檔名、orch_mail put --deliver。全部在暫存目錄。"""
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import delivery as dl  # noqa: E402
import orch_mail as om  # noqa: E402

ORCH, WORKER, OTHER = "0c0c0c0c", "aaaa1111", "bbbb2222"


class PolicyTest(unittest.TestCase):
    def test_defaults_by_kind(self):
        self.assertEqual(dl.default_for("decision", "leon"), "interrupt")
        self.assertEqual(dl.default_for("review", "leon"), "interrupt")
        self.assertEqual(dl.default_for("fyi", "leon"), "inbox")
        self.assertEqual(dl.default_for("report", WORKER), "inbox")
        self.assertEqual(dl.default_for("fyi", "hwmon"), "inbox")
        self.assertEqual(dl.default_for("fyi", "hwmon", critical=True), "interrupt")

    def test_who_may_interrupt(self):
        orch = {ORCH}
        self.assertEqual(dl.allowed("interrupt", "leon", WORKER, orch), ("interrupt", ""))
        self.assertEqual(dl.allowed("interrupt", ORCH, WORKER, orch), ("interrupt", ""))
        self.assertEqual(dl.allowed("interrupt", WORKER, ORCH, orch), ("interrupt", ""))      # 給自己的 orchestrator
        mode, why = dl.allowed("interrupt", WORKER, OTHER, orch)                              # worker 打斷 worker
        self.assertEqual(mode, "inbox")
        self.assertIn("orchestrator", why)
        self.assertEqual(dl.allowed("interrupt", "hwmon", ORCH, orch)[0], "inbox")
        self.assertEqual(dl.allowed("interrupt", "hwmon", ORCH, orch, critical=True)[0], "interrupt")
        self.assertEqual(dl.allowed("inbox", "leon", WORKER, orch), ("inbox", ""))
        with self.assertRaises(ValueError):
            dl.allowed("shout", "leon", WORKER, orch)

    def test_names(self):
        self.assertTrue(dl.is_interrupt("20261015T000000Z-dec-0123456789ab-int-panel.md"))
        self.assertTrue(dl.is_interrupt("20261015T000000Z-mail-review-int-3-panel.md"))
        self.assertFalse(dl.is_interrupt("20261015T000000Z-mail-review-panel.md"))
        self.assertFalse(dl.is_interrupt("20261015T000000Z-print-panel.md"))                # 「-int」只認結尾的標記
        self.assertFalse(dl.is_interrupt("20261015T000000Z-dec-0123456789ab-wd-panel.md"))


class WriteInboxTest(unittest.TestCase):
    def setUp(self):
        self.jobs = tempfile.mkdtemp(prefix="dl-jobs-")
        os.makedirs(os.path.join(self.jobs, WORKER))

    def test_writes_new_files_never_overwrites(self):
        first = dl.write_inbox(self.jobs, WORKER, "一", "mail-fyi", "mail", "interrupt", now=0)
        second = dl.write_inbox(self.jobs, WORKER, "二", "mail-fyi", "mail", "interrupt", now=0)
        self.assertEqual((first, second), ("19700101T000000Z-mail-fyi-int-mail.md", "19700101T000000Z-mail-fyi-int-2-mail.md"))
        self.assertTrue(all(dl.is_interrupt(n) for n in (first, second)))
        with open(os.path.join(self.jobs, WORKER, "inbox", first), encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "一\n")

    def test_rejects_bad_input(self):
        with self.assertRaises(FileNotFoundError):
            dl.write_inbox(self.jobs, OTHER, "x", "t", "mail")
        for sid, tag, src in (("../etc/x", "t", "mail"), (WORKER, "../t", "mail"), (WORKER, "t", "Mail/x")):
            with self.assertRaises(ValueError):
                dl.write_inbox(self.jobs, sid, "x", tag, src)


class ChillInboxTest(unittest.TestCase):
    """桌面 app 的 orchestrator：沒有 jobs 目錄，register 建了 chill-inbox/<id>/ → 信寫進那裡，不在 jobs 底下建目錄。"""
    def setUp(self):
        self.t = tempfile.mkdtemp(prefix="dl-chill-")
        self.jobs, self.chill = os.path.join(self.t, "jobs"), os.path.join(self.t, "chill")
        os.makedirs(os.path.join(self.chill, OTHER))
        patcher = mock.patch.dict(os.environ, {"CHILL_INBOX_DIR": self.chill})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_writes_into_chill_inbox(self):
        name = dl.write_inbox(self.jobs, OTHER, "完成", "report", "worker", now=0)
        self.assertTrue(os.path.isfile(os.path.join(self.chill, OTHER, name)))
        self.assertFalse(os.path.exists(os.path.join(self.jobs, OTHER)))

    def test_jobs_dir_wins_over_chill_inbox(self):
        os.makedirs(os.path.join(self.jobs, OTHER))
        self.assertEqual(dl.inbox_dir(self.jobs, OTHER), os.path.join(self.jobs, OTHER, "inbox"))

    def test_non_default_jobs_dir_uses_sibling_chill_inbox(self):
        """jobs 指到暫存目錄（測試）→ chill-inbox 跟著放在它旁邊，不碰 live 的 ~/.claude/chill-inbox。

        2026-10-24：面板測試經 wake_queue.request 解析出 live 的桌面 orchestrator，
        六則 `[wake pending]` 寫進了它真的信箱。"""
        sibling = os.path.join(self.t, "chill-inbox")
        os.makedirs(os.path.join(sibling, WORKER))
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CHILL_INBOX_DIR", None)
            self.assertEqual(dl.chill_inbox_root(self.jobs), sibling)
            self.assertEqual(dl.inbox_dir(self.jobs, WORKER), os.path.join(sibling, WORKER))
            self.assertEqual(dl.chill_inbox_root(), os.path.expanduser("~/.claude/chill-inbox"))
            self.assertEqual(dl.chill_inbox_root(dl.jobs_dir()), os.path.expanduser("~/.claude/chill-inbox"))

    def test_neither_is_not_found(self):
        self.assertIsNone(dl.inbox_dir(self.jobs, WORKER))
        with self.assertRaises(FileNotFoundError):
            dl.write_inbox(self.jobs, WORKER, "x", "t", "mail")


class PutDeliverTest(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp(prefix="dl-put-")
        os.makedirs(os.path.join(self.t, "jobs", OTHER))
        reg = os.path.join(self.t, "reg")
        with open(reg, "w") as handle:
            handle.write(ORCH + "\n")
        with open(os.path.join(self.t, "inst.json"), "w") as handle:
            json.dump({"instances": [{"name": "personal", "registry": os.path.join(self.t, "reg-p"), "root_cwd": self.t,
                                      "panel_port": 18790, "term_port": 18791}]}, handle)
        env = {"ORCH_MAIL_DIR": os.path.join(self.t, "store"), "ORCH_JOBS_DIR": os.path.join(self.t, "jobs"),
               "ORCH_INSTANCES_FILE": os.path.join(self.t, "inst.json"), "ORCH_REGISTRY": reg}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        body = os.path.join(self.t, "body.md")
        with open(body, "w", encoding="utf-8") as handle:
            handle.write("# 報告\n\n內容\n")
        self.body = body

    def run_put(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(om, "_orch_ids", return_value={ORCH}), redirect_stdout(out), redirect_stderr(err):
            rc = om.main(["put", "--kind", "fyi", "--to", OTHER, "--summary", "s", "--file", self.body,
                          "--deliver", OTHER, *extra])
        return rc, err.getvalue(), os.listdir(os.path.join(self.t, "jobs", OTHER, "inbox"))

    def test_worker_interrupt_downgraded(self):
        rc, err, names = self.run_put("--from", WORKER, "--interrupt")
        self.assertEqual(rc, 0)
        self.assertIn("降成 inbox", err)
        self.assertEqual([dl.is_interrupt(n) for n in names], [False])

    def test_orchestrator_interrupt_kept(self):
        _rc, _err, names = self.run_put("--from", ORCH, "--interrupt")
        self.assertEqual([dl.is_interrupt(n) for n in names], [True])
        with open(os.path.join(self.t, "jobs", OTHER, "inbox", names[0]), encoding="utf-8") as handle:
            self.assertRegex(handle.read(), r"^\[mail [0-9a-f]{16}\] fyi from 0c0c0c0c")

    def test_default_is_kind_default(self):
        _rc, _err, names = self.run_put("--from", ORCH)
        self.assertEqual([dl.is_interrupt(n) for n in names], [False])                 # fyi 預設 inbox


if __name__ == "__main__":
    unittest.main()
