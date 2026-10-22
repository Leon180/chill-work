#!/usr/bin/env python3
"""respawn／背景喚醒／便條紙的測試。

跑法：python3 -m unittest discover -s tests -p 'test_*.py'

⚠️ 三條隔離，缺一條就會碰到真的東西：
  - 便條一律寫到暫存目錄（PANEL_NOTES_PATH 在 import 之前就設好，另外再斷言一次）
  - orch.sh 換成暫存目錄裡的假腳本（PANEL_ORCH_SH），真的 respawn 一次都不會跑
  - panel._liveness 用到的 inbox._job／_live_session_ids 全部 mock——
    測試不讀任何一支 session 的 state.json
"""
import json
import os
import shutil
import socket
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="panel-controls-test-")
_REAL_NOTES = os.path.expanduser("~/.claude/panel-notes.json")
os.environ["PANEL_NOTES_PATH"] = os.path.join(_TMP, "notes", "panel-notes.json")
os.environ["PANEL_ORCH_SH"] = os.path.join(_TMP, "orch.sh")
os.environ["PANEL_PROJECTS_DIR"] = os.path.join(_TMP, "projects")
os.environ["PANEL_HEADLESS"] = "1"
with socket.socket() as _s:
    _s.bind(("127.0.0.1", 0))
    os.environ["PANEL_PORT"] = str(_s.getsockname()[1])

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import panel_liveness  # noqa: E402
import panel_notes     # noqa: E402
import panel_respawn   # noqa: E402
import panel_remove    # noqa: E402

assert panel_notes.NOTES_PATH != _REAL_NOTES, "測試不准寫真的便條檔"
UUID = "abcdef12-3456-4789-8abc-def012345678"


def _fake_orch(body):
    """寫一支假的 orch.sh。它把收到的 argv 一行一個記到 argv.txt。"""
    path = os.environ["PANEL_ORCH_SH"]
    with open(path, "w") as fh:
        fh.write("#!/bin/bash\nprintf '%s\\n' \"$@\" > \"$(dirname \"$0\")/argv.txt\"\n" + body)
    os.chmod(path, 0o755)
    return os.path.join(_TMP, "argv.txt")


class ResumeTargetsTest(unittest.TestCase):
    def test_parses_first_resume_flag_only(self):
        ps = "\n".join([
            f"claude --resume {UUID} --print 請看 --resume 99999999-0000-4000-8000-000000000000",
            "claude --resume=0598012f --print hi",
            f"vim --resume {UUID}",                     # 不是 claude
            "claude bg-spare",
        ])
        self.assertEqual(panel_liveness.resume_targets(ps), frozenset({UUID, "0598012f"}))


class JudgeTest(unittest.TestCase):
    NOW = 1_000_000.0

    def iso(self, epoch):
        return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))

    def test_ps_hit_by_uuid_or_prefix(self):
        self.assertEqual(panel_liveness.judge("abcdef12", UUID, None, {UUID}, None, self.NOW)["via"], "ps")
        self.assertEqual(panel_liveness.judge("abcdef12", "", None, {UUID}, None, self.NOW)["via"], "ps")
        self.assertIsNone(panel_liveness.judge("abcdef12", UUID, None, {"00000000"}, None, self.NOW))

    def test_fresh_transcript_after_quiet_registry_is_waking(self):
        hit = panel_liveness.judge("abcdef12", UUID, self.iso(self.NOW - 3600), set(),
                                   self.NOW - 5, self.NOW)
        self.assertEqual(hit["via"], "transcript")
        self.assertEqual(hit["age_s"], 5)

    def test_just_delivered_is_not_waking(self):
        # 剛交件：transcript 5 秒前寫過，但 registry 也在 10 秒前更新——那次寫入它自己解釋得了
        self.assertIsNone(panel_liveness.judge("abcdef12", UUID, self.iso(self.NOW - 10), set(),
                                               self.NOW - 5, self.NOW))

    def test_stale_transcript_is_not_waking(self):
        old = self.NOW - panel_liveness.FRESH_S - 1
        self.assertIsNone(panel_liveness.judge("abcdef12", UUID, None, set(), old, self.NOW))


