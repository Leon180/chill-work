#!/usr/bin/env python3
"""orchestrators.py：註冊紀錄、kind 行為、register／unregister／backfill。全部在暫存目錄。
    python3 test_orchestrators.py
"""
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import instances  # noqa: E402
import orchestrators as orch  # noqa: E402

W_ORCH, P_ORCH = "0a0a0a0a", "0b0b0b0b"
DESK_UUID = "0d0d0d0d-1111-2222-3333-444444444444"
HOST = "local_f721c4ca-b27d-4517-8b52-e950c025ab55"


class Base(unittest.TestCase):
    def setUp(self):
        self.t = os.path.realpath(tempfile.mkdtemp(prefix="orchreg-"))
        t = self.t
        for name, ids in (("reg-w", [W_ORCH]), ("reg-p", [P_ORCH])):
            with open(os.path.join(t, name), "w") as handle:
                handle.write("# 註解\n" + "\n".join(ids) + "\n")
        with open(os.path.join(t, "inst.json"), "w") as handle:
            json.dump({"instances": [
                {"name": "work", "registry": os.path.join(t, "reg-w"), "root_cwd": t, "panel_port": 18787, "term_port": 18788},
                {"name": "personal", "registry": os.path.join(t, "reg-p"), "root_cwd": t, "panel_port": 18790, "term_port": 18791},
                {"name": "desktop", "registry": os.path.join(t, "reg-d"), "root_cwd": t, "panel_port": 18799,
                 "term_port": 18800}]}, handle)
        self.jobs, self.sessions, self.chill = (os.path.join(t, d) for d in ("jobs", "sessions", "chill"))
        os.makedirs(self.sessions)
        env = {"ORCH_INSTANCES_FILE": os.path.join(t, "inst.json"), "ORCH_JOBS_DIR": self.jobs,
               "ORCH_SESSIONS_DIR": self.sessions, "CHILL_INBOX_DIR": self.chill,
               "ORCH_REGISTRATIONS_FILE": os.path.join(t, "regs.json")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        for key in ("CLAUDE_JOB_DIR", "CLAUDE_CODE_SESSION_ID", "CLAUDE_PID", "ORCH_INSTANCE"):
            os.environ.pop(key, None)

    def desk_session(self, kind="interactive", pid=None, uuid=DESK_UUID):
        pid = pid or os.getpid()                              # 活著的 pid：_alive() 會用 os.kill(pid, 0) 驗
        with open(os.path.join(self.sessions, f"{pid}.json"), "w") as handle:
            json.dump({"pid": pid, "sessionId": uuid, "kind": kind, "name": "桌面\norchestrator #1",
                       "hostSessionId": HOST}, handle)
        return {"CLAUDE_CODE_SESSION_ID": uuid, "CLAUDE_PID": str(pid)}

    def registry(self, name):
        return instances.registry_order(instances.get(name)["registry"])


class KindTest(Base):
    def test_no_record_means_bg(self):
        self.assertEqual(orch.kind_of(W_ORCH), "bg")
        self.assertTrue(orch.can_respawn(W_ORCH))
        self.assertTrue(orch.attachable(W_ORCH))

    def test_inbox_dir_follows_kind(self):
        self.assertIsNone(orch.inbox_dir(W_ORCH))                               # bg、jobs 目錄還不在
        os.makedirs(os.path.join(self.jobs, W_ORCH))
        self.assertEqual(orch.inbox_dir(W_ORCH), os.path.join(self.jobs, W_ORCH, "inbox"))
        orch.register("desktop", env=self.desk_session())
        self.assertEqual(orch.inbox_dir("0d0d0d0d"), os.path.join(self.chill, "0d0d0d0d"))
        self.assertIsNone(orch.inbox_dir("../etc"))

    def test_broken_file_raises_not_silently_bg(self):
        with open(os.environ["ORCH_REGISTRATIONS_FILE"], "w") as handle:
            handle.write("not json")
        with self.assertRaises(orch.RegistrationError):
            orch.kind_of(W_ORCH)
        with mock.patch("sys.stderr", io.StringIO()):
            self.assertEqual(orch.main(["can-respawn", W_ORCH]), 2)


class DetectTest(Base):
    def test_bg_job(self):
        got = orch.detect({"CLAUDE_JOB_DIR": f"/x/jobs/{W_ORCH}", "CLAUDE_CODE_SESSION_ID": DESK_UUID})
        self.assertEqual((got["id"], got["kind"]), (W_ORCH, "bg"))

    def test_interactive_session_by_pid_then_scan(self):
        env = self.desk_session(pid=4242)
        got = orch.detect(env)
        self.assertEqual((got["id"], got["kind"], got["host_session_id"]), ("0d0d0d0d", "interactive", HOST))
        self.assertEqual(got["name"], "桌面 orchestrator  1")          # 換行與 # 會弄壞登記檔，清掉
        self.assertEqual(orch.detect({"CLAUDE_CODE_SESSION_ID": DESK_UUID})["id"], "0d0d0d0d")

    def test_refusals(self):
        with self.assertRaises(orch.RegistrationError):
            orch.detect({})
        with self.assertRaises(orch.RegistrationError):
            orch.detect({"CLAUDE_CODE_SESSION_ID": DESK_UUID})              # 沒有 sessions 登記
        with self.assertRaises(orch.RegistrationError):
            orch.detect(self.desk_session(kind="background"))


class RegisterTest(Base):
    def test_register_interactive_binds_records_and_makes_inbox(self):
        state, rec = orch.register("desktop", env=self.desk_session())
        self.assertEqual((state, rec["kind"], rec["instance"]), ("registered", "interactive", "desktop"))
        self.assertEqual(self.registry("desktop"), ["0d0d0d0d"])
        self.assertTrue(os.path.isdir(os.path.join(self.chill, "0d0d0d0d")))
        self.assertFalse(os.path.exists(os.path.join(self.jobs, "0d0d0d0d")))
        self.assertFalse(orch.can_respawn("0d0d0d0d"))
        self.assertEqual(orch.app_link(rec), "claude://claude.ai/epitaxy/" + HOST)
        owner = instances.owner_for_caller({"CLAUDE_CODE_SESSION_ID": DESK_UUID, "PWD": "/"})
        self.assertEqual(owner, {"instance": "desktop", "orchestrator": "0d0d0d0d", "parent": "0d0d0d0d"})

    def test_register_twice_is_unchanged(self):
        env = self.desk_session()
        orch.register("desktop", env=env)
        self.assertEqual(orch.register("desktop", env=env)[0], "unchanged")
        self.assertEqual(self.registry("desktop"), ["0d0d0d0d"])

    def test_refuses_id_bound_to_another_instance(self):
        env = self.desk_session()
        orch.register("desktop", env=env)
        with self.assertRaises(orch.RegistrationError):
            orch.register("personal", env=env, force=True)
        self.assertEqual(self.registry("personal"), [P_ORCH])

    def test_refuses_to_take_over_a_live_current_without_force(self):
        os.makedirs(os.path.join(self.jobs, W_ORCH))                         # work 的現任是活著的 bg job
        env = self.desk_session()
        with self.assertRaises(orch.RegistrationError):
            orch.register("work", env=env)
        self.assertEqual(self.registry("work"), [W_ORCH])
        orch.register("work", env=env, force=True)
        self.assertEqual(self.registry("work"), [W_ORCH, "0d0d0d0d"])

    def test_dead_current_does_not_block(self):
        orch.register("work", env=self.desk_session())                       # W_ORCH 沒有 jobs 目錄＝不在
        self.assertEqual(instances.current_orchestrator("work"), "0d0d0d0d")

    def test_spawn_path_registers_bg_without_detection(self):
        state, rec = orch.register("personal", force=True, who={"id": "0e0e0e0e", "kind": "bg", "name": "orch-personal"})
        self.assertEqual((state, rec["kind"]), ("registered", "bg"))
        self.assertEqual(instances.current_orchestrator("personal"), "0e0e0e0e")
        self.assertFalse(os.path.exists(os.path.join(self.chill, "0e0e0e0e")))


class UnregisterTest(Base):
    def test_unregister_comments_out_and_current_falls_back(self):
        env = self.desk_session()
        orch.register("work", env=env, force=True)
        self.assertEqual(orch.unregister(env=env), "work")
        self.assertEqual(instances.current_orchestrator("work"), W_ORCH)
        self.assertIsNotNone(orch.record("0d0d0d0d")["retired_at"])
        with open(instances.get("work")["registry"]) as handle:
            self.assertIn("# 0d0d0d0d", handle.read())
        self.assertTrue(os.path.isdir(os.path.join(self.chill, "0d0d0d0d")), "不刪任何檔")

    def test_unknown_id_refused(self):
        with self.assertRaises(orch.RegistrationError):
            orch.unregister("0f0f0f0f")


class BackfillTest(Base):
    def test_backfill_adds_bg_for_registry_ids_only_once(self):
        before = {n: self.registry(n) for n in ("work", "personal")}
        self.assertEqual({r["id"] for r in orch.backfill(dry_run=True)}, {W_ORCH, P_ORCH})
        self.assertEqual(orch.load(), {})
        added = orch.backfill()
        self.assertEqual({(r["id"], r["kind"], r["instance"]) for r in added},
                         {(W_ORCH, "bg", "work"), (P_ORCH, "bg", "personal")})
        self.assertEqual(orch.backfill(), [])
        self.assertEqual({n: self.registry(n) for n in ("work", "personal")}, before)

    def test_backfill_keeps_existing_interactive(self):
        orch.register("work", env=self.desk_session(), force=True)
        orch.backfill()
        self.assertEqual(orch.kind_of("0d0d0d0d"), "interactive")


class CliTest(Base):
    def run_cli(self, *argv):
        out = io.StringIO()
        with mock.patch("sys.stdout", out), mock.patch("sys.stderr", io.StringIO()):
            rc = orch.main(list(argv))
        return rc, out.getvalue()

    def test_register_list_can_respawn(self):
        os.environ.update(self.desk_session())
        rc, out = self.run_cli("register", "desktop")
        self.assertEqual(rc, 0)
        self.assertIn("claude://claude.ai/epitaxy/", out)
        rc, out = self.run_cli("list")
        self.assertIn("0d0d0d0d  interactive", out)
        self.assertIn("沒有紀錄，當 bg", out)
        self.assertEqual(self.run_cli("can-respawn", "0d0d0d0d")[0], 1)
        self.assertEqual(self.run_cli("can-respawn", W_ORCH)[0], 0)

    def test_errors_exit_2(self):
        self.assertEqual(self.run_cli("register", "desktop")[0], 2)          # 認不出呼叫者
        self.assertEqual(self.run_cli("register", "ghost")[0], 2)


if __name__ == "__main__":
    unittest.main()
