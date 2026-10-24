#!/usr/bin/env python3
"""task.py：任務事件的單一寫入閘門（DESIGN-worker-task-model §4、§14 第 1a 期；Leon 決策 4e787f71fb29）。

dispatch.sh、auto_verify、人都經由這裡寫 task 串流（`task:<id>`）；投影（tasks／task_conditions）由事件推出、可整個重建。

  task.py create   --intent JSON [--writer dispatch.sh]        # 印出 task id；寫不進去 → rc 3（dispatch 拒派）
  task.py attempt  <task> --session SID [--worktree P]          # 派出後；寫不進去 → 進 spool
  task.py amend    <task> [--remove ID]... [--scope-out TEXT]... [--add KIND]... [--decision DID] --reason TEXT
  task.py verified --jid JID --doc VERIFY_JSON [--awaiting-prs N,...] [--writer auto_verify.hook]
  task.py close    <task> --end done|abandoned|split [--report MAIL] [--child T]...
  task.py show     [<task>] [--json]
  task.py rebuild                                               # 刪投影、從日誌重建
  task.py check    [--json]                                     # 可疑事件＋shadow 比對（舊檔仍是權威）
  task.py replay                                                # 重放 spool

## 第 1a 期的範圍（shadow）
intent／dispatch-verify／closed 檔仍是權威；這裡只**記錄**，不改任何派工行為。投影的狀態是「由事件推出的顯示」：
created → running（attempt）→ verifying（verified 有 U／F）→ done（verified 全 T＠當前版本 → 同時寫 task.closed{done}）。
blocked／waiting_human／租約都是第 2 期。

## 去重與版本（與 §4.3 的一處偏離，有理由）
dedup_key＝`task:<id>:<kind>:<eid>`（eid＝事件產生時的隨機 id），**不是** `<stream_ver>`：spool 的事件是在匯流壞掉時產生的，
當下讀不到版本。寫入時仍是「先查 dedup_key、再查版本」（event_bus.append_stream）：重送＝已寫過；版本被別人推進＝Conflict →
重讀後重新產生（task 事件都是追加型，重新產生只換版本號，內容不變）。

## 安全（殘餘風險，明寫）
writer 是**自我申報**：同 uid 的 worker 能直接寫 DB。投影只接受 writer ∈ VERIFIERS 的 task.verified；auto_verify 另把
dedup_key＋條件雜湊記進 dispatch-verify/<jid>.json，`check` 兩邊對不上就列為可疑。這把安靜的偽造變成大聲的，擋不住。
"""
import argparse
import fcntl
import hashlib
import json
import os
import re
import secrets
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
for _cand in (os.environ.get("ORCH_MAIL_LIB"), os.path.normpath(os.path.join(HERE, os.pardir, "orchestrator")),
              os.path.expanduser("~/orchestrator")):
    if _cand and os.path.exists(os.path.join(_cand, "event_bus.py")):
        sys.path.insert(0, _cand)
        break
import event_bus as bus  # noqa: E402

TASK_RE = re.compile(r"^t-\d{8}-[0-9a-f]{6}$")
DECISION_RE = re.compile(r"^[0-9a-f]{12}$")
COND_RE = re.compile(r"^[a-z0-9_:.\-/]{1,120}$")
ENDS = ("done", "abandoned", "split")
VERIFIERS = ("auto_verify.hook", "task.py-verify")
PROJECTION = """
CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, title TEXT NOT NULL DEFAULT '', state TEXT NOT NULL,
  contract_version INTEGER NOT NULL, contract TEXT NOT NULL, owner TEXT NOT NULL DEFAULT '', session TEXT NOT NULL DEFAULT '',
  attempt INTEGER NOT NULL DEFAULT 0, worktree TEXT NOT NULL DEFAULT '', jid TEXT NOT NULL DEFAULT '',
  end_state TEXT NOT NULL DEFAULT '', created_ts REAL NOT NULL, updated_ts REAL NOT NULL, updated_seq INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS task_conditions (task TEXT NOT NULL, cond_id TEXT NOT NULL, status TEXT NOT NULL,
  observed_version INTEGER NOT NULL, why TEXT NOT NULL DEFAULT '', verified_seq INTEGER NOT NULL,
  PRIMARY KEY (task, cond_id));
"""