class ProbeTest(unittest.TestCase):
    def setUp(self):
        panel_liveness._ps_cache.update(at=0.0, targets=frozenset(), error="")
        panel_liveness._mtime_index.update(at=0.0, map={})

    def test_ps_is_cached_within_ttl(self):
        calls = []
        with mock.patch.object(panel_liveness, "_read_ps",
                               side_effect=lambda: calls.append(1) or (frozenset(), "")):
            for i in range(5):
                panel_liveness.probe([("abcdef12", UUID, None)], now=100.0 + i)
            panel_liveness.probe([("abcdef12", UUID, None)], now=100.0 + panel_liveness.TTL_S + 1)
        self.assertEqual(len(calls), 2)

    def test_transcript_found_under_any_cwd_key(self):
        folder = os.path.join(os.environ["PANEL_PROJECTS_DIR"], "-Users-x-somewhere")
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, UUID + ".jsonl")
        with open(path, "w") as fh:
            fh.write("{}\n")
        now = time.time()
        os.utime(path, (now - 3, now - 3))
        with mock.patch.object(panel_liveness, "_read_ps", return_value=(frozenset(), "")):
            got, err = panel_liveness.probe([("abcdef12", UUID, "2020-01-01T00:00:00Z")], now=now)
        self.assertEqual(err, "")
        self.assertEqual(got["abcdef12"]["via"], "transcript")

    def test_glob_metacharacters_in_uuid_are_not_scanned(self):
        with mock.patch.object(panel_liveness, "_read_ps", return_value=(frozenset(), "")), \
             mock.patch.object(panel_liveness, "_transcript_mtime") as g:
            panel_liveness.probe([("abcdef12", "*", None), ("abcdef13", "../../x", None)])
        g.assert_not_called()

    def test_ps_error_is_reported_not_swallowed(self):
        with mock.patch.object(panel_liveness, "_read_ps", return_value=(frozenset(), "ps 執行失敗：boom")):
            _, err = panel_liveness.probe([], now=5000.0)
        self.assertIn("boom", err)

    def test_resume_running_bypasses_cache(self):
        panel_liveness._ps_cache.update(at=time.time(), targets=frozenset(), error="")
        with mock.patch.object(panel_liveness, "_read_ps", return_value=(frozenset({UUID}), "")):
            self.assertEqual(panel_liveness.resume_running("abcdef12", UUID), (True, ""))


