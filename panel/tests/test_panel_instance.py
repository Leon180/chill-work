#!/usr/bin/env python3
"""多 orchestrator 實例：面板只畫本實例的 worker（panel_instance.py 與 _snap 的接點）。

跑法：python3 -m unittest tests/test_panel_instance.py

`instances` 用假模組（放進 sys.modules）：真的 instances.py 在 dispatch skill 裡，
由 install-multi-orch.sh 套 patch 後才存在，面板測試不依賴它是否已安裝。
隔離同 test_panel_orch.py：登記檔／jobs／tracking／notes 全指到暫存，不碰真的 ~/.claude。
每一組「濾掉」都配一個「留下」的對照組。
"""
import os
import socket
import sys
import tempfile
import types
import unittest
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="panel-instance-test-",
                        dir=os.path.join(os.environ["CLAUDE_JOB_DIR"], "tmp")
                        if os.environ.get("CLAUDE_JOB_DIR") else None)
# setdefault＋延後 import panel：test_panel_csp.py 講過，panel 的模組層路徑常數由**第一個**
# import 它的測試模組鎖定。這支按字母排在 test_panel_orch 前面，若在這裡 import panel
# 就會把它的暫存登記檔換掉（實測 30 條失敗）。單獨跑時這些預設值才生效。
for _key, _value in {"PANEL_ORCH_REGISTRY": os.path.join(_TMP, "dispatch-orchestrators"),
                     "PANEL_NOTES_PATH": os.path.join(_TMP, "notes", "panel-notes.json"),
                     "PANEL_TRACKING_DIR": os.path.join(_TMP, "tracking"),
                     "PANEL_PROJECTS_DIR": os.path.join(_TMP, "projects"),
                     "PANEL_JOBS_DIR": os.path.join(_TMP, "jobs"),
                     "PANEL_HEADLESS": "1"}.items():
    os.environ.setdefault(_key, _value)
os.environ.pop("PANEL_ORCH_INSTANCE", None)
if "PANEL_PORT" not in os.environ:
    with socket.socket() as _s:
        _s.bind(("127.0.0.1", 0))
        os.environ["PANEL_PORT"] = str(_s.getsockname()[1])

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import panel_instance   # noqa: E402


def _panel():
    import panel
    assert panel.panel_orch.REGISTRY != os.path.expanduser("~/.claude/dispatch-orchestrators"), \
        "測試不准讀 Leon 真的 orchestrator 登記檔"
    return panel

OWNER = {"aaaaaaa1": "personal", "bbbbbbb2": "work", "ccccccc3": "work"}   # 沒列到的＝work
CFG = os.path.join(_TMP, "orch-instances.json")


def _fake_instances(config_exists=True, broken=False):
    mod = types.ModuleType("instances")
    mod.DEFAULT_NAME = "work"
    mod.config_path = lambda: CFG if config_exists else os.path.join(_TMP, "absent.json")

    class InstanceConfigError(ValueError):
        pass

    def load(path=None):
        if broken:
            raise InstanceConfigError("壞掉的設定")
        return [{"name": "work"}, {"name": "personal"}]

    def get(name, specs=None):
        if name not in {s["name"] for s in specs or load()}:
            raise KeyError(name)
        return {"name": name}

    def filter_rows(rows, name, key="id", specs=None):
        return [r for r in rows if OWNER.get(str(r.get(key))[:8], "work") == name]

    mod.InstanceConfigError = InstanceConfigError
    mod.load, mod.get, mod.filter_rows = load, get, filter_rows
    # 2026-10-15 嚴格歸屬：沒列在 OWNER 的＝歸不到（不再默默算 work）
    mod.instance_of_strict = lambda jid, specs=None: OWNER.get(str(jid)[:8])
    mod.orchestrator_ids = lambda specs=None: {"149c7ad6", "23ba5310"}
    return mod