class TaskError(Exception):
    pass


def spool_path(path=None):
    """spool 跟著它要重放進去的那個匯流走（PLAN-P1 PR-2）：<bus>.spool.jsonl。以前是全機一份
    ~/.claude/task-spool.jsonl，A 實例寫不進去的事件會被 B 實例重放進 B 的匯流。TASK_SPOOL 可覆寫（測試）。"""
    if os.environ.get("TASK_SPOOL"):
        return os.path.expanduser(os.environ["TASK_SPOOL"])
    try:
        return f"{path or bus.db_path()}.spool.jsonl"
    except Exception:  # noqa: BLE001 — 算不出實例的匯流（設定壞了）也要有地方 spool
        return os.path.expanduser("~/.claude/task-spool.jsonl")


def new_task_id(now=None):
    return time.strftime("t-%Y%m%d-", time.localtime(now or time.time())) + secrets.token_hex(3)


# ── 契約 ──────────────────────────────────────────────────────
def contract_from_intent(task, intent):
    """第 1a 期的契約＝今天的派工參數：--require → kind 條件、--expect → file_exists 條件、--after → deps（只記錄）。"""
    if not isinstance(intent, dict):
        raise TaskError("intent 要是 JSON 物件")
    dod = [{"id": f"kind:{k}", "kind": k} for k in intent.get("require") or [] if k]
    dod += [{"id": f"file:{p}", "kind": "file_exists", "path": p} for p in intent.get("expect") or [] if p]
    if not dod:
        raise TaskError("契約沒有任何 DoD 條件（--expect 或 --require 至少一個）")
    return {"task": task, "contract_version": 1, "title": str(intent.get("name") or intent.get("slug") or "")[:200],
            "slug": intent.get("slug", ""), "why": str(intent.get("why") or "")[:500], "ticket": intent.get("ticket", ""),
            "role": "coder", "parent": None, "dod": dod, "scope_out": [], "deps": list(intent.get("after") or [])}


# ── 寫入（閘門）────────────────────────────────────────────────
def _event(task, kind, payload, writer, now=None, eid=None):
    eid = eid or secrets.token_hex(6)
    return {"source": "task", "entity": f"task:{task}", "stream": f"task:{task}", "kind": kind,
            "ts": now or time.time(), "dedup_key": f"task:{task}:{kind}:{eid}", "payload": payload,
            "writer": writer, "summary": f"{kind} {task}"}


def _write(ev, path=None, tries=3):
    for _ in range(tries):
        expected = bus.stream_version(ev["stream"], path)
        try:
            return bus.append_stream(ev, expected, path)
        except bus.Conflict:
            continue                                  # 追加型事件：重讀版本再寫一次（內容不變）
    raise TaskError(f"{ev['stream']} 連續 {tries} 次版本衝突")


def emit(task, kind, payload, writer, path=None, spool=True, now=None):
    """寫一筆 task 事件。匯流寫不進去：spool=True → 追加到 spool（之後重放）；False → 丟 TaskError（fail-closed）。
    回 (seq 或 None, "written"｜"duplicate"｜"spooled")。"""
    if not TASK_RE.match(task or ""):
        raise TaskError(f"task id 格式不對：{task!r}")
    ev = _event(task, kind, payload, writer, now)
    try:
        replay(path)                                   # 先清掉之前卡住的，保序
        seq, how = _write(ev, path)
    except Exception as exc:  # noqa: BLE001 — BusError／sqlite3.Error／OSError 都算寫不進去
        if isinstance(exc, TaskError) or not spool:
            raise TaskError(f"事件匯流寫不進去：{type(exc).__name__}: {exc}") from exc
        _spool_append(ev, path)
        return None, "spooled"
    apply_event(seq, path)
    return seq, how


