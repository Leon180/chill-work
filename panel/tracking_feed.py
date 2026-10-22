"""ClickUp 異動 → work orchestrator 的變更 feed（docs/DESIGN-clickup-feed.md；Leon 決策 fb803a8aa146）。

兩件事，都接在既有的追蹤引擎上（tracking.py 的一輪裡各跑一次）：
1. **list 來源**：CS Customer Feedback（900902239198）等 list，每輪 1 個 REST 呼叫看整張 list 的快照 →
   新單（new_task）、狀態變更（status）。還沒結案、最近動過的單加進追蹤集（origin `feed`），留言／串內回覆交給既有深抓。
2. **orch-mail 批次**：匯流訂閱者 `orchestrator-feed` 讀游標之後的 ClickUp 事件（new_task／status／comment／reply，
   不含 Leon 自己與 bot）→ 依單合併成一封 fyi → 投遞成功才前進游標。一輪最多一封。

只用 REST（Leon 的 token）；**不用 ClickUp MCP**（全組織共用、一天 300 次）。只打 GET。
"""
import os
import time

CS_LIST = "900902239198"
DEFAULTS = {"enabled": False, "lists": [CS_LIST], "watch_days": 14, "watch_cap": 20}
FEED_KINDS = ("new_task", "status", "comment", "reply")
SUBSCRIBER = "orchestrator-feed"
CLOSED_TYPES = ("closed", "done")
DETAIL_MAX = 6                         # 每張單明細最多列幾則
TEXT_MAX = 200


def settings(config):
    """config.feed 合併預設；PANEL_TRACKING_FEED=1 只對這一個面板行程打開（不寫共用的 config.json）。"""
    raw = (config or {}).get("feed") or {}
    out = {**DEFAULTS, **(raw if isinstance(raw, dict) else {})}
    if os.environ.get("PANEL_TRACKING_FEED") == "1":
        out["enabled"] = True
    out["lists"] = [str(x) for x in out.get("lists") or [] if str(x).isdigit()]
    return out


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def fetch_list(cu, list_id):
    """一張 list 最新動過的一頁（最多 100 張）→ {單號: {name, status, status_type, updated, created, url}}。只打 GET。
    include_closed 一定要帶（CS list 的「Closed」type 是 done，不帶只回一部分；memory clickup_mcp_change_detection）。"""
    data = cu.get(f"/list/{list_id}/task?include_closed=true&subtasks=true&order_by=updated&page=0") or {}
    out = {}
    for t in data.get("tasks") or []:
        if not isinstance(t, dict) or not t.get("id"):
            continue
        st = t.get("status") if isinstance(t.get("status"), dict) else {}
        out[str(t["id"])] = {"name": str(t.get("name") or "")[:200], "status": str(st.get("status") or ""),
                             "status_type": str(st.get("type") or ""), "updated": _int(t.get("date_updated")),
                             "created": _int(t.get("date_created")),
                             "url": str(t.get("url") or f"https://app.clickup.com/t/{t['id']}")}
    return out


def _event(tid, kind, head, text, row, key):
    return {"kind": kind, "head": head, "text": text, "author": "", "self": False, "path": f"feed/{kind}",
            "key": key, "label": f"CU-{tid}", "title": row.get("name", ""), "url": row.get("url", ""),
            "link": row.get("url", ""), "source": "clickup", "backfill": False}


def diff_list(prev, cur, list_id):
    """上一輪快照 → 這一輪：新單、狀態變更。prev 是 None（第一次）＝只建基準線，不報。"""
    if prev is None:
        return []
    evs = []
    for tid, row in sorted(cur.items()):
        old = prev.get(tid)
        if old is None:
            evs.append(_event(tid, "new_task", "新單", f"list {list_id}：{row['name']}（{row['status']}）", row,
                              f"cu:{tid}:feed:new"))
        elif old.get("status") != row["status"]:
            evs.append(_event(tid, "status", "狀態變更", f"{old.get('status') or '（無）'} → {row['status']}", row,
                              f"cu:{tid}:feed:status:{row['updated']}:{row['status']}"))
    return evs


def watch_tickets(snapshots, now_ms, days, cap):
    """還沒結案、最近 days 天動過的單 → {單號: 名稱}（最新的優先，最多 cap 張），讓既有深抓追留言與串內回覆。"""
    rows = [(tid, r) for snap in snapshots for tid, r in snap.items()
            if r.get("status_type") not in CLOSED_TYPES and now_ms - r.get("updated", 0) <= days * 86400 * 1000]
    rows.sort(key=lambda kv: -kv[1].get("updated", 0))
    out = {}
    for tid, r in rows:
        if len(out) >= cap:
            break
        out.setdefault(tid, r["name"])
    return out


