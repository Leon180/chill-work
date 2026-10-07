#!/usr/bin/env python3
"""`--wake` 遇到 state=working 時的旁路判定：看起來在工作、其實已經停住。

用法（dispatch.sh 呼叫，cwd = skill 目錄）：
  python3 wake_stuck.py guard-orchestrator <id>     rc 0 = 不是 orchestrator；其餘 = 拒絕
  python3 wake_stuck.py check <id> <uuid>           rc 0 = 判定停住，放行；2 = 拒絕

## 為什麼要旁路

`claude agents` 的 state 在行程停下後會留殘值（memory session-death-causes-and-diagnosis）。
2026-09-15 ba2a5900 撞到用量上限後停住、agents 仍報 working，`--wake` 一律拒絕，
面板的「叫醒並送出」在它唯一該用的情境被擋。

## 三條全部成立才放行（Leon 2026-09-15 定案），否則照舊拒絕

1. transcript 閒置：主 transcript 與同 session `subagents/*.jsonl` 的最新 mtime 距今
   ≥ DISPATCH_WAKE_STUCK_IDLE_S（預設 900）。**只有 transcript 是可信的活體訊號**
   （memory bg-session-liveness-signal）。子代理跑長工作時主檔不動，所以一起算。
2. 行程樹沒在跑 CPU：`~/.claude/sessions/*.json` 登記的 root PID，procStart 對得上才算它
   （PID 會重用；procStart 是 UTC，ps 要 TZ=UTC0，不設會差 8 小時而全部判成重用）。
   root＋子孫 %cpu 總和 < DISPATCH_WAKE_STUCK_CPU（預設 1.0），取樣 2 次、間隔 3 秒，兩次都低於才算。
   找不到驗得過的 root ＝行程已不在 ＝成立。
3. 讀得到：transcript 存在、ps 成功、sessions 登記讀得了。任一讀不到 ＝ 不放行，不猜。

例外（2026-10-01 Leon 核可決策 53637716e9c4）：條件 1、3 成立，且 transcript 最後有一個
**沒有結果的 tool_use**、行程樹子孫**沒有 shell 行程**（沒有指令在跑）→ 判定卡在權限提示，
放行，不看條件 2 的 CPU——等提示時 root 自己閒置也會取樣到 1～5%（f2f6b202 實測 1.6%）。
有 shell 子行程（例如長跑的 go test）時照舊走條件 2。

不提供強制旗標。
"""
import glob
import json
import os
import re
import subprocess
import sys
import time

IDLE_S_DEFAULT = 900
CPU_DEFAULT = 1.0
SAMPLES = 2
GAP_S_DEFAULT = 3            # 測試用 DISPATCH_WAKE_STUCK_GAP_S 縮短；判定語義不變

HOME = os.path.expanduser("~")
JOBS_DIR = os.path.join(HOME, ".claude", "jobs")
SESSIONS_DIR = os.path.join(HOME, ".claude", "sessions")
PROJECTS_DIR = os.path.join(HOME, ".claude", "projects")
ORCH_REGISTRY = os.path.join(HOME, ".claude", "dispatch-orchestrators")
SUBAGENT_DIR = "subagents"

PS_ARGS = ["ps", "-Ao", "pid=,ppid=,lstart=,pcpu=,comm="]
_PS_LINE = re.compile(
    r"^\s*(\d+)\s+(\d+)\s+"
    r"([A-Z][a-z]{2}\s+[A-Z][a-z]{2}\s+\d{1,2}\s+\d\d:\d\d:\d\d\s+\d{4})\s+"
    r"(\d+(?:\.\d+)?)(?:\s+(\S.*?))?\s*$")
# Bash 工具的指令都跑在這類子行程裡；子孫有 shell ＝有指令在跑，沒有＝沒在跑任何指令。
SHELLS = frozenset({"zsh", "bash", "sh"})
TRANSCRIPT_TAIL_BYTES = 2_000_000

REFUSE = "❌ 拒絕：它正在工作，"


# ── orchestrator ─────────────────────────────────────────────
def orchestrator_ids(path=ORCH_REGISTRY):
    """寬鬆解析（同面板 panel_orch.ids）：一行一個，`#` 起頭是註解，取第一個 token 的前 8 碼。
    檔案不存在 → 空集合；其他讀取失敗 → None（呼叫端要拒絕）。"""
    try:
        with open(path) as handle:
            lines = handle.read().splitlines()
    except FileNotFoundError:
        return frozenset()
    except OSError:
        return None
    tokens = (line.split()[0] for line in lines if line.strip() and not line.strip().startswith("#"))
    return frozenset(tok[:8].lower() for tok in tokens)


def guard_orchestrator(sid):
    ids = orchestrator_ids()
    if ids is None:
        return False, ["❌ 拒絕：讀不到 orchestrator 登記檔，無法確認它不是 orchestrator。"]
    if sid[:8].lower() in ids:
        return False, [f"❌ 拒絕：{sid} 是 orchestrator（登記在 dispatch-orchestrators）。",
                       "   wake 會先 claude stop，對 orchestrator 等於把它停掉，不分 state 一律不做。"]
    return True, []


