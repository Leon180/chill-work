"""每支追蹤中的 .sh：`$VAR` 後面緊接非 ASCII 字元（「（」「；」…）一律要寫成 `${VAR}`。

bash 會把緊接的全形字元吃進變數名；在 `set -u` 下就是 `PLUGIN?: unbound variable`。
2026-10-14 mods/install.sh 收尾的 echo 實際因此失敗（安裝本身已完成），同型還有兩處。註解行不算。

  python3 tools/test_shell_vars.py
"""
import os
import re
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BARE_VAR_BEFORE_WIDE = re.compile(r"\$[A-Za-z_][A-Za-z0-9_]*[^\x00-\x7F]")


def offenders(paths):
    out = []
    for path in paths:
        with open(path, encoding="utf-8", errors="replace") as handle:
            for number, line in enumerate(handle, 1):
                if line.lstrip().startswith("#"):
                    continue
                if BARE_VAR_BEFORE_WIDE.search(line):
                    out.append(f"{os.path.relpath(path, ROOT)}:{number}: {line.strip()[:100]}")
    return out


def tracked_shell():
    listed = subprocess.run(["git", "ls-files", "*.sh"], cwd=ROOT, capture_output=True, text=True, check=True)
    return [os.path.join(ROOT, p) for p in listed.stdout.split() if p]


class ShellVarsTest(unittest.TestCase):
    def test_detector_catches_the_real_bug(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".sh", delete=False, encoding="utf-8") as handle:
            handle.write('echo "完成 $PLUGIN；end"\n# 註解 $X（不算）\necho "ok ${PLUGIN}；"\n')
        self.addCleanup(os.remove, handle.name)
        self.assertEqual(len(offenders([handle.name])), 1)

    def test_tracked_scripts_are_clean(self):
        found = offenders(tracked_shell())
        self.assertEqual(found, [], "改成 ${VAR}：\n" + "\n".join(found))


if __name__ == "__main__":
    sys.exit(unittest.main())
