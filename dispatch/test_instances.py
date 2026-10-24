#!/usr/bin/env python3
"""instances.py：多 orchestrator 實例的設定、標記與歸屬。全部用暫存路徑，不碰 ~/.claude。

跑法：python3 test_instances.py
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import instances  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="inst-")
        self.cfg = os.path.join(self.tmp, "orch-instances.json")
        self.jobs = os.path.join(self.tmp, "jobs")
        patcher = mock.patch.dict(os.environ, {"ORCH_INSTANCES_FILE": self.cfg, "ORCH_JOBS_DIR": self.jobs,
                                                "ORCH_INSTANCE": "", "CLAUDE_JOB_DIR": "",
                                                "CLAUDE_CODE_SESSION_ID": ""})
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, data):
        with open(self.cfg, "w", encoding="utf-8") as handle:
            json.dump(data, handle)

    def personal(self, **extra):
        reg = os.path.join(self.tmp, "reg-personal")
        self.write({"instances": [{"name": "personal", "root_cwd": self.tmp, "panel_port": 8790,
                                   "term_port": 8791, "registry": reg, **extra}]})
        return reg


class Load(Base):
    def test_missing_file_is_single_work_instance(self):
        specs = instances.load()
        self.assertEqual([s["name"] for s in specs], ["work"])
        self.assertEqual(specs[0]["panel_port"], 8787)

    def test_work_always_first_and_defaults_applied(self):
        self.personal()
        specs = instances.load()
        self.assertEqual([s["name"] for s in specs], ["work", "personal"])
        self.assertTrue(specs[1]["decisions_path"].endswith("panel-decisions-personal.json"))

    def test_invalid_name_port_and_duplicates_fail_closed(self):
        bad_configs = (
            {"instances": [{"name": "Bad Name", "root_cwd": "/x", "panel_port": 9000, "term_port": 9001}]},
            {"instances": [{"name": "p", "root_cwd": "/x", "panel_port": 80, "term_port": 9001}]},
            {"instances": [{"name": "p", "root_cwd": "/x", "panel_port": 8787, "term_port": 9001}]},  # dup with work
            {"instances": "nope"},
        )
        for data in bad_configs:
            self.write(data)
            with self.assertRaises(instances.InstanceConfigError, msg=data):
                instances.load()

    def test_broken_json_is_config_error(self):
        with open(self.cfg, "w", encoding="utf-8") as handle:
            handle.write("{")
        with self.assertRaises(instances.InstanceConfigError):
            instances.load()


class Ownership(Base):
    def test_tag_roundtrip_strips_ansi(self):
        self.personal()
        instances.tag("\x1b[36mab12cd34\x1b[39m", "personal")
        self.assertEqual(instances.read_tag("ab12cd34"), "personal")
        self.assertEqual(instances.instance_of("ab12cd34"), "personal")

    def test_tag_rejects_bad_id_and_unknown_instance(self):
        with self.assertRaises(ValueError):
            instances.tag("not-an-id", "work")
        with self.assertRaises(instances.UnknownInstance):
            instances.tag("ab12cd34", "ghost")

    def test_untagged_worker_defaults_to_work_registry_owner_wins(self):
        reg = self.personal()
        with open(reg, "w", encoding="utf-8") as handle:
            handle.write("deadbeef  # personal orchestrator\n")
        self.assertEqual(instances.instance_of("00000000"), "work")
        self.assertEqual(instances.instance_of("deadbeef"), "personal")
        self.assertIn("deadbeef", instances.orchestrator_ids())

    def test_current_resolution_order(self):
        reg = self.personal()
        with open(reg, "w", encoding="utf-8") as handle:
            handle.write("deadbeef\n")
        self.assertEqual(instances.current(env={}), "work")
        self.assertEqual(instances.current(env={"CLAUDE_JOB_DIR": "/x/jobs/deadbeef"}), "personal")
        self.assertEqual(instances.current(env={"ORCH_INSTANCE": "work", "CLAUDE_JOB_DIR": "/x/jobs/deadbeef"}), "work")
        with self.assertRaises(instances.UnknownInstance):
            instances.current(env={"ORCH_INSTANCE": "ghost"})

    def test_orchestrator_kind_defaults_and_validates(self):
        self.write({"instances": [{"name": "desk", "root_cwd": "/tmp", "orchestrator_kind": "desktop", "panel_port": 18799, "term_port": 18800}]})
        kinds = {s["name"]: s["orchestrator_kind"] for s in instances.load()}
        self.assertEqual(kinds, {"work": "bg", "desk": "desktop"})
        self.write({"instances": [{"name": "desk", "root_cwd": "/tmp", "orchestrator_kind": "cloud", "panel_port": 18799, "term_port": 18800}]})
        with self.assertRaises(instances.InstanceConfigError):
            instances.load()

    def test_filter_rows_returns_new_list(self):
        self.personal()
        instances.tag("ab12cd34", "personal")
        rows = [{"id": "ab12cd34"}, {"id": "11112222"}]
        mine = instances.filter_rows(rows, "personal")
        self.assertEqual(mine, [{"id": "ab12cd34"}])
        self.assertEqual(len(rows), 2)

    def test_quota(self):
        self.personal(max_workers=2)
        self.assertEqual(instances.quota("personal"), 2)
        self.assertIsNone(instances.quota("work"))



class StrictNames(Base):
    """instance_of_strict 吃派工 slug／session 名稱（2026-10-15：rv8046 被放進待歸屬）。"""

    def setUp(self):
        super().setUp()
        self.reg = self.personal()
        with open(self.reg, "w") as handle:
            handle.write("cccc3333\n")
        self.intent = os.path.join(self.tmp, "intent.json")
        self.sessions = os.path.join(self.tmp, "sessions")
        self.queue = os.path.join(self.tmp, "queue")
        os.makedirs(self.sessions)
        os.makedirs(self.queue)
        os.environ.update({"ORCH_INTENT_FILE": self.intent, "ORCH_SESSIONS_DIR": self.sessions,
                           "ORCH_QUEUE_DIR": self.queue})
        instances.tag("aaaa1111", "work")
        instances.tag("bbbb2222", "personal")
        with open(self.intent, "w") as handle:
            json.dump({"aaaa1111-0000-4000-8000-000000000000": {"slug": "rv8046"},
                       "bbbb2222": {"slug": "shared"}, "aaaa1111x": {"slug": "bad-key"},
                       "dddd4444": {"slug": "shared"}}, handle)
        instances.tag("dddd4444", "work")
        with open(os.path.join(self.sessions, "123.json"), "w") as handle:
            json.dump({"sessionId": "cccc3333-0000-4000-8000-000000000000", "name": "orch-personal"}, handle)

    def test_slug_resolves_through_intent(self):
        self.assertEqual(instances.instance_of_strict("rv8046"), "work")

    def test_session_name_resolves_through_sessions_registry(self):
        self.assertEqual(instances.instance_of_strict("orch-personal"), "personal")        # 登記檔裡的 orchestrator

    def test_ambiguous_slug_is_unknown(self):
        self.assertIsNone(instances.instance_of_strict("shared"))                         # 兩支分屬 work／personal

    def test_queued_slug(self):
        with open(os.path.join(self.queue, "later.json"), "w") as handle:
            json.dump({"slug": "later", "instance": "personal"}, handle)
        self.assertEqual(instances.instance_of_strict("later"), "personal")

    def test_unknown_names_and_full_uuid(self):
        for name in ("hwmon", "panel", "main", "../etc", ""):
            self.assertIsNone(instances.instance_of_strict(name), name)
        self.assertEqual(instances.instance_of_strict("bbbb2222-0000-4000-8000-000000000000"), "personal")


if __name__ == "__main__":
    unittest.main(verbosity=1)
