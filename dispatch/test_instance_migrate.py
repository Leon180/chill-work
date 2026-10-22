#!/usr/bin/env python3
"""instance_migrate（DESIGN-instance-root §6）：在假的 HOME 裡完整演練 dry-run → apply → 舊路徑仍可讀 → rollback。
memory 只複製、sha256 一致、舊的不動。面板在跑就拒絕。
    python3 test_instance_migrate.py
"""
import json
import os
import socket
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import instance_migrate as im  # noqa: E402
import instances  # noqa: E402


class Rehearsal(unittest.TestCase):
    def setUp(self):
        self.t = os.path.realpath(tempfile.mkdtemp(prefix="inst-migrate-"))
        t = self.t
        self.claude = os.path.join(t, ".claude")
        self.cwd = os.path.join(t, "project")                       # personal orchestrator 今天的 cwd
        os.makedirs(self.cwd)
        self.legacy = {"registry": os.path.join(self.claude, "dispatch-orchestrators-personal"),
                       "decisions_path": os.path.join(self.claude, "panel-decisions-personal.json"),
                       "mail_dir": os.path.join(self.claude, "orch-mail-personal"),
                       "bus_path": os.path.join(self.claude, "event-bus-personal.sqlite3")}
        os.makedirs(os.path.join(self.legacy["mail_dir"], "states"))
        with open(self.legacy["registry"], "w") as handle:
            handle.write("725326cf  # personal\n")
        with open(self.legacy["decisions_path"], "w") as handle:
            json.dump({"version": 1, "decisions": {"aaaaaaaaaaaa": {"title": "保留我"}}}, handle, ensure_ascii=False)
        for rel, body in (("0123456789abcdef.md", "報告"), ("states/0123456789abcdef.jsonl", "{}\n")):
            with open(os.path.join(self.legacy["mail_dir"], rel), "w") as handle:
                handle.write(body)
        con = sqlite3.connect(self.legacy["bus_path"])
        con.execute("CREATE TABLE events (seq INTEGER PRIMARY KEY, kind TEXT)")
        con.executemany("INSERT INTO events (kind) VALUES (?)", [("a",), ("b",), ("c",)])
        con.commit()
        con.close()
        self.mem = os.path.join(self.claude, "projects", im.encode_cwd(self.cwd), "memory")
        os.makedirs(self.mem)
        for i in range(3):
            with open(os.path.join(self.mem, f"m{i}.md"), "w") as handle:
                handle.write(f"記憶 {i}\n")
        self.port = self._free_port()
        cfg = os.path.join(t, "inst.json")
        with open(cfg, "w") as handle:
            json.dump({"instances": [{"name": "personal", "root_cwd": self.cwd, "panel_port": self.port,
                                      "term_port": self.port + 1, **self.legacy}]}, handle)
        env = {"CHILL_HOME": os.path.join(t, ".chill-work"), "ORCH_INSTANCES_FILE": cfg,
               "ORCH_JOBS_DIR": os.path.join(self.claude, "jobs")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop("ORCH_PROJECTS_DIR", None)

    @staticmethod
    def _free_port():
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        return port

    def test_dry_run_apply_rollback(self):
        _spec, rows = im.plan("personal")
        self.assertEqual([(r["key"], r["state"]) for r in rows],
                         [("registry", "copy"), ("decisions", "copy"), ("orch-mail", "copy"), ("event-bus", "copy"),
                          ("memory", "copy")])
        self.assertFalse(instances.has_root("personal"))                           # dry-run 沒動
        log = os.path.join(self.t, "log.json")
        ok, msg = im.apply("personal", log)
        self.assertTrue(ok, msg)
        root = instances.instance_root("personal")
        self.assertTrue(instances.has_root("personal"))
        # 舊路徑變成 symlink、讀得到同樣的資料；原檔改名保留
        for key in ("registry", "decisions_path", "mail_dir", "bus_path"):
            self.assertTrue(os.path.islink(self.legacy[key]), key)
            self.assertTrue(os.path.lexists(self.legacy[key] + im.SUFFIX), key)
        with open(self.legacy["decisions_path"]) as handle:
            self.assertIn("保留我", handle.read())
        con = sqlite3.connect(os.path.join(root, "data", "event-bus.sqlite3"))
        self.assertEqual(con.execute("SELECT COUNT(*) FROM events").fetchone()[0], 3)
        con.close()
        # memory：複製、內容一致、舊的原封不動（不是 symlink）
        new_mem = os.path.join(root, "data", "memory")
        self.assertEqual(im.tree_digest(new_mem), im.tree_digest(self.mem))
        self.assertFalse(os.path.islink(self.mem))
        # 實例的預設路徑：設定檔仍明示舊路徑（經 symlink 指到新位置），拿掉明示後就是根目錄底下
        self.assertTrue(os.path.realpath(instances.get("personal")["mail_dir"]).startswith(root))
        # 再跑一次：都已搬過 → 全部 skip，不重複
        self.assertTrue(all(r["state"] in ("already-linked", "exists-at-dst") for r in im.plan("personal")[1]))
        # 回退
        lines = im.rollback(log)
        self.assertFalse(instances.has_root("personal"))
        for key in ("registry", "decisions_path", "mail_dir", "bus_path"):
            self.assertFalse(os.path.islink(self.legacy[key]), key)
        with open(self.legacy["decisions_path"]) as handle:
            self.assertIn("保留我", handle.read())
        self.assertTrue(any("復原" in line for line in lines))
        self.assertEqual(len(os.listdir(self.mem)), 3)                              # memory 從頭到尾沒動

    def test_refuses_while_panel_running(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", self.port))
        srv.listen(1)
        self.addCleanup(srv.close)
        ok, msg = im.apply("personal", os.path.join(self.t, "log.json"))
        self.assertFalse(ok)
        self.assertIn("還在跑", msg)
        self.assertFalse(os.path.islink(self.legacy["registry"]))                  # 什麼都沒動

    def test_verify_failure_stops_and_leaves_source(self):
        with mock.patch.object(im, "_verify", side_effect=lambda item: "壞了" if item["key"] == "orch-mail" else ""):
            ok, msg = im.apply("personal", os.path.join(self.t, "log.json"))
        self.assertFalse(ok)
        self.assertIn("orch-mail", msg)
        self.assertFalse(os.path.islink(self.legacy["mail_dir"]))                  # 失敗那項的來源沒動
        self.assertFalse(instances.has_root("personal"))                           # 沒寫 marker
        im.rollback(os.path.join(self.t, "log.json"))
        self.assertFalse(os.path.islink(self.legacy["registry"]))                  # 先前成功的那幾項也復原了


if __name__ == "__main__":
    unittest.main()
