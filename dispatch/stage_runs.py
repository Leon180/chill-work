#!/usr/bin/env python3
"""stage_runs：每個 attempt 一列（DESIGN-stage-dag §4.5 的子集；docs/PLAN-P1-records.md PR-4）。P1 只有一個 stage（task）。

  python3 stage_runs.py rebuild [--instance X]                       # 重建投影表（該實例匯流 DB 裡的 stage_runs）
  python3 stage_runs.py report [--hours 168] [--instance X] [--json]  # P1 結束條件 1：已結束的 attempt 有沒有 usd／outcome／fail_reason

一個 attempt＝意向書裡帶 attempt id 的一支 session（PLAN-P1 PR-1 之後派的）。來源全部唯讀、可以重算：
  意向書（attempt id、task、實例）、jobs/<id>/state.json（開始時間、session 狀態）、dispatch-verify/<id>.json（verify 結果）、
  dispatch-closed.json（結案時間與理由）、該實例匯流的 attempt.stopped（成本；attempt_cost.py 寫的）。

outcome／fail_reason（§4.5 的封閉 enum；P1 只用得到這幾個，其餘要讀 transcript 判斷的留到 P2，先記 unknown）：
  verify pass                     → passed      （fail_reason 空）
  人工結案而且沒 pass             → abandoned   human_abandon
  verify fail                     → failed      guard_F:verify
  verify no_claims                → failed      guard_F:no_claims
  verify unverifiable／error      → failed      unknown
  session 已結束卻沒有 verify 紀錄 → abandoned   lease_expired
  其他（還在跑、等 CI、deferred）  → 空＝尚未結束，不算進覆蓋率
"""
import argparse
import datetime
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

COLUMNS = ("attempt_id", "task", "instance", "session_id", "started_at", "stopped_at", "verified_at", "ended_at",
           "tokens_in", "tokens_out", "tokens_cache_read", "tokens_cache_write", "usd", "verify_status", "outcome",
           "fail_reason", "close_reason", "unknown_models")
SCHEMA = ("CREATE TABLE IF NOT EXISTS stage_runs (" + ", ".join(
    f"{c} {'TEXT PRIMARY KEY' if c == 'attempt_id' else 'REAL' if c.endswith('_at') or c == 'usd' else 'INTEGER' if c.startswith('tokens') else 'TEXT'}"
    for c in COLUMNS) + ")")
ENDED_SESSION = {"done", "stopped", "failed", "error", "killed"}


def _epoch(value):
    if isinstance(value, (int, float)):
        return value / 1000 if value > 1e11 else float(value)
    if isinstance(value, str) and value:
        try:
            return datetime.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def outcome(verify_status, closed, session_state):
    """(outcome, fail_reason)；還沒結束回 ("", "")。"""
    if verify_status == "pass":
        return "passed", ""
    if closed:
        return "abandoned", "human_abandon"
    mapping = {"fail": "guard_F:verify", "no_claims": "guard_F:no_claims", "unverifiable": "unknown", "error": "unknown"}
    if verify_status in mapping:
        return "failed", mapping[verify_status]
    if not verify_status and session_state in ENDED_SESSION:
        return "abandoned", "lease_expired"
    return "", ""


def _costs(path):
    """{attempt_id: 最新的 attempt.stopped payload}。"""
    import attempt_cost
    bus = attempt_cost._bus()
    if not os.path.exists(path or bus.db_path()):
        return {}
    out = {}
    for row in attempt_cost.all_events(("attempt.stopped",), path):
        payload = row.get("payload")
        try:
            payload = json.loads(payload) if isinstance(payload, str) else payload or {}
        except ValueError:
            continue
        if payload.get("attempt_id"):
            out[payload["attempt_id"]] = {**payload, "_ts": row.get("ts")}
    return out


