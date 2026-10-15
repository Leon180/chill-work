#!/usr/bin/env python3
"""「訊息還在等牠讀」與「看起來在工作、其實停了」的測試（panel_inbox.py）。

跑法：python3 -m unittest discover -s tests -p 'test_panel_inbox.py'

隔離：jobs／projects 一律是暫存目錄——**不准碰真的 ~/.claude/jobs/*/inbox**
（寫進去就等於真的對某支 session 說話）。單元測試直接傳 jobs_dir；HTTP 測試把
`panel_inbox.JOBS_DIR` patch 到暫存目錄，並在寫之前斷言它不是真的路徑。
每一組「不成立」都配一組「成立」的對照組。
"""
import json
import os
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="panel-inbox-test-",
                        dir=os.path.join(os.environ["CLAUDE_JOB_DIR"], "tmp")
                        if os.environ.get("CLAUDE_JOB_DIR") else None)
_REAL_JOBS = os.path.expanduser("~/.claude/jobs")
os.environ.setdefault("PANEL_ORCH_REGISTRY", os.path.join(_TMP, "dispatch-orchestrators"))
os.environ.setdefault("PANEL_NOTES_PATH", os.path.join(_TMP, "notes", "panel-notes.json"))
os.environ.setdefault("PANEL_TRACKING_DIR", os.path.join(_TMP, "tracking"))
os.environ.setdefault("PANEL_PROJECTS_DIR", os.path.join(_TMP, "projects"))
os.environ.setdefault("PANEL_JOBS_DIR", os.path.join(_TMP, "jobs"))
os.environ["PANEL_HEADLESS"] = "1"
if not os.environ.get("PANEL_PORT"):
    with socket.socket() as _s:
        _s.bind(("127.0.0.1", 0))
        os.environ["PANEL_PORT"] = str(_s.getsockname()[1])

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import panel          # noqa: E402
import panel_inbox    # noqa: E402
import panel_orch     # noqa: E402

SID = "abcd1234"
UUID = "abcd1234-3456-4789-8abc-def012345678"
SECRET_BODY = "SECRET-MESSAGE-BODY-不該出伺服器"


def mkdirs(*parts):
    path = os.path.join(*parts)
    os.makedirs(path, exist_ok=True)
    return path


