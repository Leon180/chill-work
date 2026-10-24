#!/usr/bin/env python3
"""給 worker／orchestrator 照著跑的指令，不准再指到 `~/orchestrator` 底下的舊程式碼。

跑法：python3 test_no_legacy_orch_paths.py

B 之後 `~/orchestrator` 只剩工作區（hwmon 狀態、orch-work 的舊 cwd），裡面的 .py 是 cutover 前的舊版；
option C 會把 work 的家搬走（PLAN-option-c）。worker-contract 每一次派工都整份貼進 prompt，
寫著 `python3 ~/orchestrator/orch_mail.py` 就等於每支 worker 都在跑舊的指標倉。
"""
import os
import re
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 這些檔案的文字會被原樣交給 session 執行（或印給人照抄）。
FILES = ["dispatch/worker-contract.md", "panel/tracking_bus.py", "dispatch/dispatch.sh"]
LEGACY = re.compile(r"~/orchestrator/[\w.-]+\.(py|sh)")


class NoLegacyOrchPaths(unittest.TestCase):
    def test_instructions_point_at_the_release(self):
        hits = []
        for rel in FILES:
            with open(os.path.join(REPO, rel), encoding="utf-8") as handle:
                for n, line in enumerate(handle, 1):
                    if LEGACY.search(line):
                        hits.append(f"{rel}:{n}: {line.strip()[:120]}")
        self.assertEqual(hits, [], "\n".join(hits))


if __name__ == "__main__":
    unittest.main()
