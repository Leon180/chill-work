#!/usr/bin/env python3
"""一個 attempt 花了多少（DESIGN-stage-dag §4.5 tokens_*／usd；docs/PLAN-P1-records.md PR-4）。

  python3 attempt_cost.py show <id8>        # 印這支 session 的成本（JSON）
  python3 attempt_cost.py record <id8>      # 算完寫一筆 attempt.stopped 進匯流（auto_verify 背景跑完 verify 後呼叫）
  python3 attempt_cost.py sweep [--hours N] [--instance X]
                                            # 補寫：最近 N 小時（預設 24）停過、匯流裡還沒有成本的 attempt；
                                            # watchdog 每 600 秒替自己的實例跑一次（Stop hook 那邊漏寫的才會補）

算法（框架自己從 transcript 算，不讓 worker 自報）：
  - 讀這支 session 的 transcript（jobs/<id>/state.json 的 linkScanPath）加上它的 subagent 檔（<uuid>/subagents/*.jsonl）
  - 以 message.id 去重（同一個回應拆成多筆、父訊息也會回顯進 subagent 檔）；<synthetic> 不算
  - 只算這個 attempt 開始之後的記錄（state.json 的 createdAt）：--wake 分岔出來的 session 會帶著舊歷史
  - 用 token_audit.price_usd 計價（同一張價目表，所以跟 token_audit 對得起來）
寫進匯流的是**累積到當下**的快照：同一個 attempt 每停一次寫一筆，投影取最新的。總數沒變就不重寫（dedup_key）。
寫進哪個匯流：這支 session 歸屬的實例（jobs/<id>/orch-owner.json）的 bus_path；沒有歸屬照呼叫者的實例。
"""
import argparse
import datetime
import glob
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import token_audit  # noqa: E402

FIELDS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")


def jobs_dir():
    """每次呼叫才讀環境變數：測試在 import 之後才改 HOME／ORCH_JOBS_DIR。"""
    return os.path.expanduser(os.environ.get("ORCH_JOBS_DIR") or "~/.claude/jobs")


