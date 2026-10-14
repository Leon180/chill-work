#!/usr/bin/env python3
"""F4（CUTOVER-PLAN §4）：被 P2 scrub 成 example-org 常數的值，改從 config.json 讀；沒設就走安全預設。

next_action 的 REPO_OWNERS／PANEL_REPO／PR_AUTHOR 由 test_next_action 8c／8d／19b／21d 端到端守；
這裡守其餘的：verify_rules.LOCAL_MERGE_REPOS、record 的 CS 名單與 me id、backup.sh 拒跑、
SKILL.md 的 yaml 路徑，以及「程式碼裡不再有 example-org 當預設值」。

跑法：python3 test_config_constants.py（需先有 config.json；CI 從 config.example.json 複製）
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import config  # noqa: E402
import record  # noqa: E402
import verify_rules  # noqa: E402


def _fake_get(values):
    def get(path, default=None):
        return values.get(path, default)
    return get


class LocalMergeRepos(unittest.TestCase):
    def test_unset_means_no_exemption(self):
        with mock.patch.object(config, "get", _fake_get({})):
            self.assertEqual(verify_rules._local_merge_repos(), {})

    def test_repo_without_git_dir_means_no_exemption(self):
        with mock.patch.object(config, "get", _fake_get({"panel.repo": "Owner/panel"})):
            self.assertEqual(verify_rules._local_merge_repos(), {})

    def test_configured_repo_is_lowercased_like_repo_of(self):
        values = {"panel.repo": "Owner/Panel", "panel.local_git_dir": "~/panel/.git", "panel.merge_mode": "local"}
        with mock.patch.object(config, "get", _fake_get(values)):
            table = verify_rules._local_merge_repos()
        self.assertEqual(table, {"owner/panel": "~/panel/.git"})
        self.assertIn(verify_rules.repo_of("git@github.com:Owner/Panel.git"), table)

    def test_setting_survives_missing_config(self):
        with mock.patch.object(config, "get", side_effect=RuntimeError("讀不到 dispatch config")):
            self.assertEqual(verify_rules.setting("panel.repo", ""), "")


class RecordIdentity(unittest.TestCase):
    def test_me_id_prefers_scope_then_clickup(self):
        with mock.patch.object(config, "get", _fake_get({"scope.me_clickup_id": 11, "clickup.user_id": "22"})):
            self.assertEqual(record._me_id(), "11")
        with mock.patch.object(config, "get", _fake_get({"clickup.user_id": "22"})):
            self.assertEqual(record._me_id(), "22")

    def test_me_id_unset_is_empty_not_placeholder(self):
        with mock.patch.object(config, "get", _fake_get({})):
            self.assertEqual(record._me_id(), "")

    def test_empty_me_id_never_matches(self):
        task = {"name": "t", "assignees": [{"id": "", "username": "nobody"}]}
        with mock.patch.object(record, "_clickup", return_value=task), \
             mock.patch.object(record, "_comment_signals", return_value={}), \
             mock.patch.object(record, "_github", return_value={}), \
             mock.patch.object(record, "_local", return_value={}), \
             mock.patch.object(record, "_family", return_value={}):
            rec = record.build("T1", me_id="")
        self.assertFalse(rec["clickup"]["assigned_to_me"])

    def test_cs_creators_come_from_config(self):
        self.assertEqual(record.CS_CREATORS, tuple(config.get("clickup.cs_creators", []) or ()))


class BackupRefusesWithoutConfig(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="backup-cfg-")
        for name in ("backup.sh", "config.py"):
            shutil.copy(os.path.join(HERE, name), self.dir)
        with open(os.path.join(HERE, "config.example.json")) as handle:
            cfg = json.load(handle)
        cfg.pop("backup")
        with open(os.path.join(self.dir, "config.json"), "w") as handle:
            json.dump(cfg, handle)
        self.bin = os.path.join(self.dir, "bin")
        os.makedirs(self.bin)
        for tool in ("gh", "git", "rsync"):     # 任何一支被叫到都留痕；backup.sh 必須在叫它們之前就停
            path = os.path.join(self.bin, tool)
            with open(path, "w") as handle:
                handle.write(f'#!/bin/bash\necho "{tool} $*" >> "{self.dir}/called.log"\n')
            os.chmod(path, 0o755)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_refuses_and_touches_nothing(self):
        env = {"HOME": self.dir, "PATH": f"{self.bin}:/usr/bin:/bin", "LANG": "en_US.UTF-8"}
        # backup.sh 會把 /opt/homebrew/bin 等塞到 PATH 前面；設定檢查必須在第一個外部指令之前
        r = subprocess.run(["bash", os.path.join(self.dir, "backup.sh")], capture_output=True, text=True,
                           env=env, timeout=60)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("backup.{gh_account,commit_email,targets} 未設定", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "called.log")))


class NoExampleDefaultsInCode(unittest.TestCase):
    FILES = ("next_action.py", "verify_rules.py", "verify.py", "record.py", "backup.sh", "inbox.py")

    def test_no_example_identifiers_as_values(self):
        """註解可以提到 example-org（說明歷史）；程式值不行。"""
        for name in self.FILES:
            with open(os.path.join(HERE, name), encoding="utf-8") as handle:
                for number, line in enumerate(handle, 1):
                    code = line.split("#", 1)[0] if name.endswith((".py", ".sh")) else line
                    with self.subTest(file=name, line=number):
                        self.assertIsNone(re.search(r"example-(org|repo|work)|CS User [AB]|\"00000000\"", code),
                                          f"{name}:{number}: {line.strip()}")

    def test_skill_md_points_at_private_yaml(self):
        with open(os.path.join(HERE, "SKILL.md"), encoding="utf-8") as handle:
            text = handle.read()
        self.assertNotIn("example-work.yaml", text)
        self.assertIn("~/.config/chill-work/dispatch.yaml", text)
        self.assertTrue(os.path.exists(os.path.join(HERE, "dispatch.example.yaml")))


if __name__ == "__main__":
    unittest.main()
