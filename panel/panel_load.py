"""系統負載分兩層（Leon 2026-10-15：「工作狀態只顯示隸屬該 orchestrator 的，系統負載要區分整台電腦和目前 orchestrator 的」）。

- 整台電腦：load1／核數、記憶體壓力、swap（hwmon 的閘門量測）、所有實例合計佔用的 worker 名額／全機上限。
- 目前 orchestrator：本實例 session（含子孫行程，歸因同 hwmon_attrib）的 CPU%／RSS、本實例佔用／配額、等人回覆數／上限。
派工的入場兩層都看（capacity.admit：全機滿 → 拒；本實例配額或等人回覆滿 → 拒，原因寫明是哪一層）。

ps 每 10 秒最多取一次（面板 /api/state 很頻繁）。讀不到 → 該欄是 None（「不知道」，不是 0）。
"""
import os
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.realpath(__file__))
ORCH_DIR = os.environ.get("ORCH_MAIL_LIB") or os.path.normpath(os.path.join(HERE, os.pardir, "orchestrator"))
if ORCH_DIR not in sys.path:
    sys.path.append(ORCH_DIR)
try:
    import hwmon_attrib                       # noqa: E402
except ImportError:                           # 舊安裝沒有：本實例 CPU／RSS 回 None
    hwmon_attrib = None

TTL_S = 10.0
_lock = threading.Lock()
_cache = {"at": 0.0, "attrib": None}


def _sessions_dir():
    return os.path.expanduser(os.environ.get("ORCH_SESSIONS_DIR") or "~/.claude/sessions")


def _attrib(now=None, runner=None):
    """{sid8: (cpu, rss_kb)}；讀不到回 None。"""
    if hwmon_attrib is None:
        return None
    now = now if now is not None else time.monotonic()
    with _lock:
        if _cache["attrib"] is not None and now - _cache["at"] < TTL_S:
            return _cache["attrib"]
    try:
        text = (runner or _run)(hwmon_attrib.PS_ARGS)
    except (OSError, subprocess.SubprocessError):
        return None
    sessions = hwmon_attrib.load_sessions(_sessions_dir())
    if sessions is None or not text:
        return None
    rows = hwmon_attrib.attribute(hwmon_attrib.parse_ps(text), sessions, top=100000)["by_session"]
    value = {sid: (cpu, rss) for sid, cpu, rss, _comm in rows}
    with _lock:
        _cache.update(at=now, attrib=value)
    return value


def _run(argv):
    return subprocess.run(argv, capture_output=True, text=True, timeout=15).stdout


def machine(snap, max_active):
    hw = (snap.get("hw") or {}).get("metrics") or {}
    swap = hw.get("swap") or {}
    return {"load1": snap.get("load1"), "cores": snap.get("cores"), "load_ratio": snap.get("load_ratio"),
            "pressure": hw.get("pressure"),
            "swap_used_mb": swap.get("used_mb") if isinstance(swap, dict) else None,
            "swap_pct": swap.get("pct") if isinstance(swap, dict) else None,
            "occupied": snap.get("occupied_count"), "max_active": max_active,
            "awaiting_all": snap.get("awaiting_human"), "hw_ok": (snap.get("hw") or {}).get("admit")}


def instance(snap, name, resolve, attrib):
    """resolve(sid8) → 實例名或 None（instances.instance_of_strict）。attrib＝_attrib() 的結果。"""
    if attrib is None:
        cpu = rss = n = None
    else:
        mine = [(c, r) for sid, (c, r) in attrib.items() if resolve(sid) == name]
        cpu, rss, n = round(sum(c for c, _ in mine), 1), round(sum(r for _, r in mine) / 1024), len(mine)
    return {"name": name, "cpu_pct": cpu, "rss_mb": rss, "sessions": n,
            "occupied": snap.get("instance_occupied"), "quota": snap.get("instance_quota"),
            "awaiting": snap.get("instance_awaiting_human"), "max_awaiting": snap.get("instance_max_awaiting_human")}


def view(snap, name, max_active, max_awaiting_global, resolve, attrib=None):
    """面板 /api/state 的 capacity.machine 與 capacity.instance。沒有實例（單實例舊安裝）→ instance 是 None。"""
    inst = None
    if name is not None and "instance" in snap:
        inst = instance(snap, name, resolve, attrib if attrib is not None else _attrib())
        if inst["max_awaiting"] is None:
            inst["max_awaiting"] = max_awaiting_global
    return {"machine": machine(snap, max_active), "instance": inst}
