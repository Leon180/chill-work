#!/usr/bin/env python3
"""交件／等你回覆的那幾支，附上 `next_action.py check` 的判定。**只標，不執行。**

## 為什麼（注意力研究 R2、綜合 X5）

「跑一行 push」與「選 schema A 還是 B」在面板上長得一樣：都是一支等你看的 session。
而前者的前提早就有程式在驗——worker 交出封閉 schema 的 `NEXT_ACTION.json`，
`~/.claude/skills/dispatch/next_action.py check <id>` 逐條驗前提，ready 的由 orchestrator 依常駐授權執行。
面板只是沒拿這個判定來標，於是兩種注意力混在同一個桶裡，要你自己分。

## 三條界線

1. **面板不執行任何動作。** 這裡只跑 `check`（那支腳本自己保證從不寫入），面板沒有、也不加任何
   執行 NEXT_ACTION 的端點——分群是顯示，執行是授權（研究 R2 ⚠️3、`ce2126dd` K-1）。
2. **只送封閉識別字到前端**：判定（ready／blocked／unknown）、動作名（四個封閉動作之一）、
   規則 id（`A1.verify` 這種）。證據字串、worktree 路徑、worker 的自由文字摘要一律不送（PANEL-XSS-AUDIT）。
3. **三態不合併**：unknown（腳本不在、輸出壞掉、結束碼與 JSON 對不上、逾時）與 blocked 分開——
   驗證器壞掉必須看得出是壞掉（`next_action.py` 檔頭 ③）。

## 成本

`/api/state` 每幾秒輪詢一次，`check` 會跑 git（有些動作還會跑 `gh`）。所以：
只對 waiting／delivered **而且** worktree 裡真的有 `NEXT_ACTION.json` 的列跑；
結果以 (id, 檔案 mtime) 快取 `TTL_S` 秒；預設在背景執行緒跑，輪詢那一輪不等它（標 `checking`）。
"""
import json
import os
import re
import subprocess
import sys
import threading
import time

SCRIPT = os.path.expanduser(os.environ.get("PANEL_NEXT_ACTION_SCRIPT")
                            or "~/.claude/skills/dispatch/next_action.py")
FILENAME = "NEXT_ACTION.json"
GROUPS = frozenset({"waiting", "delivered"})
TTL_S = float(os.environ.get("PANEL_NEXT_ACTION_TTL_S") or 120)
TIMEOUT_S = 90
ACTIONS = frozenset({"push", "open_pr", "merge_into", "panel_merge_restart", "post_draft"})
VERDICT_BY_RC = {0: "ready", 1: "blocked", 2: "unknown"}
_RULE_RE = re.compile(r"^[A-Z][A-Za-z0-9]{0,3}\.[a-z_]{1,40}$")
_ID_RE = re.compile(r"^[0-9a-f]{8}$")
MAX_LIST = 12
UNKNOWN = {"verdict": "unknown", "actions": [], "failed": [], "unknown": []}


def _names(items, pattern=None, allowed=None):
    out = []
    for item in items:
        if not isinstance(item, str) or item in out:
            continue
        if (pattern and pattern.match(item)) or (allowed and item in allowed):
            out.append(item)
    return out[:MAX_LIST]


def parse(stdout, rc):
    """`check` 的輸出 → 只含封閉識別字的 dict。任何對不上都是 unknown，不是 ready。"""
    try:
        data = json.loads(stdout)
    except (TypeError, ValueError):
        return dict(UNKNOWN)
    if not isinstance(data, dict):
        return dict(UNKNOWN)
    verdict = VERDICT_BY_RC.get(rc, "unknown")
    if data.get("summary") != verdict:
        verdict = "unknown"
    rules = [r for r in (data.get("rules") or []) if isinstance(r, dict)]
    actions = [a.get("action") for a in (data.get("actions") or []) if isinstance(a, dict)]
    return {"verdict": verdict,
            "actions": _names(actions, allowed=ACTIONS),
            "failed": _names([r.get("rule") for r in rules if r.get("ok") is False], pattern=_RULE_RE),
            "unknown": _names([r.get("rule") for r in rules if r.get("ok") is None], pattern=_RULE_RE)}


def check(jid, script=None):
    """跑一次 `next_action.py check <id>`。回 parse() 的結果；跑不起來就是 unknown。"""
    if not _ID_RE.match(str(jid)):
        return dict(UNKNOWN)
    try:
        proc = subprocess.run([sys.executable, script or SCRIPT, "check", jid],
                              capture_output=True, text=True, timeout=TIMEOUT_S)
    except (OSError, subprocess.SubprocessError):
        return dict(UNKNOWN)
    return parse(proc.stdout, proc.returncode)


class _Cache:
    """(id, mtime) → (查的時間, 結果)。背景執行緒一次跑一支，同一支不重複排隊。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._data = {}
        self._queued = set()

    def clear(self):
        with self._lock:
            self._data.clear()
            self._queued.clear()

    def fresh(self, key, now):
        with self._lock:
            hit = self._data.get(key)
        return hit[1] if hit and now - hit[0] < TTL_S else None

    def last(self, jid):
        """同一支最近一次的結果（不論 mtime／TTL）：重查期間先顯示它，不閃回 checking。"""
        with self._lock:
            hits = [v for k, v in self._data.items() if k[0] == jid]
        return max(hits, key=lambda v: v[0])[1] if hits else None

    def put(self, key, value, now):
        with self._lock:
            self._data = {k: v for k, v in self._data.items() if k[0] != key[0]}
            self._data[key] = (now, value)
            self._queued.discard(key)

    def enqueue(self, key, script):
        with self._lock:
            if key in self._queued:
                return
            self._queued.add(key)
        threading.Thread(target=lambda: self.put(key, check(key[0], script), time.time()),
                         daemon=True, name=f"next-action-{key[0]}").start()


CACHE = _Cache()


def _file_mtime(job):
    path = (job or {}).get("worktreePath")
    if not isinstance(path, str) or not path:
        return None
    try:
        return os.stat(os.path.join(path, FILENAME)).st_mtime
    except OSError:
        return None


def _one(jid, mtime, script, sync, now):
    key = (jid, mtime)
    hit = CACHE.fresh(key, now)
    if hit is not None:
        return hit
    if sync:
        value = check(jid, script)
        CACHE.put(key, value, now)
        return value
    CACHE.enqueue(key, script)
    return CACHE.last(jid) or {"verdict": "checking"}


def annotate(rows, job_of, script=None, sync=False, now=None):
    """回**新的** rows：waiting／delivered 而且 worktree 裡有 NEXT_ACTION.json 的，多一欄 `next_action`。"""
    now = time.time() if now is None else now
    out = []
    for row in rows:
        jid = str(row.get("id") or "")[:8]
        mtime = _file_mtime(job_of(jid)) if row.get("group") in GROUPS and _ID_RE.match(jid) else None
        out.append(dict(row, next_action=_one(jid, mtime, script, sync, now)) if mtime is not None else dict(row))
    return out
