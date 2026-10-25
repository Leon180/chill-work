#!/usr/bin/env python3
"""從 dispatch_events.jsonl 重算 agent 指標（ADR 0022 步驟 2 ②）。

不預先聚合、不改事件流——每次都從原始事件重算，這樣指標定義改了也能回溯。
純標準庫。壞行不讓整份掛掉：跳過並回報壞了幾行。

用法:
    python3 metrics.py                 # 人看的摘要
    python3 metrics.py --json          # 機器讀
    python3 metrics.py --since 2026-09-01T00:00:00Z
"""
import argparse
import json
import os
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from events import clean_id  # noqa: E402  與寫入端同一條 ANSI 清理規則


def load_events(path, since=None):
    """讀 jsonl → (events, corrupt_count)。events 依 ts 排序。壞行跳過。"""
    events = []
    corrupt = 0
    try:
        handle = open(path, encoding="utf-8")
    except FileNotFoundError:
        return [], 0
    with handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                corrupt += 1
                continue
            if not isinstance(event, dict) or "task_id" not in event or "phase" not in event:
                corrupt += 1
                continue
            event = {**event, "task_id": clean_id(str(event["task_id"]))}   # 舊事件可能夾 ANSI
            if since and event.get("ts", "") < since:
                continue
            events.append(event)
    return sorted(events, key=lambda e: e.get("ts", "")), corrupt


def _key(event, by):
    """by="attempt"：detail.attempt（PLAN-P1 PR-1 之後的事件都帶）；沒帶的退回 task_id（＝session id）。"""
    if by == "attempt":
        attempt = (event.get("detail") or {}).get("attempt") if isinstance(event.get("detail"), dict) else None
        if attempt:
            return attempt
    return event["task_id"]


def group_by_task(events, by="task"):
    """回 {key: [events...]}（新 dict，不改入參）。by="task"（預設）以 task_id 分組；"attempt" 以 attempt id。"""
    tasks = {}
    for event in events:
        tasks.setdefault(_key(event, by), []).append(event)
    return tasks


def _first_ts(task_events, phase, verdict=None):
    for event in task_events:
        if event["phase"] != phase:
            continue
        if verdict is not None and event.get("verdict") != verdict:
            continue
        return event.get("ts")
    return None


def _delta_seconds(start_ts, end_ts):
    if not start_ts or not end_ts:
        return None
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    try:
        start = datetime.strptime(start_ts, fmt).replace(tzinfo=timezone.utc)
        end = datetime.strptime(end_ts, fmt).replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return (end - start).total_seconds()


def _percentile(values, pct):
    if not values:
        return None
    ordered = sorted(values)
    rank = max(0, min(len(ordered) - 1, round((pct / 100) * (len(ordered) - 1))))
    return ordered[rank]


def _rate(numerator, denominator):
    return None if denominator == 0 else round(numerator / denominator, 4)


def _is_closed(task_events):
    """最後一筆 close／reopen 是 close 才算結案（PLAN-P1 PR-3：--reopen 會寫 reopen）。
    「最後」照檔案順序（只 append），不照 ts：ts 只到秒，同一秒結案又取消會分不出先後。"""
    marks = [e["phase"] for e in task_events if e["phase"] in ("close", "reopen")]
    return bool(marks) and marks[-1] == "close"


def compute(events, by="task"):
    """回一份指標 dict。定義見 SCHEMA.md。by：見 group_by_task。"""
    tasks = group_by_task(events, by)
    dispatched = claimed = closed = succeeded = false_done = reworked = 0
    verify_latencies = []
    first_action_latencies = []
    for task_events in tasks.values():
        phases = {e["phase"] for e in task_events}
        dispatch_ts = _first_ts(task_events, "dispatch")
        if dispatch_ts:
            dispatched += 1
        if "claim" in phases:
            claimed += 1
            if _first_ts(task_events, "verify", verdict="fail"):
                false_done += 1
        if "rework" in phases:
            reworked += 1
        pass_ts = _first_ts(task_events, "verify", verdict="pass")
        if _is_closed(task_events):
            closed += 1
            if pass_ts:
                succeeded += 1
        verify_latencies.append(_delta_seconds(dispatch_ts, pass_ts))
        first_action_latencies.append(
            _delta_seconds(dispatch_ts, _first_ts(task_events, "first_action")))
    verify_latencies = [v for v in verify_latencies if v is not None]
    first_action_latencies = [v for v in first_action_latencies if v is not None]
    return {
        "tasks": len(tasks),
        "dispatched": dispatched,
        "claimed": claimed,
        "closed": closed,
        "succeeded": succeeded,
        "success_rate": _rate(succeeded, dispatched),
        "false_done_rate": _rate(false_done, claimed),
        "rework_rate": _rate(reworked, dispatched),
        "latency_to_verify_pass_s": {
            "p50": _percentile(verify_latencies, 50),
            "p90": _percentile(verify_latencies, 90),
            "n": len(verify_latencies),
        },
        "latency_to_first_action_s": {
            "p50": _percentile(first_action_latencies, 50),
            "p90": _percentile(first_action_latencies, 90),
            "n": len(first_action_latencies),
        },
    }


def format_summary(metrics, corrupt):
    lines = [
        f"tasks={metrics['tasks']}  dispatched={metrics['dispatched']}  "
        f"claimed={metrics['claimed']}  closed={metrics['closed']}  "
        f"succeeded={metrics['succeeded']}",
        f"success_rate    = {metrics['success_rate']}",
        f"false_done_rate = {metrics['false_done_rate']}",
        f"rework_rate     = {metrics['rework_rate']}",
        f"latency→verify(pass) p50={metrics['latency_to_verify_pass_s']['p50']}s "
        f"p90={metrics['latency_to_verify_pass_s']['p90']}s "
        f"(n={metrics['latency_to_verify_pass_s']['n']})",
        f"latency→first_action p50={metrics['latency_to_first_action_s']['p50']}s "
        f"p90={metrics['latency_to_first_action_s']['p90']}s "
        f"(n={metrics['latency_to_first_action_s']['n']})",
    ]
    if corrupt:
        lines.append(f"⚠ 跳過 {corrupt} 行壞資料")
    return "\n".join(lines)


def main(argv):
    parser = argparse.ArgumentParser(description="compute agent metrics from event stream")
    parser.add_argument("--path", default=None, help="event jsonl (預設同 events.py)")
    parser.add_argument("--since", help="只算此 ISO ts 之後（含）的事件")
    parser.add_argument("--json", action="store_true", help="輸出 JSON")
    parser.add_argument("--by", choices=("task", "attempt"), default="task",
                        help="分組單位（預設 task＝session id；attempt＝PLAN-P1 的 attempt id）")
    args = parser.parse_args(argv)
    path = args.path
    if path is None:
        import events
        path = events.events_path()
    all_events, corrupt = load_events(path, since=args.since)
    metrics = compute(all_events, by=args.by)
    if args.json:
        print(json.dumps({"metrics": metrics, "corrupt_lines": corrupt}, ensure_ascii=False))
    else:
        print(format_summary(metrics, corrupt))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
