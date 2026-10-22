#!/usr/bin/env python3
"""F2（CUTOVER-PLAN §4）：v2 worker 樣板的 hook 路徑一律走 {home}。

2026-10-14 前 Stop hook 寫死 /Users/me/.claude/hooks/deliver-inbox.sh（37b24b1 修掉）→ 裝到 live
後 v2 worker 收不到 inbox。dispatch 那份樣板由 dispatch/test_config.py 守；這裡守 orchestrator 這份。

跑法：python3 test_template_home.py
"""
import json
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


def _commands(data):
    """`_comment_*` 鍵（字串）不是 hook 事件，略過（dispatch 那份樣板早就這樣用）。"""
    return [h["command"] for rows in (data.get("hooks") or {}).values() if isinstance(rows, list)
            for row in rows for h in row.get("hooks") or []]


class OrchTemplateHome(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(HERE, "worker-settings.template.json"), encoding="utf-8") as handle:
            self.data = json.load(handle)

    def test_all_hook_paths_use_home(self):
        cmds = _commands(self.data)
        self.assertTrue(cmds)
        for cmd in cmds:
            with self.subTest(cmd=cmd):
                self.assertIn("{home}/", cmd)
                self.assertNotIn("/Users/", cmd)

    def test_stop_delivers_inbox(self):
        stops = [h["command"] for r in self.data["hooks"]["Stop"] for h in r["hooks"]]
        self.assertIn("{home}/.claude/hooks/deliver-inbox.sh", stops)


if __name__ == "__main__":
    unittest.main()
