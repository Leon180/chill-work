"""收件匣的實例隔離（2026-10-14 Leon：「決策／報告收件匣顯示別的 port（personal 實例）的東西」）。

全部在暫存目錄：實例設定、jobs 標記、登記檔、各實例的倉。面板的 `_bind_mail_store()` 把 ORCH_MAIL_DIR 綁到本實例的倉；
這裡驗：personal 的報告不出現在 work 的清單／決策連結，反之亦然；hwmon 不進報告清單。

    python3 -m unittest tests/test_panel_mail_instances.py -v
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
_TMP = os.path.realpath(tempfile.mkdtemp(prefix="panel-mail-inst-"))
for key, sub in (("PANEL_ORCH_REGISTRY", "reg"), ("PANEL_DECISIONS_PATH", "d.json"), ("PANEL_TRACKING_DIR", "tracking"),
                 ("PANEL_JOBS_DIR", "jobs"), ("PANEL_PROJECTS_DIR", "projects"), ("PANEL_NOTES_PATH", "notes.json"),
                 ("PANEL_VERIFY_DIR", "verify"), ("EVENT_BUS_DB", "bus.sqlite3")):
    os.environ.setdefault(key, os.path.join(_TMP, sub))
os.environ["PANEL_HEADLESS"] = "1"
os.environ.pop("ORCH_MAIL_DIR", None)
sys.path.insert(0, os.path.join(HERE, ".."))
import panel  # noqa: E402

WORK_W, PERS_W = "aaaa1111", "bbbb2222"


def _config(t):
    dirs = {"work": os.path.join(t, "mail-work"), "personal": os.path.join(t, "mail-personal")}
    cfg = {"instances": [
        {"name": "work", "registry": os.path.join(t, "reg-work"), "decisions_path": os.path.join(t, "d-work.json"),
         "mail_dir": dirs["work"], "bus_path": os.path.join(t, "bus-work.sqlite3"),
         "user_dir": os.path.join(t, "u-work"), "root_cwd": t, "panel_port": 18787, "term_port": 18788},
        {"name": "personal", "registry": os.path.join(t, "reg-personal"), "decisions_path": os.path.join(t, "d-p.json"),
         "mail_dir": dirs["personal"], "bus_path": os.path.join(t, "bus-personal.sqlite3"),
         "user_dir": os.path.join(t, "u-p"), "root_cwd": t, "panel_port": 18790,
         "term_port": 18791}]}
    with open(os.path.join(t, "instances.json"), "w") as handle:
        json.dump(cfg, handle)
    for jid, name in ((WORK_W, "work"), (PERS_W, "personal")):
        os.makedirs(os.path.join(t, "jobs", jid), exist_ok=True)
        with open(os.path.join(t, "jobs", jid, "orch-instance"), "w") as handle:
            handle.write(name + "\n")
    return dirs


class InstanceIsolationTest(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.mkdtemp(prefix="case-", dir=_TMP)
        self.dirs = _config(self.t)
        env = {"ORCH_INSTANCES_FILE": os.path.join(self.t, "instances.json"), "ORCH_JOBS_DIR": os.path.join(self.t, "jobs"),
               "ORCH_MAIL_UNASSIGNED_DIR": os.path.join(self.t, "mail-unassigned"),
               "ORCH_INTENT_FILE": os.path.join(self.t, "intent.json"), "ORCH_SESSIONS_DIR": os.path.join(self.t, "sessions"),
               "ORCH_QUEUE_DIR": os.path.join(self.t, "queue")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        for key in ("ORCH_MAIL_DIR", "ORCH_INSTANCE", "PANEL_ORCH_INSTANCE"):
            os.environ.pop(key, None)
        om = panel.panel_mail.om
        self.work = om.put("# work 報告\n", "report", WORK_W, "orch", "work 的", ref="#1")[0]
        self.pers = om.put("# personal 報告\n", "report", PERS_W, "orch", "personal 的", ref="#1")[0]
        self.hw = om.put("hwmon 長訊息\n第二行\n", "fyi", "hwmon", "orch", "硬體", instance="work")[0]

    def as_panel(self, name):
        os.environ.pop("ORCH_MAIL_DIR", None)
        os.environ["PANEL_ORCH_INSTANCE"] = name
        path, why = panel._bind_mail_store()
        self.assertEqual(path, self.dirs[name], why)
        return {m["id"]: m for m in panel.panel_mail.listing()["mails"]}

    def test_work_panel_sees_only_work(self):
        rows = self.as_panel("work")
        self.assertIn(self.work["id"], rows)
        self.assertNotIn(self.pers["id"], rows)                                  # 隔離
        self.assertNotIn(self.hw["id"], rows)                                    # 硬體不進報告清單
        self.assertEqual(panel.panel_mail.listing()["hardware"], 1)

    def test_personal_panel_sees_only_personal(self):
        rows = self.as_panel("personal")
        self.assertEqual(list(rows), [self.pers["id"]])

    def test_decision_link_does_not_cross_instances(self):
        """work 的決策（session＋ref 跟 personal 的報告一樣）不能連到 personal 的報告。"""
        self.as_panel("work")
        d = {"id": "e" * 12, "links": [], "session": PERS_W, "ref": "#1"}
        self.assertEqual(panel.panel_mail.link_for(d), (None, ""))
        d_work = {**d, "session": WORK_W}
        self.assertEqual(panel.panel_mail.link_for(d_work)[0], self.work["id"])    # 對照：自己實例的照常連上

    def test_event_bus_bound_per_instance(self):
        """事件匯流同理：personal 面板的「回覆 X」／task 事件不寫進 work 的 DB。"""
        for name in ("work", "personal"):
            os.environ.pop("EVENT_BUS_DB", None)
            self.as_panel(name)
            self.assertEqual(os.environ["EVENT_BUS_DB"], os.path.join(self.t, f"bus-{name}.sqlite3"))
            self.assertEqual(panel.tracking_bus.bus.db_path(), os.environ["EVENT_BUS_DB"])

    def test_explicit_env_wins(self):
        os.environ["ORCH_MAIL_DIR"] = os.path.join(self.t, "explicit")
        self.assertEqual(panel._bind_mail_store(), (os.environ["ORCH_MAIL_DIR"], "ORCH_MAIL_DIR"))

    def test_no_instance_config_keeps_legacy(self):
        os.environ["ORCH_INSTANCES_FILE"] = os.path.join(self.t, "nope.json")
        os.environ.pop("ORCH_MAIL_DIR", None)
        path, why = panel._bind_mail_store()
        self.assertIsNone(path)
        self.assertIn("舊的單一倉", why)
        self.assertNotIn("ORCH_MAIL_DIR", os.environ)


if __name__ == "__main__":
    unittest.main()
