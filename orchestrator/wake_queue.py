#!/usr/bin/env python3
"""interrupt 的叫醒佇列（DESIGN-worker-task-model §5.7 第 4、6、7 點；步驟 (c)）。

**只有 Claude session 能 SendMessage**，所以面板／orch_mail 只把「要叫醒誰」寫進佇列，由 orchestrator 執行：

  python3 wake_queue.py pending [--json]                # orchestrator：算出這一輪要送的（合併＋限流＋狀態判斷），不改任何東西
  python3 wake_queue.py record <session> --result delivered|held|not-sent [--ids a,b] [--note …]
  python3 wake_queue.py log [--limit 20]                # 投遞紀錄

狀態判斷只用 `claude agents --json --all`（官方建議的輪詢介面；jobs／sessions 內部檔不是穩定介面）：
  - 行程活著（有 `status`）且 idle／done → **send**：orchestrator 用 SendMessage 送一行（帶 notify_when_idle）。
  - busy → **hook**：工作中的 worker 下一次工具呼叫就會由 deliver-interrupt.sh 收到，不另外送。
  - `waitingFor` 有值（等權限、等輸入）→ **blocked**：送了也答不了；A-1 顯示。
  - 沒有行程（stopped／被 supervisor 停掉）→ **stopped**：spike Q3 有結果之前不 respawn；告訴 orchestrator 要不要改派。
  - agents 清單裡沒有 → **unknown**：留在 inbox，不送。
合併：同一個收件人的多則併成一行。限流：每個收件人 30 秒內最多一次 send（文件有 burst 拒收與 50 則上限）。
送不出去（held／not-sent）→ 信本來就在 inbox，Stop hook 照樣會遞；紀錄寫 deferred。
"""
import argparse
import json
import os
import subprocess
import sys
import time
import uuid

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import delivery as dl  # noqa: E402
import orch_mail as om  # noqa: E402

MIN_GAP_S = 30
MAX_LINE = 600
RESULTS = ("delivered", "held", "not-sent")


def _jobs(jobs=None):
    return os.path.abspath(jobs or dl.jobs_dir())


def _paths(jobs, instance):
    """佇列與紀錄放在 jobs 目錄**旁邊**（~/.claude/orch-wake/<實例>.*）：jobs 指到暫存目錄（測試）時一起跟著走，
    不會寫進 live。"""
    base = os.path.join(os.path.dirname(_jobs(jobs)), "orch-wake")
    return os.path.join(base, f"{instance}.queue.jsonl"), os.path.join(base, f"{instance}.log.jsonl")


def instance_of(sid):
    name, _why = om.resolve_instance(recipient=sid)
    return name if name and name != "legacy" else "work"


def current_instance():
    inst = om._instances()
    try:
        return inst.current() if inst is not None else "work"
    except (ValueError, KeyError) as exc:
        print(f"⚠️ 判斷不了自己是哪個實例（{exc}）：用 work", file=sys.stderr)
        return "work"


def _append(path, rec):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _read(path):
    out = []
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return out


def _orchestrator_of(sid):
    """收件人所屬實例的現任 orchestrator（登記檔最後一行）。讀不到回 ""。"""
    inst = om._instances()
    if inst is None:
        return ""
    try:
        name, _why = om.resolve_instance(recipient=sid)
        with open(os.path.expanduser(inst.get(name)["registry"]), encoding="utf-8") as handle:
            ids = [ln.split("#", 1)[0].strip()[:8] for ln in handle if ln.split("#", 1)[0].strip()]
    except (OSError, ValueError, KeyError) as exc:
        print(f"⚠️ 找不到 {sid} 的 orchestrator：{exc}", file=sys.stderr)
        return ""
    return ids[-1] if ids else ""


def _pending(queue, log):
    done = _done_ids(_read(log))
    return [r for r in _read(queue) if r.get("id") not in done]


def request(sid, text, by, file="", now=None, jobs=None, notify=True):
    """要叫醒 sid（8 碼）。text 是要送的一行（通常是 [mail …] 指標）；file 是對應的 inbox 檔名（已被 hook 遞送就不必叫醒）。
    佇列原本是空的 → 也通知該實例的 orchestrator 一行（interrupt），讓它跑 `pending`。回 request id。"""
    if not dl.SID_RE.match(sid or ""):
        raise ValueError(f"session id 格式不符：{sid!r}")
    queue, log = _paths(jobs, instance_of(sid))
    was_empty = not _pending(queue, log)
    rid = uuid.uuid4().hex[:12]
    line = " ".join(str(text).split())[:MAX_LINE]
    _append(queue, {"id": rid, "to": sid, "text": line, "by": by, "file": file,
                    "at": now if now is not None else time.time()})
    orch = _orchestrator_of(sid) if notify and was_empty else ""
    if orch and orch != sid:
        try:
            dl.write_inbox(_jobs(jobs), orch, f"[wake pending] 有 interrupt 要叫醒 {sid}：跑 python3 {os.path.abspath(__file__)} pending",
                           "wake", "mail", "interrupt")
        except (OSError, ValueError) as exc:          # fail-open：佇列已寫，orchestrator 下次跑 pending 仍看得到
            print(f"⚠️ 通知 orchestrator {orch} 失敗：{exc}", file=sys.stderr)
    return rid


