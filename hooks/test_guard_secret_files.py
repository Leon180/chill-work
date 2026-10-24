#!/usr/bin/env python3
"""guard-secret-files.py 的正反案例：舊 content-farm .env guard 的全部案例，加上它誤擋過的形狀。

跑法：python3 test_guard_secret_files.py（hooks/guard-secret-files.test.sh 會叫它）
保護範圍是暫存目錄裡的假 content-farm（含一個 worktree），設定用 CHILL_SECRET_GUARD_CONFIG 指過去，
不讀真的 ~/.chill-work。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
HOOK = os.path.join(HERE, "guard-secret-files.py")


class Guard(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = os.path.realpath(tempfile.mkdtemp(prefix="secretguard-"))
        cls.cf = os.path.join(cls.tmp, "project", "content-farm")
        cls.wt = os.path.join(cls.cf, ".claude", "worktrees", "cf-x")
        cls.other = os.path.join(cls.tmp, "project", "chill-work")
        for d in (os.path.join(cls.cf, "src"), os.path.join(cls.cf, "docs"), cls.wt, os.path.join(cls.other, "docs")):
            os.makedirs(d)
        for path, text in ((os.path.join(cls.cf, ".env"), "CF_PEXELS_API_KEY=s3cret\nCF_MLX_VIDEO_HOME=/x\n"),
                           (os.path.join(cls.wt, ".env"), "X=1\n"), (os.path.join(cls.cf, ".env.example"), "X=\n"),
                           (os.path.join(cls.other, ".env"), "Y=1\n")):
            with open(path, "w") as handle:
                handle.write(text)
        cls.config = os.path.join(cls.tmp, "config.json")
        with open(cls.config, "w") as handle:
            json.dump({"guards": {"secret_files": [{"root": cls.cf, "names": [".env"], "append_only": True}]}}, handle)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, True)

    def run_hook(self, tool, params, cwd=None, config=None):
        payload = {"tool_name": tool, "tool_input": params, "cwd": cwd or self.tmp}
        env = {**os.environ, "CHILL_SECRET_GUARD_CONFIG": config or self.config}
        return subprocess.run([sys.executable, HOOK], input=json.dumps(payload), capture_output=True, text=True,
                              env=env).returncode

    def blocks(self, tool, params, cwd=None):
        return self.run_hook(tool, params, cwd) == 2

    def test_reads_and_overwrites_are_blocked(self):
        cf, wt = self.cf, self.wt
        cases = [
            ("Bash", {"command": f"cat {cf}/.env"}, None),
            ("Bash", {"command": f"head -5 {cf}/.env"}, None),
            ("Bash", {"command": f"sed -n 1,5p {cf}/.env"}, None),
            ("Bash", {"command": f"awk -F= '{{print $2}}' {cf}/.env"}, None),
            ("Bash", {"command": f"source {cf}/.env && echo $CF_PEXELS_API_KEY"}, None),
            ("Bash", {"command": "grep PEXELS .env"}, cf),
            ("Bash", {"command": f"python3 -c \"print(open('{cf}/.env').read())\""}, None),
            ("Bash", {"command": "python3 -c \"print(open('.env').read())\""}, cf),
            ("Bash", {"command": f"printf '\\nCF_NEW_API_KEY=abc\\n' >> {cf}/.env"}, None),
            ("Bash", {"command": f"printf '\\nCF_MLX_VIDEO_HOME=/x\\n' >> {cf}/.env"}, None),
            ("Bash", {"command": f"grep -c '^X=' {cf}/.env; cat {cf}/.env"}, None),
            ("Bash", {"command": f"echo hi > {cf}/.env"}, None),
            ("Bash", {"command": "wc -c < .env"}, cf),
            ("Bash", {"command": f"cat {wt}/.env"}, None),
            ("Bash", {"command": "grep -rn KEY ."}, cf),
            ("Bash", {"command": f"bash -c 'cat {cf}/.env'"}, None),
            ("Bash", {"command": f"bash <<'X'\ncat {cf}/.env\nX"}, None),
            ("Bash", {"command": "python3 - <<X\nprint(open('.env').read())\nX"}, cf),
            ("Read", {"file_path": f"{cf}/.env"}, None),
            ("Read", {"file_path": f"{wt}/.env"}, None),
            ("Read", {"file_path": ".env"}, cf),
            ("Edit", {"file_path": f"{cf}/.env", "old_string": "a", "new_string": "b"}, None),
            ("Write", {"file_path": f"{cf}/.env", "content": "X=1"}, None),
            ("Grep", {"pattern": "KEY", "path": f"{cf}/.env"}, None),
            ("Grep", {"pattern": "KEY", "path": cf, "glob": ".env"}, None),
        ]
        for tool, params, cwd in cases:
            with self.subTest(tool=tool, params=params):
                self.assertTrue(self.blocks(tool, params, cwd), "漏放")

    def test_allowed_shapes_pass(self):
        cf, wt, other = self.cf, self.wt, self.other
        cases = [
            ("Bash", {"command": f"grep -c '^CF_MLX_VIDEO_HOME=' {cf}/.env"}, None),
            ("Bash", {"command": f"grep -oE '^[A-Z_][A-Z0-9_]*=' {cf}/.env | sed 's/=$//'"}, None),
            ("Bash", {"command": f"printf '\\n# note\\nCF_BRAND_NEW_FLAG=1\\n' >> {cf}/.env"}, None),
            ("Bash", {"command": f"{cf}/.venv/bin/python scripts/produce.py run --env-file {cf}/.env --until media"}, wt),
            ("Bash", {"command": f"ls {cf}/.env.example && cat {cf}/.env.example"}, None),
            ("Bash", {"command": "cat .env"}, other),                         # 不在保護範圍
            ("Bash", {"command": f"git -C {cf} status"}, None),
            ("Bash", {"command": f"ls -la {cf}"}, None),                     # 列目錄不印內容
            ("Read", {"file_path": f"{cf}/.env.example"}, None),
            ("Read", {"file_path": f"{cf}/README.md"}, None),
            ("Grep", {"pattern": "CF_", "path": f"{cf}/src"}, None),
        ]
        for tool, params, cwd in cases:
            with self.subTest(tool=tool, params=params):
                self.assertFalse(self.blocks(tool, params, cwd), "誤擋")

    def test_text_that_merely_mentions_the_name_is_not_a_read(self):
        """舊版只要字串裡有 .env 就擋：10/24 擋下了只是在文件裡搜尋「.env guard」字樣的 grep，
        也擋下了寫這支測試的 heredoc（同一天，這個 PR 自己踩到）。"""
        cf, other = self.cf, self.other
        cases = [
            ("Bash", {"command": "grep -n '.env guard' docs/DESIGN.md"}, other),
            ("Bash", {"command": f"grep -n '\\.env guard' {cf}/docs/notes.md"}, None),
            ("Bash", {"command": "grep -rn '.env guard' docs/"}, cf),          # docs/ 底下沒有 .env
            ("Bash", {"command": f"grep -rlE '\\.env' {self.tmp}/hooks {cf}"}, None),   # -l 只印檔名
            ("Bash", {"command": f"echo 'see content-farm/.env docs' && ls {cf}/src"}, None),
            ("Bash", {"command": "rg -n '\\.env' src"}, cf),
            ("Bash", {"command": f"cat > {self.tmp}/t.py <<'X'\nprintf 'CF_NEW_API_KEY=1' >> {cf}/.env\nX"}, None),
        ]
        for tool, params, cwd in cases:
            with self.subTest(params=params):
                self.assertFalse(self.blocks(tool, params, cwd), "誤擋")

    def test_recursive_grep_with_exclude_passes(self):
        self.assertFalse(self.blocks("Bash", {"command": "grep -rn KEY --exclude=.env ."}, self.cf))

    def test_no_rules_means_no_blocking(self):
        empty = os.path.join(self.tmp, "empty.json")
        with open(empty, "w") as handle:
            json.dump({}, handle)
        self.assertEqual(self.run_hook("Bash", {"command": f"cat {self.cf}/.env"}, config=empty), 0)

    def test_unparsable_input_is_blocked(self):
        proc = subprocess.run([sys.executable, HOOK], input="not json", capture_output=True, text=True,
                              env={**os.environ, "CHILL_SECRET_GUARD_CONFIG": self.config})
        self.assertEqual(proc.returncode, 2)

    def test_unbalanced_quotes_are_blocked(self):
        self.assertTrue(self.blocks("Bash", {"command": "cat '.env"}, self.cf))


if __name__ == "__main__":
    unittest.main()