class _Base(unittest.TestCase):
    def use(self, instance=None, **fake):
        env = {"PANEL_ORCH_INSTANCE": instance} if instance else {}
        patches = [mock.patch.dict(sys.modules, {"instances": _fake_instances(**fake)}),
                   mock.patch.dict(os.environ, env)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        if not instance:
            os.environ.pop("PANEL_ORCH_INSTANCE", None)
        with open(CFG, "w") as handle:
            handle.write("{}")


ROWS = [{"id": "aaaaaaa1"}, {"id": "bbbbbbb2"}, {"id": "ddddddd4"}]


class NameTest(_Base):
    def test_no_env_no_config_means_no_filtering(self):
        self.use(config_exists=False)
        self.assertIsNone(panel_instance.name())
        rows, err = panel_instance.filter_rows(ROWS)
        self.assertEqual(rows, ROWS)
        self.assertIsNot(rows, ROWS)
        self.assertEqual(err, "")

    def test_config_without_env_means_work(self):
        self.use()
        self.assertEqual(panel_instance.name(), "work")
        ids = [r["id"] for r in panel_instance.filter_rows(ROWS)[0]]
        self.assertEqual(ids, ["bbbbbbb2", "ddddddd4"])      # 沒標記的 ddddddd4 歸 work

    def test_env_selects_instance(self):
        self.use("personal")
        self.assertEqual([r["id"] for r in panel_instance.filter_rows(ROWS)[0]], ["aaaaaaa1"])

    def test_unknown_instance_is_error_not_silent_work(self):
        self.use("ghost")
        rows, err = panel_instance.filter_rows(ROWS)
        self.assertEqual(rows, ROWS)
        self.assertIn("實例設定有誤", err)

    def test_broken_config_shows_all_with_error(self):
        self.use("personal", broken=True)
        rows, err = panel_instance.filter_rows(ROWS)
        self.assertEqual(len(rows), 3)
        self.assertIn("沒有過濾", err)

    def test_missing_instances_module_shows_all_with_error(self):
        with mock.patch.dict(os.environ, {"PANEL_ORCH_INSTANCE": "personal"}), \
             mock.patch.dict(sys.modules, {"instances": None}):
            rows, err = panel_instance.filter_rows(ROWS)
        self.assertEqual(len(rows), 3)
        self.assertIn("instances.py", err)


class DecisionsTest(_Base):
    def test_foreign_session_dropped_unsessioned_kept(self):
        self.use("personal")
        rows = [{"id": "d1", "session": "aaaaaaa1"}, {"id": "d2", "session": "bbbbbbb2"}, {"id": "d3"}]
        kept, err = panel_instance.filter_decisions(rows)
        self.assertEqual([r["id"] for r in kept], ["d1", "d3"])
        self.assertEqual(err, "")


class OrchestratorGuardTest(_Base):
    def test_other_instances_orchestrators_are_refused(self):
        self.use("personal")
        panel = _panel()
        with mock.patch.object(panel.panel_orch, "ids", return_value={"149c7ad6"}):
            ids = panel._orchestrator_ids()
        self.assertIn("23ba5310", ids)       # work 的 orchestrator：從 personal 面板也不能 stop
        self.assertIn("149c7ad6", ids)


def _agent(jid):
    return {"id": jid, "name": f"cat-{jid}", "tokens": 0, "detail": "", "needs": "", "stale_h": 0}


class SnapTest(_Base):
    def snap(self):
        panel = _panel()
        working = [_agent("aaaaaaa1"), _agent("bbbbbbb2"), _agent("ddddddd4")]   # ddddddd4：沒標記
        blocked = [_agent("ccccccc3")]
        with mock.patch.object(panel.inbox, "closed", return_value={}), \
             mock.patch.object(panel.inbox, "working", return_value=working), \
             mock.patch.object(panel.inbox, "collect", return_value=blocked), \
             mock.patch.object(panel.inbox, "stopped", return_value=[]), \
             mock.patch.object(panel.inbox, "_agents_all", return_value=[]), \
             mock.patch.object(panel.inbox, "errors", return_value=[]), \
             mock.patch.object(panel, "_settled", return_value=([], [], 0, 0)), \
             mock.patch.object(panel, "_liveness", side_effect=lambda rows, agents: (rows, "")), \
             mock.patch.object(panel, "_says", return_value=[]), \
             mock.patch.object(panel.panel_inbox, "annotate", side_effect=lambda rows: rows), \
             mock.patch.object(panel.panel_next_action, "annotate", side_effect=lambda rows, job: rows), \
             mock.patch.object(panel, "_mark_dispatcher"), \
             mock.patch.object(panel.panel_orch, "ids", return_value=set()), \
             mock.patch.object(panel.capacity, "admit", return_value=(True, "ok", {})) as admit:
            return panel._snap(), admit

    def test_personal_board_only_has_personal_cats_and_counts_match(self):
        self.use("personal")
        out, admit = self.snap()
        self.assertEqual([c["id"] for c in out["cats"]], ["aaaaaaa1"])
        self.assertEqual(sum(out["groups"]["counts"].values()), 1)
        self.assertEqual({k: out["instance"][k] for k in ("name", "filtering", "error")},
                         {"name": "personal", "filtering": True, "error": ""})
        self.assertIn("warn", out["instance"]["permission"])          # auto 模式提醒（test_panel_automode.py）
        admit.assert_called_with(instance="personal", agents=[])

    def test_work_board_keeps_work_untagged_goes_to_unattributed(self):
        """2026-10-15 起：沒標記的不再畫在 work 的主清單（personal 早期的 worker 就是這樣混進來的），另列 unattributed。"""
        self.use("work")
        out, _ = self.snap()
        self.assertEqual(sorted(c["id"] for c in out["cats"]), ["bbbbbbb2", "ccccccc3"])
        self.assertEqual([u["id"] for u in out["groups"]["unattributed"]], ["ddddddd4"])
        self.assertEqual(sum(out["groups"]["counts"].values()), 2)                     # 數字只算主清單

    def test_legacy_board_unfiltered_and_admit_called_without_instance(self):
        self.use(config_exists=False)
        out, admit = self.snap()
        self.assertEqual(len(out["cats"]), 4)
        admit.assert_called_with()
        self.assertFalse(out["instance"]["filtering"])


if __name__ == "__main__":
    unittest.main()
