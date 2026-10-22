#!/usr/bin/env python3
"""補寫歸屬（2026-10-15 orch-work：8799 上 240 支 work 的 session 被列成未歸屬——以前派工沒寫歸屬）。**預設 dry-run**。

  python3 instance_backfill.py                 # 列出：每支沒有 orch-owner.json 的 session 會寫成哪個實例、依據是哪一步
  python3 instance_backfill.py --apply         # 照做（寫 jobs/<id>/orch-owner.json；沒有標記的也寫 orch-instance）
  python3 instance_backfill.py --rollback LOG  # 依 log 拿掉這次寫的檔（只拿掉內容沒被改過的）

依據＝instances.attribute()（標記、意向書、登記檔、派工者、orchestrator transcript 的 `backgrounded · <id>`、slug），**不猜**；
推不出來的列在最後，留給 untagged_report.py／Leon 決定。已經有 orch-owner.json 的不碰。
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import instances  # noqa: E402
import lineage  # noqa: E402


def candidates():
    """所有看得到的 session：jobs 目錄＋意向書。"""
    ids = set()
    try:
        ids |= {n for n in os.listdir(instances.jobs_dir()) if instances._JID.match(n)}
    except OSError:
        pass
    ids |= {k for k in instances._intents() if instances._JID.match(k)}
    return sorted(ids)


def plan(specs=None):
    """回 (要寫的 [{id, owner, why, tag}], 推不出來的 [id])。"""
    specs = specs if specs is not None else instances.load()
    launched = lineage.children({s["name"]: instances.registry_order(s["registry"]) for s in specs})
    intents = instances._intents()
    rows, unknown = [], []
    for jid in candidates():
        if instances.read_owner(jid):
            continue
        name, why = instances.attribute(jid, specs)
        if not name:
            unknown.append(jid)
            continue
        inst, orch = launched.get(jid, (None, ""))
        orch = orch if inst == name else ""
        parent = str((intents.get(jid) or {}).get("dispatched_by_session") or "")[:8] or orch
        rows.append({"id": jid, "owner": {"instance": name, "orchestrator": orch, "parent": parent},
                     "why": why, "tag": not instances.read_tag(jid)})
    return rows, unknown


def apply(rows, log_path, specs=None):
    done = []
    for row in rows:
        if instances.read_owner(row["id"]):            # 計畫之後有人寫了：不覆蓋
            continue
        instances.write_owner(row["id"], row["owner"], specs)
        if row["tag"] and not instances.read_tag(row["id"]):
            instances.tag(row["id"], row["owner"]["instance"], specs)
        else:
            row = {**row, "tag": False}
        done.append(row)
        with open(log_path, "w", encoding="utf-8") as handle:
            json.dump({"at": time.strftime("%FT%T"), "written": done}, handle, ensure_ascii=False, indent=1)
    return done


def rollback(log_path):
    with open(log_path, encoding="utf-8") as handle:
        rows = json.load(handle)["written"]
    removed = 0
    for row in rows:
        if instances.read_owner(row["id"]) == row["owner"]:
            os.remove(os.path.join(instances.jobs_dir(), row["id"], instances.OWNER_FILE))
            removed += 1
        if row.get("tag") and instances.read_tag(row["id"]) == row["owner"]["instance"]:
            os.remove(instances._tag_path(row["id"]))
    return removed


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--rollback")
    args = ap.parse_args(argv)
    if args.rollback:
        print(f"拿掉 {rollback(args.rollback)} 個歸屬檔")
        return 0
    rows, unknown = plan()
    tally = {}
    for r in rows:
        key = (r["owner"]["instance"], r["why"])
        tally[key] = tally.get(key, 0) + 1
        print(f"{r['id']} → {r['owner']['instance']}（{r['why']}；orchestrator={r['owner']['orchestrator'] or '—'}"
              f"{'；另寫標記' if r['tag'] else ''}）")
    print("\n小計：" + "、".join(f"{n}／{w} {c}" for (n, w), c in sorted(tally.items())) if tally else "\n沒有可以補寫的")
    print(f"推不出來 {len(unknown)} 支（不寫；用 untagged_report.py 看證據）：" + " ".join(unknown[:40])
          + (" …" if len(unknown) > 40 else ""))
    if not args.apply:
        print("（dry-run：什麼都沒寫。照做加 --apply）")
        return 0
    log = os.path.expanduser(f"~/.claude/instance-backfill-{time.strftime('%Y%m%dT%H%M%S')}.json")
    done = apply(rows, log)
    print(f"寫了 {len(done)} 支；log：{log}（回退：--rollback {log}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
