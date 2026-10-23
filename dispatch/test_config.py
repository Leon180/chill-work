#!/usr/bin/env python3
"""config.state_path：狀態檔前綴集中一處（cutover 時沿用舊檔的唯一開關）。

跑法：python3 test_config.py（需先有 config.json；CI 從 config.example.json 複製）
"""
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config  # noqa: E402


class StatePath(unittest.TestCase):
    def test_default_prefix_from_config_or_chill(self):
        with mock.patch.dict(os.environ, {"CHILL_STATE_PREFIX": ""}):
            got = config.state_path("board.json")
        expected_prefix = config.get("state.prefix", "chill")
        self.assertEqual(got, os.path.join(os.path.expanduser("~"), ".claude", f"{expected_prefix}-board.json"))

    def test_env_overrides_config(self):
        with mock.patch.dict(os.environ, {"CHILL_STATE_PREFIX": "legacy"}):
            self.assertTrue(config.state_path("pool.json").endswith(os.path.join(".claude", "legacy-pool.json")))

    def test_rejects_path_traversal_prefix(self):
        for bad in ("../x", "a/b", "a b", "~"):
            with mock.patch.dict(os.environ, {"CHILL_STATE_PREFIX": bad}):
                with self.assertRaises(RuntimeError):
                    config.state_path("pool.json")

    def test_modules_share_one_prefix(self):
        """搬到 state_path 的模組不得再自己寫死檔名（防回歸：抽取時就是各自改名才散掉的）。"""
        here = os.path.dirname(os.path.abspath(__file__))
        for name in ("board.py", "pool.py", "questions.py", "reconcile.py", "token_audit.py",
                     os.path.join("hooks", "_common.py")):
            with open(os.path.join(here, name), encoding="utf-8") as handle:
                text = handle.read()
            self.assertIn("state_path(", text, name)
            self.assertNotIn("example-board", text, name)


class WorkerSettingsTemplate(unittest.TestCase):
    """worker-settings.template.json：git 守門 fail-closed、路徑一律 {home}（不得有打包時誤換的 /Users/me）。"""

    def setUp(self):
        import json
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, "worker-settings.template.json"), encoding="utf-8") as handle:
            self.raw = handle.read()
        self.data = json.loads(self.raw)

    def test_no_scrubbed_home_paths(self):
        self.assertNotIn("/Users/me/", self.raw, "打包時把 {home} 換成了 /Users/me：裝到 live 後 hook 會指到不存在的檔")

    def test_git_guard_fail_closed_for_workers(self):
        rows = self.data["hooks"]["PreToolUse"]
        hooks = [h for r in rows if r.get("matcher") == "Bash" for h in r["hooks"]]
        guard = [h for h in hooks if h["command"].endswith("/.claude/hooks/block-dangerous-git.sh")]
        self.assertEqual(len(guard), 1)
        self.assertEqual(guard[0].get("onFailure"), "block")
        self.assertIn("CHILL_GUARD_STRICT=1", guard[0]["command"])
        self.assertTrue(guard[0]["command"].split()[-1].startswith("{home}/"))

    def test_task_store_denied_to_worker_tools(self):
        """第 1a 期：worker 的 Edit／Write 不能碰事件匯流與 spool（工具層；python 繞得過，見設計 §4.3 殘餘風險）。"""
        deny = self.data["permissions"]["deny"]
        for target in ("event-bus.sqlite3*", "task-spool.jsonl"):
            for tool in ("Edit", "Write"):
                self.assertIn(f"{tool}({{home}}/.claude/{target})", deny)

    def test_control_plane_has_no_hardcoded_home(self):
        """2026-10-14：打包時把家目錄換成 /Users/me 的地方，裝到 live 會讓 validator 拒絕所有派發、verify 找不到 repo。
        控制面程式一律用 {home}／expanduser，不得出現寫死的家目錄。"""
        here = os.path.dirname(os.path.abspath(__file__))
        for rel in ("dispatch.sh", "verify.py", "worker-settings.template.json",
                    os.path.join("..", "orchestrator", "orch.sh"),
                    os.path.join("..", "orchestrator", "worker-settings.template.json")):
            with open(os.path.join(here, rel), encoding="utf-8") as handle:
                self.assertNotIn("/Users/me/", handle.read(), rel)

    def test_skill_hooks_match_repo_hooks(self):
        """dispatch/hooks/ 是裝進 ~/.claude/skills/dispatch/hooks/ 的那份（live 的 ~/.claude/hooks/* 是指向它的 symlink）；
        repo 根目錄的 hooks/ 是改動與測試的地方。2026-10-14 兩份分岔：git 守門的嚴格模式（5a1bdea）與 deliver-inbox 的指標化
        （9f931ed）都只改了根目錄那份，照 skill 安裝等於沒裝。兩份必須逐位元組相同。"""
        here = os.path.dirname(os.path.abspath(__file__))
        root = os.path.join(here, os.pardir, "hooks")
        for name in sorted(os.listdir(os.path.join(here, "hooks"))):
            if not os.path.exists(os.path.join(root, name)):
                continue
            with open(os.path.join(here, "hooks", name), "rb") as a, open(os.path.join(root, name), "rb") as b:
                self.assertEqual(a.read(), b.read(), f"dispatch/hooks/{name} 與 hooks/{name} 不同")

    def test_every_repo_hook_is_installed_with_the_skill(self):
        """反向也要成立：根目錄 hooks/ 新增的檔（2026-10-15 deliver-interrupt.sh、inbox-lib.sh）沒複製進 dispatch/hooks/，
        live 的 symlink 就指不到。"""
        here = os.path.dirname(os.path.abspath(__file__))
        root = os.path.join(here, os.pardir, "hooks")
        missing = sorted(n for n in os.listdir(root) if not os.path.exists(os.path.join(here, "hooks", n)))
        self.assertEqual(missing, [])

    def test_interrupt_delivery_wired(self):
        """§5.7：PostToolUse 投遞 interrupt 訊息；SendMessage 不被權限類別扣住。"""
        cmds = [h["command"] for r in self.data["hooks"]["PostToolUse"] for h in r["hooks"]]
        self.assertIn("{home}/.claude/hooks/deliver-interrupt.sh", cmds)
        self.assertEqual(self.data["crossSessionInbound"], "accept")

    def test_stop_hooks_use_home(self):
        cmds = [h["command"] for r in self.data["hooks"]["Stop"] for h in r["hooks"]]
        self.assertTrue(all("{home}/" in c for c in cmds), cmds)