def _spool_append(ev, bus_path=None):
    path = spool_path(bus_path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        handle.write(json.dumps(ev, ensure_ascii=False) + "\n")


def replay(path=None):
    """重放 spool（保序）。全部成功才清空；中途失敗留下未寫的（已寫的靠 dedup_key 冪等）。回寫入數。"""
    spath = spool_path(path)
    if not os.path.exists(spath):
        return 0
    with open(spath, "r+", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        lines = [line for line in handle.read().splitlines() if line.strip()]
        done = 0
        for line in lines:
            try:
                ev = json.loads(line)
            except ValueError:
                # 壞掉的一行以前會讓 replay 每次都丟例外，連帶 fail-closed 的 create 拒派所有派工。搬到 .bad 留證據，跳過。
                with open(spath + ".bad", "a", encoding="utf-8") as bad:
                    bad.write(line + "\n")
                continue
            seq, _ = _write(ev, path)
            apply_event(seq, path)
            done += 1
        handle.seek(0)
        handle.truncate()
    return done


def _owner(intent):
    """intent 已帶 owner 就用它；否則照呼叫者算。算不出來回 None（歸屬不是派工的閘門，不擋）。"""
    if isinstance(intent, dict) and isinstance(intent.get("owner"), dict):
        return intent["owner"]
    try:
        import instances
        return instances.owner_for_caller()
    except (ImportError, ValueError, KeyError, OSError):
        return None


def _same_work(contract, owner):
    """去重的鍵：同一個實例、同一個 slug／標題、同一組 DoD 條件＝同一件事（PLAN-P1 PR-2）。"""
    return (str((owner or {}).get("instance") or ""), contract.get("slug", ""), contract.get("title", ""),
            tuple(sorted(c["id"] for c in contract.get("dod") or [])))


def find_open(contract, owner, path=None):
    """還沒到終態、而且跟這份契約是同一件事的任務 id（最新的那個）；沒有回 ""。讀不到投影＝當成沒有。"""
    want = _same_work(contract, owner)
    try:
        conn = _proj(path)
        try:
            rows = conn.execute("SELECT id, contract, owner FROM tasks WHERE end_state = '' AND title = ? "
                                "ORDER BY created_ts DESC", (contract.get("title", ""),)).fetchall()
        finally:
            conn.close()
    except Exception:  # noqa: BLE001
        return ""
    for tid, raw, row_owner in rows:
        try:
            got = _same_work(json.loads(raw), {"instance": row_owner})
        except (ValueError, KeyError, TypeError):
            continue
        if got == want:
            return tid
    return ""


def create(intent, writer="dispatch.sh", path=None, now=None, dedup=False):
    """派工前：寫 task.created。**fail-closed**（寫不進去就丟例外，dispatch.sh 據此拒派）。回 task id。
    dedup=True：同一個實例裡已經有同一件事、還沒結束的任務 → 直接回它的 id，不另建（滿載排隊、重派同一件事
    以前每次都多一個 created：10/22–23 work 有 1069 個同標題的任務）。"""
    task = intent.get("task") if isinstance(intent, dict) and TASK_RE.match(str(intent.get("task") or "")) \
        else new_task_id(now)
    contract = contract_from_intent(task, intent)
    payload = {"contract": contract}
    owner = _owner(intent)
    if dedup and not (isinstance(intent, dict) and intent.get("task")):
        existing = find_open(contract, owner, path)
        if existing:
            return existing
    if owner:
        payload["owner"] = owner                       # 歸屬（instances.owner_for_caller；2026-10-15）
    emit(task, "task.created", payload, writer, path, spool=False, now=now)
    return task


def attempt(task, session, worktree="", writer="dispatch.sh", path=None, now=None, attempt_id="", launcher=""):
    """attempt_id／launcher：PLAN-P1 PR-1（attempts.py 產生）。舊呼叫者不帶也照舊寫。"""
    payload = {"session": session, "worktree": worktree}
    payload.update({k: v for k, v in (("attempt_id", attempt_id), ("launcher", launcher)) if v})
    return emit(task, "task.attempt", payload, writer, path, now=now)


def amend(task, remove=(), scope_out=(), add=(), decision="", reason="", writer="task.py", path=None, now=None):
    """縮小（remove／scope_out）任何人可以；擴大（add）要帶決策 id，否則寫 task.rejected 並丟 TaskError。"""
    row = show(task, path)
    if not row:
        raise TaskError(f"沒有這個任務：{task}")
    if row["end_state"]:
        raise TaskError(f"{task} 已是終態（{row['end_state']}），不能修訂；重開要開新任務")
    contract = json.loads(row["contract"])
    if add and not DECISION_RE.match(decision or ""):
        emit(task, "task.rejected", {"op": "amend.add", "add": list(add), "reason": "擴大範圍要帶決策 id（--decision）"},
             writer, path, now=now)
        raise TaskError("擴大範圍要帶決策 id（--decision）；已記 task.rejected")
    ids = {c["id"] for c in contract["dod"]}
    unknown = [r for r in remove if r not in ids]
    if unknown:
        raise TaskError(f"沒有這些條件：{unknown}")
    dod = [c for c in contract["dod"] if c["id"] not in set(remove)]
    dod += [{"id": f"kind:{k}", "kind": k} for k in add if f"kind:{k}" not in ids]
    if not dod:
        raise TaskError("不能移掉所有 DoD 條件（那是 abandon，不是縮小）")
    new = {**contract, "dod": dod, "scope_out": contract.get("scope_out", []) + list(scope_out),
           "contract_version": contract["contract_version"] + 1}
    emit(task, "task.amended", {"from_v": contract["contract_version"], "to_v": new["contract_version"],
                                "diff": {"removed": list(remove), "added": list(add), "scope_out": list(scope_out)},
                                "decision": decision, "reason": reason[:500], "contract": new}, writer, path, now=now)
    return new


def cleanup(apply=False, path=None):
    """PLAN-P1 PR-2 的一次性清理（Leon 10/25 核可）：從沒接到 attempt 的任務（state=created），同一件事只留最新一筆，
    其他寫 task.closed{abandoned, report: dedup-cleanup}。只加事件、不刪任何東西；投影可以從事件重建。預設 dry-run。"""
    conn = _proj(path)
    try:
        rows = conn.execute("SELECT id, contract, owner, created_ts FROM tasks WHERE state = 'created' AND end_state = '' "
                            "ORDER BY created_ts DESC").fetchall()
    finally:
        conn.close()
    keep, drop = {}, []
    for tid, raw, owner, _ in rows:
        key = _same_work(json.loads(raw), {"instance": owner})
        if key in keep:
            drop.append((tid, keep[key]))
        else:
            keep[key] = tid
    if apply:
        for tid, kept in drop:
            close(tid, "abandoned", report=f"dedup-cleanup: 同一件事保留 {kept}", writer="task.py-cleanup", path=path)
    verb = "已寫" if apply else "會寫（dry-run，加 --apply 照做）"
    return f"從沒派出去的任務 {len(rows)} 個、{len(keep)} 件事；{verb} abandoned：{len(drop)} 個"


def close(task, end, report="", children=(), writer="task.py", path=None, now=None):
    if end not in ENDS:
        raise TaskError(f"end 要是 {ENDS} 之一")
    return emit(task, "task.closed", {"end": end, "report": report, "children": list(children)}, writer, path, now=now)


# ── verify 結果 → 三值條件 ─────────────────────────────────────
def conditions_from_verify(contract, doc, awaiting_prs=()):
    """verify.py --json 的結果 → {cond_id: {s: T|F|U, why}}（§4.1「三值對照」）。
    漏列＝U（今天算 fail，shadow 期是已解釋差異）；CI 只有待跑＝U；ok=None＝U；ok=False＝F。"""
    rows = (doc or {}).get("results") or []
    awaiting = {str(p) for p in awaiting_prs}
    out = {}
    for cond in contract["dod"]:
        if cond["kind"] == "file_exists" and "path" in cond:
            want = os.path.expanduser(cond["path"])
            mine = [r for r in rows if r.get("kind") == "file_exists"
                    and (os.path.expanduser(str(r.get("path", ""))) == want
                         or os.path.basename(str(r.get("path", ""))) == os.path.basename(want))]
        else:
            mine = [r for r in rows if r.get("kind") == cond["kind"]]
        out[cond["id"]] = _tri(cond, mine, awaiting)
    return out


def _tri(cond, rows, awaiting):
    if not rows:
        return {"s": "U", "why": "沒有對應的 claim（漏列）"}
    if any(r.get("ok") is False and not (cond["kind"] == "checks_green" and str(r.get("pr")) in awaiting) for r in rows):
        bad = next(r for r in rows if r.get("ok") is False)
        return {"s": "F", "why": str(bad.get("detail") or "")[:200]}
    if any(r.get("ok") is not True for r in rows):
        return {"s": "U", "why": "CI 待跑" if cond["kind"] == "checks_green" and awaiting else "驗不動（ok=None）"}
    return {"s": "T", "why": ""}


def verified(jid, doc, awaiting_prs=(), writer="auto_verify.hook", path=None, now=None):
    """auto_verify 收工驗證後呼叫。intent 沒有 task id（DISPATCH_TASKS 關著派的）→ 什麼都不寫，回 None。
    回 {"task", "dedup_key", "hash", "all_true"}（auto_verify 存進 dispatch-verify 記錄，供 check 比對）。"""
    task = task_of_job(jid)
    if not task:
        return None
    row = show(task, path)
    if not row:
        raise TaskError(f"intent 有 task {task}，但匯流裡沒有這個任務（可能還在 spool）")
    contract = json.loads(row["contract"])
    conds = conditions_from_verify(contract, doc, awaiting_prs)
    payload = {"contract_version": contract["contract_version"], "conditions": conds, "jid": jid}
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
    ev = _event(task, "task.verified", {**payload, "hash": digest}, writer, now)
    try:
        replay(path)
        seq, _ = _write(ev, path)
        apply_event(seq, path)
    except Exception:  # noqa: BLE001 — Stop hook 只有 30 秒：寫不進去就 spool，不擋收工
        _spool_append(ev)
    all_true = bool(conds) and all(c["s"] == "T" for c in conds.values())
    if all_true and not row["end_state"]:
        close(task, "done", writer=writer, path=path, now=now)
    return {"task": task, "dedup_key": ev["dedup_key"], "hash": digest, "all_true": all_true}


def task_of_job(jid):
    try:
        sys.path.insert(0, HERE)
        import inbox
        import verify_rules
        it = (inbox.intents() or {}).get(verify_rules.job_key(jid)) or {}
    except (ImportError, OSError, ValueError, AttributeError):
        return ""
    task = str(it.get("task") or "")
    return task if TASK_RE.match(task) else ""


# ── 投影 ──────────────────────────────────────────────────────
def _proj(path=None):
    conn = bus.connect(path)
    conn.executescript(PROJECTION)
    return conn


def apply_event(seq, path=None, conn=None):
    """把一筆 task 事件套進投影（冪等：seq <= updated_seq 略過）。"""
    own = conn is None
    conn = conn or _proj(path)
    try:
        row = conn.execute(f"SELECT {', '.join(bus.FIELDS)} FROM events WHERE seq = ?", (seq,)).fetchone()
        if not row:
            return
        ev = dict(zip(bus.FIELDS, row))
        if not ev["stream"] or not ev["stream"].startswith("task:"):
            return
        with conn:
            _apply(conn, ev)
    finally:
        if own:
            conn.close()


def _owner_name(owner):
    """tasks.owner 存歸屬的實例名（payload.owner 是 {instance, orchestrator, parent}）；以前誤填成 writer。"""
    return str(owner.get("instance") or "") if isinstance(owner, dict) else ""


def _apply(conn, ev):
    task, kind, seq, ts = ev["stream"][5:], ev["kind"], ev["seq"], ev["ts"]
    p = json.loads(ev["payload"] or "{}")
    cur = conn.execute("SELECT updated_seq, contract_version, end_state FROM tasks WHERE id = ?", (task,)).fetchone()
    if kind == "task.created":
        if cur is None:
            c = p["contract"]
            conn.execute("INSERT INTO tasks (id, title, state, contract_version, contract, owner, created_ts, updated_ts,"
                         " updated_seq) VALUES (?,?,?,?,?,?,?,?,?)",
                         (task, c.get("title", ""), "created", c["contract_version"], json.dumps(c, ensure_ascii=False,
                          sort_keys=True), _owner_name(p.get("owner")), ts, ts, seq))
        return
    if cur is None or seq <= cur[0] or cur[2]:
        return                                        # 未知任務／已套用／終態後的事件都不動
    if kind == "task.attempt":
        conn.execute("UPDATE tasks SET state='running', session=?, worktree=?, attempt=attempt+1, updated_ts=?,"
                     " updated_seq=? WHERE id=?", (p.get("session", ""), p.get("worktree", ""), ts, seq, task))
    elif kind == "task.amended":
        conn.execute("UPDATE tasks SET contract=?, contract_version=?, updated_ts=?, updated_seq=? WHERE id=?",
                     (json.dumps(p["contract"], ensure_ascii=False, sort_keys=True), p["to_v"], ts, seq, task))
    elif kind == "task.verified" and ev["writer"] in VERIFIERS:
        _apply_verified(conn, task, p, seq, ts, cur[1])
    elif kind == "task.closed":
        conn.execute("UPDATE tasks SET state=?, end_state=?, updated_ts=?, updated_seq=? WHERE id=?",
                     (p["end"], p["end"], ts, seq, task))
    else:
        conn.execute("UPDATE tasks SET updated_seq=? WHERE id=?", (seq, task))   # rejected／非驗證器的 verified


def _apply_verified(conn, task, p, seq, ts, contract_version):
    conds = p.get("conditions") or {}
    for cid, c in conds.items():
        conn.execute("INSERT OR REPLACE INTO task_conditions (task, cond_id, status, observed_version, why, verified_seq)"
                     " VALUES (?,?,?,?,?,?)", (task, cid, c.get("s", "U"), p.get("contract_version", 0),
                                               c.get("why", ""), seq))
    current = p.get("contract_version") == contract_version
    state = "verifying" if not current or any(c.get("s") != "T" for c in conds.values()) else "verified"
    conn.execute("UPDATE tasks SET state=?, jid=?, updated_ts=?, updated_seq=? WHERE id=?",
                 (state, p.get("jid", ""), ts, seq, task))


def rebuild(path=None):
    """刪投影、照 seq 重放所有 task 串流。回套用的事件數。"""
    conn = _proj(path)
    try:
        with conn:
            conn.execute("DELETE FROM tasks")
            conn.execute("DELETE FROM task_conditions")
        seqs = [r[0] for r in conn.execute("SELECT seq FROM events WHERE stream LIKE 'task:%' ORDER BY seq")]
        for seq in seqs:
            apply_event(seq, conn=conn)
        return len(seqs)
    finally:
        conn.close()


def dump(path=None):
    """投影的穩定文字表示（rebuild 位元組一致的驗收用）。"""
    conn = _proj(path)
    try:
        tasks = conn.execute("SELECT * FROM tasks ORDER BY id").fetchall()
        conds = conn.execute("SELECT * FROM task_conditions ORDER BY task, cond_id").fetchall()
    finally:
        conn.close()
    return json.dumps({"tasks": tasks, "conditions": conds}, ensure_ascii=False, sort_keys=True)


def show(task=None, path=None):
    conn = _proj(path)
    try:
        cols = [d[1] for d in conn.execute("PRAGMA table_info(tasks)")]
        if task:
            row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task,)).fetchone()
            if not row:
                return None
            out = dict(zip(cols, row))
            out["conditions"] = {c: {"s": s, "v": v, "why": w} for c, s, v, w in conn.execute(
                "SELECT cond_id, status, observed_version, why FROM task_conditions WHERE task = ? ORDER BY cond_id",
                (task,))}
            out["events"] = [{"v": r[0], "kind": r[1], "writer": r[2], "ts": r[3]} for r in conn.execute(
                "SELECT stream_ver, kind, writer, ts FROM events WHERE stream = ? ORDER BY stream_ver", (f"task:{task}",))]
            return out
        return [dict(zip(cols, r)) for r in conn.execute("SELECT * FROM tasks ORDER BY created_ts DESC")]
    finally:
        conn.close()


