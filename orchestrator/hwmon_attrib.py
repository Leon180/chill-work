"""hwmon 警示依實例投遞（Leon 決策 da7ca40679b7，2026-10-14）。

- **可歸因到行程的**（目前只有 `load`）：行程樹往上找到 Claude session → 那支 session 的實例 → 只送給那個實例的
  orchestrator。session 吃掉的 CPU 合計要佔 ≥ `share_min`（預設 0.5 🟡）才算歸因成功。
- **機器層的**（sleep_wake、pressure、swap、thermal）→ 所有實例。
- **歸不到**（CPU 主要不是 session 吃的、ps／sessions 讀不到）→ 所有實例，訊息標「未歸屬」。

行程 → session：`~/.claude/sessions/<pid>.json` 登記的 root pid（同 wake_stuck.py 的做法），**procStart 要對得上**
（PID 會重用；ps 用 TZ=UTC0 印 lstart，與 procStart 同為 UTC）。session → 實例：instances.instance_of_strict（不猜）。
純函式＋一個取樣函式（snapshot），方便測試。
"""
import json
import os
import re

MACHINE_WIDE = ("sleep_wake", "pressure", "swap", "thermal")
ATTRIBUTABLE = ("load",)
PS_ARGS = ["env", "TZ=UTC0", "ps", "-Ao", "pid=,ppid=,pcpu=,rss=,lstart=,comm="]
_PS_LINE = re.compile(r"^\s*(\d+)\s+(\d+)\s+([\d.]+)\s+(\d+)\s+(\w{3}\s+\w{3}\s+\d+\s+[\d:]+\s+\d{4})\s+(.*)$")


def parse_ps(text):
    """`ps -Ao pid=,ppid=,pcpu=,rss=,lstart=,comm=` → {pid: {ppid, cpu, rss_kb, start, comm}}。讀不懂的行略過。"""
    out = {}
    for line in (text or "").splitlines():
        m = _PS_LINE.match(line)
        if m:
            out[int(m.group(1))] = {"ppid": int(m.group(2)), "cpu": float(m.group(3)), "rss_kb": int(m.group(4)),
                                    "start": " ".join(m.group(5).split()), "comm": os.path.basename(m.group(6).strip())}
    return out


def load_sessions(sessions_dir):
    """~/.claude/sessions/*.json → {pid: (session 前 8 碼, procStart)}。讀不到的檔略過；目錄讀不到回 None。"""
    try:
        names = os.listdir(sessions_dir)
    except OSError:
        return None
    out = {}
    for name in names:
        if not name.endswith(".json"):
            continue
        try:
            with open(os.path.join(sessions_dir, name), encoding="utf-8") as handle:
                rec = json.load(handle)
            pid, sid = int(rec.get("pid")), str(rec.get("sessionId") or rec.get("jobId") or "")
        except (OSError, ValueError, TypeError):
            continue
        if re.match(r"^[0-9a-f]{8}", sid):
            out[pid] = (sid[:8], " ".join(str(rec.get("procStart") or "").split()))
    return out


def attribute(ps_rows, sessions, top=5):
    """每支 session 的子孫行程 CPU 合計。回 {"by_session": [(sid8, cpu, rss_kb, 最吃的指令)…], "total_cpu", "session_cpu"}。

    root pid 的 procStart 對不上 ps 的 lstart（PID 重用）→ 不算那支 session。"""
    roots = {pid: sid for pid, (sid, start) in (sessions or {}).items()
             if pid in ps_rows and (not start or ps_rows[pid]["start"] == start)}
    owner_cache = {}

    def owner(pid):
        chain, cur, seen = [], pid, set()
        while cur and cur not in seen:
            if cur in owner_cache:
                found = owner_cache[cur]
                break
            if cur in roots:
                found = roots[cur]
                break
            seen.add(cur)
            chain.append(cur)
            cur = ps_rows.get(cur, {}).get("ppid")
        else:
            found = None
        for p in chain:
            owner_cache[p] = found
        return found

    agg = {}
    total = 0.0
    for pid, row in ps_rows.items():
        total += row["cpu"]
        sid = owner(pid)
        if not sid:
            continue
        cur = agg.setdefault(sid, {"cpu": 0.0, "rss_kb": 0, "top": ("", -1.0)})
        cur["cpu"] += row["cpu"]
        cur["rss_kb"] += row["rss_kb"]
        if row["cpu"] > cur["top"][1]:
            cur["top"] = (row["comm"], row["cpu"])
    ranked = sorted(agg.items(), key=lambda kv: -kv[1]["cpu"])[:top]
    return {"by_session": [(sid, round(v["cpu"], 1), v["rss_kb"], v["top"][0]) for sid, v in ranked],
            "total_cpu": round(total, 1), "session_cpu": round(sum(v["cpu"] for v in agg.values()), 1)}


def route(categories, attrib, resolve, instances_all, share_min=0.5, min_cpu=10.0):
    """回 [(實例清單, 類別清單, 歸因說明)]——每個元素送一次。

    resolve(sid8) → 實例名或 None；instances_all＝所有實例名。"""
    machine = [c for c in categories if c not in ATTRIBUTABLE]
    attributable = [c for c in categories if c in ATTRIBUTABLE]
    out = []
    if machine:
        out.append((list(instances_all), machine, "機器層：送所有實例"))
    if not attributable:
        return out
    if not attrib or not attrib.get("total_cpu"):
        out.append((list(instances_all), attributable, "未歸屬：讀不到行程／session 資料"))
        return out
    hot = [(sid, cpu, rss, comm) for sid, cpu, rss, comm in attrib["by_session"] if cpu >= min_cpu]
    share = attrib["session_cpu"] / attrib["total_cpu"] if attrib["total_cpu"] else 0.0
    owners = {}
    for sid, cpu, _rss, comm in hot:
        inst = resolve(sid)
        owners.setdefault(inst, []).append(f"{sid}（{cpu:.0f}% CPU，{comm}）")
    if share < share_min or not hot or None in owners:
        why = (f"未歸屬：session 只佔 {share:.0%} CPU" if share < share_min or not hot
               else "未歸屬：有 session 歸不到實例 " + "、".join(owners[None]))
        out.append((list(instances_all), attributable, why))
        return out
    for inst, items in sorted(owners.items()):
        out.append(([inst], attributable, f"歸因：{'、'.join(items)}（session 合計佔 {share:.0%} CPU）"))
    return out


def snapshot(runner, sessions_dir):
    """取一次 ps＋sessions 登記並歸因。任一讀不到 → None（呼叫端當成未歸屬）。"""
    sessions = load_sessions(sessions_dir)
    text = runner(PS_ARGS)
    if sessions is None or not text:
        return None
    return attribute(parse_ps(text), sessions)