def write(path, text="x", mtime=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


class Fixture(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="case-", dir=_TMP)
        self.jobs = mkdirs(self.root, "jobs")
        self.projects = mkdirs(self.root, "projects")
        self.now = 2_000_000_000.0
        self.box = os.path.join(self.jobs, SID, "inbox")
        panel_inbox.invalidate()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        panel_inbox.invalidate()


class PendingTest(Fixture):
    def test_counts_only_undelivered_top_level_md_and_txt(self):
        write(os.path.join(self.box, "20260915T145800Z-panel.md"), SECRET_BODY, self.now - 720)
        write(os.path.join(self.box, "20260915T150000Z-orchestrator.md"), "o", self.now - 600)
        write(os.path.join(self.box, "note.txt"), "t", self.now - 60)
        # 以下都**不算**：已遞送（.done/）、點開頭、hook 不收的副檔名
        write(os.path.join(self.box, ".done", "20260915T140000Z-20260915T135900Z-panel.md"), "old", self.now - 9999)
        write(os.path.join(self.box, ".done", "x.txt"), "old", self.now - 9999)
        write(os.path.join(self.box, ".tmp-writing.md"), "w", self.now - 9999)
        write(os.path.join(self.box, "state.json"), "{}", self.now - 9999)
        box = panel_inbox.pending(SID, self.now, self.jobs)
        self.assertEqual(box, {"known": True, "pending": 3,
                               "oldest_at": "2033-05-18T03:21:20+00:00", "oldest_age_s": 720,
                               "from_panel": 1, "from_orchestrator": 1})

    def test_delivered_moves_to_done_and_count_drops_to_zero(self):
        src = write(os.path.join(self.box, "a-panel.md"), "m", self.now - 30)
        self.assertEqual(panel_inbox.pending(SID, self.now, self.jobs)["pending"], 1)   # 對照組
        mkdirs(self.box, ".done")
        os.rename(src, os.path.join(self.box, ".done", "stamp-a-panel.md"))
        box = panel_inbox.pending(SID, self.now, self.jobs)
        self.assertEqual((box["known"], box["pending"], box["oldest_at"]), (True, 0, None))

    def test_missing_job_dir_is_unknown_not_zero(self):
        self.assertEqual(panel_inbox.pending("feedbeef", self.now, self.jobs), {"known": False})
        # 對照組：job 在、inbox 還沒建（從來沒人送過）＝已知的 0
        mkdirs(self.jobs, SID)
        self.assertEqual(panel_inbox.pending(SID, self.now, self.jobs)["known"], True)
        self.assertEqual(panel_inbox.pending(SID, self.now, self.jobs)["pending"], 0)

    def test_unreadable_inbox_is_unknown(self):
        write(self.box, "inbox 是個檔案，不是目錄")
        self.assertEqual(panel_inbox.pending(SID, self.now, self.jobs), {"known": False})

    def test_output_has_no_content_names_or_paths(self):
        write(os.path.join(self.box, "20260915T145800Z-panel.md"), SECRET_BODY, self.now - 700)
        job = write(os.path.join(self.jobs, SID, "state.json"),
                    json.dumps({"sessionId": UUID, "linkScanPath": os.path.join(self.projects, "k", UUID + ".jsonl")}))
        write(os.path.join(self.projects, "k", UUID + ".jsonl"), "{}\n", self.now - 900)
        with mock.patch.object(panel_inbox.time, "time", return_value=self.now):
            rows = panel_inbox.annotate([{"id": SID, "pose": "typing"}], self.jobs, self.projects)
        text = json.dumps(rows, ensure_ascii=False)
        for secret in (SECRET_BODY, "20260915T145800Z", self.root, self.jobs, UUID, "inbox/", job, ".jsonl"):
            self.assertNotIn(secret, text)
        self.assertEqual(set(rows[0]["inbox"]), {"known", "pending", "oldest_at", "oldest_age_s",
                                                 "from_panel", "from_orchestrator"})
        self.assertEqual(set(rows[0]["alive"]), {"transcript_known", "transcript_idle_s", "likely_stopped", "why"})


class JudgeTest(unittest.TestCase):
    BOX = {"known": True, "pending": 2}

    def test_all_three_conditions_true(self):
        self.assertIs(panel_inbox.judge(True, self.BOX, 601, 600)[0], True)

    def test_each_missing_condition_is_false(self):
        self.assertIs(panel_inbox.judge(False, self.BOX, 5000, 600)[0], False, "不在工作中")
        self.assertIs(panel_inbox.judge(True, self.BOX, 599, 600)[0], False, "transcript 最近在長")
        self.assertIs(panel_inbox.judge(True, {"known": True, "pending": 0}, 5000, 600)[0], False, "沒有訊息")

    def test_insufficient_data_is_null_not_a_guess(self):
        self.assertIsNone(panel_inbox.judge(True, self.BOX, None, 600)[0], "找不到 transcript")
        self.assertIsNone(panel_inbox.judge(True, {"known": False}, 5000, 600)[0], "讀不到 inbox")
        # 但已經被另一條否定的，就不是 null
        self.assertIs(panel_inbox.judge(False, {"known": False}, None, 600)[0], False)
        self.assertIs(panel_inbox.judge(True, {"known": False}, 10, 600)[0], False)

    def test_default_threshold_is_600_seconds(self):
        self.assertEqual(panel_inbox.STUCK_IDLE_S, float(os.environ.get("PANEL_STUCK_IDLE_S") or 600))


class TranscriptTest(Fixture):
    def job(self, link):
        write(os.path.join(self.jobs, SID, "state.json"), json.dumps({"sessionId": UUID, "linkScanPath": link}))

    def test_idle_seconds_from_link_scan_path(self):
        link = write(os.path.join(self.projects, "k", UUID + ".jsonl"), "{}\n", self.now - 900)
        self.job(link)
        self.assertEqual(panel_inbox.transcript_idle_s(SID, self.now, self.jobs, self.projects), 900)

    def test_moved_transcript_is_found_by_uuid_glob(self):
        write(os.path.join(self.projects, "new-key", UUID + ".jsonl"), "{}\n", self.now - 42)
        self.job(os.path.join(self.projects, "old-key", UUID + ".jsonl"))       # 搬家前的舊路徑
        self.assertEqual(panel_inbox.transcript_idle_s(SID, self.now, self.jobs, self.projects), 42)

    def test_subagent_writes_count_as_activity(self):
        link = write(os.path.join(self.projects, "k", UUID + ".jsonl"), "{}\n", self.now - 900)
        self.job(link)
        write(os.path.join(self.projects, "k", UUID, "subagents", "agent-1.jsonl"), "{}\n", self.now - 20)
        self.assertEqual(panel_inbox.transcript_idle_s(SID, self.now, self.jobs, self.projects), 20)

    def test_no_transcript_is_none(self):
        mkdirs(self.jobs, SID)
        self.assertIsNone(panel_inbox.transcript_idle_s(SID, self.now, self.jobs, self.projects))


class AnnotateTest(Fixture):
    def stage(self, idle, pending_n):
        link = write(os.path.join(self.projects, "k", UUID + ".jsonl"), "{}\n", self.now - idle)
        write(os.path.join(self.jobs, SID, "state.json"), json.dumps({"sessionId": UUID, "linkScanPath": link}))
        mkdirs(self.box)
        for i in range(pending_n):
            write(os.path.join(self.box, f"2026091{i}T000000Z-panel.md"), "m", self.now - 700)

    def annotate(self, pose="typing"):
        panel_inbox.invalidate()
        with mock.patch.object(panel_inbox.time, "time", return_value=self.now):
            return panel_inbox.annotate([{"id": SID, "pose": pose, "name": "n"}], self.jobs, self.projects)[0]

    def test_stuck_worker_is_likely_stopped_and_controls_are_not(self):
        self.stage(idle=900, pending_n=1)
        row = self.annotate()
        self.assertIs(row["alive"]["likely_stopped"], True)
        self.assertEqual(row["alive"]["transcript_idle_s"], 900)
        self.assertEqual(row["inbox"]["pending"], 1)
        self.assertIs(self.annotate(pose="hand")["alive"]["likely_stopped"], False)

    def test_recent_transcript_is_not_stopped(self):
        self.stage(idle=30, pending_n=1)
        self.assertIs(self.annotate()["alive"]["likely_stopped"], False)

    def test_no_pending_is_not_stopped(self):
        self.stage(idle=900, pending_n=0)
        self.assertIs(self.annotate()["alive"]["likely_stopped"], False)

    def test_input_rows_are_not_mutated(self):
        self.stage(idle=900, pending_n=1)
        rows = [{"id": SID, "pose": "typing"}]
        out = panel_inbox.annotate(rows, self.jobs, self.projects)
        self.assertEqual(rows, [{"id": SID, "pose": "typing"}])
        self.assertIn("inbox", out[0])


class CacheTest(Fixture):
    def test_concurrent_requests_share_one_sample(self):
        calls = []

        def slow(row, now, jobs_dir, projects_dir):
            calls.append(row["id"])
            time.sleep(0.2)
            return {"inbox": {"known": False}, "alive": {}}

        rows = [{"id": SID, "pose": "typing"}]
        with mock.patch.object(panel_inbox, "_one", side_effect=slow):
            threads = [threading.Thread(target=panel_inbox.annotate, args=(rows, self.jobs, self.projects))
                       for _ in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(calls, [SID], "8 個同時的請求只該取樣一次")

    def test_ttl_expiry_and_invalidate_resample(self):
        mkdirs(self.box)
        rows = [{"id": SID, "pose": "typing"}]
        self.assertEqual(panel_inbox.annotate(rows, self.jobs, self.projects)[0]["inbox"]["pending"], 0)
        write(os.path.join(self.box, "a-panel.md"))
        self.assertEqual(panel_inbox.annotate(rows, self.jobs, self.projects)[0]["inbox"]["pending"], 0,
                         "快取期間內不重讀")
        panel_inbox.invalidate()
        self.assertEqual(panel_inbox.annotate(rows, self.jobs, self.projects)[0]["inbox"]["pending"], 1)
        write(os.path.join(self.box, "b-panel.md"))
        with mock.patch.object(panel_inbox, "TTL_S", 0):
            self.assertEqual(panel_inbox.annotate(rows, self.jobs, self.projects)[0]["inbox"]["pending"], 2)


class HttpTest(unittest.TestCase):
    """真的起 panel.Handler：/api/tell 寫進暫存 jobs → /api/state 立刻看到 pending。"""

    @classmethod
    def setUpClass(cls):
        # Host 白名單綁 panel.PORT，所以用那個 port（同 test_panel_orch.HttpTest）
        cls.srv = panel.ThreadingHTTPServer(("127.0.0.1", panel.PORT), panel.Handler)
        cls.base = f"http://127.0.0.1:{panel.PORT}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        self.jobs = tempfile.mkdtemp(prefix="http-jobs-", dir=_TMP)
        self.assertNotEqual(os.path.realpath(self.jobs), os.path.realpath(_REAL_JOBS))
        mkdirs(self.jobs, SID)
        # 登記檔用 panel_orch 實際讀的那一份（別的測試檔可能先 import 了 panel），並在收尾還原。
        # 放在 jobs **外面**：primary() 刻意回登記檔路徑（"path"，~ 縮寫），放在 jobs 裡面的話
        # 「不回 inbox 路徑」的斷言會被登記檔路徑誤觸——_TMP 不在 ~ 底下時（CI）必紅。
        self.registry = os.path.join(tempfile.mkdtemp(prefix="http-reg-", dir=_TMP), "dispatch-orchestrators")
        with open(self.registry, "w", encoding="utf-8") as fh:
            fh.write("")
        self.reg_patch = mock.patch.object(panel_orch, "REGISTRY", self.registry)
        self.reg_patch.start()
        panel_inbox.invalidate()
        panel._cache.update(at=0.0, data=None)

    def tearDown(self):
        self.reg_patch.stop()
        shutil.rmtree(self.jobs, ignore_errors=True)
        shutil.rmtree(os.path.dirname(self.registry), ignore_errors=True)
        panel._cache.update(at=0.0, data=None)

    def post(self, path, body):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(), method="POST")
        req.add_header("Content-Type", "application/json")
        req.add_header("X-Panel-Token", panel.TOKEN)
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as r:
            return json.loads(r.read())

    def board(self):
        working = [{"id": SID, "name": "worker", "tokens": 1, "detail": ""}]
        return [mock.patch.object(panel.inbox, "working", return_value=working),
                mock.patch.object(panel.inbox, "collect", return_value=[]),
                mock.patch.object(panel.inbox, "stopped", return_value=[]),
                mock.patch.object(panel.inbox, "closed", return_value={}),
                mock.patch.object(panel.inbox, "errors", return_value=[]),
                mock.patch.object(panel.inbox, "_agents_all", return_value=[]),
                mock.patch.object(panel.inbox, "_live_session_ids", return_value=set()),
                mock.patch.object(panel, "_says", return_value=[]),
                mock.patch.object(panel, "_mark_dispatcher", return_value=None),
                mock.patch.object(panel.panel_liveness, "probe", return_value=({}, "")),
                mock.patch.object(panel.capacity, "admit", return_value=(True, "", {})),
                mock.patch.object(panel_inbox, "JOBS_DIR", self.jobs)]

    def test_tell_then_state_shows_pending_without_content(self):
        patches = self.board()
        for p in patches:
            p.start()
        try:
            before = self.get("/api/state")["cats"][0]
            self.assertEqual((before["inbox"]["known"], before["inbox"]["pending"]), (True, 0))
            self.assertTrue(self.post("/api/tell", {"id": SID, "text": SECRET_BODY})["ok"])
            box = os.listdir(os.path.join(self.jobs, SID, "inbox"))
            self.assertEqual(len(box), 1, "訊息寫進暫存 jobs，不是真的 ~/.claude/jobs")
            raw = urllib.request.urlopen(self.base + "/api/state", timeout=10).read().decode()
            cat = json.loads(raw)["cats"][0]
            self.assertEqual(cat["inbox"]["pending"], 1, "送出後下一輪就要看得到（不等快取）")
            self.assertEqual(cat["inbox"]["from_panel"], 1)
            self.assertIn(cat["alive"]["likely_stopped"], (None, False, True))
            for secret in (SECRET_BODY, box[0], self.jobs):
                self.assertNotIn(secret, raw)
        finally:
            for p in patches:
                p.stop()

    def test_orch_primary_carries_inbox_counts_without_content(self):
        """常駐那一支的 pending 計數（沒有終端時的說話框要畫）。

        2026-09-16 起 `panel_orch` 只回常駐那一支（`primary()`），不再回整份登記檔狀態；
        寫壞的那一行連 id 都不算，本來就進不了這條路。**內容與路徑一個字都不回。**"""
        orch = "0a1b2c3d"
        with open(self.registry, "w", encoding="utf-8") as fh:
            fh.write(f"{orch}  # v3\nnot-hex-\n")
        os.makedirs(os.path.join(self.jobs, orch), exist_ok=True)
        write(os.path.join(self.jobs, orch, "inbox", "20260915T000000Z-panel.md"), SECRET_BODY)

        data = panel_orch.primary([{"id": orch, "state": "working"}], jobs_dir=self.jobs)
        self.assertEqual(data["primary"], orch)
        self.assertEqual(data["inbox"]["pending"], 1)
        self.assertNotIn(SECRET_BODY, json.dumps(data, ensure_ascii=False))
        raw = json.dumps(data, ensure_ascii=False)
        self.assertNotIn(self.jobs, raw, "不回 inbox 的路徑，只回計數")
        # 對照組：沒有人可以常駐時是 UNKNOWN，不是「0 則」
        with open(self.registry, "w", encoding="utf-8") as fh:
            fh.write("not-hex-\n")
        self.assertEqual(panel_orch.primary([], jobs_dir=self.jobs)["inbox"],
                         dict(panel_orch.panel_inbox.UNKNOWN))


if __name__ == "__main__":
    unittest.main()