# ── 條件 1：transcript ────────────────────────────────────────
def transcript_path(sid, uuid):
    """state.json 的 linkScanPath；檔案不在時 glob `projects/*/<uuid>.jsonl` 取最新
    （transcript 會隨換 worktree 搬家，memory bg-session-liveness-signal）。找不到回 ""。"""
    try:
        with open(os.path.join(JOBS_DIR, sid, "state.json")) as handle:
            link = json.load(handle).get("linkScanPath") or ""
    except (OSError, ValueError, AttributeError):
        link = ""
    if isinstance(link, str) and link.endswith(".jsonl") and os.path.isfile(link):
        return link
    if not re.fullmatch(r"[0-9a-f-]{36}", uuid or ""):
        return ""
    found = [p for p in glob.glob(os.path.join(PROJECTS_DIR, "*", uuid + ".jsonl")) if os.path.isfile(p)]
    return max(found, key=os.path.getmtime) if found else ""


def newest_mtime(path):
    """主 transcript 與 subagents/*.jsonl 的最新 mtime。主檔讀不到回 None。"""
    try:
        newest = os.stat(path).st_mtime
    except OSError:
        return None
    for sub in glob.glob(os.path.join(path[:-len(".jsonl")], SUBAGENT_DIR, "*.jsonl")):
        try:
            newest = max(newest, os.stat(sub).st_mtime)
        except OSError:
            continue          # 列出後被搬走；主檔已讀到，不影響判定方向
    return newest


def pending_tool(path):
    """transcript 最後一個「發出但沒有 tool_result」的工具名稱；沒有或讀不到 → ""。

    2026-10-01：卡在權限提示的 worker，transcript 的最後一筆就是一個沒有結果的 tool_use
    （f2f6b202 停在 Write、aa7259aa 停在 git switch、771bba8d 停在 make wire）。
    """
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            handle.seek(max(0, handle.tell() - TRANSCRIPT_TAIL_BYTES))
            lines = handle.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    open_calls = {}
    for line in lines:
        try:
            content = json.loads(line).get("message", {}).get("content")
        except (ValueError, AttributeError):
            continue          # 尾端截斷的第一行、或非物件列
        if not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                open_calls = {**open_calls, block.get("id"): block.get("name") or "?"}
            elif block.get("type") == "tool_result":
                open_calls = {k: v for k, v in open_calls.items() if k != block.get("tool_use_id")}
    return list(open_calls.values())[-1] if open_calls else ""


# ── 條件 2：行程樹 CPU ────────────────────────────────────────
def parse_ps(text):
    procs = {}
    for line in text.splitlines():
        m = _PS_LINE.match(line)
        if m:
            procs[int(m.group(1))] = {"ppid": int(m.group(2)), "start": " ".join(m.group(3).split()),
                                      "cpu": float(m.group(4)), "comm": m.group(5) or ""}
    return procs


