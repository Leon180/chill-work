#!/usr/bin/env python3
"""行程表 → 每個 session 的 CPU／RSS／行程數。**純函式，不做 I/O**（`/api/resources` 用）。

## 歸屬規則（handoff 2026-09-15，見 RESOURCE-TELEMETRY.md）

1. **主要**：`~/.claude/sessions/<pid>.json` 的 pid 當根，根＋所有子孫加總。
2. **PID 身分驗證**：registry 的 `procStart` 是 UTC ctime 字串；`ps` 必須以 `TZ=UTC0` 跑，
   兩邊空白正規化後逐字相等才算同一個行程。**不驗就會把 PID 重用後的無關行程掛到舊 session 上。**
   2026-09-15 實測：不設 TZ 時本地 lstart 與 procStart 差 8 小時，每一支都會被判成重用。
3. **前景喚醒相容**：唯一一個 `claude … --resume <完整 uuid>` 行程可歸給那一支
   （解析規則同 `panel_liveness.resume_targets`：只取第一個 `--resume`）。
4. `claude attach <id>` 是終端 UI 的開銷，不是那一支的工作量——**除非它真的在根的樹裡**，否則不算。
5. 某個已歸屬的根若是另一個根的子孫，外層加總時**在內層根停下**，每個行程只算一次。
6. 行程不在快照裡 → `available: false` 並附原因，**不是 0**。

## 為什麼 top_process 只給類別

`args` 裡有路徑、prompt、token、socket 路徑。這裡只回一個固定集合裡的類別字串，
原始參數離開這支檔案的唯一出口是 `category()`，而它的回傳值是封閉集合。
"""
import os
import re

# 一次 ps 取完所有欄位。args 放最後（它含空白）。
PS_ARGS = ["ps", "-Ao", "pid=,ppid=,lstart=,pcpu=,rss=,etime=,args="]
PS_ENV = {"TZ": "UTC0", "LC_ALL": "C"}

_LINE_RE = re.compile(
    r"^\s*(\d+)\s+(\d+)\s+"
    r"([A-Z][a-z]{2}\s+[A-Z][a-z]{2}\s+\d{1,2}\s+\d\d:\d\d:\d\d\s+\d{4})\s+"
    r"(\d+(?:\.\d+)?)\s+(\d+)\s+(\S+)(?:\s+(.*))?$")
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")

CATEGORIES = frozenset({"claude", "MCP", "go test", "go", "node", "python", "git", "shell", "other"})

REASON_NOT_RUNNING = "session process is not running"
REASON_PID_REUSED = "registry PID now belongs to a different process (start time differs)"
REASON_NOT_CLAUDE = "registry PID is not a Claude process"
REASON_AMBIGUOUS = "more than one foreground --resume process targets this session"
REASON_CLAIMED = "root process is already attributed to another session"


def normalize_start(text):
    """`Wed Sep  2 03:06:12 2026` 與 `Wed Sep 2 03:06:12 2026` 視為相同。"""
    return " ".join(str(text or "").split())


def parse_ps(text):
    """`ps -Ao pid=,ppid=,lstart=,pcpu=,rss=,etime=,args=` 的輸出 → (procs, 解析失敗行數)。"""
    procs, unparsed = {}, 0
    for line in text.splitlines():
        if not line.strip():
            continue
        m = _LINE_RE.match(line)
        if not m:
            unparsed += 1
            continue
        pid = int(m.group(1))
        procs[pid] = {"pid": pid, "ppid": int(m.group(2)),
                      "start": normalize_start(m.group(3)), "cpu": float(m.group(4)),
                      "rss_kb": int(m.group(5)), "etime": m.group(6), "args": m.group(7) or ""}
    return procs, unparsed


def _split_exe(args):
    """args → (執行檔路徑, 其餘 token)。

    桌面 app 的 claude 在 `~/Library/Application Support/Claude/claude-code/<ver>/…/claude`：
    路徑含空白，`split()[0]` 會變成 `…/Application`。絕對路徑開頭時往後接「含 /、
    不以 / 或 - 開頭」的 token，**接出來以 /claude 結尾才採用**；否則維持第一個 token
    （不然 `/usr/bin/python3 tools/run.py` 會被接成 `run.py`）。
    已知誤判：`/usr/bin/python3 tools/claude` 會被當成 claude。
    """
    toks = args.split()
    if not toks:
        return "", []
    if toks[0].startswith("/"):
        path = toks[0]
        for i, tok in enumerate(toks[1:], start=2):
            if tok.startswith(("/", "-")) or "/" not in tok:
                break
            path = f"{path} {tok}"
            if os.path.basename(path) == "claude":
                return path, toks[i:]
    return toks[0], toks[1:]


def _exe(args):
    return os.path.basename(_split_exe(args)[0]).lower()


def is_claude(args):
    return _exe(args) == "claude"


