#!/usr/bin/env python3
"""dispatch_events.jsonl 的 append-only logger（ADR 0022 步驟 2 ①）。

只加不改：每次呼叫追加一行 JSON。純標準庫。並發安全（flock + 原子 append）。
壞輸入在邊界擋掉（fail fast），不靜默吞掉。

用法（Python）:
    import events
    events.log("0c8d2f57", "dispatch", actor="orchestrator",
               project="example-repo", ticket="TICKET-1")

用法（CLI，給 dispatch.sh / orch.sh 呼叫）:
    python3 events.py <task_id> <phase> [--actor A] [--project P] [--ticket T]
                      [--pr N] [--verdict pass|fail] [--detail '<json>']
"""
import argparse
import fcntl
import json
import os
import re
import sys
from datetime import datetime, timezone

VALID_PHASES = frozenset({
    "dispatch", "first_action", "claim", "verify",
    "rework", "merge", "close", "reopen", "error",
})
VALID_ACTORS = frozenset({"orchestrator", "worker", "watchdog", "human"})
VALID_VERDICTS = frozenset({"pass", "fail"})


DEFAULT_EVENTS = "~/lab/orch-tools/state/dispatch_events.jsonl"   # = dispatch config.DEFAULTS["paths.eval_events"]


def _dispatch_config():
    """dispatch 的私有設定檔（同 dispatch/config.private_dir 的規則）：release 裡在 ~/.chill-work/shared/dispatch/，
    checkout 裡在 ../dispatch/。直接讀 JSON，不 import config（那支載入時會要求 repo.root 等必填值）。"""
    here = os.path.dirname(os.path.realpath(__file__))
    chill = os.path.expanduser(os.environ.get("CHILL_HOME") or "~/.chill-work")
    releases = os.path.realpath(os.path.join(chill, "releases"))
    in_release = here.startswith(releases + os.sep)
    path = os.path.join(chill, "shared", "dispatch", "config.json") if in_release \
        else os.path.join(here, os.pardir, "dispatch", "config.json")
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def events_path():
    """事件檔位置：環境變數 DISPATCH_EVENTS_PATH → dispatch 設定的 paths.eval_events → 預設。
    以前是「程式旁邊的 ../state/」——程式搬進唯讀的 release 之後那裡寫不進去，所以改成設定。"""
    override = os.environ.get("DISPATCH_EVENTS_PATH")
    if override:
        return override
    configured = (_dispatch_config().get("paths") or {}).get("eval_events")
    return os.path.expanduser(configured if isinstance(configured, str) and configured else DEFAULT_EVENTS)


_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def clean_id(task_id):
    """orch.sh 從 `claude --bg` 的彩色輸出擷取 sid，會夾帶 ANSI 色碼（\x1b[36m…\x1b[39m）。
    不清掉的話 dispatch 事件的 task_id 永遠對不上 verify 事件 → 指標算不出來。"""
    return _ANSI.sub("", task_id).strip() if isinstance(task_id, str) else task_id


def _validate(task_id, phase, actor, verdict):
    """邊界驗證：型別與列舉。壞就 ValueError，不寫檔。"""
    if not isinstance(task_id, str) or not task_id.strip():
        raise ValueError("task_id 必須是非空字串")
    if phase not in VALID_PHASES:
        raise ValueError(f"phase 不在允許清單：{phase!r}（可用 {sorted(VALID_PHASES)}）")
    if actor not in VALID_ACTORS:
        raise ValueError(f"actor 不在允許清單：{actor!r}（可用 {sorted(VALID_ACTORS)}）")
    if verdict is not None and verdict not in VALID_VERDICTS:
        raise ValueError(f"verdict 只能是 pass/fail 或不給：{verdict!r}")
    if verdict is not None and phase != "verify":
        raise ValueError("verdict 只在 phase=verify 時有意義")


def build_event(task_id, phase, actor="orchestrator", verdict=None, **fields):
    """組一筆事件（回新 dict，不改入參）。ts 由此處補，呼叫端不用給。"""
    task_id = clean_id(task_id)
    _validate(task_id, phase, actor, verdict)
    event = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "task_id": task_id,
        "phase": phase,
        "actor": actor,
    }
    if verdict is not None:
        event["verdict"] = verdict
    for key, value in fields.items():
        if value is not None:
            event[key] = value
    return event


def log(task_id, phase, actor="orchestrator", verdict=None, path=None, **fields):
    """追加一筆事件到 jsonl。回寫下的那筆 dict。"""
    event = build_event(task_id, phase, actor=actor, verdict=verdict, **fields)
    target = path or events_path()
    os.makedirs(os.path.dirname(target), exist_ok=True)
    line = json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n"
    with open(target, "a", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            handle.write(line)
            handle.flush()
            os.fsync(handle.fileno())
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    return event


def _parse_args(argv):
    parser = argparse.ArgumentParser(description="append one dispatch event")
    parser.add_argument("task_id")
    parser.add_argument("phase", choices=sorted(VALID_PHASES))
    parser.add_argument("--actor", default="orchestrator", choices=sorted(VALID_ACTORS))
    parser.add_argument("--project")
    parser.add_argument("--ticket")
    parser.add_argument("--pr", type=int)
    parser.add_argument("--verdict", choices=sorted(VALID_VERDICTS))
    parser.add_argument("--detail", help="JSON object string")
    return parser.parse_args(argv)


def main(argv):
    args = _parse_args(argv)
    detail = None
    if args.detail:
        try:
            detail = json.loads(args.detail)
        except json.JSONDecodeError as exc:
            print(f"--detail 不是合法 JSON：{exc}", file=sys.stderr)
            return 2
        if not isinstance(detail, dict):
            print("--detail 必須是 JSON 物件", file=sys.stderr)
            return 2
    try:
        event = log(
            args.task_id, args.phase, actor=args.actor, verdict=args.verdict,
            project=args.project, ticket=args.ticket, pr=args.pr, detail=detail,
        )
    except ValueError as exc:
        print(f"拒絕寫入：{exc}", file=sys.stderr)
        return 2
    print(json.dumps(event, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
