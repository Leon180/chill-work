#!/usr/bin/env python3
"""控制迴路的 controller/actuator：三段階梯的第一段 **steer**（研究 §⑤階段 4、§④）。

## 這一段補的是什麼

研究 §④ 查證後的結論：set point 早就存在（`capacity.py` 的 `max_active_workers`
/ `load_ratio_ceiling` / `max_awaiting_human`），sensor 也存在（`capacity.snapshot()`
+ `inbox.collect()`）。**缺的是「越線之後自動做什麼」。**

munder-difflin 的答案是三段階梯 `steer → constrain → stop`。本輪只做 steer：

    steer      越線時往 worker 的 inbox 投一則訊息。可逆、成本低、不打斷工作。
    constrain  轉唯讀 + 要 sign-off 才能繼續。**未實作**——見下。
    stop       自動停掉 session。**未實作**，預設 OFF。

`constrain` 之所以不是「還沒做」而是「做不到」：worker 的權限設定在 session 啟動
時就固化了（memory `session_startup_freezes_config`），沒有機制能把一支正在跑的
session 轉成唯讀。要做只能是「請它自己轉唯讀」，那就退化成一則 steer 訊息，
不是一道閘門。把它誠實標成 `enabled: false` 並寫下理由，比假裝有三段好。

## actuator 走哪條路

`~/.claude/jobs/<id>/inbox/` —— 跟 v1 `dispatch.sh --tell` 同一條，因為那是實測
唯一走得通的路（`send_message` 對 --bg session 一律 Session not found）。

**沿用 v1 --tell 的硬判準：沒有行程就不投遞。** 遞送靠該 session 的 Stop hook，
行程不在就沒有任何東西會觸發它——訊息會躺在目錄裡永遠不會被讀。2026-09-08 清點
時發現過兩則躺著沒人讀的訊息，其中一則空等了 8 小時。

## 預設 dry-run

`--control` 只印計畫；要真的投遞得加 `--apply`。理由與 `projects --scan` 只印不寫
是同一條：自動化的第一版該讓人先看見它想做什麼。
"""
import json
import os
import sys
import time

import config

sys.path.insert(0, config.V1_LIB)   # 借用 v1 的 capacity.py / inbox.py（唯讀）
import capacity                     # noqa: E402
import inbox                        # noqa: E402

STATE = os.path.expanduser("~/.claude/orchestrator-steer-state.json")
JOBS = os.path.expanduser("~/.claude/jobs")


def _state():
    try:
        with open(STATE) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def _save_state(data):
    with open(STATE, "w") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)


def _cooled_down(jid, rule, now=None):
    """同一支 session 的同一條規則在冷卻期內不重複投遞。

    沒有冷卻的話，每次跑 --control 就投一則，worker 的 inbox 會被控制訊息淹掉，
    而那正好會**增加**它的負擔——一個把自己的問題變嚴重的控制器。
    """
    minutes = config.setting("control.steer.cooldown_minutes")
    now = now or time.time()
    last = (_state().get(jid) or {}).get(rule)
    return last is None or (now - last) >= minutes * 60


def _mark_sent(jid, rule, now=None):
    data = _state()
    data.setdefault(jid, {})[rule] = now or time.time()
    _save_state(data)


# --------------------------------------------------------------------------
# 規則：set point → 越線時對誰說什麼
# --------------------------------------------------------------------------

def _rule_load(snap):
    """CPU 面：load 超過上限。對還在跑的 worker 說「先別開重活」。"""
    ceiling = config.setting("capacity.load_ratio_ceiling")
    if snap.get("load_ratio") is None or snap["load_ratio"] < ceiling:
        return None
    targets = [w["id"] for w in (snap.get("busy_workers") or [])]
    body = (
        "## 控制訊息：機器負載越線（orchestrator v2 steer）\n\n"
        f"目前 load {snap['load1']} / {snap['cores']} 核 = **{snap['load_ratio']}×**，"
        f"超過上限 {ceiling}×。同時有 {snap.get('busy_count')} 支 worker 在跑。\n\n"
        "**請你做的事**（不是要你停下來）：\n\n"
        "- 接下來這一段先做讀檔／分析，**把 `go build` / `go test ./...` / 大型掃描往後挪**，"
        "或縮小到單一 package（`go test ./internal/service -run '^TestXxx$'`）。\n"
        "- 已經在跑的重指令不要砍掉重來——砍掉重跑等於把成本付兩次。\n"
        "- 若你的任務**非跑全量測試不可**，照跑，然後在報告裡寫一行說明。"
        "這是 steer 不是 stop，判斷仍然在你手上。\n"
    )
    return {"rule": "load", "targets": targets, "body": body,
            "why": f"load_ratio {snap['load_ratio']} ≥ {ceiling}"}


