"""panel_next_action：交件／等你回覆的那幾支，附上 `next_action.py check` 的判定。

跑法：python3 -m unittest tests/test_panel_next_action.py

注意力研究 R2（綜合 X5）：「跑一行指令」與「選 schema A 還是 B」排在同一個桶，你得自己分。
`NEXT_ACTION.json` 的前提早就有程式在驗（`next_action.py check`），面板只是沒拿它來標。
這裡只**標**，不執行——面板沒有任何會跑那個動作的端點（R2 ⚠️3）。

每一條配對照組；假的 check 腳本由環境變數指定，不碰真的 skill 目錄。
"""
import json
import os
import stat
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import panel_next_action as pna  # noqa: E402

_TMP = tempfile.mkdtemp(prefix="panel-next-action-test-",
                        dir=os.path.join(os.environ["CLAUDE_JOB_DIR"], "tmp")
                        if os.environ.get("CLAUDE_JOB_DIR") else None)


def fake_script(body):
    """寫一支假的 next_action.py：`body` 是它印出的 JSON 與結束碼，並記下被叫了幾次。"""
    path = os.path.join(tempfile.mkdtemp(dir=_TMP), "next_action.py")
    log = path + ".calls"
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("import json, sys\n"
                 f"open({log!r}, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
                 f"out, rc = {body!r}\n"
                 "print(out)\nsys.exit(rc)\n")
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)
    return path, log


def calls(log):
    if not os.path.exists(log):
        return []
    with open(log, encoding="utf-8") as fh:
        return fh.read().splitlines()


def check_output(summary, rules, actions=("panel_merge_restart",)):
    return json.dumps({"job": "x", "summary": summary, "worktree": "/abs/secret/path",
                       "display_summary": "worker 自由文字 <img src=x>",
                       "actions": [{"action": a, "repo": "example-org/cat-cafe-panel", "branch": "b",
                                    "head_sha": "0" * 40, "claims_ref": "CLAIMS.jsonl"} for a in actions],
                       "rules": [{"rule": r, "ok": ok, "evidence": "/abs/secret/path 的證據"} for r, ok in rules]})


class Base(unittest.TestCase):
    def setUp(self):
        pna.CACHE.clear()
        self.wt = tempfile.mkdtemp(dir=_TMP)
        self.jobs = {"aaaa0001": {"worktreePath": self.wt}}

    def job_of(self, jid):
        return self.jobs.get(jid)

    def write_next_action(self):
        with open(os.path.join(self.wt, "NEXT_ACTION.json"), "w") as fh:
            fh.write('{"version":1,"actions":[]}')

    def rows(self, group="delivered"):
        return [{"id": "aaaa0001", "group": group}]

    def annotate(self, script, rows=None, now=None):
        return pna.annotate(rows or self.rows(), self.job_of, script=script, sync=True, now=now)


class VerdictTest(Base):
    def test_ready_blocked_unknown_come_from_the_exit_code(self):
        self.write_next_action()
        for rc, summary, want in ((0, "ready", "ready"), (1, "blocked", "blocked"), (2, "unknown", "unknown")):
            pna.CACHE.clear()
            script, _ = fake_script((check_output(summary, [("A1.verify", rc == 0)]), rc))
            got = self.annotate(script)[0]["next_action"]
            self.assertEqual(got["verdict"], want, rc)

    def test_failed_and_unknown_rules_are_named(self):
        self.write_next_action()
        script, _ = fake_script((check_output("blocked", [("A0.job", True), ("A1.verify", False),
                                                          ("A1.clean_worktree", False), ("A0.repo", None)]), 1))
        got = self.annotate(script)[0]["next_action"]
        self.assertEqual(got, {"verdict": "blocked", "actions": ["panel_merge_restart"],
                               "failed": ["A1.verify", "A1.clean_worktree"], "unknown": ["A0.repo"]})

    def test_only_closed_identifiers_reach_the_page(self):
        """證據字串、worktree 路徑、worker 的自由文字摘要一律不送（PANEL-XSS-AUDIT：只用計數與判定）。"""
        self.write_next_action()
        script, _ = fake_script((check_output("blocked", [("A1.verify", False), ("<img src=x>", False)],
                                              actions=("panel_merge_restart", "rm -rf /")), 1))
        got = json.dumps(self.annotate(script)[0]["next_action"], ensure_ascii=False)
        for leak in ("/abs/secret/path", "證據", "worker 自由文字", "<img", "rm -rf"):
            self.assertNotIn(leak, got)
        self.assertIn("A1.verify", got, "對照組：合法的規則名照送")

    def test_verdict_disagreeing_with_exit_code_is_unknown(self):
        """結束碼說 ready、JSON 說 blocked：驗證器自己不一致，就是驗不動（D3：壞掉要看得出是壞掉）。"""
        self.write_next_action()
        script, _ = fake_script((check_output("blocked", [("A1.verify", False)]), 0))
        self.assertEqual(self.annotate(script)[0]["next_action"]["verdict"], "unknown")

    def test_garbage_output_is_unknown_not_ready(self):
        self.write_next_action()
        script, _ = fake_script(("not json", 0))
        self.assertEqual(self.annotate(script)[0]["next_action"]["verdict"], "unknown")
        pna.CACHE.clear()
        self.assertEqual(self.annotate("/nonexistent/next_action.py")[0]["next_action"]["verdict"], "unknown",
                         "腳本不存在也是驗不動，不是沒有")


