#!/usr/bin/env python3
"""「全部復原」的預覽：逐支分類、說理由、列出動作。**這支檔案零副作用**（只讀）。

Leon 2026-09-11：「需要讓工作面板有一個按鈕可以直接將所有的狀態復原，
不然還是得一個一個回到 claude code ui 上看」。session 常被閒置回收或中途斷線，
被 --wake 叫醒的在面板上看起來是睡著的，他得逐支開 UI 確認。

## 分類（依序比對，第一個成立的就是答案）

| 分類 | 判準 | 動作 |
|---|---|---|
| 排除 | orchestrator（`~/.claude/dispatch-orchestrators`） | 不列 |
| 正常 | 已結案（`inbox.closed()` 帳本） | 無 |
| 顯示不實 | agents 說 done/stopped，但有舊式 `--resume` 行程，或 transcript ≤ 90 秒內寫過且晚於 registry 最後更新 30 秒以上 | 無（面板直接改顯示成在跑） |
| 被閒置回收 | daemon.log 最後退場原因是 `retire:idle-prompt`，而且沒有任何行程訊號 | `orch.sh --respawn <id>` |
| 中途斷線 | agents 說 working/blocked，或 agents 說 done 但 timeline 最後一筆不是 done；沒有任何行程訊號；transcript 超過 10 分鐘沒動 | `dispatch.sh --wake <id> <固定續跑訊息>`（**燒 token**） |
| 判斷不了 | 像中途斷線但 transcript 找不到或未滿 10 分鐘；或不認得的狀態 | 無，理由照列 |
| 正常 | 其餘 | 無 |

「行程訊號」＝ agents 有 pid、`~/.claude/sessions` 有登記、行程表有 `--resume` 指到它，任一個。

## 刻意的判斷（orchestrator 的規格沒寫到的邊界）

- **已結案的一律不動**：結案是 Leon 做的決定，復原它等於推翻那個決定。
- **stopped 不自動喚醒**：`claude stop` 是明確的動作（人或 --wake 做的），不是斷線；
  真資料上 stopped 動輒二十幾支，全部喚醒是一次燒掉幾百萬 token 前綴。
- **顯示不實多一道「晚於 registry」**：只看「90 秒內寫過」會把剛交件的那一支判成在跑
  （見 panel_liveness.py 的同一條理由）。
- **daemon.log 的退場原因與 respawn.py 同一條規則**（`_exit_reasons` 逐字照搬）。這是複本，
  所以分類與 respawn.py 可能分岔；但真正執行時仍走 `orch.sh --respawn` 的四道檢查，分岔只會
  變成「預覽說可以、執行被拒並回原文」，不會變成誤叫。
"""
import datetime
import glob
import hashlib
import json
import os
import re
import threading
import time

PROJECTS_DIR = os.path.expanduser(os.environ.get("PANEL_PROJECTS_DIR") or "~/.claude/projects")
JOBS_DIR = os.path.expanduser(os.environ.get("PANEL_JOBS_DIR") or "~/.claude/jobs")
DAEMON_LOG = os.path.expanduser(os.environ.get("DAEMON_LOG") or "~/.claude/daemon.log")
DISPLAY_FRESH_S = 90          # 顯示不實：transcript 在這麼多秒內寫過
QUIET_MARGIN_S = 30           # …而且晚於 registry 最後更新這麼多秒
STALE_S = 600                 # 中途斷線：transcript 超過這麼多秒沒動
PREVIEW_TTL_S = 600           # 預覽多久之後不能拿來執行
KNOWN_STATES = ("working", "blocked", "done", "stopped")
_ID_RE = re.compile(r"^[0-9a-f]{8}$")
_LOG_RE = re.compile(r"\bbg (claimed-spare|retire|settled) ([0-9a-f]{8})\b(.*)$")

CATEGORIES = {
    "display_mismatch": "顯示不實",
    "idle_retired": "被閒置回收",
    "disconnected": "中途斷線",
    "undetermined": "判斷不了",
    "normal": "正常",
}
ACTIONS = {"idle_retired": "respawn", "disconnected": "wake"}

_previews = {}
_previews_lock = threading.Lock()