def _rule_awaiting(snap):
    """評審頻寬面：卡在等人回答的 session 太多。

    這條的 target **不是** busy worker，是**卡住的那些**——瓶頸在人，
    對還在跑的 worker 喊話沒有用。對卡住的說「這個問題你能不能自己決定」才有用。
    """
    limit = config.setting("capacity.max_awaiting_human")
    awaiting = snap.get("awaiting_human")
    if not limit or awaiting is None or awaiting < limit:
        return None
    try:
        rows = inbox.collect() or []
        closed = inbox.closed()
        targets = [r["id"] for r in rows if r.get("id") not in closed]
    except Exception:
        targets = []
    body = (
        "## 控制訊息：評審佇列飽和（orchestrator v2 steer）\n\n"
        f"目前有 **{awaiting} 支** session 卡在等人回答（上限 {limit}）。"
        "瓶頸是評審頻寬不是 CPU——**再多等一會兒不會讓你被讀到**，"
        "因為前面還排著這麼多支。\n\n"
        "**請你重新檢查你在等的那件事：**\n\n"
        "- 它是「這個決定會影響別人」或「前提變了」嗎？是 → 繼續等，你做對了。\n"
        "- 它是「我不確定要選哪個」嗎？→ **自己選**，在報告裡寫下你的假設與理由。"
        "方法選擇、失敗重試、產出檔名、既有範圍內的實作取捨，契約寫明由你決定。\n"
        "- 它是被權限提示擋住嗎？→ 回報後**停在那裡**，不要換一個工具再試一次。\n\n"
        "卡住的 worker 不算進容量，從外面看像不存在——所以「等著」的成本比看起來高。\n"
    )
    return {"rule": "awaiting_human", "targets": targets, "body": body,
            "why": f"awaiting_human {awaiting} ≥ {limit}"}


RULES = (_rule_load, _rule_awaiting)


def evaluate(snap=None):
    """跑一次控制迴路，回「打算做什麼」。**不投遞任何東西。**"""
    snap = snap or capacity.snapshot()
    live = set()
    try:
        live = set(inbox._live_session_ids())
    except Exception:
        pass

    plan = []
    for rule_fn in RULES:
        fired = rule_fn(snap)
        if not fired:
            continue
        for jid in fired["targets"]:
            short = (jid or "")[:8]
            if not short:
                continue
            reason_skip = None
            if short not in live:
                # 與 v1 --tell 同一條硬判準。投了也沒人讀，比不投更糟——
                # 因為它會讓「我已經通知過了」變成一個假的事實。
                reason_skip = "沒有行程（Stop hook 不會觸發，訊息永遠不會被讀）"
            elif not os.path.isdir(os.path.join(JOBS, short)):
                reason_skip = f"查無 job 目錄 {JOBS}/{short}"
            elif not _cooled_down(short, fired["rule"]):
                reason_skip = f"冷卻中（{config.setting('control.steer.cooldown_minutes')} 分鐘內已投過）"
            plan.append({"id": short, "rule": fired["rule"], "why": fired["why"],
                         "body": fired["body"], "skip": reason_skip})
    return {"snapshot": snap, "plan": plan,
            "steer_enabled": bool(config.setting("control.steer.enabled")),
            "constrain_enabled": bool(config.setting("control.constrain.enabled")),
            "stop_enabled": bool(config.setting("control.stop.enabled"))}


def apply(result=None):
    """真的投遞。回投出去的筆數。"""
    result = result or evaluate()
    if not result["steer_enabled"]:
        return 0, "control.steer.enabled = false，不投遞"
    sent = 0
    for item in result["plan"]:
        if item["skip"]:
            continue
        box = os.path.join(JOBS, item["id"], "inbox")
        os.makedirs(box, exist_ok=True)
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        path = os.path.join(box, f"{stamp}-orchestrator-steer-{item['rule']}.md")
        with open(path, "w") as handle:
            handle.write(item["body"])
        _mark_sent(item["id"], item["rule"])
        sent += 1
    return sent, None


def print_report(result=None, applied=None):
    result = result or evaluate()
    snap = result["snapshot"]
    print("=== 控制迴路（v2）===")
    print(f"  sensor    load {snap.get('load1')} / {snap.get('cores')} 核 "
          f"= {snap.get('load_ratio')}×　busy={snap.get('busy_count')}　"
          f"awaiting_human={snap.get('awaiting_human')}")
    print(f"  set point max_active={config.setting('capacity.max_active_workers')}　"
          f"load_ceiling={config.setting('capacity.load_ratio_ceiling')}×　"
          f"max_awaiting={config.setting('capacity.max_awaiting_human')}")
    print(f"  階梯      steer={'on' if result['steer_enabled'] else 'off'}　"
          f"constrain={'on' if result['constrain_enabled'] else 'off'}（未實作，見 config 註解）　"
          f"stop={'on' if result['stop_enabled'] else 'off'}（未實作）")
    if not result["plan"]:
        print("\n  ✅ 沒有 set point 越線，不做任何事。")
        return
    print(f"\n  越線 → 計畫投遞 {len([p for p in result['plan'] if not p['skip']])} 則"
          f"（另 {len([p for p in result['plan'] if p['skip']])} 則跳過）：")
    for item in result["plan"]:
        flag = "跳過" if item["skip"] else "投遞"
        print(f"    [{flag}] {item['id']}  規則={item['rule']}  ({item['why']})")
        if item["skip"]:
            print(f"            理由：{item['skip']}")
    if applied is None:
        print("\n  ※ 這是 dry-run，沒有投遞任何東西。要真的投遞：orch.sh --control --apply")
    else:
        print(f"\n  已投遞 {applied} 則。")


if __name__ == "__main__":
    res = evaluate()
    if "--apply" in sys.argv:
        n, err = apply(res)
        print_report(res, applied=n)
        if err:
            print(f"  ⚠️ {err}")
    else:
        print_report(res)