def ps_snapshot():
    """一次 ps 取整張行程表。失敗或解析不到任何一行 → None。"""
    try:
        run = subprocess.run(PS_ARGS, capture_output=True, text=True, timeout=15,
                             env={**os.environ, "TZ": "UTC0", "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError):
        return None
    procs = parse_ps(run.stdout) if run.returncode == 0 else {}
    return procs or None


def registry_records(sid):
    """sessions/*.json 裡 sessionId 前 8 碼相符的 [(pid, procStart)]。目錄或任一檔讀不到 → None。"""
    if not os.path.isdir(SESSIONS_DIR):
        return None
    out = []
    for path in glob.glob(os.path.join(SESSIONS_DIR, "*.json")):
        try:
            with open(path) as handle:
                rec = json.load(handle)
        except FileNotFoundError:
            continue          # 行程結束時登記檔被移除，屬正常
        except (OSError, ValueError):
            return None       # 讀不到的那份可能就是它的——不猜
        if isinstance(rec, dict) and str(rec.get("sessionId") or "")[:8] == sid[:8]:
            out.append((rec.get("pid"), " ".join(str(rec.get("procStart") or "").split())))
    return out


def tree_cpu(procs, root):
    total, stack, seen = 0.0, [root], set()
    kids = {}
    for pid, p in procs.items():
        kids.setdefault(p["ppid"], []).append(pid)
    while stack:
        pid = stack.pop()
        if pid in seen or pid not in procs:
            continue
        seen.add(pid)
        total += procs[pid]["cpu"]
        stack.extend(k for k in kids.get(pid, ()) if k != pid)
    return total


def tree_has_shell(procs, root):
    """root 的子孫（不含 root）裡有沒有 shell 行程——Bash 工具的指令正在跑的訊號。"""
    kids = {}
    for pid, p in procs.items():
        kids.setdefault(p["ppid"], []).append(pid)
    stack, seen = [k for k in kids.get(root, ()) if k != root], set()
    while stack:
        pid = stack.pop()
        if pid in seen or pid not in procs:
            continue
        seen.add(pid)
        if os.path.basename(procs[pid]["comm"].split()[0] if procs[pid]["comm"] else "").lstrip("-") in SHELLS:
            return True
        stack.extend(child for child in kids.get(pid, ()) if child != pid)
    return False


def sample_once(records, snapshot):
    """→ (cpu 總和, 驗得過的 root 列表, 對不上的 PID 列表, 子孫有 shell?)；ps 失敗 → None。"""
    procs = snapshot()
    if procs is None:
        return None
    roots, reused = [], []
    for pid, start in records:
        proc = procs.get(pid)
        if proc is None:
            continue
        (roots if proc["start"] == start else reused).append(pid)
    return (sum(tree_cpu(procs, r) for r in roots), roots, reused,
            any(tree_has_shell(procs, r) for r in roots))


# ── 判定 ─────────────────────────────────────────────────────
def _env_number(name, default):
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return default
    value = float(raw)                      # 非數字 → ValueError，由呼叫端轉成拒絕
    if value < 0:
        raise ValueError(name)
    return value


def _dur(seconds):
    seconds = int(seconds)
    return f"{seconds // 60} 分鐘" if seconds >= 60 else f"{seconds} 秒"


def check(sid, uuid, now=None, snapshot=ps_snapshot, sleep=time.sleep):
    """→ (放行?, 要印的行)。"""
    try:
        idle_min = _env_number("DISPATCH_WAKE_STUCK_IDLE_S", IDLE_S_DEFAULT)
        cpu_max = _env_number("DISPATCH_WAKE_STUCK_CPU", CPU_DEFAULT)
        gap = _env_number("DISPATCH_WAKE_STUCK_GAP_S", GAP_S_DEFAULT)
    except ValueError:
        return False, [REFUSE + "門檻環境變數不是非負數字，無法判定是否停住。"]

    path = transcript_path(sid, uuid)
    newest = newest_mtime(path) if path else None
    if newest is None:
        return False, [REFUSE + "讀不到 transcript，無法判定是否停住。"]
    idle = max(0.0, (time.time() if now is None else now) - newest)
    if idle < idle_min:
        return False, [REFUSE + f"transcript 最後動靜 {_dur(idle)}前（門檻 {_dur(idle_min)}）。"]

    records = registry_records(sid)
    if records is None:
        return False, [REFUSE + "讀不到 ~/.claude/sessions 登記，無法確認行程是否還在。"]
    samples = []
    for i in range(SAMPLES):
        if i:
            sleep(gap)
        got = sample_once(records, snapshot)
        if got is None:
            return False, [REFUSE + "讀不到行程表（ps 失敗），無法判定是否停住。"]
        samples.append(got)
    return _verdict(idle, idle_min, cpu_max, samples, pending_tool(path))


def _root_note(samples):
    roots = sorted({r for _, rs, _, _ in samples for r in rs})
    reused = sorted({r for _, _, rs, _ in samples for r in rs} - set(roots))
    note = (f"root PID {', '.join(map(str, roots))} 在" if roots
            else "root PID 不在（行程已結束）")
    if reused:
        note += f"；登記的 PID {', '.join(map(str, reused))} procStart 對不上（PID 重用），不當成它"
    return note


def _verdict(idle, idle_min, cpu_max, samples, pending=""):
    cpus = "／".join(f"{cpu:.1f}%" for cpu, _, _, _ in samples)
    shell_running = any(shell for _, _, _, shell in samples)
    # 等權限提示：有沒結果的 tool_use、且沒有任何 shell 子行程在跑指令。這時 root 自己的
    # CPU（閒置也會取樣到 1～5%）不代表在工作，不拿來擋（2026-10-01 f2f6b202 被擋兩次）。
    if pending and not shell_running:
        return True, ["⚠️ state=working 但判定卡在權限提示，放行：",
                      f"   transcript 閒置 {_dur(idle)}（門檻 {_dur(idle_min)}）",
                      f"   最後一個工具呼叫 {pending} 沒有結果，且沒有 shell 子行程在跑指令",
                      f"   行程樹 CPU {cpus}（不採計：等提示時 root 本身也有 CPU）",
                      f"   {_root_note(samples)}"]
    if any(cpu >= cpu_max for cpu, _, _, _ in samples):
        return False, [REFUSE + f"行程樹 CPU {cpus}（門檻 {cpu_max:g}）。"]
    return True, ["⚠️ state=working 但判定已停住，放行：",
                  f"   transcript 閒置 {_dur(idle)}（門檻 {_dur(idle_min)}）",
                  f"   行程樹 CPU {cpus}（門檻 {cpu_max:g}，取樣 {len(samples)} 次）",
                  f"   {_root_note(samples)}"]


def main(argv):
    if len(argv) == 3 and argv[1] == "guard-orchestrator":
        ok, lines = guard_orchestrator(argv[2])
    elif len(argv) == 4 and argv[1] == "check":
        ok, lines = check(argv[2], argv[3])
    else:
        print("用法: wake_stuck.py guard-orchestrator <id> | check <id> <uuid>", file=sys.stderr)
        return 2
    for line in lines:
        print(line, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
