#!/usr/bin/env python3
"""「搬到新位置」的演練（DESIGN-instance-root §8；Leon：「每個 chill-work 換個電腦還是可以繼續用」）。

機器 A＝一個暫存 HOME：舊的散落資料 → instance_migrate --apply → export。
機器 B＝**另一個**暫存 HOME（路徑不同）：import → 在 B 的環境下讀決策、報告、匯流、memory，
並確認沒有任何檔還帶著 A 的 HOME（除了 manifest 記錄來源的那一欄）。全程不碰真的 HOME。
    python3 test_instance_portable.py
"""
import json
import os
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import instance_migrate as im  # noqa: E402
import instance_portable as ip  # noqa: E402
import instances  # noqa: E402


def machine_env(home):
    return {"HOME": home, "CHILL_HOME": os.path.join(home, ".chill-work"),
            "ORCH_INSTANCES_FILE": os.path.join(home, ".claude", "orch-instances.json"),
            "ORCH_JOBS_DIR": os.path.join(home, ".claude", "jobs")}


class MoveRehearsal(unittest.TestCase):
    def setUp(self):
        self.t = os.path.realpath(tempfile.mkdtemp(prefix="portable-"))
        self.a, self.b = os.path.join(self.t, "machine-a"), os.path.join(self.t, "machine-b", "nested-home")
        for home in (self.a, self.b):
            os.makedirs(os.path.join(home, ".claude"))
        for key in ("ORCH_PROJECTS_DIR", "PANEL_DECISIONS_PATH", "ORCH_MAIL_DIR", "EVENT_BUS_DB", "CHILL_INSTANCE",
                    "ORCH_INSTANCE", "PANEL_ORCH_INSTANCE", "CLAUDE_JOB_DIR", "CLAUDE_CODE_SESSION_ID"):
            os.environ.pop(key, None)
        self.on(self.a)
        self.seed_machine_a()

    def on(self, home):
        patcher = mock.patch.dict(os.environ, machine_env(home))
        patcher.start()
        self.addCleanup(patcher.stop)

    def seed_machine_a(self):
        c = os.path.join(self.a, ".claude")
        cwd = os.path.join(self.a, "project")
        os.makedirs(cwd)
        os.makedirs(os.path.join(c, "orch-mail-personal"))
        with open(os.path.join(c, "dispatch-orchestrators-personal"), "w") as handle:
            handle.write("725326cf  # personal\n")
        with open(os.path.join(c, "panel-decisions-personal.json"), "w") as handle:
            json.dump({"version": 1, "decisions": {"aaaaaaaaaaaa": {
                "title": "要不要搬家", "status": "open", "options": [], "question": "q",
                "links": [os.path.join(c, "orch-mail-personal", "0123456789abcdef.md")]}}}, handle, ensure_ascii=False)
        with open(os.path.join(c, "orch-mail-personal", "0123456789abcdef.md"), "w") as handle:
            handle.write(f"---\nuri: file://{c}/orch-mail-personal/0123456789abcdef.md\n---\n# 報告\n內容\n")
        con = sqlite3.connect(os.path.join(c, "event-bus-personal.sqlite3"))
        con.execute("CREATE TABLE events (seq INTEGER PRIMARY KEY, kind TEXT)")
        con.executemany("INSERT INTO events (kind) VALUES (?)", [("a",), ("b",)])
        con.commit()
        con.close()
        mem = os.path.join(c, "projects", im.encode_cwd(cwd), "memory")
        os.makedirs(mem)
        for i in range(4):
            with open(os.path.join(mem, f"m{i}.md"), "w") as handle:
                handle.write(f"記憶 {i}\n")
        with open(os.environ["ORCH_INSTANCES_FILE"], "w") as handle:
            json.dump({"instances": [{"name": "personal", "root_cwd": cwd, "panel_port": 18790, "term_port": 18791,
                                      "max_workers": 1}]}, handle)

    def test_move_to_new_home(self):
        ok, msg = im.apply("personal", os.path.join(self.t, "migrate-log.json"))
        self.assertTrue(ok, msg)
        tar = os.path.join(self.t, "personal.tar.gz")
        manifest = ip.export("personal", tar)
        self.assertEqual(manifest["home"], self.a)
        self.assertTrue(os.path.exists(os.path.join(instances.instance_root("personal"), "state", "exported.json")))
        with tarfile.open(tar) as t:
            names = t.getnames()
        self.assertFalse(any(n.startswith("state/") for n in names))                 # state 不帶走
        self.assertIn("config/instance-spec.json", names)

        self.on(self.b)                                                               # ── 換到機器 B ──
        root, rewritten, checklist = ip.import_(tar)
        self.assertTrue(root.startswith(self.b))
        self.assertIn("data/decisions.json", rewritten)
        self.assertTrue(any("Claude 登入" in c for c in checklist))
        spec = instances.get("personal")
        self.assertEqual(spec["max_workers"], 1)                                       # 配額跟著走
        self.assertTrue(spec["decisions_path"].startswith(self.b))                     # 路徑由 B 的實例根推出
        # 決策（用面板的 CLI，在 B 的環境下另起行程讀）
        out = subprocess.run([sys.executable, os.path.join(REPO, "panel", "panel_decisions.py"), "list"],
                             capture_output=True, text=True, env={**os.environ, "PANEL_ORCH_INSTANCE": "personal"},
                             timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("aaaaaaaaaaaa", out.stdout)
        # 報告
        with open(os.path.join(spec["mail_dir"], "0123456789abcdef.md")) as handle:
            self.assertIn("# 報告", handle.read())
        # 匯流（快照完整）
        con = sqlite3.connect(spec["bus_path"])
        self.assertEqual(con.execute("SELECT COUNT(*) FROM events").fetchone()[0], 2)
        con.close()
        # memory
        self.assertEqual(len(os.listdir(spec["memory_dir"])), 4)
        # 沒有任何檔還帶著 A 的 HOME
        leftovers = []
        for dirpath, _d, files in os.walk(root):
            for name in files:
                with open(os.path.join(dirpath, name), "rb") as handle:
                    if self.a.encode() in handle.read():
                        leftovers.append(os.path.relpath(os.path.join(dirpath, name), root))
        self.assertEqual(leftovers, [])
        # 同一個實例不能匯入兩次（不覆蓋）
        with self.assertRaises(ip.PortableError):
            ip.import_(tar)

    def test_secret_blocks_export(self):
        im.apply("personal", os.path.join(self.t, "migrate-log.json"))
        with open(os.path.join(instances.instance_root("personal"), "config", "leak.json"), "w") as handle:
            json.dump({"token": "ghp_" + "A" * 36}, handle)
        with self.assertRaises(ip.PortableError) as ctx:
            ip.export("personal", os.path.join(self.t, "x.tar.gz"))
        self.assertIn("GitHub token", str(ctx.exception))
        self.assertFalse(os.path.exists(os.path.join(self.t, "x.tar.gz")))

    def test_tampered_archive_rejected(self):
        im.apply("personal", os.path.join(self.t, "migrate-log.json"))
        tar = os.path.join(self.t, "p.tar.gz")
        ip.export("personal", tar)
        bad = os.path.join(self.t, "bad.tar.gz")
        with tarfile.open(tar) as src, tarfile.open(bad, "w:gz") as dst:
            for m in src.getmembers():
                data = src.extractfile(m).read()
                if m.name == "data/decisions.json":
                    data = data.replace("要不要搬家".encode(), "被改過".encode())
                    m.size = len(data)
                import io
                dst.addfile(m, io.BytesIO(data))
        self.on(self.b)
        with self.assertRaises(ip.PortableError) as ctx:
            ip.import_(bad)
        self.assertIn("sha256", str(ctx.exception))
        self.assertFalse(os.path.exists(instances.instance_root("personal")))

    def test_export_requires_root(self):
        with self.assertRaises(ip.PortableError):
            ip.export("personal", os.path.join(self.t, "y.tar.gz"))


if __name__ == "__main__":
    unittest.main()