def _epoch(iso):
    if not iso:
        return None
    try:
        return datetime.datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def exit_reasons(path=None):
    """daemon.log → {id: 最後一次上線之後的退場原因}。規則與 respawn.py last_exit_reason() 相同，
    差別只在這裡一次掃完所有 id（daemon.log 只讀一遍）。讀不到回 (None, 錯誤訊息)。"""
    out = {}
    try:
        with open(path or DAEMON_LOG, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                m = _LOG_RE.search(line)
                if not m:
                    continue
                verb, sid, rest = m.groups()
                if verb == "claimed-spare":
                    out[sid] = "claimed"
                elif verb == "retire" and rest.startswith(":"):
                    out[sid] = "retire:" + rest[1:].split(",", 1)[0].strip()
                elif verb == "settled" and out.get(sid) == "claimed":
                    out[sid] = "settled:" + line.strip().split()[-1]
    except OSError as exc:
        return None, f"讀不到 {path or DAEMON_LOG}：{exc}"
    return out, ""


def timeline_last_state(sid, jobs_dir=None):
    """timeline.jsonl 最後一筆的 state。只讀檔尾 8KB。"""
    path = os.path.join(jobs_dir or JOBS_DIR, sid, "timeline.jsonl")
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 8192))
            lines = fh.read().decode("utf-8", "ignore").splitlines()
    except OSError:
        return None
    for raw in reversed(lines):
        try:
            return json.loads(raw).get("state")
        except ValueError:
            continue
    return None


def transcript_mtime(sid, projects_dir=None):
    """每次重新找：`<projects>/*/<id>*.jsonl` 最新的 mtime 與路徑。session 進 worktree 會換目錄。"""
    best = (None, "")
    for path in glob.glob(os.path.join(projects_dir or PROJECTS_DIR, "*", sid + "*.jsonl")):
        try:
            m = os.path.getmtime(path)
        except OSError:
            continue
        if best[0] is None or m > best[0]:
            best = (m, path)
    return best


def _normal(reason):
    return "normal", [reason]


def _decide(r):
    """單一 session 的分類。純函式。回 (category, [理由…])。"""
    state, age, procs = r["state"], r["transcript_age_s"], r["proc_signals"]
    if r["closed"]:
        return _normal("已結案（Leon 標記過），不動")
    if state in ("done", "stopped"):
        if r["resume_ps"]:
            return "display_mismatch", [f"agents 說 {state}，但行程表裡有舊式 claude --resume 在跑它"]
        if age is not None and age <= DISPLAY_FRESH_S:
            quiet = _epoch(r["updated_at"])
            if quiet is None or r["transcript_mtime"] - quiet >= QUIET_MARGIN_S:
                return "display_mismatch", [f"agents 說 {state}，但 transcript {round(age)} 秒前還在寫，"
                                            "晚於 registry 最後一次更新"]
    if r["daemon_reason"] == "retire:idle-prompt":
        if procs:
            return _normal("被閒置回收過，但現在已經有行程（" + "；".join(procs) + "）")
        why = ["daemon.log 最後退場原因是 retire:idle-prompt（停在提示處被回收），現在沒有行程"]
        if state == "stopped":
            # 2026-09-11 真資料：15 支候選裡 11 支是 stopped。stop 是明確的動作，
            # 叫回每支又佔一個常駐行程，所以照列、但畫面上預設不勾，由人決定。
            why.append("agents 記 stopped（之後被 claude stop 過）：叫回會重新佔一個常駐行程，預設不勾")
        return "idle_retired", why
    interrupted = state in ("working", "blocked") or (
        state == "done" and r["timeline_last"] not in (None, "done"))
    if interrupted:
        why = (f"agents 說 {state}" if state != "done"
               else f"agents 說 done，但 timeline 最後一筆是 {r['timeline_last']}")
        if procs:
            return _normal(why + "，而且有行程（" + "；".join(procs) + "）")
        if age is None:
            return "undetermined", [why + "、沒有行程，但找不到 transcript，量不到它多久沒動"]
        if age < STALE_S:
            return "undetermined", [why + f"、沒有行程，但 transcript {round(age)} 秒前還動過，"
                                    f"未滿 {STALE_S // 60} 分鐘，先不判定斷線"]
        return "disconnected", [why + f"、沒有行程、transcript {round(age / 60)} 分鐘沒動"]
    if state == "stopped":
        return _normal("被停下（stop 是明確的動作，不是斷線；不自動喚醒）")
    if state not in KNOWN_STATES:
        return "undetermined", [f"不認得的狀態 {state!r}"]
    return _normal(f"agents 說 {state}")