class NotesTest(unittest.TestCase):
    def setUp(self):
        self.path = os.path.join(tempfile.mkdtemp(dir=_TMP), "n.json")

    def test_roundtrip_preserves_others_and_empty_deletes(self):
        self.assertTrue(panel_notes.save("aaaaaaaa", "記得看 PR", self.path)[0])
        self.assertTrue(panel_notes.save("bbbbbbbb", "第二張", self.path)[0])
        self.assertEqual(panel_notes.all_notes(self.path)["aaaaaaaa"]["text"], "記得看 PR")
        ok, msg, entry = panel_notes.save("aaaaaaaa", "  \n ", self.path)
        self.assertEqual((ok, msg, entry), (True, "已清除", None))
        self.assertEqual(sorted(panel_notes.all_notes(self.path)), ["bbbbbbbb"])

    def test_delete_is_explicit_idempotent_and_keeps_others(self):
        panel_notes.save("aaaaaaaa", "要刪的", self.path)
        panel_notes.save("bbbbbbbb", "留著", self.path)
        self.assertEqual(panel_notes.delete("aaaaaaaa", self.path), (True, "已刪除"))
        self.assertEqual(panel_notes.all_notes(self.path),
                         {"bbbbbbbb": panel_notes.all_notes(self.path)["bbbbbbbb"]})
        before = os.path.getmtime(self.path)
        self.assertEqual(panel_notes.delete("aaaaaaaa", self.path), (True, "本來就沒有這張便條"))
        self.assertEqual(os.path.getmtime(self.path), before, "刪不存在的不重寫檔案")
        self.assertFalse(panel_notes.delete("../x", self.path)[0])

    def test_delete_refuses_on_corrupt_file(self):
        with open(self.path, "w") as fh:
            fh.write("[")
        ok, msg = panel_notes.delete("aaaaaaaa", self.path)
        self.assertFalse(ok)
        self.assertIn("不覆寫", msg)

    def test_limit_is_bytes_and_refused_not_truncated(self):
        panel_notes.save("aaaaaaaa", "原本的", self.path)
        cjk = "字" * 1366                   # 1366 × 3 = 4098 bytes > 4096
        ok, msg, _ = panel_notes.save("aaaaaaaa", cjk, self.path)
        self.assertFalse(ok)
        self.assertIn("4098", msg)
        self.assertEqual(panel_notes.all_notes(self.path)["aaaaaaaa"]["text"], "原本的")
        self.assertTrue(panel_notes.save("aaaaaaaa", "字" * 1365, self.path)[0])

    def test_rejects_bad_ids_and_types(self):
        for sid in ("ABCDEF12", "abcdef1", "../../x", "abcdef12 ", None, 12345678):
            self.assertFalse(panel_notes.save(sid, "x", self.path)[0], sid)
        self.assertFalse(panel_notes.save("abcdef12", ["x"], self.path)[0])
        self.assertFalse(os.path.exists(self.path))

    def test_corrupt_file_is_never_overwritten(self):
        with open(self.path, "w") as fh:
            fh.write("{ 這不是 json")
        ok, msg, _ = panel_notes.save("aaaaaaaa", "x", self.path)
        self.assertFalse(ok)
        self.assertIn("不覆寫", msg)
        with open(self.path) as fh:
            self.assertEqual(fh.read(), "{ 這不是 json")

    def test_atomic_write_leaves_no_temp_and_is_private(self):
        panel_notes.save("aaaaaaaa", "x", self.path)
        leftovers = [f for f in os.listdir(os.path.dirname(self.path)) if f.endswith(".tmp")]
        self.assertEqual(leftovers, [])
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)

    def test_failed_rename_keeps_old_file(self):
        panel_notes.save("aaaaaaaa", "舊的", self.path)
        with mock.patch.object(panel_notes.os, "replace", side_effect=OSError("disk full")):
            ok, msg, _ = panel_notes.save("aaaaaaaa", "新的", self.path)
        self.assertFalse(ok)
        self.assertIn("disk full", msg)
        self.assertEqual(panel_notes.all_notes(self.path)["aaaaaaaa"]["text"], "舊的")
        self.assertEqual([f for f in os.listdir(os.path.dirname(self.path)) if f.endswith(".tmp")], [])