def _component_config(component):
    import importlib.util
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    spec = importlib.util.spec_from_file_location(f"{component}_config_pm", os.path.join(root, component, "config.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PermissionMode(unittest.TestCase):
    """auto 權限模式開關（DESIGN-stage-dag §5.1 第 6 項）：兩份 config 同一個 key、同一組環境變數，預設 auto。"""
    CLEAN = {"CHILL_PERMISSION_MODE": "", "DISPATCH_PERMISSION_MODE": ""}

    def each(self, values=None, env=None):
        for component in ("dispatch", "orchestrator"):
            module = _component_config(component)
            module._cache = values if values is not None else {}
            with mock.patch.dict(os.environ, {**self.CLEAN, **(env or {})}):
                yield component, module

    def test_default_is_auto(self):
        for component, module in self.each():
            self.assertEqual(module.permission_mode(), "auto", component)

    def test_config_then_env_override(self):
        cfg = {"worker": {"permission_mode": "acceptEdits"}}
        for component, module in self.each(cfg):
            self.assertEqual(module.permission_mode(), "acceptEdits", component)
        for component, module in self.each(cfg, {"DISPATCH_PERMISSION_MODE": "auto"}):
            self.assertEqual(module.permission_mode(), "auto", component)          # 舊的環境變數仍有效
        for component, module in self.each(cfg, {"CHILL_PERMISSION_MODE": "auto", "DISPATCH_PERMISSION_MODE": "acceptEdits"}):
            self.assertEqual(module.permission_mode(), "auto", component)          # 新的優先

    def test_rejects_other_modes(self):
        for bad in ({"worker": {"permission_mode": "bypassPermissions"}}, {"worker": {"permission_mode": "plan"}}):
            for component, module in self.each(bad):
                with self.assertRaises(ValueError, msg=component):
                    module.permission_mode()
        for component, module in self.each(env={"CHILL_PERMISSION_MODE": "bypassPermissions"}):
            with self.assertRaises(ValueError, msg=component):
                module.permission_mode()


if __name__ == "__main__":
    unittest.main(verbosity=1)
