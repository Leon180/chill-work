#!/usr/bin/env python3
"""對帳：同一批 attempt，把每份紀錄逐支對起來，列出不一致（docs/PLAN-P1-records.md PR-5；P1 結束條件 2、3）。

  python3 reconcile.py [--hours 24] [--json] [--no-cost] [--append FILE]
  （--append：另外把整份結果附一行 JSON 到 FILE；work 的 watchdog 每天跑一次，寫到 ~/.chill-work/state/p1-reconcile.jsonl）

對象：這段時間內開始的 attempt（stage_runs 的列；PLAN-P1 PR-1 之後派的）。每一支比對：
  結案       dispatch-closed.json（人工結案的真相）  ↔  eval 最後一筆 close／reopen
  verify     dispatch-verify/<id>.json 的最後狀態    ↔  eval 最後一筆 verify 的 verdict
  task       有 task id 的：帳本結案了 → 任務要到終態；任務 done → verify 要 pass；verify pass 卻 abandoned 也不對
  outcome    stage_runs 的 passed  ↔  verify pass
指標（結束條件 2）：eval 算的 success_rate（metrics.compute）與帳本＋verify 對出來的，分子分母都要相同。
成本（結束條件 3）：stage_runs 的 usd 加總與 token_audit 對同一批 session 的結果，相差 ≤5%。
有任何不一致（或成本超出）exit 1；全部對得上 exit 0。
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DISPATCH = os.path.join(os.path.dirname(HERE), "dispatch")
sys.path[:0] = [HERE, DISPATCH]
import metrics  # noqa: E402

COST_TOLERANCE = 0.05


def _eval_events():
    import events
    loaded, _ = metrics.load_events(events.events_path())
    return metrics.group_by_task(loaded)


def _task_end(row, bus_path):
    if not row["task"]:
        return None
    try:
        import task as tk
        got = tk.show(row["task"], bus_path)
        return (got or {}).get("end_state") or ""
    except Exception:  # noqa: BLE001
        return None


def check_attempt(row, closed, eval_events, bus_path):
    """回這一支的不一致清單（字串）。"""
    import auto_verify
    sid, problems = row["session_id"], []
    events = eval_events.get(sid, [])
    ledger_closed = sid in closed
    eval_closed = metrics._is_closed(events)
    if ledger_closed != eval_closed:
        problems.append(f"結案：帳本 {'有' if ledger_closed else '無'}、eval {'有' if eval_closed else '無'}")
    status = str((auto_verify.read_record(sid) or {}).get("status") or "")
    verdicts = [e.get("verdict") for e in events if e["phase"] == "verify"]
    if status in ("pass", "fail") and (verdicts[-1] if verdicts else None) != status:
        problems.append(f"verify：紀錄 {status}、eval {verdicts[-1] if verdicts else '沒有'}")
    end = _task_end(row, bus_path)
    if end is not None:
        if ledger_closed and not end:
            problems.append(f"task：帳本已結案，{row['task']} 還沒到終態")
        if end == "done" and status != "pass":
            problems.append(f"task：{row['task']} 是 done，verify 卻是 {status or '沒有'}")
        if end == "abandoned" and status == "pass":
            problems.append(f"task：verify pass，{row['task']} 卻是 abandoned")
    if (row["outcome"] == "passed") != (status == "pass"):
        problems.append(f"outcome：stage_runs {row['outcome'] or '未結束'}、verify {status or '沒有'}")
    return problems


def success(rows, closed, eval_events):
    """（eval 算的, 對帳算的）：各是 {succeeded, dispatched}。只看這批 attempt 的 session。"""
    import auto_verify
    sids = {r["session_id"] for r in rows}
    picked = [e for sid, evs in eval_events.items() if sid in sids for e in evs]
    by_eval = metrics.compute(picked)
    truth = sum(1 for sid in sids if sid in closed and (auto_verify.read_record(sid) or {}).get("status") == "pass")
    return ({"succeeded": by_eval["succeeded"], "dispatched": by_eval["dispatched"]},
            {"succeeded": truth, "dispatched": len(sids)})


def cost_gap(rows, since):
    """stage_runs 的 usd 加總 vs token_audit（同一批 session：主 transcript＋它的 subagent 檔）。"""
    import attempt_cost
    import token_audit
    files = {}
    for r in rows:
        main, subs = attempt_cost.transcripts(r["session_id"])
        for path in [main, *subs] if main else []:
            files[os.path.realpath(path)] = r["session_id"]
    day = time.strftime("%Y-%m-%d", time.localtime(since))
    data = token_audit.collect(day, "9999-12-31")
    audit = sum(bucket.usd for sid, bucket in data["sessions"].items()
                if os.path.realpath(data["meta"].get(sid, {}).get("path", "")) in files)
    ours = sum(r["usd"] or 0 for r in rows)
    gap = abs(ours - audit) / audit if audit else (0.0 if not ours else 1.0)
    return {"stage_runs_usd": round(ours, 4), "token_audit_usd": round(audit, 4), "gap": round(gap, 4),
            "ok": gap <= COST_TOLERANCE}


def _bus_path(spec):
    """同 event_bus.db_path 的優先序：EVENT_BUS_DB 覆寫一切，其次實例的 bus_path。"""
    return os.environ.get("EVENT_BUS_DB") or spec["bus_path"]


def reconcile(hours=24, with_cost=True):
    import inbox
    import instances
    import stage_runs
    since = time.time() - hours * 3600
    closed, eval_events, out = inbox.closed(), _eval_events(), []
    rows = []
    for spec in instances.load():
        bus_path = _bus_path(spec)
        for row in stage_runs.rows(spec["name"], bus_path):
            if (row["started_at"] or 0) >= since:
                rows.append(row)
                problems = check_attempt(row, closed, eval_events, bus_path)
                if problems:
                    out.append({"attempt_id": row["attempt_id"], "session": row["session_id"], "problems": problems})
    by_eval, truth = success(rows, closed, eval_events)
    report = {"since": since, "attempts": len(rows), "mismatches": out,
              "success": {"eval": by_eval, "reconciled": truth, "equal": by_eval == truth},
              "coverage": stage_runs.coverage(rows, since)}
    if with_cost:
        report["cost"] = cost_gap(rows, since)
    report["ok"] = not out and report["success"]["equal"] and report.get("cost", {"ok": True})["ok"]
    return report


def _human(report):
    s, c = report["success"], report["coverage"]
    lines = [f"attempt {report['attempts']} 個；已結束 {c['ended']}，完整 {c['complete']}；不一致 {len(report['mismatches'])} 支",
             f"success：eval {s['eval']['succeeded']}/{s['eval']['dispatched']}，"
             f"對帳 {s['reconciled']['succeeded']}/{s['reconciled']['dispatched']}（{'一致' if s['equal'] else '不一致'}）"]
    if "cost" in report:
        k = report["cost"]
        lines.append(f"成本：stage_runs ${k['stage_runs_usd']}，token_audit ${k['token_audit_usd']}，差 {k['gap']:.1%}"
                     f"（{'≤' if k['ok'] else '>'}{COST_TOLERANCE:.0%}）")
    for m in report["mismatches"][:20]:
        lines.append(f"  ✗ {m['attempt_id']}（{m['session']}）：" + "；".join(m["problems"]))
    return "\n".join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--hours", type=float, default=24)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-cost", action="store_true", help="不跑 token_audit（它要掃全部 transcript，約 20 秒）")
    ap.add_argument("--append", help="另外把結果附一行 JSON 到這個檔（每日對帳的紀錄）")
    args = ap.parse_args(argv)
    report = reconcile(args.hours, with_cost=not args.no_cost)
    if args.append:
        os.makedirs(os.path.dirname(os.path.abspath(args.append)), exist_ok=True)
        with open(args.append, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"at": time.strftime("%Y-%m-%dT%H:%M:%S"), "hours": args.hours, **report},
                                    ensure_ascii=False) + "\n")
    print(json.dumps(report, ensure_ascii=False, indent=1) if args.json else _human(report))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