# ── 檢查：可疑事件＋shadow 比對 ───────────────────────────────
EXPLAINED = {
    ("U", "fail"): "漏列必備＝U（今天算不符）",
    ("U", "no_claims"): "沒有 claims＝U",
    ("U", "awaiting_ci"): "CI 待跑＝U",
    ("U", "ci_stale"): "CI 逾時仍待跑＝U",
    ("U", "unverifiable"): "驗不動＝U",
}


def check(path=None, verify_dir=None):
    """回 {"suspicious": [...], "diff": [...], "explained": [...]}。舊檔（intent／verify／closed）是權威。"""
    verify_dir = verify_dir or os.path.expanduser("~/.claude/dispatch-verify")
    conn = _proj(path)
    try:
        marks = ",".join("?" * len(VERIFIERS))
        bad_writer = conn.execute("SELECT stream, stream_ver, writer FROM events WHERE kind='task.verified' AND stream "
                                  "LIKE 'task:%' AND writer NOT IN (" + marks + ")", VERIFIERS).fetchall()
        verified_keys = {r[0]: r[1] for r in conn.execute(
            "SELECT dedup_key, payload FROM events WHERE kind='task.verified' AND stream LIKE 'task:%'")}
    finally:
        conn.close()
    out = {"suspicious": [f"{s} v{v}：task.verified 的 writer「{w}」不是驗證器" for s, v, w in bad_writer],
           "diff": [], "explained": []}
    for t in show(path=path) or []:
        _check_task(t, verify_dir, verified_keys, out, path)
    return out


