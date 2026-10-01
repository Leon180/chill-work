#!/usr/bin/env python3
"""`GET /api/resources`：每個 session 的 CPU／RSS／行程數／token 用量。**唯讀。**

- 行程歸屬與加總：`panel_proctree.py`（純函式）
- token：`panel_tokens.py`（增量讀 transcript，語意沿用 token_audit.py）
- 全域負載：`capacity.snapshot()`，**不另起第二個定義**

## 安全邊界

- 瀏覽器**只**拿到 8 碼 session id、數字、時間、固定集合的類別字串與固定集合的原因字串。
  不回 PID、完整 UUID、args、cwd、socket 路徑、transcript 路徑、訊息內容。
  `leaks()` 是出口前的最後一道：任何從來源讀到的敏感字串出現在 JSON 裡就整份換成錯誤。
- session 細節只給**本機層**（loopback）。遠端層只拿全域負載，`sessions` 為空並講明原因。
- 沒有任何輸入參數：不收 PID、不收指令過濾。

## 快取

面板輪詢頻繁，`ps` 掃全機、transcript 可能數 MB。整份結果快取 `TTL_S` 秒，
**同時進來的請求共用同一次取樣**（計算期間持鎖，後到的等前一個算完直接拿結果）。
"""
import datetime
import glob
import json
import os
import re
import subprocess
import threading
import time

import panel_proctree
import panel_tokens

SESSIONS_DIR = os.path.expanduser(os.environ.get("PANEL_SESSIONS_DIR") or "~/.claude/sessions")
JOBS_DIR = os.path.expanduser(os.environ.get("PANEL_JOBS_DIR") or "~/.claude/jobs")
PROJECTS_DIR = os.path.expanduser(os.environ.get("PANEL_PROJECTS_DIR") or "~/.claude/projects")
TTL_S = float(os.environ.get("PANEL_RESOURCES_TTL_S") or 4)

_ID_RE = re.compile(r"^[0-9a-f]{8}$")
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_PID_FILE_RE = re.compile(r"^(\d+)\.json$")

WARN_RSS = "rss_bytes is approximate and double-counts shared pages"
WARN_CPU = "cpu_percent is ps's point-in-time estimate (macOS: decaying average), not a rate over the poll interval"
SYSTEM_KEYS = ("load1", "cores", "load_ratio", "busy_count", "budget")
MAX_REGISTRY_BYTES = 64 * 1024


def run_ps():
    """回 (stdout, 錯誤訊息)。失敗要講出來，不能讀成「沒有行程」。"""
    try:
        r = subprocess.run(panel_proctree.PS_ARGS, capture_output=True, text=True, timeout=10,
                           env={**os.environ, **panel_proctree.PS_ENV})
    except (OSError, subprocess.SubprocessError) as exc:
        return "", f"ps failed ({type(exc).__name__})"
    if r.returncode != 0:
        return "", f"ps exited with rc={r.returncode}"
    return r.stdout, ""


def read_registry(sessions_dir):
    """`<pid>.json` → ({id: {uuid, registry:[{pid, proc_start}]}}, 敏感字串集合, 壞檔數)。"""
    out, secrets, bad = {}, set(), 0
    for path in sorted(glob.glob(os.path.join(sessions_dir, "*.json"))):
        m = _PID_FILE_RE.match(os.path.basename(path))
        try:
            if not m or os.path.getsize(path) > MAX_REGISTRY_BYTES:
                raise ValueError("unexpected registry file")
            with open(path, encoding="utf-8") as fh:
                rec = json.load(fh)
            uuid = rec.get("sessionId") if isinstance(rec, dict) else None
            if not (isinstance(uuid, str) and _UUID_RE.match(uuid)) or rec.get("pid") != int(m.group(1)):
                raise ValueError("registry record shape")
        except (OSError, ValueError):
            bad += 1
            continue
        sid = uuid[:8]
        entry = out.setdefault(sid, {"uuid": uuid, "registry": []})
        entry["registry"].append({"pid": rec["pid"], "proc_start": rec.get("procStart")})
        secrets.update(str(v) for k, v in rec.items()
                       if k in ("sessionId", "cwd", "messagingSocketPath", "name") and v)
    return out, secrets, bad


def read_job(jobs_dir, sid):
    """`jobs/<id>/state.json` 只取 sessionId 與 linkScanPath。讀不到回 {}。"""
    try:
        with open(os.path.join(jobs_dir, sid, "state.json"), encoding="utf-8") as fh:
            job = json.load(fh)
    except (OSError, ValueError):
        return {}
    if not isinstance(job, dict):
        return {}
    return {k: job[k] for k in ("sessionId", "linkScanPath") if isinstance(job.get(k), str)}


def transcript_path(job, uuid, projects_dir):
    """沿用既有兩條路：state.json 的 `linkScanPath`（panel_orch／panel._load_history），
    找不到再 glob `projects/*/<uuid>.jsonl` 取最新（panel_liveness）。"""
    link = job.get("linkScanPath") or ""
    if link.endswith(".jsonl") and os.path.isfile(link):
        return link
    if not (uuid and _UUID_RE.match(uuid)):
        return ""
    found = glob.glob(os.path.join(projects_dir, "*", uuid + ".jsonl"))
    return max(found, key=lambda p: os.path.getmtime(p) if os.path.exists(p) else 0) if found else ""


