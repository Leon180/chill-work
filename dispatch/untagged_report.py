#!/usr/bin/env python3
"""歸不到實例的 session：列出、附建議與證據、印出可審的 `instances.py tag` 指令。**不自動標記**。

2026-10-15（Leon：「兩個實例還是沒隔離」）：面板改成嚴格歸屬後，沒標記、也不在任何登記檔的 session
放進「未歸屬」。這支幫你決定它們各屬哪個實例：

  python3 untagged_report.py            # 未結案的
  python3 untagged_report.py --all      # 含已結案
  python3 untagged_report.py --json

建議只看資料本身：同一個 project（派工意向書的 `project`）裡**已經有標記**的 session 都標成哪個實例。
全部一致才給建議，否則只列證據。沒有 project 的 → 不建議（不猜）。
"""
import argparse
import collections
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import instances  # noqa: E402


def _load(path, default):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def report(include_closed=False, specs=None, intents=None, closed=None):
    specs = specs if specs is not None else instances.load()
    intents = intents if intents is not None else _load(
        os.path.expanduser(os.environ.get("ORCH_INTENT_FILE") or "~/.claude/dispatch-intent.json"), {})
    closed = set(closed if closed is not None else _load(
        os.path.expanduser(os.environ.get("ORCH_CLOSED_FILE") or "~/.claude/dispatch-closed.json"), []))
    owner = {k[:8]: instances.instance_of_strict(k[:8], specs) for k in intents}
    evidence = collections.defaultdict(collections.Counter)            # project → {實例: 已標記的 session 數}
    for k, v in intents.items():
        if owner.get(k[:8]) and isinstance(v, dict) and v.get("project"):
            evidence[v["project"]][owner[k[:8]]] += 1
    rows = []
    for k, v in sorted(intents.items()):
        sid = k[:8]
        if owner.get(sid) is not None or (sid in closed and not include_closed) or not isinstance(v, dict):
            continue
        project = v.get("project") or ""
        votes = dict(evidence.get(project) or {})
        suggest = next(iter(votes)) if len(votes) == 1 else None
        rows.append({"id": sid, "slug": v.get("slug", ""), "name": v.get("name", ""), "project": project,
                     "closed": sid in closed, "suggest": suggest, "evidence": votes})
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--all", action="store_true", help="含已結案")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    rows = report(args.all)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return 0
    for r in rows:
        ev = "、".join(f"{k} {n}" for k, n in sorted(r["evidence"].items())) or "無"
        print(f"{r['id']}  {r['slug'] or '—':<28} project={r['project'] or '—':<22} 建議={r['suggest'] or '（不建議）':<10} "
              f"證據：同 project 已標記 {ev}{'（已結案）' if r['closed'] else ''}")
    print(f"\n共 {len(rows)} 支歸不到實例。審過再標（每行一支；實例名照 orch-instances.json）：")
    for r in rows:
        if r["suggest"]:
            print(f"python3 ~/.claude/skills/dispatch/instances.py tag {r['id']} {r['suggest']}   # {r['slug']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