def _check_task(t, verify_dir, verified_keys, out, path):
    jid = t.get("jid") or ""
    rec = {}
    if jid:
        try:
            with open(os.path.join(verify_dir, f"{jid}.json"), encoding="utf-8") as handle:
                rec = json.load(handle)
        except (OSError, ValueError):
            rec = {}
    te = rec.get("task_event") or {}
    if te:
        payload = verified_keys.get(te.get("dedup_key"))
        if payload is None or json.loads(payload).get("hash") != te.get("hash"):
            out["suspicious"].append(f"{t['id']}：dispatch-verify 記錄的驗證事件（{te.get('dedup_key')}）在匯流裡對不上")
    status = rec.get("status", "")
    full = show(t["id"], path)
    marks = {c["s"] for c in (full or {}).get("conditions", {}).values()}
    proj = "T" if marks == {"T"} else "F" if "F" in marks else "U" if marks else ""
    if not status or not proj:
        return
    if (proj, status) in (("T", "pass"), ("T", "deferred"), ("F", "fail")):
        return
    key = (proj, status)
    (out["explained"] if key in EXPLAINED else out["diff"]).append(
        f"{t['id']}（{jid}）：投影 {proj} vs dispatch-verify {status}" + (f"——{EXPLAINED[key]}" if key in EXPLAINED else ""))


