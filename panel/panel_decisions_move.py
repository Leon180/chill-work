#!/usr/bin/env python3
"""把放錯實例決策檔的決策搬到正確的實例（2026-10-15：8defba3e3de2「投資 schema A/B」在 work 的決策檔裡，分實例之前就在）。
**預設 dry-run**。

  python3 panel_decisions_move.py [--from work]                 # 列出 session 明確屬於別的實例的決策（不動）
  python3 panel_decisions_move.py --id 8defba3e3de2 --to personal   # 指定一則（session 沒標記時用這個）
  … --apply                                                     # 照做；寫 log
  python3 panel_decisions_move.py --rollback LOG                # 依 log 搬回

順序：**先加進目的地、再從來源移除**（兩步都用決策檔自己的鎖 panel_decisions._locked）——中途失敗最多是兩邊各有一份，
不會兩邊都沒有。目的地已有同 id → 那則拒絕（不覆蓋）。實例與決策檔路徑照 dispatch 的 instances.py。
"""
import argparse
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
for _cand in (os.environ.get("ORCH_INSTANCES_LIB"), os.path.normpath(os.path.join(HERE, os.pardir, "dispatch")),
              os.path.expanduser("~/.claude/skills/dispatch")):
    if _cand and os.path.exists(os.path.join(_cand, "instances.py")):
        sys.path.insert(0, _cand)
        break
import instances  # noqa: E402
import panel_decisions as pd  # noqa: E402

DID = re.compile(r"^[0-9a-f]{12}$")


def _path(name, specs):
    return instances.get(name, specs)["decisions_path"]


def plan(src="work", ids=(), to=None, specs=None):
    """回 [{id, title, session, from, to, why}]。ids＋to＝明示；否則找 session 明確屬於別的實例的。"""
    specs = specs if specs is not None else instances.load()
    current = pd._load(_path(src, specs))
    out = []
    if ids:
        if not to:
            raise SystemExit("--id 要搭配 --to")
        instances.get(to, specs)
        for did in ids:
            if did not in current:
                raise SystemExit(f"{src} 的決策檔裡沒有 {did}")
            out.append({"id": did, "title": current[did].get("title", ""), "session": current[did].get("session", ""),
                        "from": src, "to": to, "why": "明示"})
        return out
    for did, entry in sorted(current.items()):
        sid = str((entry or {}).get("session") or "")
        owner = instances.instance_of_strict(sid, specs) if sid else None
        if owner and owner != src:
            out.append({"id": did, "title": entry.get("title", ""), "session": sid, "from": src, "to": owner,
                        "why": f"session {sid} 屬於 {owner}"})
    return out


def _move_one(did, src_path, dst_path):
    """先加後刪。回 "" 或拒絕原因。"""
    holder = {}

    def take(cur):
        holder["entry"] = cur.get(did)
        return None, None

    pd._locked(src_path, take)
    entry = holder.get("entry")
    if entry is None:
        return "來源已經沒有這則"

    def add(cur):
        if did in cur:
            return None, "目的地已有同 id（不覆蓋）"
        return {**cur, did: entry}, ""

    why = pd._locked(dst_path, add)
    if why:
        return why

    def drop(cur):
        return ({k: v for k, v in cur.items() if k != did}, "") if did in cur else (None, "")

    pd._locked(src_path, drop)
    return ""


def apply(moves, log_path, specs=None):
    specs = specs if specs is not None else instances.load()
    done, skipped = [], []
    for m in moves:
        src, dst = _path(m["from"], specs), _path(m["to"], specs)
        why = _move_one(m["id"], src, dst)
        if why:
            skipped.append((m["id"], why))
            continue
        done.append({"id": m["id"], "from": src, "to": dst})
        with open(log_path, "w", encoding="utf-8") as handle:
            json.dump({"at": time.strftime("%FT%T"), "moved": done}, handle, ensure_ascii=False, indent=1)
    return done, skipped


def rollback(log_path):
    with open(log_path, encoding="utf-8") as handle:
        moved = json.load(handle)["moved"]
    back = 0
    for m in reversed(moved):
        if not _move_one(m["id"], m["to"], m["from"]):
            back += 1
    return back


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--from", dest="src", default="work")
    ap.add_argument("--id", action="append", default=[])
    ap.add_argument("--to")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--rollback")
    args = ap.parse_args(argv)
    if args.rollback:
        print(f"搬回 {rollback(args.rollback)} 則")
        return 0
    bad = [d for d in args.id if not DID.match(d)]
    if bad:
        print(f"❌ 決策 id 格式不對：{bad}", file=sys.stderr)
        return 2
    moves = plan(args.src, args.id, args.to)
    for m in moves:
        print(f"{m['id']}  {m['title'][:40]}  session={m['session'] or '—'}  {m['from']} → {m['to']}（{m['why']}）")
    print(f"共 {len(moves)} 則")
    if not args.apply:
        print("（dry-run：什麼都沒動。照做加 --apply）")
        return 0
    log = os.path.join(os.path.dirname(_path(args.src, instances.load())) or ".",
                       f"decisions-move-log-{time.strftime('%Y%m%dT%H%M%S')}.json")
    done, skipped = apply(moves, log)
    print(f"搬了 {len(done)} 則；跳過 {len(skipped)} 則；log：{log}（回退：--rollback {log}）")
    for did, why in skipped:
        print(f"  跳過 {did}：{why}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