# ── orch-mail 批次 ─────────────────────────────────────────
def collect(rows, ignore=()):
    """匯流事件 → {單號: {kinds: {kind: [文字…]}, actors: {kind: [人…]}, url, last_seq}}。
    只收 ClickUp 的 FEED_KINDS；Leon 自己（actor_self）與 ignore 名單（bot）的不收。"""
    out = {}
    for r in rows:
        if r.get("source") != "clickup" or r.get("kind") not in FEED_KINDS or r.get("actor_self"):
            continue
        if (r.get("actor") or "").strip().lower() in ignore:
            continue
        ticket = str(r.get("entity") or "").split("/", 1)[-1]
        if not ticket:
            continue
        g = out.setdefault(ticket, {"kinds": {}, "actors": {}, "url": "", "last_seq": 0})
        texts = g["kinds"].setdefault(r["kind"], [])
        summary = " ".join(str(r.get("summary") or "").split())
        if summary not in texts:                  # list 與深抓看到同一次變更 → 一行
            texts.append(summary)
            if r.get("actor"):
                g["actors"].setdefault(r["kind"], []).append(r["actor"])
        g["url"] = g["url"] or r.get("url") or f"https://app.clickup.com/t/{ticket}"
        g["last_seq"] = max(g["last_seq"], int(r.get("seq") or 0))
    return out


def _status_text(texts):
    """「狀態變更：a → b」→ 最後一次的 a → b。"""
    last = texts[-1]
    return last.split("：", 1)[1] if "：" in last else last


def describe(group):
    """一張單改了什麼（一行）。"""
    k, a, parts = group["kinds"], group["actors"], []
    if "new_task" in k:
        parts.append("新單")
    if "status" in k:
        parts.append("狀態 " + _status_text(k["status"]))
    for kind, label in (("comment", "新留言"), ("reply", "串內回覆")):
        if kind in k:
            who = "、".join(dict.fromkeys(a.get(kind) or [])) or "?"
            parts.append(f"{label} {len(k[kind])} 則（{who}）")
    return "；".join(parts)


def compose(groups, titles):
    """回 (summary, tldr 行, 內文 markdown)。titles：{單號: 標題}。"""
    order = sorted(groups, key=lambda t: groups[t]["last_seq"])
    tldr = [f"CU-{t} {(titles.get(t) or '')[:40]}：{describe(groups[t])}".replace("  ", " ") for t in order]
    summary = f"ClickUp 異動 {len(order)} 張單：" + "、".join(f"CU-{t}" for t in order[:4]) + ("…" if len(order) > 4 else "")
    lines = ["# ClickUp 異動（tracking feed）", "", "## TL;DR"] + [f"- {x}" for x in tldr] + ["", "## 明細"]
    for t in order:
        g = groups[t]
        lines += ["", f"### CU-{t} {titles.get(t) or ''}".rstrip(), f"- {g['url']}"]
        shown = 0
        for kind in FEED_KINDS:
            for text in g["kinds"].get(kind) or []:
                if shown < DETAIL_MAX:
                    lines.append(f"- {text[:TEXT_MAX]}")
                shown += 1
        if shown > DETAIL_MAX:
            lines.append(f"- …另有 {shown - DETAIL_MAX} 則（面板的追蹤側欄看全部）")
    lines += ["", "要不要派工請先問 Leon（自動派工未授權）。"]
    return summary[:100], tldr, "\n".join(lines) + "\n"


def feed_round(bus, deliver, titles, path=None, ignore=(), initialized=True):
    """訂閱者 orchestrator-feed：讀游標之後 → 一封 → 投遞成功才前進游標（至少一次）。
    deliver(summary, tldr, body) → (ok, 訊息)。

    initialized=False（呼叫端記的「第一次啟用」）：游標放到最新，不灌歷史。**不能用「游標是 0」判斷第一次**：
    啟用時匯流還是空的，游標放到最新仍是 0，下一輪真的新事件就會被當成歷史吞掉（eval R2 抓到）。
    回 (寄了幾封 0／1, 錯誤字串)。"""
    if bus is None:
        return 0, "找不到 event_bus"
    try:
        if not initialized:
            bus.ack(SUBSCRIBER, bus.stats(path)["last_seq"], path)
            return 0, ""
        rows = bus.read(SUBSCRIBER, path, limit=1000)
        if not rows:
            return 0, ""
        groups = collect(rows, ignore)
        if groups:
            ok, msg = deliver(*compose(groups, titles))
            if not ok:
                return 0, f"投遞給 orchestrator 失敗（游標不前進，下一輪重送）：{msg}"
        bus.ack(SUBSCRIBER, rows[-1]["seq"], path)
        return int(bool(groups)), ""
    except Exception as exc:  # noqa: BLE001 — feed 壞了不能拖垮追蹤
        return 0, f"feed 失敗：{type(exc).__name__}: {exc}"


def now_ms():
    return int(time.time() * 1000)