# ── CLI ───────────────────────────────────────────────────────
def _parser():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("create")
    c.add_argument("--intent", required=True)
    c.add_argument("--writer", default="dispatch.sh")
    c.add_argument("--dedup", action="store_true", help="同一件事已有未結束的任務就重用它的 id")
    cu = sub.add_parser("cleanup", help="一次性清理：重複而且從沒派出去的任務寫 abandoned（只加事件、不刪）")
    cu.add_argument("--apply", action="store_true")
    a = sub.add_parser("attempt")
    a.add_argument("task")
    a.add_argument("--session", required=True)
    a.add_argument("--worktree", default="")
    a.add_argument("--writer", default="dispatch.sh")
    a.add_argument("--attempt-id", default="")
    a.add_argument("--launcher", default="")
    m = sub.add_parser("amend")
    m.add_argument("task")
    m.add_argument("--remove", action="append", default=[])
    m.add_argument("--scope-out", action="append", default=[])
    m.add_argument("--add", action="append", default=[])
    m.add_argument("--decision", default="")
    m.add_argument("--reason", required=True)
    v = sub.add_parser("verified")
    v.add_argument("--jid", required=True)
    v.add_argument("--doc", required=True, help="verify.py --json 的輸出檔")
    v.add_argument("--awaiting-prs", default="")
    v.add_argument("--writer", default="task.py-verify")
    cl = sub.add_parser("close")
    cl.add_argument("task")
    cl.add_argument("--end", required=True, choices=ENDS)
    cl.add_argument("--report", default="")
    cl.add_argument("--child", action="append", default=[])
    s = sub.add_parser("show")
    s.add_argument("task", nargs="?")
    s.add_argument("--json", action="store_true")
    sub.add_parser("rebuild")
    ck = sub.add_parser("check")
    ck.add_argument("--json", action="store_true")
    sub.add_parser("replay")
    return ap