def classify(r):
    category, reasons = _decide(r)
    return {
        "id": r["id"], "name": r["name"], "state": r["state"],
        "category": category, "label": CATEGORIES[category],
        "action": ACTIONS.get(category), "burns_tokens": category == "disconnected",
        "reasons": reasons,
        "evidence": {k: r[k] for k in ("daemon_reason", "timeline_last", "proc_signals",
                                       "transcript_path", "updated_at")}
                    | {"transcript_age_s": None if r["transcript_age_s"] is None
                       else round(r["transcript_age_s"])},
    }


def gather(src, now=None):
    """把每一支 session 的原始證據收齊。src 提供 agents()／job(id)／registered()／closed()／
    protected()／ps_targets()。回 (records, 錯誤訊息清單)。"""
    now = time.time() if now is None else now
    agents = src.agents()
    if agents is None:
        return [], ["claude agents --all 讀不到，無法預覽"]
    reasons, log_err = exit_reasons()
    errors = [log_err] if log_err else []
    targets, ps_err = src.ps_targets()
    if ps_err:
        errors.append(ps_err)
    registered, closed, protected = src.registered(), src.closed(), src.protected()
    records = []
    for a in agents:
        sid = str(a.get("id") or "")[:8]
        if not _ID_RE.match(sid) or sid in protected:
            continue
        job = src.job(sid) or {}
        uuid = str(job.get("sessionId") or a.get("sessionId") or "")
        resume_ps = any(t == uuid or t[:8] == sid for t in targets) if uuid else any(t[:8] == sid for t in targets)
        procs = ([f"pid={a.get('pid')}"] if a.get("pid") else []) \
            + (["~/.claude/sessions 有它的登記檔"] if sid in registered else []) \
            + (["行程表裡有 claude --resume 指到它"] if resume_ps else []) \
            + (["讀不到行程表，無法確認沒有 --resume 行程"] if ps_err else [])
        mtime, tpath = transcript_mtime(sid)
        records.append({
            "id": sid, "name": a.get("name") or job.get("name") or sid,
            "state": str(a.get("state") or ""), "closed": sid in closed,
            "proc_signals": procs, "resume_ps": resume_ps,
            "transcript_mtime": mtime, "transcript_path": tpath,
            "transcript_age_s": None if mtime is None else max(0.0, now - mtime),
            "updated_at": job.get("updatedAt"), "timeline_last": timeline_last_state(sid),
            "daemon_reason": (reasons or {}).get(sid, "" if reasons is not None else "（daemon.log 讀不到）"),
        })
    return records, errors


def current_items(src, now=None):
    """現在的分類（不存成預覽）。執行前的重新分類用這個。回 ({id: item}, 錯誤訊息清單)。"""
    records, errors = gather(src, now)
    return {r["id"]: classify(r) for r in records}, errors


def plan_hash(items):
    """整份預覽的指紋：任何一支的分類或動作變了，雜湊就變。"""
    canon = sorted((i["id"], i["category"], i["action"] or "") for i in items)
    return hashlib.sha256(json.dumps(canon).encode()).hexdigest()


def preview(src, now=None):
    """GET /api/restore/preview 的內容。存一份在記憶體裡，執行時只認得存過的預覽。"""
    now = time.time() if now is None else now
    records, errors = gather(src, now)
    items = sorted((classify(r) for r in records),
                   key=lambda i: (list(CATEGORIES).index(i["category"]), i["id"]))
    digest = plan_hash(items)
    with _previews_lock:
        for k in [k for k, v in _previews.items() if now - v["at"] > PREVIEW_TTL_S]:
            del _previews[k]
        _previews[digest] = {"at": now, "items": {i["id"]: i for i in items}}
    counts = {c: sum(1 for i in items if i["category"] == c) for c in CATEGORIES}
    return {"plan_hash": digest, "at": now, "ttl_s": PREVIEW_TTL_S, "items": items,
            "counts": counts, "errors": errors}


def stored_preview(digest, now=None):
    now = time.time() if now is None else now
    with _previews_lock:
        hit = _previews.get(digest)
    if not hit or now - hit["at"] > PREVIEW_TTL_S:
        return None
    return hit
