"""hwmon 的輸出解析——純函式，只吃字串，測試全靠 fixture。

每個 parser 解析不到就回 None（或空清單），**不猜值**：呼叫端把 None 記成「讀不到」。
"""
import re

_SWAP = re.compile(r"total\s*=\s*([\d.]+)([KMG])\s+used\s*=\s*([\d.]+)([KMG])")
_UNIT_MB = {"K": 1 / 1024, "M": 1.0, "G": 1024.0}
_TIMEVAL = re.compile(r"sec\s*=\s*(\d+),\s*usec\s*=\s*(\d+)")
_FREE_PCT = re.compile(r"free percentage:\s*(\d+)%")
_SPEED = re.compile(r"CPU_Speed_Limit\s*=\s*(\d+)")
_WARN = re.compile(r"(thermal|performance) warning level\s*(?:=|is)\s*(\d+)", re.I)
_ASSERT_OWNER = re.compile(r"^\s*pid (\d+)\(([^)]*)\):\s*\[[^\]]*\]\s*\S+\s+(\w+)\s+named:\s*\"([^\"]*)\"")
_PMLOG = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d [+-]\d{4}) (Sleep|Wake|DarkWake) *\t(.*?)\s*$")

PRESSURE_NAMES = {1: "normal", 2: "warn", 4: "critical"}


def swap(text):
    """`sysctl -n vm.swapusage` → {total_mb, used_mb, pct}。total 0（沒開 swap）⇒ pct 0。"""
    m = _SWAP.search(text or "")
    if not m:
        return None
    total = float(m.group(1)) * _UNIT_MB[m.group(2)]
    used = float(m.group(3)) * _UNIT_MB[m.group(4)]
    pct = 0.0 if total <= 0 else round(used / total * 100, 1)
    return {"total_mb": round(total, 1), "used_mb": round(used, 1), "pct": pct}


def pressure_level(text):
    """`sysctl -n kern.memorystatus_vm_pressure_level` → (level, name)；不認得的值照實回、name=unknown。"""
    raw = (text or "").strip()
    if not raw.isdigit():
        return None
    level = int(raw)
    return {"level": level, "name": PRESSURE_NAMES.get(level, "unknown")}


def free_pct(text):
    """`memory_pressure -Q` → 系統可用記憶體百分比（只記錄，不判定）。"""
    m = _FREE_PCT.search(text or "")
    return int(m.group(1)) if m else None


def timeval(text):
    """`sysctl -n kern.waketime` 的 `{ sec = N, usec = M } …` → 浮點秒；sec 0 ＝從沒發生 ⇒ None。"""
    m = _TIMEVAL.search(text or "")
    if not m or int(m.group(1)) == 0:
        return None
    return int(m.group(1)) + int(m.group(2)) / 1e6


def therm(text):
    """`pmset -g therm` → {speed_limit, thermal_level, performance_level}，沒記錄的欄位是 None。"""
    text = text or ""
    speed = _SPEED.search(text)
    levels = {kind.lower(): int(val) for kind, val in _WARN.findall(text)}
    return {"speed_limit": int(speed.group(1)) if speed else None,
            "thermal_level": levels.get("thermal"),
            "performance_level": levels.get("performance")}


def assertions(text, own_pid=None):
    """`pmset -g assertions` 的 "Listed by owning process" 段 → [{pid, proc, type, name, mine}]。"""
    out = []
    for line in (text or "").splitlines():
        m = _ASSERT_OWNER.match(line)
        if m:
            pid = int(m.group(1))
            out.append({"pid": pid, "proc": m.group(2), "type": m.group(3),
                        "name": m.group(4), "mine": own_pid is not None and pid == own_pid})
    return out


def caffeinate_summary(rows):
    cafe = [r for r in rows if r["proc"] == "caffeinate"]
    return {"caffeinate_pids": sorted(r["pid"] for r in cafe),
            "caffeinate_others": sum(1 for r in cafe if not r["mine"]),
            "prevent_sleep": sum(1 for r in rows if "Sleep" in r["type"])}


def pmset_log_events(text, after=""):
    """`pmset -g log` → 時間字串 > after 的 Sleep／Wake／DarkWake。

    時間字串格式固定（`YYYY-MM-DD HH:MM:SS +zzzz`），同一時區下字串比較＝時間比較。
    只收第 4 欄恰好是事件名（補空白後接 tab）的列：`Assertions` 列的內容常含 Wake／Sleep 字樣，
    `Wake Requests` 的欄名也以 Wake 開頭。"""
    out = []
    for line in (text or "").splitlines():
        m = _PMLOG.match(line)
        if m and m.group(1) > after:
            out.append({"at": m.group(1), "kind": m.group(2), "detail": m.group(3)[:200]})
    return out


def busy_workers(rows, orchestrators):
    """`claude agents --json --all` 的列 → 忙碌中的 background worker 短 id（扣掉 orchestrator）。

    判準與 capacity._active_workers 相同（kind=background、state/status ∈ working/busy）。"""
    busy = {"working", "busy"}
    out = []
    for row in rows or []:
        if not isinstance(row, dict) or row.get("kind") != "background":
            continue
        if str(row.get("state") or "").lower() in busy or str(row.get("status") or "").lower() in busy:
            jid = str(row.get("id") or row.get("sessionId") or "")[:8]
            if jid and jid not in orchestrators:
                out.append(jid)
    return sorted(set(out))


def registry_current(text):
    """登記檔 → 最後一行非註解的短 id（現任；與 watchdog／面板同一規則）。沒有 ⇒ None。"""
    ids = [line.split("#", 1)[0].strip()[:8] for line in (text or "").splitlines()]
    ids = [i for i in ids if re.fullmatch(r"[0-9a-f]{8}", i)]
    return ids[-1] if ids else None


def registry_all(text):
    ids = [line.split("#", 1)[0].strip()[:8] for line in (text or "").splitlines()]
    return {i for i in ids if re.fullmatch(r"[0-9a-f]{8}", i)}