def _state(jid):
    try:
        with open(os.path.join(jobs_dir(), jid, "state.json"), encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _epoch(value):
    """state.json 的時間可能是毫秒整數或 ISO 字串；transcript 是 ISO（Z）。都轉成秒。"""
    if isinstance(value, (int, float)):
        return value / 1000 if value > 1e11 else float(value)
    if isinstance(value, str) and value:
        try:
            return datetime.datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return None
    return None


def transcripts(jid):
    """(主 transcript, [subagent 檔])。找不到主檔回 (None, [])。"""
    state = _state(jid)
    main = state.get("linkScanPath") or ""
    if not main or not os.path.isfile(main):
        return None, []
    uuid = state.get("sessionId") or os.path.basename(main)[:-6]
    subs = sorted(glob.glob(os.path.join(os.path.dirname(main), uuid, "subagents", "*.jsonl")))
    return main, subs


def _records(path):
    with open(path, encoding="utf-8", errors="replace") as handle:
        for line in handle:
            if '"usage"' not in line:
                continue
            try:
                yield json.loads(line)
            except ValueError:
                continue


def cost(jid, since=None):
    """回 {tokens{...}, usd, messages, models{}, unknown_models[], files, since}；沒有 transcript 回 None。"""
    main, subs = transcripts(jid)
    if main is None:
        return None
    since = since if since is not None else _epoch(_state(jid).get("createdAt"))
    seen, tokens, usd, models, unknown = set(), dict.fromkeys(FIELDS, 0), 0.0, {}, set()
    for path in [main, *subs]:
        for event in _records(path):
            message = event.get("message")
            if not isinstance(message, dict) or not isinstance(message.get("usage"), dict):
                continue
            mid, model = message.get("id"), message.get("model") or "?"
            if not mid or model == "<synthetic>" or mid in seen:
                continue
            ts = _epoch(event.get("timestamp"))
            if since and ts and ts < since:
                continue
            seen.add(mid)
            usage = message["usage"]
            for field in FIELDS:
                tokens[field] += usage.get(field) or 0
            usd += token_audit.price_usd(model, usage)
            models[model] = models.get(model, 0) + 1
            if model not in token_audit.PRICES:
                unknown.add(model)
    return {"tokens": tokens, "usd": round(usd, 6), "messages": len(seen), "models": models,
            "unknown_models": sorted(unknown), "files": 1 + len(subs), "since": since}


def _bus():
    for cand in (os.environ.get("ORCH_MAIL_LIB"), os.path.normpath(os.path.join(HERE, os.pardir, "orchestrator"))):
        if cand and os.path.exists(os.path.join(cand, "event_bus.py")) and cand not in sys.path:
            sys.path.insert(0, cand)
    import event_bus
    return event_bus


def owner_instance(jid):
    try:
        import instances
        return (instances.read_owner(jid) or {}).get("instance") or ""
    except Exception:  # noqa: BLE001
        return ""


def _bus_for(jid):
    """歸屬實例的匯流；算不出來回 None（＝event_bus 的預設：呼叫者的實例）。"""
    inst = owner_instance(jid)
    if not inst:
        return None
    try:
        import instances
        return instances.get(inst)["bus_path"]
    except Exception:  # noqa: BLE001
        return None


def all_events(kinds, path=None):
    """這幾種事件全部（bus.query 一次最多 5000 筆，照 seq 往後翻頁）。"""
    bus, after, out = _bus(), 0, []
    while True:
        page = bus.query(path, after=after, limit=5000, kinds=kinds)
        out += page
        if len(page) < 5000:
            return out
        after = page[-1]["seq"]


def record(jid, verify_status="", path=None):
    """算成本並寫 attempt.stopped（stream attempt:<attempt id>）。回 (寫入的 payload, 說明)。fail-open 由呼叫端負責。"""
    import attempts
    started = time.monotonic()
    path = path or _bus_for(jid)
    got = cost(jid)
    if got is None:
        return None, "沒有 transcript，不寫"
    aid = attempts.of_job(jid) or f"s-{jid}.1"
    intent_task = aid.split(".")[0] if aid.startswith("t-") else ""
    payload = {"attempt_id": aid, "session": jid, "task": intent_task, "verify_status": verify_status,
               **got, "cost_ms": round((time.monotonic() - started) * 1000)}
    # 不用 task 的 stream（STREAM_RE 只收 task:<id>）：一般 append＋dedup_key 就夠冪等，投影取最新一筆。
    bus = _bus()
    entity = f"attempt:{aid}"
    totals = f"{got['usd']:.6f}:{got['tokens']['output_tokens']}:{verify_status}"
    ev = {"source": "attempt", "entity": entity, "kind": "attempt.stopped", "ts": time.time(),
          "dedup_key": f"{entity}:stopped:{totals}", "payload": payload, "writer": "attempt_cost",
          "summary": f"attempt.stopped {aid} ${got['usd']:.4f}"}
    fresh, bad = bus.append([ev], path)
    if bad:
        raise RuntimeError(f"匯流拒收：{bad}")
    return payload, "已寫" if fresh else "沒變（已有同一份快照）"


def _recorded(path=None):
    """匯流裡已經有 attempt.stopped 的 session（sweep 用來跳過）。"""
    out = set()
    for row in all_events(("attempt.stopped",), path):
        try:
            payload = row.get("payload")
            out.add((json.loads(payload) if isinstance(payload, str) else payload or {}).get("session"))
        except (ValueError, AttributeError):
            continue
    return out


def sweep(hours=24, path=None, instance=""):
    """補寫最近 N 小時有 verify 紀錄、但匯流裡還沒有成本的 session。instance：只補歸屬這個實例的（沒有歸屬算 work）。
    回寫入數。"""
    import auto_verify
    cutoff, done = time.time() - hours * 3600, 0
    todo = [(jid, rec) for jid, rec in sorted(auto_verify.records().items())
            if float(rec.get("at_epoch") or 0) >= cutoff
            and (not instance or (owner_instance(jid) or "work") == instance)]
    if not todo:
        return 0                                     # 沒事做就不開匯流（connect 會建檔）
    have = _recorded(path)
    for jid, rec in todo:
        if jid in have:
            continue
        payload, _ = record(jid, rec.get("status") or "", path)
        done += payload is not None
    return done


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("show", "record"):
        sub.add_parser(name).add_argument("jid")
    sw = sub.add_parser("sweep")
    sw.add_argument("--hours", type=float, default=24)
    sw.add_argument("--instance", default="")
    args = ap.parse_args(argv)
    if args.cmd == "show":
        print(json.dumps(cost(args.jid), ensure_ascii=False, indent=1))
    elif args.cmd == "record":
        payload, why = record(args.jid)
        print(why, json.dumps(payload, ensure_ascii=False) if payload else "")
    else:
        print(f"補寫 {sweep(args.hours, instance=args.instance)} 筆")
    return 0


if __name__ == "__main__":
    sys.exit(main())