def _print_show(task, as_json):
    got = show(task)
    if as_json or not task:
        print(json.dumps(got, ensure_ascii=False, indent=1, default=str))
        return 0 if got is not None else 1
    if not got:
        print(f"沒有這個任務：{task}", file=sys.stderr)
        return 1
    print(f"{got['id']}  {got['state']}  v{got['contract_version']}  {got['title']}")
    print(f"  session {got['session'] or '—'}  attempt {got['attempt']}  jid {got['jid'] or '—'}")
    for cid, c in got["conditions"].items():
        print(f"  [{c['s']}] {cid} @v{c['v']} {c['why']}")
    print("  事件：" + " → ".join(f"{e['kind'].split('.', 1)[1]}({e['writer']})" for e in got["events"]))
    return 0


def main(argv=None):
    args = _parser().parse_args(argv)
    try:
        if args.cmd == "create":
            print(create(json.loads(args.intent), writer=args.writer, dedup=args.dedup))
        elif args.cmd == "cleanup":
            print(cleanup(apply=args.apply))
        elif args.cmd == "attempt":
            print(attempt(args.task, args.session, args.worktree, writer=args.writer, attempt_id=args.attempt_id,
                          launcher=args.launcher)[1])
        elif args.cmd == "amend":
            new = amend(args.task, args.remove, args.scope_out, args.add, args.decision, args.reason)
            print(f"{args.task} → v{new['contract_version']}")
        elif args.cmd == "verified":
            with open(args.doc, encoding="utf-8") as handle:
                doc = json.load(handle)
            prs = [p for p in args.awaiting_prs.split(",") if p]
            print(json.dumps(verified(args.jid, doc, prs, writer=args.writer), ensure_ascii=False))
        elif args.cmd == "close":
            print(close(args.task, args.end, args.report, args.child)[1])
        elif args.cmd == "show":
            return _print_show(args.task, args.json)
        elif args.cmd == "rebuild":
            print(f"重建：套用 {rebuild()} 筆事件")
        elif args.cmd == "check":
            res = check()
            print(json.dumps(res, ensure_ascii=False, indent=1) if args.json else
                  "\n".join([f"可疑 {len(res['suspicious'])}、未解釋差異 {len(res['diff'])}、已解釋 {len(res['explained'])}"]
                            + [f"  ⚠️ {x}" for x in res["suspicious"]] + [f"  ✗ {x}" for x in res["diff"]]
                            + [f"  · {x}" for x in res["explained"]]))
            return 1 if res["suspicious"] or res["diff"] else 0
        else:
            print(f"重放 {replay()} 筆")
        return 0
    except (TaskError, bus.BusError, ValueError, OSError, sqlite3.Error) as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 3 if args.cmd == "create" else 2


if __name__ == "__main__":
    sys.exit(main())
