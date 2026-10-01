#!/usr/bin/env python3
"""讀 config.json。所有公司識別字集中在那裡，程式碼本身不寫死。

推 GitHub 前 config.json 要換成範本、真值留本機——這是把 identifiers
抽出來的目的。
"""
import json
import os

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")
_cache = None


def load():
    global _cache
    if _cache is None:
        try:
            with open(_PATH) as handle:
                _cache = json.load(handle)
        except (OSError, ValueError) as error:
            raise RuntimeError(f"讀不到 dispatch config：{_PATH}（{error}）") from error
    return _cache


def get(path, default=None):
    """以 'repo.root' 這種點號路徑取值。取不到回 default，不臆測。"""
    node = load()
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


REPO = os.path.expanduser(get("repo.root", ""))
APPEND_POINTS = frozenset(get("append_points.files", []))
WATCHED_ROOTS = tuple(get("hooks.watched_roots", []))


def render_worker_settings():
    """把樣板的 {home} 換成實際家目錄，產出可直接餵給 --settings 的檔案。

    worker-settings.json 本身 gitignore——它含絕對路徑，是本機產物不是原始碼。
    """
    here = os.path.dirname(os.path.abspath(__file__))
    template_path = os.path.join(here, "worker-settings.template.json")
    output_path = os.path.join(here, "worker-settings.json")
    with open(template_path) as handle:
        rendered = handle.read().replace("{home}", os.path.expanduser("~"))
    with open(output_path, "w") as handle:
        handle.write(rendered)
    return output_path


if __name__ == "__main__":
    print(f"repo           {REPO}")
    print(f"wiki           {get('repo.wiki')}")
    print(f"clickup ws     {get('clickup.workspace_id')}")
    print(f"append points  {len(APPEND_POINTS)} 個")
    print(f"watched roots  {WATCHED_ROOTS}")
    print(f"迴歸案例       {list((get('regression') or {}).keys())}")