class RespawnTest(unittest.TestCase):
    def test_fixed_argv_and_dry_run(self):
        argv_file = _fake_orch("echo 'DRY_RUN：檢查全數通過'\n")
        ok, msg, extra = panel_respawn.respawn("abcdef12", True)
        self.assertTrue(ok)
        self.assertEqual(msg, "DRY_RUN：檢查全數通過")
        with open(argv_file) as fh:
            self.assertEqual(fh.read().split("\n")[:3], ["--respawn", "abcdef12", "--dry-run"])
        panel_respawn.respawn("abcdef12", False)
        with open(argv_file) as fh:
            self.assertEqual(fh.read().split(), ["--respawn", "abcdef12"])

    def test_refusal_stderr_is_passed_through_verbatim(self):
        line = "拒絕：abcdef12 最後退場原因是「settled:0」，不是閒置回收。 確定要叫回就加 --force。"
        _fake_orch(f"echo '{line}' >&2\nexit 2\n")
        ok, msg, extra = panel_respawn.respawn("abcdef12")
        self.assertFalse(ok)
        self.assertEqual(msg, line)
        self.assertEqual((extra["rc"], extra["stderr"]), (2, line))

    def test_rejects_anything_but_8_hex_and_bool(self):
        argv_file = _fake_orch("exit 0\n")
        if os.path.exists(argv_file):
            os.unlink(argv_file)
        for sid in ("abcdef1", "ABCDEF12", "abcdef12;id", "--force", "abcdef12 --force", None, 1):
            self.assertFalse(panel_respawn.respawn(sid)[0], sid)
        self.assertFalse(panel_respawn.respawn("abcdef12", "true")[0])
        self.assertFalse(panel_respawn.respawn("abcdef12", 1)[0])
        self.assertFalse(os.path.exists(argv_file), "驗證沒過就不該執行任何東西")

    def test_timeout_kills_process_group(self):
        pidfile = os.path.join(_TMP, "child.pid")
        _fake_orch(f"sleep 30 & echo $! > {pidfile}\nwait\n")
        with mock.patch.object(panel_respawn, "TIMEOUT_S", 1):
            ok, msg, extra = panel_respawn.respawn("abcdef12")
        self.assertFalse(ok)
        self.assertIsNone(extra["rc"])
        self.assertIn("超過 1 秒", msg)
        with open(pidfile) as fh:
            child = int(fh.read())
        time.sleep(0.3)
        with self.assertRaises(OSError):
            os.kill(child, 0)             # 孫行程也要死

    def test_concurrent_click_is_refused(self):
        _fake_orch("sleep 1\necho done\n")
        results = []
        t = threading.Thread(target=lambda: results.append(panel_respawn.respawn("abcdef12")))
        t.start()
        time.sleep(0.3)
        second = panel_respawn.respawn("abcdef12")
        t.join()
        self.assertFalse(second[0])
        self.assertIn("已經在叫回", second[1])
        self.assertTrue(results[0][0])


