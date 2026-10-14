#!/usr/bin/env python3
"""J6：panel.merge_mode 決定面板能不能「本機合併＋重啟」進 main（A4 panel_merge_restart）。

- "pr"   ：A4 一律擋，提示走 PR；只在本機合併的豁免（verify_rules.LOCAL_MERGE_REPOS）也關掉。
- "local"：保留舊行為（A4 照 target／模擬合併判；豁免照 repo＋local_git_dir 判）。
- 沒設   ：等同 "pr"（fail closed）。
- 對照組：把 A4 的 merge_mode 檢查拿掉（＝修正前的程式），"pr" 情境必須判不出擋。

端到端（真 git、stub gh）的同一組情境在 test_next_action 21／21e／21f／21g 與 test_k2b R15。
跑法：python3 test_panel_merge_mode.py（需先有 config.json；CI 從 config.example.json 複製）
"""
import importlib.util
import os
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import config  # noqa: E402
import next_action  # noqa: E402
import verify_rules  # noqa: E402

PANEL = "Owner/panel"
GATE = '    if PANEL_MERGE_MODE != "local":\n        return _rule("A4.merge_mode", False'


def _fake_get(values):
    def get(path, default=None):
        return values.get(path, default)
    return get


def _panel_action():
    return {"action": "panel_merge_restart", "repo": PANEL, "branch": "fix/LeonLi/x", "base": "main",
            "head_sha": "a" * 40, "claims_ref": "CLAIMS.jsonl"}


def _fake_git(worktree, *args):
    if args[:2] == ("rev-parse", "--verify"):
        return 0, "b" * 40, ""
    if args[0] == "merge-tree":
        return 0, "c" * 40, ""
    raise AssertionError(f"非預期的 git 呼叫：{args}")


def _run_panel(module, mode):
    with mock.patch.object(module, "PANEL_REPO", PANEL), \
         mock.patch.object(module, "PANEL_MERGE_MODE", mode), \
         mock.patch.object(module, "_git", _fake_git):
        return module.checks_panel(_panel_action(), "/nowhere", 0, {"pins": [], "prior": []})


def _pre_fix_module():
    """修正前的 next_action：A4 的 merge_mode 檢查拿掉，其餘逐字相同。"""
    with open(os.path.join(HERE, "next_action.py"), encoding="utf-8") as handle:
        source = handle.read()
    assert source.count(GATE) == 1, "對照組錨點不唯一或不存在"
    spec = importlib.util.spec_from_loader("next_action_pre_fix", loader=None)
    module = importlib.util.module_from_spec(spec)
    exec(compile(source.replace(GATE, GATE.replace('PANEL_MERGE_MODE != "local"', "False")),
                 "next_action_pre_fix", "exec"), module.__dict__)
    return module


class MergeModeSetting(unittest.TestCase):
    def test_pr(self):
        with mock.patch.object(config, "get", _fake_get({"panel.merge_mode": "pr"})):
            self.assertEqual(verify_rules.panel_merge_mode(), "pr")

    def test_local(self):
        with mock.patch.object(config, "get", _fake_get({"panel.merge_mode": "local"})):
            self.assertEqual(verify_rules.panel_merge_mode(), "local")

    def test_unset_defaults_to_pr(self):
        with mock.patch.object(config, "get", _fake_get({})):
            self.assertEqual(verify_rules.panel_merge_mode(), "pr")

    def test_unknown_value_is_pr(self):
        for value in ("LOCAL", "yes", True, 1):
            with mock.patch.object(config, "get", _fake_get({"panel.merge_mode": value})):
                self.assertEqual(verify_rules.panel_merge_mode(), "pr", value)

    def test_missing_config_is_pr(self):
        with mock.patch.object(config, "get", side_effect=RuntimeError("讀不到 dispatch config")):
            self.assertEqual(verify_rules.panel_merge_mode(), "pr")


class LocalMergeExemption(unittest.TestCase):
    BASE = {"panel.repo": "Owner/Panel", "panel.local_git_dir": "~/panel/.git"}

    def table(self, extra):
        with mock.patch.object(config, "get", _fake_get({**self.BASE, **extra})):
            return verify_rules._local_merge_repos()

    def test_pr_has_no_exemption(self):
        self.assertEqual(self.table({"panel.merge_mode": "pr"}), {})

    def test_unset_has_no_exemption(self):
        self.assertEqual(self.table({}), {})

    def test_local_keeps_exemption(self):
        self.assertEqual(self.table({"panel.merge_mode": "local"}), {"owner/panel": "~/panel/.git"})


class PanelMergeRestart(unittest.TestCase):
    def _mode_rule(self, rules):
        return next(r for r in rules if r["rule"] == "A4.merge_mode")

    def test_pr_blocks_and_points_at_pr(self):
        rules = _run_panel(next_action, "pr")
        rule = self._mode_rule(rules)
        self.assertIs(rule["ok"], False)
        self.assertIn("只能走 PR", rule["evidence"])
        self.assertNotIn("A4.merge_sim", [r["rule"] for r in rules])

    def test_local_keeps_old_behaviour(self):
        rules = _run_panel(next_action, "local")
        self.assertTrue(all(r["ok"] is True for r in rules), rules)
        self.assertIn("A4.merge_sim", [r["rule"] for r in rules])

    def test_unset_reads_as_pr(self):
        with mock.patch.object(config, "get", _fake_get({})):
            mode = verify_rules.panel_merge_mode()
        self.assertIs(self._mode_rule(_run_panel(next_action, mode))["ok"], False)

    def test_control_pre_fix_lets_pr_through(self):
        """對照組：修正前的程式在 pr 情境沒有任何一條擋——證明上面的斷言抓得到這個 bug。"""
        rules = _run_panel(_pre_fix_module(), "pr")
        self.assertTrue(all(r["ok"] is True for r in rules), rules)
        self.assertIn("A4.merge_sim", [r["rule"] for r in rules])   # 修正前會一路走到模擬合併＝ready


if __name__ == "__main__":
    unittest.main()