def _already_delivered(rec, jobs):
    """inbox 檔已被 hook（PostToolUse／Stop）取走＝已遞送，不必再叫醒。沒記檔名的一律當未遞送。"""
    name = rec.get("file") or ""
    return bool(name) and not os.path.exists(os.path.join(_jobs(jobs), rec["to"], "inbox", name))


def _done_ids(log):
    return {i for rec in log for i in rec.get("ids", [])}


def _last_send(log, sid):
    times = [rec["at"] for rec in log if rec.get("to") == sid and rec.get("action") == "send"]
    return max(times) if times else None


def classify(agent):
    if agent is None:
        return "unknown"
    if agent.get("waitingFor"):
        return "blocked"
    status = agent.get("status")
    if not status:
        return "stopped"
    return "hook" if status == "busy" else "send"


def _index(agents):
    out = {}
    for a in agents or []:
        for key in (a.get("sessionId"), a.get("id")):
            if key:
                out[str(key)[:8]] = a
    return out


def plan(agents, now=None, jobs=None, instance=None):
    """回 [{to, action, text, ids, name, wait_s}]；不寫任何東西。instance 預設＝呼叫者（orchestrator）自己的實例。"""
    queue, log_path = _paths(jobs, instance or current_instance())
    now = now if now is not None else time.time()
    log = _read(log_path)
    pending = {}
    for rec in _pending(queue, log_path):
        if _already_delivered(rec, jobs):
            continue
        pending.setdefault(rec["to"], []).append(rec)
    index = _index(agents)
    out = []
    for sid, recs in sorted(pending.items()):
        agent = index.get(sid)
        action = classify(agent)
        last = _last_send(log, sid)
        wait = 0 if last is None else max(0, int(MIN_GAP_S - (now - last)))
        if action == "send" and wait:
            action = "rate-limited"
        texts = [r["text"] for r in recs]
        text = texts[0] if len(texts) == 1 else f"【打斷】{len(texts)} 則：" + " ｜ ".join(texts)
        out.append({"to": sid, "action": action, "text": text[:MAX_LINE * 2], "ids": [r["id"] for r in recs],
                    "name": (agent or {}).get("name", ""), "session_id": (agent or {}).get("sessionId", ""),
                    "wait_s": wait})
    return out


def record(sid, result, ids, note="", now=None, jobs=None):
    """orchestrator 送完（或決定不送）之後記一筆。delivered 才算 send；其他都是 deferred（信仍在 inbox）。"""
    if result not in RESULTS:
        raise ValueError(f"result 要是 {RESULTS} 之一")
    rec = {"to": sid, "ids": list(ids), "result": result, "action": "send" if result == "delivered" else "deferred",
           "note": note[:300], "at": now if now is not None else time.time()}
    _append(_paths(jobs, instance_of(sid))[1], rec)
    return rec


def agents_now():
    """`claude agents --json --all`。拿不到 → 回 None（呼叫端說明，不假裝全部 unknown）。"""
    try:
        raw = subprocess.run(["claude", "agents", "--json", "--all"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        print(f"⚠️ 讀不到 claude agents：{exc}", file=sys.stderr)
        return None
    if raw.returncode != 0:
        print(f"⚠️ claude agents exit {raw.returncode}：{raw.stderr.strip()[:300]}", file=sys.stderr)
        return None
    try:
        data = json.loads(raw.stdout)
    except ValueError as exc:
        print(f"⚠️ claude agents 輸出不是 JSON：{exc}", file=sys.stderr)
        return None
    return data if isinstance(data, list) else data.get("agents", [])


HOW = {"send": "SendMessage（notify_when_idle）→ 再 record", "hook": "不用送：工作中，下一次工具呼叫 hook 會遞",
       "blocked": "等權限／輸入：送了也答不了", "stopped": "行程停了：spike Q3 之前不 respawn；要改派嗎？",
       "unknown": "agents 清單沒有它：留在 inbox", "rate-limited": "30 秒內送過：下一輪再送"}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pending")
    p.add_argument("--json", action="store_true")
    p.add_argument("--agents-file", help="測試用：不呼叫 claude agents")
    r = sub.add_parser("record")
    r.add_argument("session")
    r.add_argument("--result", required=True, choices=RESULTS)
    r.add_argument("--ids", default="")
    r.add_argument("--note", default="")
    lg = sub.add_parser("log")
    lg.add_argument("--limit", type=int, default=20)
    args = ap.parse_args(argv)
    if args.cmd == "record":
        print(json.dumps(record(args.session, args.result, [i for i in args.ids.split(",") if i], args.note),
                         ensure_ascii=False))
        return 0
    if args.cmd == "log":
        for rec in _read(_paths(None, current_instance())[1])[-args.limit:]:
            print(json.dumps(rec, ensure_ascii=False))
        return 0
    if args.agents_file:
        with open(args.agents_file, encoding="utf-8") as handle:
            agents = json.load(handle)
    else:
        agents = agents_now()
        if agents is None:
            return 3
    rows = plan(agents)
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return 0
    for row in rows:
        print(f"{row['to']} {row['name'] or '—'}  {row['action']}：{HOW[row['action']]}\n    {row['text']}\n    ids={','.join(row['ids'])}")
    print(f"共 {len(rows)} 個收件人待處理" if rows else "沒有待叫醒的")
    return 0


if __name__ == "__main__":
    sys.exit(main())
