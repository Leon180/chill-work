#!/usr/bin/env python3
"""skills/ 的結構與版本紀錄檢查（不需要模型）。

- 每個 skill 目錄有 SKILL.md，frontmatter 的 name＝目錄名、description 非空
- VERSIONS.json 與目錄一一對應；version 是 semver；evals 欄位與 evals/evals.json 的存在一致
- evals.json 符合 {"skill_name", "evals": [{"id", "prompt", "expected_output", "files"}]}
- 附帶的 shell 腳本可執行

行為 eval（evals.json 的 prompt→expected_output）需要模型跑，不在這裡；見 docs/PHASE1-SYNC.md。
跑法：python3 test_skills.py
"""
import json
import os
import re
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SEMVER = re.compile(r"^\d+\.\d+\.\d+$")


def skill_dirs():
    return sorted(d for d in os.listdir(HERE)
                  if os.path.isdir(os.path.join(HERE, d)) and not d.startswith((".", "_")))


def frontmatter(path):
    with open(path, encoding="utf-8") as handle:
        text = handle.read()
    match = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    if not match:
        return None
    fields = {}
    for line in match.group(1).splitlines():
        if ":" in line and not line.startswith((" ", "\t")):
            key, value = line.split(":", 1)
            fields[key.strip()] = value.strip()
    return fields


class Skills(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(os.path.join(HERE, "VERSIONS.json"), encoding="utf-8") as handle:
            cls.versions = json.load(handle)["skills"]

    def test_every_skill_has_valid_frontmatter(self):
        for name in skill_dirs():
            with self.subTest(skill=name):
                fields = frontmatter(os.path.join(HERE, name, "SKILL.md"))
                self.assertIsNotNone(fields, "缺 frontmatter")
                self.assertEqual(fields.get("name"), name)
                self.assertTrue(fields.get("description"), "description 不能空")

    def test_versions_manifest_matches_directories(self):
        self.assertEqual(sorted(self.versions), skill_dirs())
        for name, info in self.versions.items():
            with self.subTest(skill=name):
                self.assertRegex(info["version"], SEMVER)
                self.assertTrue(info["history"] and info["history"][-1].startswith(info["version"]),
                                "history 最後一行要對應目前版本")
                has_evals = os.path.exists(os.path.join(HERE, name, "evals", "evals.json"))
                self.assertEqual(info["evals"], "present" if has_evals else "todo")

    def test_evals_schema(self):
        for name in skill_dirs():
            path = os.path.join(HERE, name, "evals", "evals.json")
            if not os.path.exists(path):
                continue
            with self.subTest(skill=name), open(path, encoding="utf-8") as handle:
                data = json.load(handle)
                self.assertEqual(data.get("skill_name"), name)
                self.assertTrue(data.get("evals"))
                ids = [case["id"] for case in data["evals"]]
                self.assertEqual(len(ids), len(set(ids)), "eval id 重複")
                for case in data["evals"]:
                    self.assertTrue(case.get("prompt") and case.get("expected_output"))
                    self.assertIsInstance(case.get("files", []), list)

    def test_bundled_scripts_are_executable(self):
        for name in skill_dirs():
            for fname in os.listdir(os.path.join(HERE, name)):
                if fname.endswith(".sh"):
                    with self.subTest(script=f"{name}/{fname}"):
                        self.assertTrue(os.access(os.path.join(HERE, name, fname), os.X_OK))


if __name__ == "__main__":
    unittest.main(verbosity=1)
