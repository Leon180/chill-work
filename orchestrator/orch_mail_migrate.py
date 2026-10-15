#!/usr/bin/env python3
"""把共用指標倉（~/.claude/orch-mail）裡的信搬到各實例自己的倉（2026-10-14 實例隔離）。**預設 dry-run**。

  orch_mail_migrate.py                    # 列出每封要去哪（不動任何檔）
  orch_mail_migrate.py --apply            # 照做；每一步記進 migrate-log（可回退）
  orch_mail_migrate.py --rollback LOG     # 依 log 反向搬回
  orch_mail_migrate.py --holding          # 列出待歸屬倉裡的信
  orch_mail_migrate.py --assign ID --to INSTANCE   # 把一封信（通常在待歸屬倉）指定給某個實例（連附屬檔，可回退）

歸屬順序（不猜；歸不到就進待歸屬倉等 Leon 看）：
  1. 收件者（meta.to）是 session → 它的實例
  2. 寄件者（meta.from）是 session → 它的實例（jobs 標記 → orchestrator 登記檔）
     收件者／寄件者是**派工 slug 或 session 名稱**（例 from=rv8046）→ 經 dispatch 意向書／佇列／session 登記換成 session
     再判（instances.instance_of_strict；對到的 session 分屬不同實例＝歸不到）
  2b. 都不是 session 時，寫的是 orchestrator 名字 `orch-<實例>`（例 to=orch-work）→ 那個實例
  3. review 信 → 跟著它評的那份報告（meta.ref＝報告 id）
  4. meta.ref 是決策 id（12 碼）→ 哪個實例的決策檔有它
  5. hwmon 的 fyi → **原地不動**（機器層的歷史；面板已不把它列進報告清單）
  6. 其餘 → 待歸屬倉
跟著信一起搬的：states/<id>.jsonl、acks/<id>.*、reviews/*.json（report＝這封或 id＝這封）。
已經在目的地的同名檔 → 那一封跳過並列出（不覆蓋）。
"""
import argparse
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import orch_mail as om  # noqa: E402

SID = re.compile(r"^[0-9a-f]{8}$")
DID = re.compile(r"^[0-9a-f]{12}$")
STAY = "stay"