def rows(instance=None, path=None):
    """這個實例（None＝全部）的 attempt 列。"""
    import attempt_cost
    import auto_verify
    import inbox
    closed, out = inbox.closed(), []
    costs = _costs(path)
    for sid, intent in sorted((inbox.intents() or {}).items()):
        aid = str(intent.get("attempt") or "")
        inst = str(intent.get("instance") or "work")
        if not aid or (instance and inst != instance):
            continue
        jid = sid[:8]
        state = attempt_cost._state(jid)
        rec = auto_verify.read_record(jid) or {}
        status = "" if rec.get("status") == "running" else str(rec.get("status") or "")
        close = closed.get(sid) or closed.get(jid) or {}
        result, reason = outcome(status, bool(close), str(state.get("state") or ""))
        cost = costs.get(aid) or {}
        tokens = cost.get("tokens") or {}
        out.append({"attempt_id": aid, "task": str(intent.get("task") or ""), "instance": inst, "session_id": jid,
                    "started_at": _epoch(state.get("createdAt")), "stopped_at": cost.get("_ts"),
                    "verified_at": rec.get("at_epoch") if status else None, "ended_at": _epoch(close.get("at")),
                    "tokens_in": tokens.get("input_tokens"), "tokens_out": tokens.get("output_tokens"),
                    "tokens_cache_read": tokens.get("cache_read_input_tokens"),
                    "tokens_cache_write": tokens.get("cache_creation_input_tokens"),
                    "usd": cost.get("usd"), "verify_status": status, "outcome": result, "fail_reason": reason,
                    "close_reason": str(close.get("reason") or "")[:300],
                    "unknown_models": ",".join(cost.get("unknown_models") or [])})
    return out


def rebuild(instance, path=None):
    """投影：先清掉這個實例的列再整批寫入（可以隨時重跑，結果只取決於來源）。回列數。"""
    import attempt_cost
    path = path or _bus_path(instance)
    data = rows(instance, path)
    bus = attempt_cost._bus()
    if not data and not os.path.exists(path or bus.db_path()):
        return 0                                     # 沒列可寫、匯流也還不存在：不建檔（watchdog 每 10 分鐘會跑）
    conn = bus.connect(path)
    try:
        with conn:
            conn.execute(SCHEMA)
            conn.execute("DELETE FROM stage_runs WHERE instance = ?", (instance,))
            conn.executemany(f"INSERT OR REPLACE INTO stage_runs ({', '.join(COLUMNS)}) VALUES "
                             f"({', '.join('?' * len(COLUMNS))})", [tuple(r[c] for c in COLUMNS) for r in data])
    finally:
        conn.close()
    return len(data)


def _bus_path(instance):
    try:
        import instances
        return instances.get(instance)["bus_path"]
    except Exception:  # noqa: BLE001
        return None


def coverage(data, since):
    """結束條件 1：自 since 以來開始、而且已結束的 attempt，有 usd／outcome／fail_reason 的比例。"""
    ended = [r for r in data if r["outcome"] and (r["started_at"] or 0) >= since]
    has = {"usd": sum(r["usd"] is not None for r in ended),
           "outcome": len(ended),
           "fail_reason": sum(bool(r["fail_reason"]) or r["outcome"] == "passed" for r in ended)}
    complete = [r for r in ended if r["usd"] is not None and (r["fail_reason"] or r["outcome"] == "passed")]
    return {"ended": len(ended), "complete": len(complete), "has": has,
            "running": sum(1 for r in data if not r["outcome"] and (r["started_at"] or 0) >= since),
            "missing_usd": [r["attempt_id"] for r in ended if r["usd"] is None][:20],
            "usd_total": round(sum(r["usd"] or 0 for r in ended), 4)}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    rb = sub.add_parser("rebuild")
    rb.add_argument("--instance", default=os.environ.get("ORCH_INSTANCE") or "work")
    rp = sub.add_parser("report")
    rp.add_argument("--hours", type=float, default=168)
    rp.add_argument("--instance", default="")
    rp.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "rebuild":
        print(f"stage_runs[{args.instance}]：{rebuild(args.instance)} 列")
        return 0
    data = []
    import instances
    for spec in instances.load():
        if not args.instance or spec["name"] == args.instance:
            data += rows(spec["name"], spec["bus_path"])
    cov = coverage(data, time.time() - args.hours * 3600)
    print(json.dumps(cov, ensure_ascii=False, indent=1) if args.json else
          f"已結束 {cov['ended']} 個 attempt，完整 {cov['complete']}；"
          f"有 usd {cov['has']['usd']}、有 fail_reason／passed {cov['has']['fail_reason']}；還在跑 {cov['running']}；"
          f"合計 ${cov['usd_total']}")
    return 0 if cov["ended"] == cov["complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
