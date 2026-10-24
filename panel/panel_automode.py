"""auto 權限模式的提醒（DESIGN-stage-dag §5.1 第 6 項，Leon 2026-10-24：開關預設開，但風險要一直看得到）。

worker 跑 auto 模式，而且 §5.1 第 1–3 項還沒補成硬約束時，/api/state 的 instance.permission.warn 為 true，
面板頂端顯示一條提醒。三項各自用實際的設定檔判斷，補好一項就少一條理由，全補好提醒自己消失：
  1. worker 還允許 python3／node 任意執行（worker-settings 的 allow）
  2. 使用者層的大範圍 allow 會帶進 worker（~/.claude/settings.json 的 allow）
  3. worker 的 deny 沒有擋 gh api 寫入（禁止 merge 只靠 gh pr merge 那條 deny）
讀不到設定時不藏提醒：當成還沒補（warn 偏向顯示）。結果快取 60 秒，/api/state 每 4 秒輪詢一次。
"""
import json
import os
import time

PYTHON_NODE = ("Bash(python3:*)", "Bash(python3 *)", "Bash(node:*)", "Bash(node *)")
USER_BROAD = ("Bash(gh api:*)", "Bash(gh api *)", "Bash(git -C:*)", "Bash(git -C *)", "Bash(rtk curl:*)", "Bash(rtk curl *)")
CACHE_SECONDS = 60
MESSAGE = "auto 模式開著，gh api 還能繞過禁止 merge"
_cache = {"at": 0.0, "value": None}


def _config():
    """dispatch 的 config.py。panel.py 已把 DISPATCH 放進 sys.path。"""
    import config
    return config


def _rules(path, key):
    with open(path, encoding="utf-8") as handle:
        return list((json.load(handle).get("permissions") or {}).get(key) or [])


def _worker_settings(config):
    return os.path.join(config.private_dir(), "worker-settings.json")


def gaps(config):
    """還沒補上的 §5.1 項目：[{item, why}]。"""
    out = []
    worker = _worker_settings(config)
    try:
        allow, deny = _rules(worker, "allow"), _rules(worker, "deny")
    except (OSError, ValueError) as exc:
        return [{"item": 1, "why": f"讀不到 {worker}（{exc}）"}, {"item": 3, "why": "同上"}]
    loose = [r for r in allow if r in PYTHON_NODE]
    if loose:
        out.append({"item": 1, "why": "worker 允許 " + "、".join(loose)})
    user = os.path.join(os.path.expanduser("~"), ".claude", "settings.json")
    try:
        broad = [r for r in _rules(user, "allow") if r in USER_BROAD]
    except (OSError, ValueError) as exc:
        broad = [f"讀不到 {user}（{exc}）"]
    if broad:
        out.append({"item": 2, "why": "使用者層 allow 有 " + "、".join(broad)})
    if not any("gh api" in r for r in deny):
        out.append({"item": 3, "why": "worker deny 沒有擋 gh api（只擋 gh pr merge）"})
    return out


def _compute():
    try:
        config = _config()
        mode = config.permission_mode()
    except (ImportError, ValueError, RuntimeError) as exc:
        return {"mode": None, "warn": True, "message": MESSAGE, "gaps": [], "error": f"讀不到權限模式（{exc}）"}
    open_gaps = gaps(config) if mode == "auto" else []
    return {"mode": mode, "warn": bool(open_gaps), "message": MESSAGE if open_gaps else "", "gaps": open_gaps,
            "error": ""}


def status(now=None):
    now = time.time() if now is None else now
    if _cache["value"] is None or now - _cache["at"] >= CACHE_SECONDS:
        _cache.update(at=now, value=_compute())
    return _cache["value"]