class ScopeTest(Base):
    def test_only_rows_with_a_next_action_file_are_checked(self):
        script, log = fake_script((check_output("ready", [("A1.verify", True)]), 0))
        got = self.annotate(script)[0]
        self.assertNotIn("next_action", got)
        self.assertEqual(calls(log), [], "沒有檔案就不跑 check")
        self.write_next_action()
        self.assertIn("next_action", self.annotate(script)[0], "對照組：有檔案就標")

    def test_only_waiting_and_delivered_are_checked(self):
        self.write_next_action()
        script, log = fake_script((check_output("ready", [("A1.verify", True)]), 0))
        for group in ("working", "closed", "stopped"):
            self.assertNotIn("next_action", self.annotate(script, self.rows(group))[0], group)
        self.assertEqual(calls(log), [])
        for group in ("waiting", "delivered"):
            pna.CACHE.clear()
            self.assertIn("next_action", self.annotate(script, self.rows(group))[0], group)

    def test_job_without_worktree_is_skipped(self):
        self.jobs = {"aaaa0001": {}}
        script, log = fake_script((check_output("ready", []), 0))
        self.assertNotIn("next_action", self.annotate(script)[0])
        self.jobs = {}
        self.assertNotIn("next_action", self.annotate(script)[0])
        self.assertEqual(calls(log), [])

    def test_rows_are_not_mutated(self):
        self.write_next_action()
        script, _ = fake_script((check_output("ready", [("A1.verify", True)]), 0))
        rows = self.rows()
        self.annotate(script, rows)
        self.assertEqual(rows, [{"id": "aaaa0001", "group": "delivered"}])


class CacheTest(Base):
    def test_cached_within_ttl_rechecked_after_ttl_or_file_change(self):
        self.write_next_action()
        script, log = fake_script((check_output("ready", [("A1.verify", True)]), 0))
        t0 = time.time()
        self.annotate(script, now=t0)
        self.annotate(script, now=t0 + pna.TTL_S - 1)
        self.assertEqual(len(calls(log)), 1, "TTL 內只跑一次")
        self.annotate(script, now=t0 + pna.TTL_S + 1)
        self.assertEqual(len(calls(log)), 2, "過了 TTL 重跑")
        os.utime(os.path.join(self.wt, "NEXT_ACTION.json"), (t0 + 5000, t0 + 5000))
        self.annotate(script, now=t0 + pna.TTL_S + 2)
        self.assertEqual(len(calls(log)), 3, "檔案換過（mtime 變了）就重跑")
        self.assertEqual(calls(log)[0], "check aaaa0001")

    def test_background_mode_never_blocks_and_says_checking(self):
        """面板每幾秒輪詢一次 /api/state：check 放背景跑，第一輪標 checking，之後才有判定。"""
        self.write_next_action()
        script, log = fake_script((check_output("ready", [("A1.verify", True)]), 0))
        first = pna.annotate(self.rows(), self.job_of, script=script)[0]["next_action"]
        self.assertEqual(first, {"verdict": "checking"})
        for _ in range(100):
            got = pna.annotate(self.rows(), self.job_of, script=script)[0]["next_action"]
            if got["verdict"] != "checking":
                break
            time.sleep(0.05)
        self.assertEqual(got["verdict"], "ready")
        self.assertEqual(len(calls(log)), 1)


if __name__ == "__main__":
    unittest.main()
