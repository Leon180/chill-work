#!/usr/bin/env python3
"""`/api/resources`（每個 session 的 CPU／RSS／token）的測試。

跑法：python3 -m unittest discover -s tests -p 'test_panel_resources.py'

隔離：registry／jobs／projects／notes／tracking／orch 登記檔一律指到暫存目錄；
`ps` 一律由 fixture 文字注入（HTTP 那組 patch `panel_resources.run_ps`）。
**不讀 Leon 真的 ~/.claude/sessions、jobs、projects。**
"""
import importlib.util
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

_TMP = tempfile.mkdtemp(prefix="panel-res-test-",
                        dir=os.path.join(os.environ["CLAUDE_JOB_DIR"], "tmp")
                        if os.environ.get("CLAUDE_JOB_DIR") else None)
os.environ["PANEL_SESSIONS_DIR"] = os.path.join(_TMP, "sessions")
os.environ["PANEL_JOBS_DIR"] = os.path.join(_TMP, "jobs")
os.environ["PANEL_PROJECTS_DIR"] = os.path.join(_TMP, "projects")
os.environ["PANEL_ORCH_REGISTRY"] = os.path.join(_TMP, "dispatch-orchestrators")
os.environ["PANEL_NOTES_PATH"] = os.path.join(_TMP, "notes", "panel-notes.json")
os.environ["PANEL_TRACKING_DIR"] = os.path.join(_TMP, "tracking")
os.environ["PANEL_HEADLESS"] = "1"
with socket.socket() as _s:
    _s.bind(("127.0.0.1", 0))
    os.environ["PANEL_PORT"] = str(_s.getsockname()[1])

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import panel             # noqa: E402
import panel_proctree as pt  # noqa: E402
import panel_resources as pr  # noqa: E402
import panel_tokens      # noqa: E402

assert pr.SESSIONS_DIR.startswith(_TMP), "測試不准讀真的 ~/.claude/sessions"

START_A = "Tue Sep 15 04:48:17 2026"
START_B = "Wed Sep  2 03:06:12 2026"          # ps 的真實格式：個位數日期是雙空白
UUID_A = "ce049508-29f2-4ea9-a7bd-b25026b82636"
UUID_B = "63e811c3-ee61-4a9c-a07a-c6d26c09c15d"
UUID_C = "8e45a158-d56b-435d-8dbd-393e2599f202"
SOCKET = "/private/tmp/claude-sock/secret-socket-path.sock"
CWD = "/Users/someone/very/private/cwd-path"
DESKTOP_CLAUDE = ("/Users/someone/Library/Application Support/Claude/claude-code/2.1.308/"
                  "a93ded4b1b47/claude.app/Contents/MacOS/claude")


def ps_line(pid, ppid, start, cpu, rss, args, etime="01:02"):
    return f"{pid:>5} {ppid:>5} {start} {cpu:>5} {rss:>7} {etime:>11} {args}"


def table(*lines):
    return "\n".join(lines) + "\n"


def sess(sid, uuid=None, registry=()):
    return {"id": sid, "uuid": uuid, "registry": list(registry)}


def rec(pid, start):
    return {"pid": pid, "proc_start": start}


def fake_capacity():
    return {"load1": 4.2, "cores": 10, "load_ratio": 0.42, "busy_count": 3,
            "budget": "3 worker x GOMAXPROCS 2 = 6 cores", "busy_workers": [{"id": "x"}]}


def write_registry(root, pid, uuid, start):
    os.makedirs(root, exist_ok=True)
    with open(os.path.join(root, f"{pid}.json"), "w") as fh:
        json.dump({"pid": pid, "sessionId": uuid, "jobId": uuid[:8], "cwd": CWD,
                   "procStart": start, "messagingSocketPath": SOCKET, "status": "idle",
                   "name": "a very private session name"}, fh)