def _git(cwd, *args):
    import subprocess
    subprocess.run(["git", "-C", cwd, *args], check=True, capture_output=True,
                   env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                            GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t"))


def _pushed_clone():
    """一個有遠端、而且全部推上去了的 repo。回 clone 的路徑。"""
    base = tempfile.mkdtemp(dir=_TMP)
    remote, clone = os.path.join(base, "remote.git"), os.path.join(base, "wt")
    _git(base, "init", "--bare", "-q", remote)
    _git(base, "clone", "-q", remote, clone)
    with open(os.path.join(clone, "a.txt"), "w") as fh:
        fh.write("a\n")
    _git(clone, "add", "a.txt")
    _git(clone, "commit", "-q", "-m", "a")
    _git(clone, "push", "-q", "origin", "HEAD")
    return clone


def _fake_claude(body="echo removed\n"):
    path = os.path.join(_TMP, "fake-claude")
    with open(path, "w") as fh:
        fh.write("#!/bin/bash\nprintf '%s\\n' \"$@\" > \"$(dirname \"$0\")/claude-argv.txt\"\n" + body)
    os.chmod(path, 0o755)
    return path, os.path.join(_TMP, "claude-argv.txt")


class RemoveTest(unittest.TestCase):
    """claude rm 的守門。git 用真的（暫存 repo），claude 用假的（記下 argv）。"""

    def setUp(self):
        self.bin, self.argv_file = _fake_claude()
        if os.path.exists(self.argv_file):
            os.unlink(self.argv_file)
        self.patch = mock.patch.object(panel_remove, "CLAUDE_BIN", self.bin)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.clone = _pushed_clone()
        self.job = {"worktreePath": self.clone}

    def rm(self, sid="abcdef12", confirm="abcdef12", dry_run=False, protected=frozenset(),
           job=None, signals=(), still=False):
        return panel_remove.remove(sid, confirm, dry_run, protected,
                                   self.job if job is None else job, list(signals), lambda: still)

    def ran(self):
        return os.path.exists(self.argv_file)

    def test_clean_pushed_worktree_is_removed_with_fixed_argv(self):
        self.assertEqual(panel_remove.worktree_risk(self.clone)[:3], (0, 0, ""))
        ok, msg, extra = self.rm()
        self.assertTrue(ok, msg)
        with open(self.argv_file) as fh:
            argv = fh.read().split()
        self.assertEqual(argv, ["rm", "abcdef12"])
        self.assertFalse(set(argv) & set(panel_remove.NEVER_FLAGS))

    def test_uncommitted_file_is_refused(self):
        with open(os.path.join(self.clone, "new.txt"), "w") as fh:
            fh.write("x")
        ok, msg, _ = self.rm()
        self.assertFalse(ok)
        self.assertIn("未提交 1 檔", msg)
        self.assertIn("--discard-unpushed", msg)
        self.assertFalse(self.ran())

    def test_unpushed_commit_is_refused(self):
        with open(os.path.join(self.clone, "b.txt"), "w") as fh:
            fh.write("b")
        _git(self.clone, "add", "b.txt")
        _git(self.clone, "commit", "-q", "-m", "b")
        ok, msg, _ = self.rm()
        self.assertFalse(ok)
        self.assertIn("未推 1 個 commit", msg)
        self.assertFalse(self.ran())

    def test_unknown_risk_is_refused_not_read_as_zero(self):
        not_repo = tempfile.mkdtemp(dir=_TMP)
        ok, msg, _ = self.rm(job={"worktreePath": not_repo})
        self.assertFalse(ok)
        self.assertIn("無法確認", msg)
        self.assertFalse(self.ran())

    def test_missing_worktree_dir_is_not_a_risk(self):
        ok, _, extra = self.rm(job={"worktreePath": os.path.join(_TMP, "gone")})
        self.assertTrue(ok)
        self.assertIn("已經不在", extra["worktree"])

    def test_typed_confirmation_must_match_exactly(self):
        for bad in ("", "ABCDEF12", "abcdef1", " abcdef12", None, True):
            ok, msg, _ = self.rm(confirm=bad)
            self.assertFalse(ok, repr(bad))
            self.assertIn("逐字輸入", msg)
        self.assertFalse(self.ran())

    def test_orchestrator_and_running_sessions_are_refused(self):
        ok, msg, _ = self.rm(protected=frozenset({"abcdef12"}))
        self.assertFalse(ok)
        self.assertIn("orchestrator", msg)
        ok, msg, _ = self.rm(signals=["pid=77"])
        self.assertFalse(ok)
        self.assertIn("pid=77", msg)
        self.assertFalse(self.ran())

    def test_dry_run_needs_no_confirmation_and_runs_nothing(self):
        ok, msg, extra = self.rm(confirm="", dry_run=True)
        self.assertTrue(ok)
        self.assertIn("檢查全數通過", msg)
        self.assertFalse(self.ran())
        self.assertFalse(self.rm(dry_run="true")[0])

    def test_claude_refusal_is_passed_through_verbatim(self):
        line = ("Worktree has 2 unpushed commits. Re-run with "
                "--discard-unpushed 1a2b3c@wt-9 to discard them.")
        _fake_claude(f"echo '{line}' >&2\nexit 1\n")
        ok, msg, extra = self.rm()
        self.assertFalse(ok)
        self.assertEqual(msg, line)
        self.assertEqual(extra["rc"], 1)

    def test_rc0_but_still_listed_is_not_success(self):
        ok, msg, _ = self.rm(still=True)
        self.assertFalse(ok)
        self.assertIn("仍列著", msg)


class SnapLivenessTest(unittest.TestCase):
    """panel._liveness 的族群搬家與 respawn 資格。inbox 全部 mock。"""

    @classmethod
    def setUpClass(cls):
        import panel
        cls.panel = panel

    def run_liveness(self, rows, agents, waking, registered=frozenset(), ps_error=""):
        p = self.panel
        with mock.patch.object(p.inbox, "_job", return_value={"sessionId": UUID}), \
             mock.patch.object(p.inbox, "_live_session_ids", return_value=set(registered)), \
             mock.patch.object(p.panel_liveness, "probe", return_value=(waking, ps_error)), \
             mock.patch.object(p, "_says", return_value=["在跑測試"]):
            return p._liveness(rows, agents)

    def row(self, jid, group):
        return {"id": jid, "name": jid, "group": group, "pose": "sleep", "note": "", "says": [],
                "stale_h": 3.0}

    def test_waking_stopped_becomes_working_and_input_is_untouched(self):
        rows = [self.row("aaaaaaaa", "stopped"), self.row("bbbbbbbb", "stopped")]
        before = json.dumps(rows, sort_keys=True)
        hit = {"via": "ps", "age_s": None, "why": "行程表裡有 claude --resume 在跑這一支"}
        out, _ = self.run_liveness(rows, [], {"aaaaaaaa": hit})
        self.assertEqual(json.dumps(rows, sort_keys=True), before)
        a, b = out
        self.assertEqual((a["group"], a["pose"], a["stale_h"]), ("working", "typing", None))
        self.assertEqual(a["waking"], hit)
        self.assertFalse(a["respawnable"])
        self.assertEqual((b["group"], b["waking"], b["respawnable"], b["proc"]),
                         ("stopped", None, True, []))

    def test_closed_is_flagged_not_moved(self):
        hit = {"via": "transcript", "age_s": 4, "why": "transcript 4 秒前還在寫"}
        out, _ = self.run_liveness([self.row("aaaaaaaa", "closed")], [], {"aaaaaaaa": hit})
        self.assertEqual(out[0]["group"], "closed")
        self.assertIn("背景喚醒中", out[0]["note"])

    def test_any_process_signal_hides_respawn(self):
        rows = [self.row("aaaaaaaa", "waiting"), self.row("bbbbbbbb", "waiting"),
                self.row("cccccccc", "delivered")]
        out, _ = self.run_liveness(rows, [{"id": "aaaaaaaa", "pid": 4242}], {},
                                   registered={"bbbbbbbb"})
        self.assertEqual([r["respawnable"] for r in out], [False, False, True])
        self.assertEqual(out[0]["proc"], ["pid=4242"])
        self.assertIn("sessions", out[1]["proc"][0])

    def test_ps_error_means_unknown_so_no_respawn(self):
        out, err = self.run_liveness([self.row("aaaaaaaa", "stopped")], [], {},
                                     ps_error="ps 執行失敗：boom")
        self.assertEqual(err, "ps 執行失敗：boom")
        self.assertFalse(out[0]["respawnable"])


class HttpTest(unittest.TestCase):
    """真的起一個 Handler，打 POST。port 是測試開始時挑的空 port。"""

    @classmethod
    def setUpClass(cls):
        import panel
        cls.panel = panel
        cls.srv = panel.ThreadingHTTPServer(("127.0.0.1", panel.PORT), panel.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{panel.PORT}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def post(self, path, body, token=True, origin=None):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method="POST")
        req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("X-Panel-Token", self.panel.TOKEN)
        if origin is not None:
            req.add_header("Origin", origin)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read() or b"{}")

    def test_note_needs_token_and_writes_temp_path_only(self):
        self.assertEqual(self.post("/api/note", {"id": "abcdef12", "text": "x"}, token=False)[0], 403)
        code, j = self.post("/api/note", {"id": "abcdef12", "text": "回來看這支的 G1"})
        self.assertEqual((code, j["ok"]), (200, True))
        self.assertTrue(os.path.exists(os.environ["PANEL_NOTES_PATH"]))
        with urllib.request.urlopen(self.base + "/api/notes", timeout=10) as r:
            self.assertEqual(json.loads(r.read())["notes"]["abcdef12"]["text"], "回來看這支的 G1")

    def test_note_crud_over_http(self):
        self.assertEqual(self.post("/api/note", {"id": "abcdef14", "text": "C"})[0], 200)
        self.assertEqual(self.post("/api/note", {"id": "abcdef14", "text": "U"})[1]["note"]["text"], "U")
        self.assertEqual(self.post("/api/note/delete", {"id": "abcdef14"}, token=False)[0], 403)
        code, j = self.post("/api/note/delete", {"id": "abcdef14"})
        self.assertEqual((code, j["message"]), (200, "已刪除"))
        with urllib.request.urlopen(self.base + "/api/notes", timeout=10) as r:
            self.assertNotIn("abcdef14", json.loads(r.read())["notes"])
        self.assertEqual(self.post("/api/note/delete", {"id": "nothex!!"})[0], 400)

    def test_note_text_is_not_stripped_or_truncated(self):
        text = "  前後空白要留著\n" + "a" * 4000
        code, j = self.post("/api/note", {"id": "abcdef13", "text": text})
        self.assertEqual(code, 200)
        self.assertEqual(j["note"]["text"], text)
        self.assertEqual(self.post("/api/note", {"id": "abcdef13", "text": "a" * 4097})[0], 400)

    def test_respawn_endpoint_passes_refusal_through(self):
        _fake_orch("echo '拒絕：abcdef12 還有行程在跑（pid=1、state=working），不需要也不該 respawn。' >&2\nexit 2\n")
        self.assertEqual(self.post("/api/respawn", {"id": "abcdef12"}, token=False)[0], 403)
        code, j = self.post("/api/respawn", {"id": "abcdef12"})
        self.assertEqual((code, j["ok"], j["rc"]), (400, False, 2))
        self.assertTrue(j["message"].startswith("拒絕：abcdef12 還有行程在跑"))
        self.assertEqual(self.post("/api/respawn", {"id": "abcdef12", "force": True})[1]["command"],
                         "orch.sh --respawn abcdef12", "force 欄位不能變成 --force")

    def test_origin_is_checked_on_every_post(self):
        """帶著正確 token 也一樣：Origin 不是本機這個 port 就 403。每一條 POST 都驗。"""
        p_ = self.panel
        own = f"http://127.0.0.1:{p_.PORT}"
        paths = ["/api/note", "/api/note/delete", "/api/respawn", "/api/rm", "/api/restore/run",
                 "/api/attach", "/api/close",
                 "/api/stop", "/api/tell", "/api/wake", "/api/board/refresh", "/api/import/actor"]
        # 檢查若壞掉，這些端點會真的動到東西（開終端機、寫結案帳本、claude stop…）。
        # 全部換成「被呼叫就讓測試失敗」的替身，壞掉的方向是紅燈，不是副作用。
        boom = mock.Mock(side_effect=AssertionError("Origin 檢查沒擋住，端點被執行了"))
        with mock.patch.object(p_, "attach", boom), mock.patch.object(p_, "do_tell", boom), \
             mock.patch.object(p_, "_wake_worker", boom), mock.patch.object(p_, "board_refresh", boom), \
             mock.patch.object(p_, "import_actor", boom), mock.patch.object(p_.subprocess, "run", boom), \
             mock.patch.object(p_.inbox, "mark_closed", boom), \
             mock.patch.object(p_.panel_notes, "save", boom), mock.patch.object(p_.panel_notes, "delete", boom), \
             mock.patch.object(p_.panel_respawn, "respawn", boom), \
             mock.patch.object(p_.panel_remove, "remove", boom), \
             mock.patch.object(p_.panel_restore_run, "check", boom), \
             mock.patch.object(p_.inbox, "_agents_all", boom):
            for bad in ("https://evil.example", "null", f"http://127.0.0.1:{p_.PORT + 1}",
                        f"https://127.0.0.1:{p_.PORT}"):
                for p in paths:
                    code, j = self.post(p, {"id": "abcdef12", "text": "x"}, origin=bad)
                    self.assertEqual((code, j.get("error")), (403, "bad origin"), f"{p} {bad}")
        boom.assert_not_called()
        self.assertEqual(self.post("/api/note", {"id": "abcdef15", "text": "x"}, origin=own)[0], 200)
        self.assertEqual(self.post("/api/note", {"id": "abcdef15", "text": "x"},
                                   origin=f"http://localhost:{self.panel.PORT}")[0], 200)

    def rm_env(self, agents_seq, orch=frozenset(), registered=frozenset(), running=False, job=None):
        """/api/rm 會現查的東西全部 mock：claude agents、state.json、sessions 登記、行程表、orchestrator 名冊。"""
        p_ = self.panel
        fake, argv_file = _fake_claude()
        if os.path.exists(argv_file):
            os.unlink(argv_file)
        patches = [
            mock.patch.object(p_.inbox, "_agents_all", side_effect=list(agents_seq)),
            mock.patch.object(p_.inbox, "_job", return_value=job if job is not None else {}),
            mock.patch.object(p_.inbox, "_live_session_ids", return_value=set(registered)),
            mock.patch.object(p_.panel_liveness, "resume_running", return_value=(running, "")),
            mock.patch.object(p_, "_orchestrator_ids", return_value=frozenset(orch)),
            mock.patch.object(p_.panel_remove, "CLAUDE_BIN", fake),
        ]
        for pt in patches:
            pt.start()
            self.addCleanup(pt.stop)
        return argv_file

    def test_rm_endpoint_guards(self):
        me = {"id": "abcdef12", "sessionId": UUID}
        body = {"id": "abcdef12", "confirm": "abcdef12"}
        self.rm_env([[me]])
        self.assertEqual(self.post("/api/rm", body, token=False)[0], 403)
        cases = [
            (dict(agents_seq=[[]]), "查無"),
            (dict(agents_seq=[[me]], orch={"abcdef12"}), "orchestrator"),
            (dict(agents_seq=[[dict(me, pid=99)]]), "pid=99"),
            (dict(agents_seq=[[me]], registered={"abcdef12"}), "sessions"),
            (dict(agents_seq=[[me]], running=True), "--resume"),
        ]
        for kw, needle in cases:
            argv_file = self.rm_env(**kw)
            code, j = self.post("/api/rm", body)
            self.assertEqual(code, 400, needle)
            self.assertIn(needle, j["message"])
            self.assertFalse(os.path.exists(argv_file), f"{needle}：被擋下還執行了 claude")
        argv_file = self.rm_env([[me]])
        code, j = self.post("/api/rm", {"id": "abcdef12"})
        self.assertIn("逐字輸入", j["message"])
        self.assertFalse(os.path.exists(argv_file))

    def test_rm_endpoint_success_and_no_escape_flags(self):
        me = {"id": "abcdef12", "sessionId": UUID}
        argv_file = self.rm_env([[me], []], job={"worktreePath": _pushed_clone()})
        code, j = self.post("/api/rm", {"id": "abcdef12", "confirm": "abcdef12",
                                        "discard_unpushed": "x@y", "force_remove_worktree": "y"})
        self.assertEqual((code, j["ok"], j["rc"]), (200, True, 0), j)
        with open(argv_file) as fh:
            self.assertEqual(fh.read().split(), ["rm", "abcdef12"], "body 裡的欄位不能變成旗標")

    def test_non_object_body_is_400(self):
        self.assertEqual(self.post("/api/note", b"[1,2]")[0], 400)
        self.assertEqual(self.post("/api/respawn", b'"abcdef12"')[0], 400)


def tearDownModule():
    shutil.rmtree(_TMP, ignore_errors=True)       # 便條、假 orch.sh、假 projects 全在這裡


if __name__ == "__main__":
    unittest.main()
