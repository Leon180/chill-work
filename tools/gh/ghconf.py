#!/usr/bin/env python3
"""tools/gh/*.sh 的設定：從 dispatch 的私有設定讀，印一個值給 shell 用（DESIGN-stage-dag §5.2「tools/ 搬進 repo，路徑改由設定提供」）。

  python3 ghconf.py repo            # tools.gh.repo → repo.slug（owner/name）
  python3 ghconf.py merge_base      # tools.gh.merge_base，預設 develop
  python3 ghconf.py infra_patterns  # tools.ci.infra_patterns：runner 基礎設施失敗的 log 樣式（ERE，一行一個）
  python3 ghconf.py code_patterns   # tools.ci.code_patterns：程式層面失敗的 log 樣式
  python3 ghconf.py state_dir       # 觀察類工具記上一次狀態的地方：~/.chill-work/state/gh

環境變數優先（測試與臨時改用）：CHILL_GH_REPO、CHILL_GH_MERGE_BASE、CHILL_GH_CONFIG（另一份 JSON）。
設定檔位置同 dispatch/config.private_dir：release 裡是 ~/.chill-work/shared/dispatch/config.json，checkout 裡是 dispatch/config.json。
預設樣式只放通用的；專案自己的（例如 runner 磁碟水位的訊息、某種語言的編譯錯誤格式）寫在私有設定。
樣式是 POSIX ERE（grep -E）：寫 [0-9] 不要寫 \\d——macOS 的 grep 認得 \\d，CI 的 GNU grep 不認得。
"""
import json
import os
import sys

DEFAULTS = {
    "merge_base": "develop",
    "infra_patterns": ["exit with code 137", "exit code 137", "No space left on device"],
    "code_patterns": ["--- FAIL", "panic:", "##\\[error\\]"],
}


def chill_home():
    return os.path.expanduser(os.environ.get("CHILL_HOME") or "~/.chill-work")


def config_path():
    explicit = os.environ.get("CHILL_GH_CONFIG")
    if explicit:
        return explicit
    here = os.path.dirname(os.path.realpath(__file__))
    if here.startswith(os.path.realpath(os.path.join(chill_home(), "releases")) + os.sep):
        return os.path.join(chill_home(), "shared", "dispatch", "config.json")
    return os.path.join(here, os.pardir, os.pardir, "dispatch", "config.json")


def load():
    try:
        with open(config_path(), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _section(data, name):
    value = (data.get("tools") or {}).get(name) if isinstance(data.get("tools"), dict) else None
    return value if isinstance(value, dict) else {}


def value(key):
    data = load()
    gh, ci = _section(data, "gh"), _section(data, "ci")
    if key == "repo":
        repo = os.environ.get("CHILL_GH_REPO") or gh.get("repo") or (data.get("repo") or {}).get("slug") or ""
        if not repo or repo.count("/") != 1:
            raise SystemExit("沒有設定 repo（tools.gh.repo 或 repo.slug，格式 owner/name；或環境變數 CHILL_GH_REPO）")
        return repo
    if key == "merge_base":
        return os.environ.get("CHILL_GH_MERGE_BASE") or gh.get("merge_base") or DEFAULTS["merge_base"]
    if key in ("infra_patterns", "code_patterns"):
        patterns = ci.get(key)
        patterns = patterns if isinstance(patterns, list) and patterns else DEFAULTS[key]
        return "\n".join(p for p in patterns if isinstance(p, str) and p)
    if key == "state_dir":
        return os.path.join(chill_home(), "state", "gh")
    raise SystemExit(f"沒有這個設定：{key}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__.split("\n\n")[1])
    print(value(sys.argv[1]))