def system_block(capacity_snapshot):
    try:
        snap = capacity_snapshot()
    except Exception as exc:  # noqa: BLE001 — capacity 讀 agents／檔案，任何失敗都要講出來
        return {"available": False, "reason": f"capacity.snapshot() failed ({type(exc).__name__})"}
    return {"available": True, **{k: snap.get(k) for k in SYSTEM_KEYS}}


def _session_ids(registry, board_ids_fn, warnings):
    ids = set(registry)
    try:
        ids.update(i for i in board_ids_fn() if isinstance(i, str) and _ID_RE.match(i))
    except Exception as exc:  # noqa: BLE001 — 板子讀不到時仍回 registry 那一群，並講出來
        warnings.append(f"board session ids unavailable ({type(exc).__name__})")
    return sorted(ids)


def collect(board_ids_fn, capacity_snapshot, ps_runner=None, tracker=None,
            sessions_dir=None, jobs_dir=None, projects_dir=None):
    """一次完整取樣。所有來源都可注入（測試用 fixture）。回 (payload, 敏感字串集合)。"""
    tracker = tracker or TRACKER
    ps_runner = ps_runner or run_ps
    warnings = [WARN_RSS, WARN_CPU]
    registry, secrets, bad = read_registry(sessions_dir or SESSIONS_DIR)
    if bad:
        warnings.append(f"{bad} unreadable session registry file(s) skipped")
    ids = _session_ids(registry, board_ids_fn, warnings)
    ps_text, ps_error = ps_runner()
    procs, unparsed = panel_proctree.parse_ps(ps_text)
    if unparsed:
        warnings.append(f"{unparsed} ps line(s) not parsed")
    secrets.update(p["args"] for p in procs.values() if len(p["args"]) >= 8)
    jobs = {sid: read_job(jobs_dir or JOBS_DIR, sid) for sid in ids}
    sessions_in = [{"id": sid, "uuid": (registry.get(sid) or {}).get("uuid") or jobs[sid].get("sessionId"),
                    "registry": (registry.get(sid) or {}).get("registry") or []} for sid in ids]
    usage = panel_proctree.attribute(procs, sessions_in) if not ps_error else {}
    rows = []
    for s in sessions_in:
        row = {"id": s["id"], **(usage.get(s["id"]) or {"available": False, "reason": ps_error})}
        path = transcript_path(jobs[s["id"]], s["uuid"], projects_dir or PROJECTS_DIR)
        if path:
            secrets.add(path)
        tokens = tracker.usage(path)
        if tokens.get("skipped_lines"):
            warnings.append(f"{tokens['skipped_lines']} malformed transcript line(s) skipped for {s['id']}")
        secrets.update(v for v in (s["uuid"], jobs[s["id"]].get("linkScanPath")) if v)
        rows.append({**row, "tokens": tokens})
    payload = {"sampled_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
               "system": system_block(capacity_snapshot), "sessions_available": True,
               "sessions": rows, "warnings": warnings}
    return payload, secrets


FORBIDDEN_KEYS = frozenset({"pid", "ppid", "args", "cwd", "uuid", "sessionId", "path",
                            "linkScanPath", "messagingSocketPath", "procStart"})


def _keys(value):
    if isinstance(value, dict):
        for key, inner in value.items():
            yield key
            yield from _keys(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _keys(inner)


def leaks(payload, secrets):
    """出口前最後一道。兩種檢查：
    1. 來源讀到的敏感字串（uuid、cwd、socket、args、transcript 路徑、session 名）出現在 JSON 裡；
    2. 任何一層出現 FORBIDDEN_KEYS 的欄位名（pid 是數字，字串比對會跟 token 數撞，所以用欄位名擋）。
    """
    text = json.dumps(payload, ensure_ascii=False)
    if any(secret and len(secret) >= 8 and secret in text for secret in secrets):
        return True
    return any(key in FORBIDDEN_KEYS for key in _keys(payload))


class _Cache:
    def __init__(self):
        self._lock = threading.Lock()
        self._at = 0.0
        self._value = None

    def get(self, build, now=None):
        with self._lock:          # 持鎖計算＝同時到的請求共用同一次取樣
            now = time.monotonic() if now is None else now
            if self._value is None or now - self._at >= TTL_S:
                self._value = build()
                self._at = time.monotonic()
            return self._value, self._at

    def clear(self):
        with self._lock:
            self._value, self._at = None, 0.0


TRACKER = panel_tokens.Tracker()
CACHE = _Cache()


def _safe_build(board_ids_fn, capacity_snapshot, ps_runner):
    payload, secrets = collect(board_ids_fn, capacity_snapshot, ps_runner)
    if leaks(payload, secrets):
        return {"sampled_at": payload["sampled_at"], "system": payload["system"],
                "sessions_available": False, "sessions": [],
                "sessions_reason": "withheld: output failed the redaction check",
                "warnings": payload["warnings"]}
    return payload


def snapshot(board_ids_fn, capacity_snapshot, local, ps_runner=None):
    """HTTP 層用。`local=False`（非 loopback）只回全域負載。"""
    payload, built_at = CACHE.get(lambda: _safe_build(board_ids_fn, capacity_snapshot, ps_runner))
    age_ms = max(0, round((time.monotonic() - built_at) * 1000))
    if not local:
        return {"sampled_at": payload["sampled_at"], "system": payload["system"],
                "sessions_available": False, "sessions": [],
                "sessions_reason": "session details are local-only",
                "warnings": []}
    sessions = [{**row, "sample_age_ms": age_ms} if row.get("available") else row
                for row in payload["sessions"]]
    return {**payload, "sessions": sessions}
