#!/usr/bin/env python3
"""attempt id：同一個任務的第幾次嘗試（DESIGN-stage-dag §4.5；docs/PLAN-P1-records.md PR-1）。

  python3 attempts.py mint --session <id8> [--task <t-…>]   # 印 attempt id
  python3 attempts.py of <id8>                              # 這支 session 的 attempt id（從意向書讀；沒有就空）

格式：
  <task>.<n>        有 task id（DISPATCH_TASKS 開著）：n＝匯流裡這個任務已經有的 attempt 數＋1。例 t-20261025-ab12cd.2
  <task>.s<id8>     有 task id 但讀不到匯流：用 session id 代替序號，仍然唯一
  s-<id8>.1         沒有 task id：一支 session 自己算一個任務的第一次
一個 attempt＝一支新開的 session。--wake 的 resume（同一支 session 接回）不是新 attempt；改派（開新 session）才是。
**fail-open**：這裡任何錯誤都不擋派工（呼叫端拿到空字串就照舊派、只是少一個欄位）。
"""
import argparse
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

SESSION_RE = re.compile(r"[0-9a-f]{8}")
TASK_RE = re.compile(r"^t-\d{8}-[0-9a-f]{6}$")
ATTEMPT_RE = re.compile(r"^(t-\d{8}-[0-9a-f]{6}\.([1-9]\d*|s[0-9a-f]{8})|s-[0-9a-f]{8}\.1)$")


def _session8(session):
    """`claude --bg` 印出的 id 可能夾著 ANSI 色碼；取第一段 8 碼十六進位。"""
    found = SESSION_RE.search(re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", str(session or "")))
    if not found:
        raise ValueError(f"不是 session id：{session!r}")
    return found.group(0)


def mint(session, task="", path=None):
    sid = _session8(session)
    if not (task and TASK_RE.match(task)):
        return f"s-{sid}.1"
    try:
        import task as task_mod
        row = task_mod.show(task, path) or {}
        return f"{task}.{int(row.get('attempt') or 0) + 1}"
    except Exception:  # noqa: BLE001 — 匯流壞掉也要有一個唯一的 id，不擋派工
        return f"{task}.s{sid}"


def of_job(jid):
    """意向書裡這支 session 的 attempt id；沒有（P1 之前派的、或沒帶 intent）回 ""。"""
    try:
        import inbox
        import verify_rules
        value = str(((inbox.intents() or {}).get(verify_rules.job_key(jid)) or {}).get("attempt") or "")
    except (ImportError, OSError, ValueError, AttributeError):
        return ""
    return value if ATTEMPT_RE.match(value) else ""


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("mint")
    m.add_argument("--session", required=True)
    m.add_argument("--task", default="")
    o = sub.add_parser("of")
    o.add_argument("jid")
    args = ap.parse_args(argv)
    try:
        print(mint(args.session, args.task) if args.cmd == "mint" else of_job(args.jid))
    except ValueError as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
