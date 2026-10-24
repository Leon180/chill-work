"""auto 權限模式的提醒（DESIGN-stage-dag §5.1 第 6 項，Leon 2026-10-24：開關預設開，但風險要一直看得到）。

worker 跑 auto 模式，而且 §5.1 第 1–3 項還沒補成硬約束時，/api/state 的 instance.permission.warn 為 true，
面板頂端顯示一條提醒。三項各自用實際的設定檔判斷，補好一項就少一條理由，全補好提醒自己消失：
  1. worker 還允許直譯器任意執行（worker-settings 的 allow 有 python／node／bash… 的萬用規則）
  2. 使用者層的大範圍 allow 會帶進 worker（~/.claude/settings.json 與 settings.local.json）
  3. worker 的 deny 沒有整個擋下 gh api（禁止 merge 只靠 gh pr merge 那條 deny）
規則照 Claude Code 的寫法解析（`Bash`、`Bash(*)`、`Bash(cmd:*)`、`Bash(cmd *)`），不比對字串：
任何一條萬用規則只要涵蓋危險指令就算還開著。專案層的 .claude/settings*.json 不看（每個 worktree 不同）。
讀不到或格式不對時不藏提醒：當成還沒補（warn 偏向顯示），任何例外都變成 error 欄位，不讓 /api/state 掛掉。
權限模式讀的是面板這個行程看到的 config／環境變數；dispatch.sh 的環境若另外覆寫，以它為準。
結果快取 60 秒（/api/state 每 4 秒輪詢一次）。
"""
import json
import os
import re
import time

INTERPRETERS = frozenset({"python", "python3", "node", "npx", "bash", "sh", "zsh", "env", "perl", "ruby", "deno",
                          "bun", "uv", "uvx", "osascript", "eval", "exec", "xargs"})
USER_DANGEROUS = (("gh", "api"), ("git", "-C"), ("rtk", "curl"), ("curl",))
GH_API = ("gh", "api")
CACHE_SECONDS = 60
MESSAGE = "auto 模式開著，gh api 還能繞過禁止 merge"
_BASH = re.compile(r"^Bash(?:\((.*)\))?$", re.S)
_cache = {"at": None, "value": None}


def _config():
    """dispatch 的 config.py。panel.py 已把 DISPATCH 放進 sys.path。"""
    import config
    return config


def parse(rule):
    """Bash 規則 → (前綴 token, 是不是萬用)。整個 Bash 都放行回 ((), True)；不是 Bash 規則回 None。"""
    match = _BASH.match(rule.strip()) if isinstance(rule, str) else None
    if not match:
        return None
    inner = (match.group(1) or "").strip()
    if inner in ("", "*", "**"):
        return (), True
    wildcard = inner.endswith("*")
    body = re.sub(r"(:\*|\s*\*+)$", "", inner).strip()
    return tuple(body.split()), wildcard


def covers(rule, command):
    """這條規則會不會放行（或擋下）以 command 開頭的指令。"""
    parsed = parse(rule)
    if not parsed:
        return False
    tokens, wildcard = parsed
    return wildcard and tuple(command[:len(tokens)]) == tokens


def _rules(path, key):
    """permissions[key] 裡的字串規則。檔案不是預期的形狀就 ValueError（呼叫端當成還沒補）。"""
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError(f"{path} 不是 JSON 物件")
    permissions = data.get("permissions") or {}
    if not isinstance(permissions, dict):
        raise ValueError(f"{path} 的 permissions 不是物件")
    rules = permissions.get(key) or []
    if not isinstance(rules, list):
        raise ValueError(f"{path} 的 permissions.{key} 不是清單")
    return [r for r in rules if isinstance(r, str)]


def _loose_interpreters(allow):
    out = []
    for rule in allow:
        parsed = parse(rule)
        if parsed and parsed[1] and (not parsed[0] or parsed[0][0] in INTERPRETERS):
            out.append(rule)
    return out


def _user_broad():
    home = os.path.join(os.path.expanduser("~"), ".claude")
    found = []
    for name in ("settings.json", "settings.local.json"):
        path = os.path.join(home, name)
        if not os.path.exists(path):
            continue
        try:
            allow = _rules(path, "allow")
        except (OSError, ValueError) as exc:
            found.append(f"讀不到 {path}（{exc}）")
            continue
        found += [r for r in allow if any(covers(r, cmd) for cmd in USER_DANGEROUS)]
    return found


def gaps(config):
    """還沒補上的 §5.1 項目：[{item, why}]。"""
    worker = os.path.join(config.private_dir(), "worker-settings.json")
    try:
        allow, deny = _rules(worker, "allow"), _rules(worker, "deny")
    except (OSError, ValueError) as exc:
        return [{"item": 1, "why": f"讀不到 {worker}（{exc}）"}, {"item": 3, "why": "同上"}]
    out = []
    loose = _loose_interpreters(allow)
    if loose:
        out.append({"item": 1, "why": "worker 允許 " + "、".join(loose)})
    broad = _user_broad()
    if broad:
        out.append({"item": 2, "why": "使用者層 allow 有 " + "、".join(broad)})
    if not any(covers(r, GH_API) for r in deny):
        out.append({"item": 3, "why": "worker deny 沒有整個擋下 gh api（只擋 gh pr merge）"})
    return out


def _compute():
    try:
        config = _config()
        mode = config.permission_mode()
        open_gaps = gaps(config) if mode == "auto" else []
    except Exception as exc:                 # noqa: BLE001 — 面板不能因為這條提醒掛掉；錯誤照樣顯示在提醒上
        return {"mode": None, "warn": True, "message": MESSAGE, "gaps": [],
                "error": f"判斷不了權限風險（{type(exc).__name__}: {exc}）"}
    return {"mode": mode, "warn": bool(open_gaps), "message": MESSAGE if open_gaps else "", "gaps": open_gaps,
            "error": ""}


def status(now=None):
    now = time.monotonic() if now is None else now
    if _cache["value"] is None or now - _cache["at"] >= CACHE_SECONDS:
        _cache.update(at=now, value=_compute())
    return _cache["value"]