def _decision_owner(ref, specs):
    for spec in specs:
        try:
            with open(spec["decisions_path"], encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            continue
        if ref in (data.get("decisions") or {}):
            return spec["name"]
    return None


def classify(rows, inst, specs):
    """rows＝[(meta, path)]。回 {mail id: (目的實例名｜None｜STAY, 依據)}。review 依報告的結果，所以分兩輪。"""
    out = {}
    for meta, _path in rows:
        mid, sender, to, ref = meta["id"], str(meta.get("from") or ""), str(meta.get("to") or ""), str(meta.get("ref") or "")
        if sender == "hwmon":
            out[mid] = (STAY, "hwmon：機器層歷史，原地")
            continue
        found = None
        for who, label in ((to, "收件 session"), (sender, "寄件 session")):
            name = inst.instance_of_strict(who, specs) if who else None    # session id、派工 slug、session 名稱都行
            if name:
                found = (name, f"{label} {who[:8]}")
                break
        names = {sp["name"] for sp in specs}
        for who in () if found else (to, sender):          # session 證據優先；名字只在沒有 session 時用
            m = re.match(r"^orch-([a-z][a-z0-9-]*)$", who)
            if m and m.group(1) in names:
                found = (m.group(1), f"orchestrator 名字 {who}")
                break
        if not found and DID.match(ref):
            name = _decision_owner(ref, specs)
            if name:
                found = (name, f"決策 {ref} 在 {name} 的決策檔")
        out[mid] = found or (None, "歸不到")
    for meta, _path in rows:                                       # review 跟著報告
        if meta.get("kind") == "review" and str(meta.get("ref") or "") in out:
            out[meta["id"]] = (out[meta["ref"]][0], f"跟著被評的報告 {meta['ref']}")
    return out


def _sidecars(src, mid):
    files = [os.path.join(src, f"{mid}.md")]
    for sub, pred in (("states", lambda n: n == f"{mid}.jsonl"), ("acks", lambda n: n.startswith(f"{mid}."))):
        d = os.path.join(src, sub)
        files += [os.path.join(d, n) for n in sorted(os.listdir(d)) if pred(n)] if os.path.isdir(d) else []
    rdir = os.path.join(src, "reviews")
    if os.path.isdir(rdir):
        for n in sorted(os.listdir(rdir)):
            if not n.endswith(".json"):
                continue
            try:
                with open(os.path.join(rdir, n), encoding="utf-8") as handle:
                    side = json.load(handle)
            except (OSError, ValueError):
                continue
            if mid in (side.get("report"), side.get("id")):
                files.append(os.path.join(rdir, n))
    return [f for f in files if os.path.exists(f)]


def plan(src=None, inst=None):
    inst = inst or om._instances()
    if inst is None:
        raise SystemExit("讀不到 instances.py——不能決定歸屬，什麼都不做")
    specs = inst.load()
    src = src or inst.mail_dir("work", specs)
    rows = om.listing(src)
    decided = classify(rows, inst, specs)
    moves = []
    for meta, _path in rows:
        target, why = decided[meta["id"]]
        dest = None if target == STAY else inst.mail_dir(target, specs)
        if target == "work" or dest == src:
            target = STAY
        moves.append({"id": meta["id"], "kind": meta.get("kind"), "from": meta.get("from"), "to": meta.get("to"),
                      "target": target if target != STAY else "（原地）", "why": why,
                      "files": [] if target == STAY else [[f, os.path.join(dest, os.path.relpath(f, src))]
                                                          for f in _sidecars(src, meta["id"])]})
    return src, moves


def apply(moves, log_path):
    done, skipped = [], []
    for m in moves:
        clash = [d for _s, d in m["files"] if os.path.exists(d)]
        if clash:
            skipped.append((m["id"], f"目的地已有：{clash[0]}"))
            continue
        for s, d in m["files"]:
            os.makedirs(os.path.dirname(d), exist_ok=True)
            os.replace(s, d)                                   # 同一個檔案系統：原子搬移
            done.append([s, d])
            with open(log_path, "w", encoding="utf-8") as handle:
                json.dump({"at": time.strftime("%FT%T"), "moved": done}, handle, ensure_ascii=False, indent=1)
    return done, skipped


def rollback(log_path):
    with open(log_path, encoding="utf-8") as handle:
        moved = json.load(handle)["moved"]
    back = 0
    for s, d in reversed(moved):
        if os.path.exists(d) and not os.path.exists(s):
            os.makedirs(os.path.dirname(s), exist_ok=True)
            os.replace(d, s)
            back += 1
    return back


def assign(mid, instance, log_path, inst=None):
    """把一封信指定給某個實例：從它現在所在的倉（通常是待歸屬倉）連附屬檔搬過去。回 (搬了的 [[src, dst]], 錯誤或 "")。"""
    inst = inst or om._instances()
    if inst is None:
        return [], "讀不到 instances.py"
    specs = inst.load()
    try:
        dest = inst.mail_dir(instance, specs)
    except Exception as exc:  # noqa: BLE001 — 名字寫錯
        return [], f"沒有這個實例：{instance}（{exc}）"
    src = om.locate(mid)
    if src is None:
        return [], f"找不到信 {mid}"
    if os.path.realpath(src) == os.path.realpath(dest):
        return [], f"{mid} 已經在 {instance} 的倉"
    move = {"id": mid, "files": [[f, os.path.join(dest, os.path.relpath(f, src))] for f in _sidecars(src, mid)]}
    done, skipped = apply([move], log_path)
    return done, (skipped[0][1] if skipped else "")


def holding(inst=None):
    inst = inst or om._instances()
    return om.listing(inst.mail_dir(None)) if inst is not None else []


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--rollback")
    ap.add_argument("--src", help="來源倉（預設 work 的倉＝舊的共用倉）")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--holding", action="store_true", help="列出待歸屬倉")
    ap.add_argument("--assign", metavar="MAIL_ID", help="把這封信指定給 --to 的實例")
    ap.add_argument("--to", metavar="INSTANCE")
    args = ap.parse_args(argv)
    if args.holding:
        rows = holding()
        for meta, _p in rows:
            print(f"{meta['id']} {meta.get('kind'):<8} from={meta.get('from')} to={meta.get('to')} ref={meta.get('ref')}  {meta.get('description', '')[:60]}")
        print(f"待歸屬 {len(rows)} 封")
        return 0
    if args.assign:
        if not args.to:
            print("--assign 要搭配 --to <實例>", file=sys.stderr)
            return 2
        src = om.locate(args.assign) or om.store_dir()
        log = os.path.join(src, f"assign-log-{time.strftime('%Y%m%dT%H%M%S')}.json")
        done, err = assign(args.assign, args.to, log)
        if err:
            print(f"❌ {err}", file=sys.stderr)
            return 2
        print(f"{args.assign} → {args.to}：搬了 {len(done)} 個檔；log：{log}（回退：--rollback {log}）")
        return 0
    if args.rollback:
        print(f"搬回 {rollback(args.rollback)} 個檔")
        return 0
    src, moves = plan(args.src)
    summary = {}
    for m in moves:
        summary[m["target"]] = summary.get(m["target"], 0) + 1
    if args.json:
        print(json.dumps({"src": src, "summary": summary, "moves": moves}, ensure_ascii=False, indent=1))
    else:
        print(f"來源：{src}（{len(moves)} 封）")
        for target, n in sorted(summary.items(), key=lambda kv: str(kv[0])):
            print(f"  → {target or '待歸屬'}：{n}")
        for m in moves:
            if m["files"]:
                print(f"  {m['id']} {m['kind']:<8} from={m['from']} to={m['to']} → {m['target'] or '待歸屬'}（{m['why']}；{len(m['files'])} 檔）")
    if not args.apply:
        print("\n（dry-run：什麼都沒動。照做加 --apply）" if not args.json else "", end="")
        return 0
    log = os.path.join(src, f"migrate-log-{time.strftime('%Y%m%dT%H%M%S')}.json")
    done, skipped = apply(moves, log)
    print(f"\n搬了 {len(done)} 個檔；跳過 {len(skipped)} 封；log：{log}（回退：--rollback {log}）")
    for mid, why in skipped:
        print(f"  跳過 {mid}：{why}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
