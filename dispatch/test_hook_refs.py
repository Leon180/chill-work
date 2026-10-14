#!/usr/bin/env python3
"""F3（CUTOVER-PLAN §4）：settings 會引用到的每支 hook 都存在，而且是收斂後的那一份。

範圍：worker 樣板兩份＋使用者層 ~/.claude/settings.json 引用的那幾支（方案 A 下經 symlink 解析進
dispatch/）。同名檔若也在 repo 根目錄 hooks/，兩份必須逐位元相同。不碰 ~/.claude。

跑法：python3 test_hook_refs.py
"""
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
ORCH = os.path.join(REPO, "orchestrator")

# 使用者層 ~/.claude/settings.json 引用的 hook（live 2026-10-14 實讀；graft 的 helpers 不歸 chill 管）。
# 切到方案 A 後這些路徑會經 symlink 解析進 dispatch/，少一支就是所有 session 的 hook 都壞。
USER_SETTINGS_HOOKS = (
    "{home}/.claude/hooks/block-dangerous-git.sh",
    "{home}/.claude/hooks/block-cd.sh",
    "{home}/.claude/hooks/deliver-inbox.sh",
    "{home}/.claude/skills/dispatch/hooks/notification.py",
    "{home}/.claude/skills/dispatch/hooks/permission_request.py",
    "{home}/.claude/skills/dispatch/hooks/stop.py",
    "{home}/.claude/skills/dispatch/hooks/user_prompt.py",
)

HOOK_REF = re.compile(r"\{home\}/\.claude/(hooks|skills/dispatch)/([\w./-]+)")


def _read(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


class HookReferencesResolve(unittest.TestCase):
    def _refs(self):
        refs = set(USER_SETTINGS_HOOKS)
        for tpl in (os.path.join(HERE, "worker-settings.template.json"),
                    os.path.join(ORCH, "worker-settings.template.json")):
            found = HOOK_REF.findall(_read(tpl))
            self.assertTrue(found, f"{tpl} 沒有任何 hook 引用——正規式壞了？")
            refs.update(f"{{home}}/.claude/{a}/{b}" for a, b in found)
        return sorted(refs)

    @staticmethod
    def _local(ref):
        """~/.claude/hooks/X 在 live 是指向 skills/dispatch/hooks/X 的 symlink；skills/dispatch → dispatch/。"""
        kind, rest = HOOK_REF.search(ref).groups()
        return os.path.join(HERE, "hooks", rest) if kind == "hooks" else os.path.join(HERE, rest)

    def test_every_referenced_hook_exists(self):
        for ref in self._refs():
            with self.subTest(ref=ref):
                path = self._local(ref)
                self.assertTrue(os.path.isfile(path), f"{ref} → {path} 不存在")
                if path.endswith(".sh"):
                    self.assertTrue(os.access(path, os.X_OK), f"{path} 不可執行")

    def test_referenced_hooks_match_root_copy(self):
        for ref in self._refs():
            path = self._local(ref)
            root_copy = os.path.join(REPO, "hooks", os.path.basename(path))
            if os.path.dirname(path) != os.path.join(HERE, "hooks") or not os.path.exists(root_copy):
                continue
            with self.subTest(ref=ref):
                with open(path, "rb") as a, open(root_copy, "rb") as b:
                    self.assertEqual(a.read(), b.read(), f"{path} 與 {root_copy} 不同")

    def test_deliver_inbox_is_pointer_version(self):
        """方案 A 換過去拿到的 deliver-inbox 必須是有 orch-mail 指標投遞的新版（CUTOVER-PLAN §1.2）。"""
        self.assertIn("orch_mail", _read(os.path.join(HERE, "hooks", "deliver-inbox.sh")))

    def test_git_guard_has_strict_mode(self):
        self.assertIn("CHILL_GUARD_STRICT", _read(os.path.join(HERE, "hooks", "block-dangerous-git.sh")))


if __name__ == "__main__":
    unittest.main()
