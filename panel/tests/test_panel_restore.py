#!/usr/bin/env python3
"""「全部復原」的測試。跑法：python3 -m unittest discover -s tests -p 'test_*.py'

隔離：projects／jobs／daemon.log 全是暫存目錄裡的假資料；dispatch.sh 與 orch.sh 是假腳本
（只把 argv 記下來）。**不對任何真實 session 執行 respawn 或 wake。**
模組常數用 mock.patch.object 換（同一個行程裡別的測試檔可能先 import 過，env 來不及）。
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import panel_respawn      # noqa: E402
import panel_restore      # noqa: E402
import panel_restore_run  # noqa: E402

NOW = 2_000_000_000.0
UUIDS = {}


def iso(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


class Fleet:
    """假的證據來源：agents 清單、state.json、sessions 登記、結案帳本、orchestrator 名冊、行程表。"""

    def __init__(self):
        self.agents_list, self.jobs, self.reg, self.closed_ids = [], {}, set(), set()
        self.orch, self.targets = set(), set()

    def add(self, sid, state, pid=None, updated=NOW - 7200, name=None):
        uuid = f"{sid}-0000-4000-8000-000000000000"
        UUIDS[sid] = uuid
        self.agents_list.append({"id": sid, "state": state, "pid": pid, "sessionId": uuid,
                                 "name": name or sid, "kind": "background"})
        self.jobs[sid] = {"sessionId": uuid, "updatedAt": iso(updated)}

    def agents(self):
        return [dict(a) for a in self.agents_list]

    def job(self, sid):
        return self.jobs.get(sid, {})

    def registered(self):
        return set(self.reg)

    def closed(self):
        return {s: {} for s in self.closed_ids}

    def protected(self):
        return frozenset(self.orch)

    def ps_targets(self):
        return frozenset(self.targets), ""


class RestoreBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="panel-restore-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.projects = os.path.join(self.tmp, "projects")
        self.jobs = os.path.join(self.tmp, "jobs")
        self.log = os.path.join(self.tmp, "daemon.log")
        os.makedirs(self.projects)
        os.makedirs(self.jobs)
        open(self.log, "w").close()
        for target, attr, value in [(panel_restore, "PROJECTS_DIR", self.projects),
                                    (panel_restore, "JOBS_DIR", self.jobs),
                                    (panel_restore, "DAEMON_LOG", self.log)]:
            p = mock.patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)
        panel_restore._previews.clear()
        self.fleet = Fleet()

    def transcript(self, sid, age, cwd_key="-Users-x-wt"):
        folder = os.path.join(self.projects, cwd_key)
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, UUIDS[sid] + ".jsonl")
        with open(path, "w") as fh:
            fh.write("{}\n")
        os.utime(path, (NOW - age, NOW - age))

    def timeline(self, sid, *states):
        os.makedirs(os.path.join(self.jobs, sid), exist_ok=True)
        with open(os.path.join(self.jobs, sid, "timeline.jsonl"), "w") as fh:
            for i, s in enumerate(states):
                fh.write(json.dumps({"at": iso(NOW - 9000 + i), "state": s}) + "\n")

    def daemon(self, *lines):
        with open(self.log, "a") as fh:
            for line in lines:
                fh.write(f"[2026-09-11T00:00:00.000Z] [bg] {line}\n")

    def items(self):
        return {i["id"]: i for i in panel_restore.preview(self.fleet, now=NOW)["items"]}


class ClassifyTest(RestoreBase):
    def test_display_mismatch_old_resume_process(self):
        self.fleet.add("aaaa0001", "stopped")
        self.fleet.targets.add(UUIDS["aaaa0001"])
        it = self.items()["aaaa0001"]
        self.assertEqual((it["category"], it["action"]), ("display_mismatch", None))
        self.assertIn("--resume", it["reasons"][0])

    def test_display_mismatch_transcript_grew_after_registry(self):
        self.fleet.add("aaaa0002", "done", updated=NOW - 3600)
        self.transcript("aaaa0002", age=20)
        self.assertEqual(self.items()["aaaa0002"]["category"], "display_mismatch")

    def test_just_delivered_is_not_display_mismatch(self):
        self.fleet.add("aaaa0003", "done", updated=NOW - 15)
        self.transcript("aaaa0003", age=20)
        self.timeline("aaaa0003", "working", "done")
        self.assertEqual(self.items()["aaaa0003"]["category"], "normal")

    def test_transcript_moved_to_another_cwd_is_found(self):
        self.fleet.add("aaaa0004", "done", updated=NOW - 3600)
        self.transcript("aaaa0004", age=4000, cwd_key="-Users-x-main")
        self.transcript("aaaa0004", age=10, cwd_key="-Users-x-main--claude-worktrees-t")
        self.assertEqual(self.items()["aaaa0004"]["category"], "display_mismatch")

    def test_idle_retired_needs_no_process(self):
        self.fleet.add("bbbb0001", "blocked")
        self.fleet.add("bbbb0002", "done", pid=4242)
        self.daemon("bg claimed-spare bbbb0001 (shell)", "bg retire bbbb0001: idle-prompt, 30m",
                    "bg claimed-spare bbbb0002 (shell)", "bg retire bbbb0002: idle-prompt, 30m")
        items = self.items()
        self.assertEqual((items["bbbb0001"]["category"], items["bbbb0001"]["action"]),
                         ("idle_retired", "respawn"))
        self.assertEqual(items["bbbb0002"]["category"], "normal")
        self.assertIn("pid=4242", items["bbbb0002"]["reasons"][0])

    def test_idle_retired_but_stopped_is_listed_with_warning(self):
        self.fleet.add("bbbb0003", "stopped")
        self.daemon("bg claimed-spare bbbb0003 (shell)", "bg retire bbbb0003: idle-prompt, 30m")
        it = self.items()["bbbb0003"]
        self.assertEqual((it["category"], it["action"]), ("idle_retired", "respawn"))
        self.assertIn("預設不勾", it["reasons"][1])

    def test_disconnected_working_without_process_and_stale(self):
        self.fleet.add("cccc0001", "working")
        self.transcript("cccc0001", age=1200)
        self.daemon("bg claimed-spare cccc0001 (shell)", "bg settled cccc0001 (killed)")
        it = self.items()["cccc0001"]
        self.assertEqual((it["category"], it["action"], it["burns_tokens"]), ("disconnected", "wake", True))
        self.assertEqual(it["evidence"]["daemon_reason"], "settled:(killed)")

    def test_disconnected_done_but_timeline_not_done(self):
        self.fleet.add("cccc0002", "done")
        self.transcript("cccc0002", age=3600)
        self.timeline("cccc0002", "working", "blocked")
        self.assertEqual(self.items()["cccc0002"]["category"], "disconnected")

    def test_undetermined_when_recent_or_no_transcript(self):
        self.fleet.add("dddd0001", "working")
        self.transcript("dddd0001", age=300)
        self.fleet.add("dddd0002", "blocked")
        items = self.items()
        self.assertEqual(items["dddd0001"]["category"], "undetermined")
        self.assertIn("未滿 10 分鐘", items["dddd0001"]["reasons"][0])
        self.assertEqual(items["dddd0002"]["category"], "undetermined")
        self.assertIn("找不到 transcript", items["dddd0002"]["reasons"][0])

    def test_normal_cases_and_exclusions(self):
        self.fleet.add("eeee0001", "stopped")                  # stop 是明確動作
        self.transcript("eeee0001", age=99999)
        self.fleet.add("eeee0002", "working")                  # 已結案：就算像斷線也不動
        self.transcript("eeee0002", age=99999)
        self.fleet.closed_ids.add("eeee0002")
        self.fleet.add("eeee0003", "blocked", pid=7)           # 有行程在等人
        self.fleet.add("eeee0004", "working")                  # sessions 登記＝有行程
        self.fleet.reg.add("eeee0004")
        self.fleet.add("f0f00001", "working")                  # orchestrator：整支不列
        self.fleet.orch.add("f0f00001")
        items = self.items()
        for sid in ("eeee0001", "eeee0002", "eeee0003", "eeee0004"):
            self.assertEqual(items[sid]["category"], "normal", sid)
        self.assertNotIn("f0f00001", items)

    def test_exit_reasons_match_respawn_py(self):
        """daemon.log 的規則與 orchestrator/respawn.py 的 last_exit_reason() 同一條（拿它本人比）。

        比 repo 裡相鄰的那份（同一個 commit），不是 ~/orchestrator 的已安裝版本：
        後者在 CI 上不存在，這條原本在 CI 一律 skip。"""
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                            "orchestrator", "respawn.py")
        if not os.path.exists(path):
            self.skipTest(f"找不到 {path}")
        self.daemon("bg claimed-spare 11110001 (shell)", "bg settled 11110001 (killed)",
                    "bg claimed-spare 11110002 (shell)", "bg retire 11110002: idle-prompt, 31m",
                    "bg claimed-spare 11110003 (fleet)", "bg retire 11110003: settled, x",
                    "bg claimed-spare 11110003 (fleet)",
                    "bg retire 11110004: stale-spare", "bg settled 11110004 (done)")
        spec = importlib.util.spec_from_file_location("respawn_for_test", path)
        ref = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ref)
        ref.DAEMON_LOG = self.log
        mine, err = panel_restore.exit_reasons()
        self.assertEqual(err, "")
        for sid in ("11110001", "11110002", "11110003", "11110004"):
            self.assertEqual(mine.get(sid, ""), ref.last_exit_reason(sid), sid)


def _script(path, body):
    with open(path, "w") as fh:
        fh.write("#!/bin/bash\nprintf '%s ' \"$0\" \"$@\" >> \"$(dirname \"$0\")/calls.log\"; "
                 "echo >> \"$(dirname \"$0\")/calls.log\"\n" + body)
    os.chmod(path, 0o755)


class RunBase(RestoreBase):
    def setUp(self):
        super().setUp()
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        _script(os.path.join(self.bin, "dispatch.sh"),
                'cat "$3" >> "$(dirname "$0")/msg.log"\n'
                'if [ "$2" = "cccc0009" ]; then echo "❌ 沒有接回原 session：CLI 開了複本（9f9f9f9f）" >&2; exit 3; fi\n'
                'echo "✅ 已接回 $2（同一個 id）"\n')
        _script(os.path.join(self.bin, "orch.sh"), 'echo "✅ 已叫回 $2"\n')
        for target, attr, value in [
                (panel_restore_run, "DISPATCH_SH", os.path.join(self.bin, "dispatch.sh")),
                (panel_respawn, "ORCH_SH", os.path.join(self.bin, "orch.sh"))]:
            p = mock.patch.object(target, attr, value)
            p.start()
            self.addCleanup(p.stop)
        # 分類一律用固定的 NOW（transcript 的年齡才對得上）
        real = panel_restore.current_items
        p = mock.patch.object(panel_restore, "current_items", lambda src, now=None: real(src, NOW))
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(panel_restore.time, "time", lambda: NOW)
        p.start()
        self.addCleanup(p.stop)
        self.fleet.add("bbbb0001", "blocked")
        self.daemon("bg claimed-spare bbbb0001 (shell)", "bg retire bbbb0001: idle-prompt, 30m")
        self.fleet.add("cccc0001", "working")
        self.transcript("cccc0001", age=1200)

    def calls(self):
        path = os.path.join(self.bin, "calls.log")
        if not os.path.exists(path):
            return []
        with open(path) as fh:
            return [line.split() for line in fh.read().splitlines() if line.strip()]

    def run_and_wait(self, body):
        accepted, rejected, err = panel_restore_run.check(body, self.fleet)
        if err or not accepted:
            return accepted, rejected, err, None
        jid, err = panel_restore_run.start(accepted, rejected, self.fleet)
        self.assertEqual(err, "")
        for _ in range(100):
            st = panel_restore_run.status(jid)
            if st["state"] == "finished":
                return accepted, rejected, "", st
            time.sleep(0.05)
        self.fail("背景執行 5 秒內沒結束")


class RunTest(RunBase):
    def test_executes_only_previewed_actions_with_fixed_argv(self):
        pv = panel_restore.preview(self.fleet, now=NOW)
        body = {"plan_hash": pv["plan_hash"],
                "items": [{"id": "cccc0001", "action": "wake"}, {"id": "bbbb0001", "action": "respawn"}]}
        accepted, rejected, err, st = self.run_and_wait(body)
        self.assertEqual((rejected, err), ([], ""))
        self.assertEqual([i["id"] for i in st["items"]], ["bbbb0001", "cccc0001"], "respawn 先、wake 後")
        self.assertEqual([(i["status"], i["rc"]) for i in st["items"]], [("done", 0), ("done", 0)])
        calls = self.calls()
        self.assertEqual([c[1:] for c in calls],
                         [["--respawn", "bbbb0001"],
                          ["--wake", "cccc0001", panel_restore_run.WAKE_MESSAGE]])
        flat = " ".join(" ".join(c) for c in calls)
        for banned in (" rm ", "--force", "--discard-unpushed", "--force-remove-worktree"):
            self.assertNotIn(banned, " " + flat + " ")

    def test_state_changed_after_preview_is_rejected(self):
        pv = panel_restore.preview(self.fleet, now=NOW)
        self.fleet.agents_list[1]["pid"] = 999            # cccc0001 在預覽之後有了行程
        body = {"plan_hash": pv["plan_hash"], "items": [{"id": "cccc0001", "action": "wake"},
                                                        {"id": "bbbb0001", "action": "respawn"}]}
        accepted, rejected, err, st = self.run_and_wait(body)
        self.assertEqual([r["id"] for r in rejected], ["cccc0001"])
        self.assertIn("預覽時是「中途斷線」", rejected[0]["reason"])
        self.assertIn("pid=999", rejected[0]["reason"])
        self.assertEqual([c[1:] for c in self.calls()], [["--respawn", "bbbb0001"]], "被拒的那支沒動")

    def test_unknown_or_expired_preview_runs_nothing(self):
        body = {"plan_hash": "0" * 64, "items": [{"id": "cccc0001", "action": "wake"}]}
        self.assertIn("重新預覽", panel_restore_run.check(body, self.fleet)[2])
        pv = panel_restore.preview(self.fleet, now=NOW - panel_restore.PREVIEW_TTL_S - 1)
        body["plan_hash"] = pv["plan_hash"]
        self.assertIn("重新預覽", panel_restore_run.check(body, self.fleet)[2])
        self.assertEqual(self.calls(), [])

    def test_action_not_in_preview_is_rejected(self):
        self.fleet.add("eeee0001", "stopped")
        pv = panel_restore.preview(self.fleet, now=NOW)
        body = {"plan_hash": pv["plan_hash"], "items": [{"id": "eeee0001", "action": "wake"},
                                                        {"id": "cccc0001", "action": "respawn"}]}
        accepted, rejected, err = panel_restore_run.check(body, self.fleet)
        self.assertEqual(accepted, [])
        self.assertEqual(len(rejected), 2)
        self.assertTrue(all("預覽裡沒有" in r["reason"] for r in rejected))

    def test_body_validation_and_wake_cap(self):
        bad = [{}, {"plan_hash": "x", "items": []},
               {"plan_hash": "0" * 64, "items": [{"id": "cccc0001", "action": "rm"}]},
               {"plan_hash": "0" * 64, "items": [{"id": "cccc0001; rm", "action": "wake"}]},
               {"plan_hash": "0" * 64, "items": [{"id": "cccc0001", "action": "wake"}] * 2},
               {"plan_hash": "0" * 64, "items": [{"id": f"cccc000{i}", "action": "wake"} for i in range(5)]}]
        for body in bad:
            with self.assertRaises(ValueError, msg=repr(body)[:80]):
                panel_restore_run.parse(body)
        with self.assertRaisesRegex(ValueError, "一次最多 4 支 wake"):
            panel_restore_run.parse(bad[-1])

    def test_fork_exit_3_is_reported_verbatim(self):
        self.fleet.add("cccc0009", "working")
        self.transcript("cccc0009", age=1200)
        pv = panel_restore.preview(self.fleet, now=NOW)
        _, _, _, st = self.run_and_wait({"plan_hash": pv["plan_hash"],
                                         "items": [{"id": "cccc0009", "action": "wake"}]})
        item = st["items"][0]
        self.assertEqual((item["status"], item["rc"]), ("failed", 3))
        self.assertEqual(item["message"], "❌ 沒有接回原 session：CLI 開了複本（9f9f9f9f）")

    def test_recheck_right_before_each_item(self):
        """整批跑的途中狀態變了：輪到那一支時再核一次，變了就跳過，不照舊計畫動手。"""
        self.fleet.reg.add("cccc0001")
        result = panel_restore_run._run_one("cccc0001", "wake", self.fleet)
        self.assertEqual(result["status"], "skipped")
        self.assertIn("sessions", result["message"])
        self.assertEqual(self.calls(), [])


class HttpRestoreTest(RunBase):
    """走真的 Handler：GET 預覽 → POST 執行 → GET 進度。證據來源換成假的 fleet。"""

    @classmethod
    def setUpClass(cls):
        import socket
        import threading
        if "panel" not in sys.modules:
            with socket.socket() as s:
                s.bind(("127.0.0.1", 0))
                os.environ["PANEL_PORT"] = str(s.getsockname()[1])
            os.environ.setdefault("PANEL_HEADLESS", "1")
            os.environ.setdefault("PANEL_NOTES_PATH", os.path.join(tempfile.mkdtemp(), "n.json"))
        import panel
        cls.panel = panel
        cls.srv = panel.ThreadingHTTPServer(("127.0.0.1", panel.PORT), panel.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{panel.PORT}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        super().setUp()
        fleet = self.fleet
        for name in ("agents", "job", "registered", "closed", "protected", "ps_targets"):
            p = mock.patch.object(self.panel._RestoreSources, name, staticmethod(getattr(fleet, name)))
            p.start()
            self.addCleanup(p.stop)

    def http(self, method, path, body=None, token=True):
        import urllib.error
        import urllib.request
        req = urllib.request.Request(self.base + path, method=method,
                                     data=None if body is None else json.dumps(body).encode())
        req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("X-Panel-Token", self.panel.TOKEN)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read() or b"{}")

    def test_preview_run_job_over_http(self):
        code, pv = self.http("GET", "/api/restore/preview")
        self.assertEqual(code, 200)
        self.assertEqual({i["id"]: i["action"] for i in pv["items"] if i["action"]},
                         {"bbbb0001": "respawn", "cccc0001": "wake"})
        body = {"plan_hash": pv["plan_hash"], "items": [{"id": "cccc0001", "action": "wake"}]}
        self.assertEqual(self.http("POST", "/api/restore/run", body, token=False)[0], 403)
        code, j = self.http("POST", "/api/restore/run", body)
        self.assertEqual((code, j["ok"]), (200, True), j)
        for _ in range(100):
            code, st = self.http("GET", "/api/restore/job?id=" + j["job"])
            if st.get("state") == "finished":
                break
            time.sleep(0.05)
        self.assertEqual([(i["id"], i["status"], i["rc"]) for i in st["items"]], [("cccc0001", "done", 0)])
        self.assertEqual(self.http("GET", "/api/restore/job?id=nope!!")[0], 404)

    def wake_worker(self, sid, text, running=False):
        p_ = self.panel
        with mock.patch.object(p_.inbox, "_job", return_value={"sessionId": UUIDS.get(sid, "")}), \
             mock.patch.object(p_.panel_liveness, "resume_running", return_value=(running, "")):
            p_._wake_worker("wk-" + sid, sid, text)
        return p_._jobs["wk-" + sid]

    def test_side_panel_wake_goes_through_dispatch_sh(self):
        """側欄「跟牠說話」的喚醒也走 dispatch.sh --wake，不再自己拼 claude stop／--resume --print。"""
        job = self.wake_worker("cccc0001", "照這個做：先跑測試")
        self.assertEqual((job["state"], job["rc"]), ("done", 0))
        self.assertEqual(job["text"], "✅ 已接回 cccc0001（同一個 id）")
        call = self.calls()[-1]
        self.assertEqual(call[1:3], ["--wake", "cccc0001"])
        self.assertFalse(os.path.exists(call[3]), "訊息暫存檔用完要刪")
        with open(os.path.join(self.bin, "msg.log")) as fh:
            self.assertIn("照這個做：先跑測試", fh.read())

    def test_side_panel_wake_fork_and_old_resume_guard(self):
        self.fleet.add("cccc0009", "working")
        job = self.wake_worker("cccc0009", "hi")
        self.assertEqual((job["state"], job["rc"]), ("error", 3))
        self.assertIn("CLI 開了複本", job["text"])
        before = len(self.calls())
        job = self.wake_worker("cccc0001", "hi", running=True)
        self.assertEqual(job["state"], "error")
        self.assertIn("舊式 claude --resume", job["text"])
        self.assertEqual(len(self.calls()), before, "舊式行程還在時不能再喚")

    def test_drift_over_http_is_409_and_runs_nothing(self):
        code, pv = self.http("GET", "/api/restore/preview")
        self.fleet.reg.add("cccc0001")
        code, j = self.http("POST", "/api/restore/run",
                            {"plan_hash": pv["plan_hash"], "items": [{"id": "cccc0001", "action": "wake"}]})
        self.assertEqual((code, j["ok"]), (409, False))
        self.assertIn("預覽時是「中途斷線」", j["rejected"][0]["reason"])
        self.assertEqual(self.calls(), [])


if __name__ == "__main__":
    unittest.main()