def usage_line(mid, inp=1, out=2, read=3, w1h=4, w5m=5, ts="2026-09-15T05:00:00.000Z",
               model="claude-opus-5", content="hello"):
    return json.dumps({"type": "assistant", "timestamp": ts, "isSidechain": False,
                       "message": {"id": mid, "role": "assistant", "model": model,
                                   "content": [{"type": "text", "text": content}],
                                   "usage": {"input_tokens": inp, "output_tokens": out,
                                             "cache_read_input_tokens": read,
                                             "cache_creation_input_tokens": w1h + w5m,
                                             "cache_creation": {"ephemeral_1h_input_tokens": w1h,
                                                                "ephemeral_5m_input_tokens": w5m}}}})


class Scratch(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(dir=_TMP)
        self.sessions = os.path.join(self.dir, "sessions")
        self.jobs = os.path.join(self.dir, "jobs")
        self.projects = os.path.join(self.dir, "projects")
        os.makedirs(self.sessions)
        os.makedirs(self.jobs)
        os.makedirs(self.projects)
        pr.CACHE.clear()

    def transcript(self, uuid, lines, key="-Users-x-proj"):
        path = os.path.join(self.projects, key, uuid + ".jsonl")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write("".join(line + "\n" for line in lines))
        return path

    def collect(self, ps_text, board=(), ps_error=""):
        return pr.collect(lambda: list(board), fake_capacity,
                          ps_runner=lambda: (ps_text, ps_error),
                          tracker=panel_tokens.Tracker(), sessions_dir=self.sessions,
                          jobs_dir=self.jobs, projects_dir=self.projects)


# ── 1–8：行程歸屬（純函式） ────────────────────────────────────────────
class Attribution(unittest.TestCase):
    def test_1_one_root_with_nested_children(self):
        procs, bad = pt.parse_ps(table(
            ps_line(100, 50, START_A, 0.4, 1000, "claude bg-spare"),
            ps_line(101, 100, START_A, 1.0, 2000, "npm exec terraform-mcp-server"),
            ps_line(102, 101, START_A, 30.5, 3000, "go test ./... -run TestSecretThing"),
            ps_line(200, 1, START_A, 99.0, 9000, "unrelated")))
        self.assertEqual(bad, 0)
        out = pt.attribute(procs, [sess("ce049508", UUID_A, [rec(100, START_A)])])["ce049508"]
        self.assertEqual(out, {"available": True, "cpu_percent": 31.9, "rss_bytes": 6000 * 1024,
                               "process_count": 3, "top_process": "go test",
                               "confidence": "registry-root"})

    def test_2_two_independent_sessions(self):
        procs, _ = pt.parse_ps(table(
            ps_line(100, 50, START_A, 1.0, 100, "claude bg-spare"),
            ps_line(101, 100, START_A, 2.0, 100, "node /x/mcp-server.js"),
            ps_line(300, 60, START_B, 5.0, 500, "claude bg-spare"),
            ps_line(301, 300, START_B, 6.0, 600, "git status")))
        out = pt.attribute(procs, [sess("ce049508", UUID_A, [rec(100, START_A)]),
                                   sess("63e811c3", UUID_B, [rec(300, START_B)])])
        self.assertEqual((out["ce049508"]["cpu_percent"], out["ce049508"]["process_count"],
                          out["ce049508"]["top_process"]), (3.0, 2, "MCP"))
        self.assertEqual((out["63e811c3"]["cpu_percent"], out["63e811c3"]["rss_bytes"],
                          out["63e811c3"]["top_process"]), (11.0, 1100 * 1024, "git"))

    def test_3_pid_reuse_detected_by_start_time(self):
        procs, _ = pt.parse_ps(table(ps_line(100, 50, START_B, 50.0, 100, "claude bg-spare")))
        reused = pt.attribute(procs, [sess("ce049508", UUID_A, [rec(100, START_A)])])["ce049508"]
        self.assertEqual(reused, {"available": False, "reason": pt.REASON_PID_REUSED})
        # 對照組：同一張表、start 相符（registry 的單空白寫法也要認）→ 可用
        same = pt.attribute(procs, [sess("ce049508", UUID_A,
                                         [rec(100, "Wed Sep 2 03:06:12 2026")])])["ce049508"]
        self.assertTrue(same["available"])

    def test_3b_pid_reused_by_non_claude_process_with_same_start(self):
        procs, _ = pt.parse_ps(table(ps_line(100, 50, START_A, 5.0, 100, "python3 x.py")))
        out = pt.attribute(procs, [sess("ce049508", UUID_A, [rec(100, START_A)])])["ce049508"]
        self.assertEqual(out["reason"], pt.REASON_NOT_CLAUDE)

    def test_4_registry_pid_missing_from_process_table(self):
        procs, _ = pt.parse_ps(table(ps_line(999, 1, START_A, 1.0, 1, "claude bg-spare")))
        out = pt.attribute(procs, [sess("ce049508", UUID_A, [rec(100, START_A)])])["ce049508"]
        self.assertEqual(out, {"available": False, "reason": pt.REASON_NOT_RUNNING})

    def test_6_foreground_resume_attribution(self):
        procs, _ = pt.parse_ps(table(
            ps_line(400, 1, START_A, 7.0, 700,
                    f"claude --resume {UUID_C} --print see also --resume {UUID_A}"),
            ps_line(401, 400, START_A, 1.0, 100, "zsh -c make")))
        out = pt.attribute(procs, [sess("8e45a158", UUID_C), sess("ce049508", UUID_A)])
        self.assertEqual((out["8e45a158"]["available"], out["8e45a158"]["confidence"],
                          out["8e45a158"]["process_count"]), (True, "foreground-resume", 2))
        # 訊息內容裡提到的另一支 uuid 不是旗標
        self.assertFalse(out["ce049508"]["available"])

    def test_6b_two_foreground_resumes_are_ambiguous(self):
        procs, _ = pt.parse_ps(table(
            ps_line(400, 1, START_A, 7.0, 700, f"claude --resume {UUID_C} --print a"),
            ps_line(500, 1, START_A, 7.0, 700, f"claude --resume={UUID_C} --print b")))
        out = pt.attribute(procs, [sess("8e45a158", UUID_C)])["8e45a158"]
        self.assertEqual(out["reason"], pt.REASON_AMBIGUOUS)

    def test_7_attach_process_is_not_counted(self):
        procs, _ = pt.parse_ps(table(
            ps_line(100, 50, START_A, 1.0, 100, "claude bg-spare"),
            ps_line(700, 1, START_A, 40.0, 90000, "claude attach ce049508"),
            ps_line(701, 700, START_A, 40.0, 90000, "zsh")))
        out = pt.attribute(procs, [sess("ce049508", UUID_A, [rec(100, START_A)])])["ce049508"]
        self.assertEqual((out["process_count"], out["cpu_percent"]), (1, 1.0))
        # 沒有 registry 根時，attach 也不會被當成前景行程撿走
        alone = pt.attribute(procs, [sess("ce049508", UUID_A)])["ce049508"]
        self.assertFalse(alone["available"])
        self.assertIsNone(pt.resume_uuid(f"claude attach ce049508 --resume {UUID_A}"))

    def test_8_nested_roots_are_not_double_counted(self):
        procs, _ = pt.parse_ps(table(
            ps_line(100, 50, START_A, 1.0, 100, "claude bg-spare"),
            ps_line(101, 100, START_A, 2.0, 200, "zsh"),
            ps_line(150, 101, START_B, 4.0, 400, "claude bg-spare"),
            ps_line(151, 150, START_B, 8.0, 800, "python3 -m pytest")))
        out = pt.attribute(procs, [sess("ce049508", UUID_A, [rec(100, START_A)]),
                                   sess("63e811c3", UUID_B, [rec(150, START_B)])])
        self.assertEqual((out["ce049508"]["process_count"], out["ce049508"]["cpu_percent"]), (2, 3.0))
        self.assertEqual((out["63e811c3"]["process_count"], out["63e811c3"]["cpu_percent"]), (2, 12.0))
        self.assertEqual(out["ce049508"]["process_count"] + out["63e811c3"]["process_count"], len(procs))

    def test_same_root_claimed_twice_goes_to_one_session(self):
        procs, _ = pt.parse_ps(table(ps_line(100, 50, START_A, 1.0, 100, "claude bg-spare")))
        out = pt.attribute(procs, [sess("ce049508", UUID_A, [rec(100, START_A)]),
                                   sess("63e811c3", UUID_B, [rec(100, START_A)])])
        self.assertEqual(sum(1 for v in out.values() if v["available"]), 1)
        self.assertEqual(out["ce049508"]["reason"] if not out["ce049508"]["available"]
                         else out["63e811c3"]["reason"], pt.REASON_CLAIMED)

    def test_9_desktop_app_claude_path_with_spaces(self):
        """桌面 app 的 claude 路徑含空白（Application Support）；split()[0] 會變成 …/Application。"""
        cmd = f"{DESKTOP_CLAUDE} --output-format stream-json --verbose"
        self.assertTrue(pt.is_claude(cmd))
        self.assertEqual(pt.category(cmd), "claude")
        self.assertEqual(pt.resume_uuid(f"{DESKTOP_CLAUDE} --resume {UUID_A}"), UUID_A)
        procs, _ = pt.parse_ps(table(
            ps_line(100, 50, START_A, 2.0, 100, cmd),
            ps_line(101, 100, START_A, 3.0, 200, "zsh -c make")))
        out = pt.attribute(procs, [sess("ce049508", UUID_A, [rec(100, START_A)])])["ce049508"]
        self.assertEqual((out["available"], out["confidence"], out["process_count"]),
                         (True, "registry-root", 2))

    def test_9b_space_join_only_accepts_a_claude_basename(self):
        # 包裝行程：旗標之後才出現 claude，不算
        self.assertFalse(pt.is_claude(
            f"/Applications/Claude.app/Contents/Helpers/disclaimer --pgroup -- {DESKTOP_CLAUDE} -x"))
        # 直譯器＋相對路徑腳本：不能被接成腳本名
        self.assertEqual(pt.category("/usr/bin/python3 tools/run.py"), "python")
        self.assertFalse(pt.is_claude("/usr/bin/python3 tools/claude.py"))
        self.assertIsNone(pt.resume_uuid(f"{DESKTOP_CLAUDE} attach ce049508 --resume {UUID_A}"))

    def test_category_is_a_closed_set(self):
        for args in ("claude bg-spare", "/opt/go/bin/go test ./x", "pkg.test -test.run X",
                     "node /a/b.js", "npx @x/mcp-server", "python3.12 s.py", "git log",
                     "/bin/zsh -c 'rm -rf ~'", "terraform-mcp-server", "weird --token=abc", ""):
            self.assertIn(pt.category(args), pt.CATEGORIES, args)

    def test_ps_parser_handles_real_macos_lines(self):
        procs, bad = pt.parse_ps(
            " 6408 6384 Tue Sep 15 04:48:17 2026       0.4 222688       51:19 claude bg-spare\n"
            "17032 17027 Wed Sep  2 03:06:12 2026       0.0  23488 13-02:33:24 claude bg-spare\n"
            "  123     1 Wed Sep  2 03:06:12 2026       0.0      0       00:01 \n"
            "garbage line\n")
        self.assertEqual((sorted(procs), bad), ([123, 6408, 17032], 1))
        self.assertEqual(procs[17032]["start"], "Wed Sep 2 03:06:12 2026")

    def test_ps_runs_in_utc(self):
        """registry 的 procStart 是 UTC；ps 不設 TZ 會印本地時間，每一支都會被判成 PID 重用。"""
        with mock.patch.object(pr.subprocess, "run") as run:
            run.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            pr.run_ps()
        env = run.call_args.kwargs["env"]
        self.assertEqual((env["TZ"], env["LC_ALL"]), ("UTC0", "C"))
        self.assertIn("lstart=", run.call_args.args[0][2])


# ── 5, 9, 10, 11, 12：組裝、遮蔽、快取、全域負載 ──────────────────────
class Assembly(Scratch):
    def test_5_process_exits_between_registry_and_sample(self):
        write_registry(self.sessions, 100, UUID_A, START_A)
        # registry 讀到 pid 100，但取樣時它已經退出；子行程被 launchd 收養（ppid 1）
        payload, _ = self.collect(table(ps_line(101, 1, START_A, 50.0, 100, "node mcp")))
        row = payload["sessions"][0]
        self.assertEqual((row["id"], row["available"], row["reason"]),
                         ("ce049508", False, pt.REASON_NOT_RUNNING))

    def test_9_raw_args_uuid_cwd_socket_never_reach_json(self):
        write_registry(self.sessions, 100, UUID_A, START_A)
        path = self.transcript(UUID_A, [usage_line("m1", content="TOP-SECRET-CONTENT")])
        os.makedirs(os.path.join(self.jobs, "ce049508"))
        with open(os.path.join(self.jobs, "ce049508", "state.json"), "w") as fh:
            json.dump({"sessionId": UUID_A, "linkScanPath": path}, fh)
        payload, secrets = self.collect(table(
            ps_line(100, 50, START_A, 1.0, 100, "claude bg-spare"),
            ps_line(101, 100, START_A, 9.0, 100,
                    f"node {CWD}/mcp.js --socket {SOCKET} --token=sk-ant-SECRET")))
        text = json.dumps(payload)
        for needle in (UUID_A, CWD, SOCKET, "sk-ant-SECRET", path, "TOP-SECRET-CONTENT",
                       "a very private session name", '"pid"', "100,"):
            self.assertNotIn(needle, text)
        self.assertEqual(payload["sessions"][0]["tokens"]["total"], 15)
        self.assertFalse(pr.leaks(payload, secrets))

    def test_9b_leak_check_catches_a_path_smuggled_into_the_response(self):
        write_registry(self.sessions, 100, UUID_A, START_A)
        path = self.transcript(UUID_A, [usage_line("m1")])
        real = pr.collect

        def smuggle(*a, **kw):
            payload, secrets = real(*a, **kw, sessions_dir=self.sessions, jobs_dir=self.jobs,
                                    projects_dir=self.projects, tracker=panel_tokens.Tracker())
            payload["sessions"][0]["tokens"]["debug"] = path
            return payload, secrets

        ps = table(ps_line(100, 50, START_A, 1.0, 100, "claude bg-spare"))
        with mock.patch.object(pr, "collect", smuggle):
            out = pr.snapshot(lambda: [], fake_capacity, local=True, ps_runner=lambda: (ps, ""))
        self.assertEqual(out["sessions"], [])
        self.assertFalse(out["sessions_available"])
        self.assertNotIn(path, json.dumps(out))
        # 欄位名也擋：pid 是數字，字串比對擋不住
        self.assertTrue(pr.leaks({"sessions": [{"id": "ce049508", "pid": 100}]}, set()))
        self.assertFalse(pr.leaks({"sessions": [{"id": "ce049508", "cpu_percent": 1.0}]}, set()))

    def test_10_cache_coalesces_simultaneous_requests(self):
        calls = []

        def slow_ps():
            calls.append(1)
            time.sleep(0.3)
            return "", ""

        results = []
        threads = [threading.Thread(target=lambda: results.append(
            pr.snapshot(lambda: ["ce049508"], fake_capacity, local=True, ps_runner=slow_ps)))
            for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(calls), 1)
        self.assertEqual(len({r["sampled_at"] for r in results}), 1)
        # 對照組：過期之後會重取
        with mock.patch.object(pr, "TTL_S", 0):
            pr.snapshot(lambda: [], fake_capacity, local=True, ps_runner=slow_ps)
        self.assertEqual(len(calls), 2)

    def test_11_global_load_comes_from_capacity_snapshot(self):
        payload, _ = self.collect("")
        self.assertEqual(payload["system"], {"available": True, "load1": 4.2, "cores": 10,
                                             "load_ratio": 0.42, "busy_count": 3,
                                             "budget": "3 worker x GOMAXPROCS 2 = 6 cores"})

        def broken():
            raise RuntimeError("agents down")
        self.assertEqual(pr.system_block(broken)["available"], False)

    def test_12_unavailable_is_never_zero(self):
        write_registry(self.sessions, 100, UUID_A, START_A)
        payload, _ = self.collect("", board=["63e811c3"], ps_error="ps exited with rc=1")
        self.assertEqual(len(payload["sessions"]), 2)
        for row in payload["sessions"]:
            self.assertFalse(row["available"])
            self.assertTrue(row["reason"])
            for key in ("cpu_percent", "rss_bytes", "process_count", "top_process"):
                self.assertNotIn(key, row)
            self.assertFalse(row["tokens"]["available"])
            self.assertNotIn("total", row["tokens"])
        # 對照組：ps 正常、行程在 → 有數字
        ok, _ = self.collect(table(ps_line(100, 50, START_A, 0.0, 0, "claude bg-spare")))
        row = [r for r in ok["sessions"] if r["id"] == "ce049508"][0]
        self.assertEqual((row["available"], row["cpu_percent"]), (True, 0.0))

    def test_board_ids_failure_is_reported_and_registry_still_served(self):
        write_registry(self.sessions, 100, UUID_A, START_A)

        def boom():
            raise OSError("agents")
        payload, _ = pr.collect(boom, fake_capacity, ps_runner=lambda: ("", ""),
                                tracker=panel_tokens.Tracker(), sessions_dir=self.sessions,
                                jobs_dir=self.jobs, projects_dir=self.projects)
        self.assertEqual([r["id"] for r in payload["sessions"]], ["ce049508"])
        self.assertTrue(any("board session ids unavailable" in w for w in payload["warnings"]))

    def test_remote_layer_gets_only_global_load(self):
        write_registry(self.sessions, 100, UUID_A, START_A)
        ps = table(ps_line(100, 50, START_A, 1.0, 100, "claude bg-spare"))
        with mock.patch.object(pr, "SESSIONS_DIR", self.sessions):
            out = pr.snapshot(lambda: [], fake_capacity, local=False, ps_runner=lambda: (ps, ""))
        self.assertEqual((out["sessions"], out["sessions_available"]), ([], False))
        self.assertEqual(out["system"]["load1"], 4.2)
        self.assertNotIn("ce049508", json.dumps(out))


# ── token 用量 ─────────────────────────────────────────────────────────
class Tokens(Scratch):
    def test_same_message_id_counts_once(self):
        path = self.transcript(UUID_A, [usage_line("m1")] * 3 + [usage_line("m2", inp=10)])
        got = panel_tokens.Tracker().usage(path)
        self.assertEqual((got["input"], got["output"], got["total"]), (11, 4, 11 + 4 + 6 + 18))

    def test_cache_read_and_creation_are_separate(self):
        path = self.transcript(UUID_A, [usage_line("m1", inp=1, out=2, read=300, w1h=40, w5m=5)])
        got = panel_tokens.Tracker().usage(path)
        self.assertEqual((got["cache_read"], got["cache_creation"], got["total"]), (300, 45, 348))
        self.assertTrue(got["last_turn_at"].startswith("2026-09-15T"))
        self.assertEqual(got["source"], "transcript")

    def test_incremental_read_only_reads_appended_bytes(self):
        path = self.transcript(UUID_A, [usage_line("m1")])
        tracker = panel_tokens.Tracker()
        tracker.usage(path)
        before = tracker.bytes_read
        extra = usage_line("m2", inp=100) + "\n"
        with open(path, "a") as fh:
            fh.write(extra)
        got = tracker.usage(path)
        self.assertEqual(tracker.bytes_read - before, len(extra.encode()))
        self.assertEqual(got["input"], 101)

    def test_partial_last_line_waits_and_is_not_a_bad_line(self):
        path = self.transcript(UUID_A, [usage_line("m1")])
        tracker = panel_tokens.Tracker()
        half = usage_line("m2", inp=100)
        with open(path, "a") as fh:
            fh.write(half[:40])
        got = tracker.usage(path)
        self.assertEqual((got["input"], got["skipped_lines"]), (1, 0))
        with open(path, "a") as fh:
            fh.write(half[40:] + "\n")
        self.assertEqual(tracker.usage(path)["input"], 101)

    def test_truncated_or_rotated_file_is_recomputed(self):
        path = self.transcript(UUID_A, [usage_line("m1", inp=1), usage_line("m2", inp=2)])
        tracker = panel_tokens.Tracker()
        self.assertEqual(tracker.usage(path)["input"], 3)
        # 截短（原地、變小）
        with open(path, "w") as fh:
            fh.write(usage_line("m9", inp=50) + "\n")
        self.assertEqual(tracker.usage(path)["input"], 50)
        # 輪替（換 inode、而且比原來大）
        other = path + ".new"
        with open(other, "w") as fh:
            fh.write("".join(usage_line(f"r{i}", inp=1000) + "\n" for i in range(5)))
        os.replace(other, path)
        self.assertEqual(tracker.usage(path)["input"], 5000)
        # 同 inode 截短後重寫得更大：開頭 64 bytes 一模一樣、size 也沒變小
        inode = os.stat(path).st_ino
        with open(path, "w") as fh:
            fh.write("".join(usage_line(f"n{i}", inp=7, content="x" * 80) + "\n" for i in range(6)))
        self.assertEqual(os.stat(path).st_ino, inode)
        self.assertEqual(tracker.usage(path)["input"], 42)

    def test_missing_transcript_is_unavailable(self):
        tracker = panel_tokens.Tracker()
        for path in ("", os.path.join(self.dir, "nope.jsonl")):
            got = tracker.usage(path)
            self.assertFalse(got["available"])
            self.assertNotIn("total", got)
            self.assertNotIn(self.dir, json.dumps(got))

    def test_bad_lines_skipped_and_counted_in_warnings(self):
        write_registry(self.sessions, 100, UUID_A, START_A)
        self.transcript(UUID_A, [usage_line("m1"), "{not json", "[1,2]", usage_line("m2")])
        payload, _ = self.collect(table(ps_line(100, 50, START_A, 1.0, 1, "claude bg-spare")))
        tokens = payload["sessions"][0]["tokens"]
        self.assertEqual((tokens["available"], tokens["skipped_lines"], tokens["input"]), (True, 2, 2))
        self.assertTrue(any("2 malformed transcript line(s) skipped for ce049508" in w
                            for w in payload["warnings"]))

    def test_unrecognised_format_is_unavailable_not_zero(self):
        path = self.transcript(UUID_A, ["this is not a transcript", "neither is this"])
        got = panel_tokens.Tracker().usage(path)
        self.assertEqual(got, {"available": False, "reason": "transcript format not recognised"})

    def test_synthetic_and_idless_records_are_skipped(self):
        path = self.transcript(UUID_A, [usage_line("s1", inp=999, model="<synthetic>"),
                                        json.dumps({"message": {"usage": {"input_tokens": 5}}}),
                                        usage_line("m1", inp=1)])
        self.assertEqual(panel_tokens.Tracker().usage(path)["input"], 1)

    def test_transcript_found_by_glob_when_state_json_missing(self):
        write_registry(self.sessions, 100, UUID_A, START_A)
        self.transcript(UUID_A, [usage_line("m1", inp=42)])
        payload, _ = self.collect("")
        self.assertEqual(payload["sessions"][0]["tokens"]["input"], 42)


def load_token_audit():
    path = os.path.join(panel.DISPATCH, "token_audit.py")
    spec = importlib.util.spec_from_file_location("token_audit_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TokenAuditParity(Scratch):
    """同一份 fixture 上與 ~/.claude/skills/dispatch/token_audit.py 逐欄一致。"""

    def fixture_lines(self):
        return [json.dumps({"type": "user", "message": {"role": "user", "content": "hi"}}),
                usage_line("m1", inp=3, out=100, read=5000, w1h=700, w5m=0),
                usage_line("m1", inp=3, out=100, read=5000, w1h=700, w5m=0),   # 同回應第二個 block
                usage_line("m2", inp=1, out=50, read=5700, w1h=0, w5m=30),
                usage_line("syn", inp=77, out=77, model="<synthetic>"),
                "{broken",
                json.dumps({"type": "custom-title", "customTitle": "t"}),
                usage_line("m3", inp=2, out=9, read=5730, w1h=12, w5m=0)]

    def audit(self, since="0000-00-00", until="9999-99-99"):
        ta = load_token_audit()
        with mock.patch.object(ta, "PROJECTS", self.projects):
            return ta.collect(since, until)

    def test_single_session_matches_token_audit(self):
        path = self.transcript(UUID_A, self.fixture_lines())
        data = self.audit()
        bucket = data["sessions"][UUID_A]
        mine = panel_tokens.Tracker().usage(path)
        self.assertEqual((mine["input"], mine["output"], mine["cache_read"], mine["cache_creation"]),
                         (bucket.inp, bucket.out, bucket.read, bucket.w1h + bucket.w5m))
        self.assertEqual(bucket.calls, 3)
        # 對照組：不去重會得到不同的數字（證明這個 fixture 有鑑別力）
        self.assertNotEqual(mine["output"], 100 + 100 + 50 + 9)

    def test_fork_copy_is_the_documented_difference(self):
        """分岔 session 複製母 session 歷史：token_audit 全語料去重，只算給先排序到的檔；
        面板單檔去重，兩個檔各算一次。這是刻意的差異（見 panel_tokens.py 檔頭）。"""
        parent = self.transcript(UUID_A, [usage_line("m1", inp=10)], key="-a")
        child = self.transcript(UUID_B, [usage_line("m1", inp=10), usage_line("m2", inp=1)], key="-b")
        data = self.audit()
        self.assertEqual((data["sessions"][UUID_A].inp, data["sessions"][UUID_B].inp), (10, 1))
        tracker = panel_tokens.Tracker()
        self.assertEqual((tracker.usage(parent)["input"], tracker.usage(child)["input"]), (10, 11))


# ── HTTP 路由（panel.py 只加了一條 GET） ─────────────────────────────
class Route(Scratch):
    @classmethod
    def setUpClass(cls):
        cls.srv = panel.ThreadingHTTPServer(("127.0.0.1", 0), panel.Handler)
        cls.base = f"http://127.0.0.1:{cls.srv.server_address[1]}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def get(self):
        req = urllib.request.Request(self.base + "/api/resources",
                                     headers={"Host": f"127.0.0.1:{panel.PORT}"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())

    def test_route_serves_board_and_registry_sessions_with_capacity(self):
        write_registry(self.sessions, 100, UUID_A, START_A)
        ps = table(ps_line(100, 50, START_A, 2.5, 100, "claude bg-spare"))
        with mock.patch.object(pr, "SESSIONS_DIR", self.sessions), \
                mock.patch.object(pr, "JOBS_DIR", self.jobs), \
                mock.patch.object(pr, "PROJECTS_DIR", self.projects), \
                mock.patch.object(pr, "run_ps", lambda: (ps, "")), \
                mock.patch.object(panel, "state", lambda: {"cats": [{"id": "63e811c3"}]}), \
                mock.patch.object(panel.capacity, "snapshot", fake_capacity):
            status, body = self.get()
            pr.CACHE.clear()
            with mock.patch.object(panel, "_is_loopback", return_value=False):
                _, remote = self.get()
        self.assertEqual(status, 200)
        rows = {r["id"]: r for r in body["sessions"]}
        self.assertEqual(sorted(rows), ["63e811c3", "ce049508"])
        self.assertEqual((rows["ce049508"]["cpu_percent"], rows["63e811c3"]["available"]), (2.5, False))
        self.assertIn("sample_age_ms", rows["ce049508"])
        self.assertEqual(body["system"]["cores"], 10)
        self.assertEqual((remote["sessions"], remote["sessions_available"]), ([], False))


def tearDownModule():
    shutil.rmtree(_TMP, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