def category(args):
    """原始參數 → 固定集合裡的類別。回傳值一定在 CATEGORIES 裡。"""
    rest = _split_exe(args)[1]
    exe = _exe(args)
    if not exe:
        return "other"
    if exe == "claude":
        return "claude"
    if "mcp" in exe:
        return "MCP"
    if exe in ("node", "npm", "npx", "bun", "deno", "uv", "uvx") or exe.startswith("python"):
        if "mcp" in args.lower():
            return "MCP"
        return "python" if exe.startswith("python") else "node"
    if exe == "go":
        return "go test" if rest and rest[0] == "test" else "go"
    if exe.endswith(".test"):
        return "go test"          # go test 編出來的測試二進位
    if exe == "git":
        return "git"
    if exe in ("zsh", "bash", "sh", "fish", "dash"):
        return "shell"
    return "other"


def resume_uuid(args):
    """`claude … --resume <uuid>` → uuid；`claude attach …` 與非完整 uuid 一律 None。"""
    path, toks = _split_exe(args)
    if not path or os.path.basename(path) != "claude":
        return None
    if toks and toks[0] == "attach":
        return None
    for i, tok in enumerate(toks):
        value = None
        if tok == "--resume" and i + 1 < len(toks):
            value = toks[i + 1]
        elif tok.startswith("--resume="):
            value = tok.split("=", 1)[1]
        if value is not None or tok == "--resume":
            return value if value and _UUID_RE.match(value) else None
    return None


def children_of(procs):
    kids = {}
    for pid, p in procs.items():
        if p["ppid"] != pid:
            kids.setdefault(p["ppid"], []).append(pid)
    return kids


def _ancestors(procs, pid):
    seen, cur = set(), procs.get(pid, {}).get("ppid")
    while cur in procs and cur not in seen:
        seen.add(cur)
        cur = procs[cur]["ppid"]
    return seen


def _registry_root(procs, records):
    """回 (root pid 或 None, 失敗原因)。多筆紀錄時任一筆驗得過就用；否則回最有資訊的原因。"""
    reasons = []
    for rec in records:
        proc = procs.get(rec.get("pid"))
        if proc is None:
            reasons.append(REASON_NOT_RUNNING)
        elif proc["start"] != normalize_start(rec.get("proc_start")):
            reasons.append(REASON_PID_REUSED)
        elif not is_claude(proc["args"]):
            reasons.append(REASON_NOT_CLAUDE)
        else:
            return proc["pid"], ""
    for preferred in (REASON_PID_REUSED, REASON_NOT_CLAUDE):
        if preferred in reasons:
            return None, preferred
    return None, REASON_NOT_RUNNING


def _resume_root(procs, uuid):
    """唯一的前景 `--resume <uuid>` 行程。自己是另一個候選的子孫的先剔掉。"""
    if not uuid:
        return None, ""
    cands = {pid for pid, p in procs.items() if resume_uuid(p["args"]) == uuid}
    tops = [pid for pid in cands if not (_ancestors(procs, pid) & cands)]
    if len(tops) == 1:
        return tops[0], ""
    return None, (REASON_AMBIGUOUS if tops else "")


def find_roots(procs, sessions):
    """sessions：[{id, uuid, registry:[{pid, proc_start}]}] → ({id: (root, confidence)}, {id: 原因})。"""
    roots, reasons, claimed = {}, {}, {}
    for s in sorted(sessions, key=lambda s: s["id"]):
        root, why = _registry_root(procs, s.get("registry") or [])
        confidence = "registry-root"
        if root is None:
            alt, alt_why = _resume_root(procs, s.get("uuid"))
            if alt is not None:
                root, confidence = alt, "foreground-resume"
            elif alt_why:
                why = alt_why
        if root is None:
            reasons[s["id"]] = why or REASON_NOT_RUNNING
        elif root in claimed:
            reasons[s["id"]] = REASON_CLAIMED
        else:
            claimed[root] = s["id"]
            roots[s["id"]] = (root, confidence)
    return roots, reasons


def aggregate(procs, kids, root, stop_at):
    """根＋子孫加總。遇到 `stop_at`（其他 session 的根）就不往下走，避免重複計算。"""
    total_cpu, total_kb, members, stack, seen = 0.0, 0, [], [root], set()
    while stack:
        pid = stack.pop()
        if pid in seen or pid not in procs:
            continue
        seen.add(pid)
        p = procs[pid]
        members.append(p)
        total_cpu += p["cpu"]
        total_kb += p["rss_kb"]
        stack.extend(c for c in kids.get(pid, ()) if c not in stop_at)
    top = max(members, key=lambda p: (p["cpu"], p["rss_kb"]))
    return {"cpu_percent": round(total_cpu, 1), "rss_bytes": total_kb * 1024,
            "process_count": len(members), "top_process": category(top["args"])}


def attribute(procs, sessions):
    """整張行程表 → {id: 對外可見的資源區塊}。這是對外輸出的唯一組裝點。"""
    roots, reasons = find_roots(procs, sessions)
    kids = children_of(procs)
    root_pids = {root for root, _ in roots.values()}
    out = {}
    for sid, (root, confidence) in roots.items():
        block = aggregate(procs, kids, root, root_pids - {root})
        out[sid] = {"available": True, **block, "confidence": confidence}
    for sid, why in reasons.items():
        out[sid] = {"available": False, "reason": why}
    return out
