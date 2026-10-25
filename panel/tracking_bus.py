"""追蹤引擎 → 事件匯流（orchestrator/event_bus.py）的轉接層，外加兩件第一期要的事：

1. **轉接**：tracking 的事件（鍵 `cu:<id>:…`／`gh:<repo>#<n>:…`）轉成統一格式寫進日誌。不改抓取邏輯。
2. **追蹤集補洞**（2026-10-14 86eyuzf78 實例）：追蹤目標原本只來自「活著的 session 綁定」＋GitHub 釘選／通知。
   綁定的 session 一結案，單還在進行中、PM 還在留言，面板就不再抓了（那張單最後一次抓是 10:45，Linus 之後留了兩則）。
   補兩個 origin：`assigned`（ClickUp 指派給 Leon、未關閉）與 `decision`（未回覆決策的 ref 是 ClickUp 單號）。
3. **投影**：哪幾張單「別人留了言、Leon 還沒回」→ A-1 未結案清單的「回覆 X」列（open_items.from_replies）。

全部 fail-open：匯流寫不進去、指派清單抓不到，都只記錯誤，不擋追蹤本身。
"""
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ORCH_DIR = os.environ.get("ORCH_MAIL_LIB") or os.path.normpath(os.path.join(HERE, os.pardir, "orchestrator"))
if ORCH_DIR not in sys.path:
    sys.path.append(ORCH_DIR)
try:
    import event_bus as bus            # noqa: E402
    IMPORT_ERROR = ""
except ImportError as exc:             # 匯流不在 → 追蹤照常，只是不寫日誌
    bus = None
    IMPORT_ERROR = f"找不到 event_bus.py（{ORCH_DIR}）：{exc}"

_CU_KEY = re.compile(r"^cu:([0-9a-z]{6,20}):")
_GH_KEY = re.compile(r"^gh:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)#(\d+):")
CU_TICKET = re.compile(r"^(?:CU-|cu-|#)?([0-9a-z]{7,12})$")
REPLY_KINDS = ("comment", "reply")              # 「別人跟你說話」的事件種類（ClickUp 留言／串內回覆、GitHub 留言）
ASSIGNED_MAX = 40                               # 指派給 Leon 的單最多追幾張（ClickUp 一輪 80 次上限，見 tracking.py）
ASSIGNED_REFRESH_S = 1800                       # 指派清單 30 分鐘抓一次（一次 1～2 個呼叫）


def entity_of(key):
    """tracking 的事件鍵 → 匯流的 entity；認不得回 None（不猜）。"""
    m = _CU_KEY.match(key or "")
    if m:
        return "clickup", f"clickup:task/{m.group(1)}"
    m = _GH_KEY.match(key or "")
    if m:
        return "github", f"github:{m.group(1)}#{m.group(2)}"
    return None, None


def to_bus(e, at):
    """一則 tracking 事件 → 匯流事件 dict；認不得 entity 回 None。"""
    source, entity = entity_of(e.get("key", ""))
    if not entity:
        return None
    head, text = str(e.get("head") or e.get("kind") or ""), " ".join(str(e.get("text") or "").split())
    return {"source": source, "entity": entity, "kind": str(e.get("kind") or "change")[:40],
            "actor": e.get("author") or "", "actor_self": bool(e.get("self")), "ts": at,
            "dedup_key": e["key"], "summary": f"{head}：{text}" if text else head,
            "url": e.get("link") or e.get("url") or "", "payload_ref": f"tracking:{e['key']}"}


def publish(events, at, path=None):
    """寫一批（fail-open）。回 (新寫入數, 錯誤字串)。"""
    if bus is None:
        return 0, IMPORT_ERROR
    rows = [r for r in (to_bus(e, at) for e in events) if r]
    if not rows:
        return 0, ""
    try:
        fresh, bad = bus.append(rows, path=path, now=at)
    except Exception as exc:  # noqa: BLE001 — 匯流壞了不能拖垮追蹤執行緒
        return 0, f"事件匯流寫不進去：{type(exc).__name__}: {exc}"
    return len(fresh), ("；".join(f"{k}：{why}" for k, why in bad[:3]) if bad else "")


# ── 追蹤集補洞 ─────────────────────────────────────────────
def cu_spec(ticket):
    return {"source": "clickup", "ref": ticket, "kind": "task", "label": f"CU-{ticket}",
            "url": f"https://app.clickup.com/t/{ticket}"}


def decision_tickets(decisions):
    """未回覆決策的 ref 是 ClickUp 單號 → {單號: 決策 id}。PR 號（#8152 這種純數字）不算。"""
    out = {}
    for d in decisions or []:
        if d.get("status") != "open":
            continue
        m = CU_TICKET.match(str(d.get("ref") or "").strip())
        if m and not m.group(1).isdigit():
            out.setdefault(m.group(1), d.get("id", ""))
    return out


def fetch_assigned(cu):
    """ClickUp 指派給「這個 token 的人」、未關閉的單。回 ({單號: 名稱}, 錯誤字串)。只打 GET。"""
    try:
        user = (cu.get("/user") or {}).get("user") or {}
        uid = user.get("id")
        teams = (cu.get("/team") or {}).get("teams") or []
        if not uid or not teams:
            return None, "認不出 ClickUp 使用者或 workspace"
        out = {}
        for team in teams[:3]:
            data = cu.get(f"/team/{team['id']}/task?assignees%5B%5D={uid}&subtasks=true&page=0") or {}
            for t in data.get("tasks") or []:
                if isinstance(t, dict) and t.get("id"):
                    out[str(t["id"])] = str(t.get("name") or "")
        return dict(list(sorted(out.items()))[:ASSIGNED_MAX]), ""
    except Exception as exc:  # noqa: BLE001 — SourceError／網路／形狀不對都一樣：這輪少一半，報出來
        return None, f"抓不到指派給你的單：{exc}"


# ── 投影：別人留言、你還沒回 ──────────────────────────────────
IGNORE_ACTORS = tuple(a.strip().lower() for a in (os.environ.get("PANEL_REPLY_IGNORE_ACTORS") or "Claude Bot").split(",")
                      if a.strip())
REPLY_SOURCES = ("clickup",)                    # 第一期只看 ClickUp；GitHub PR 留言含 bot／CI，另案


def pending_replies(rows, sources=REPLY_SOURCES, ignore=IGNORE_ACTORS):
    """匯流事件（同一來源可混）→ [{entity, actor, summary, url, ts, seq, count}]。

    規則：某個實體上，最後一則「別人的 comment/reply」比你最後一次動作（自己的 comment/reply、或面板 ack）新 → 等你回。
    你在 ClickUp／GitHub 上回了（下一輪會抓到自己的留言）或在面板上按「已處理」（寫一則 panel ack）就消失。"""
    last = {}
    for r in rows:
        if r["source"] not in sources and r["kind"] != "ack":
            continue
        if not r["actor_self"] and (r["actor"] or "").strip().lower() in ignore:
            continue
        ent = r["entity"]
        cur = last.setdefault(ent, {"mine": 0, "theirs": None, "count": 0})
        mine = r["actor_self"] or r["kind"] == "ack"
        if mine and (r["kind"] in REPLY_KINDS or r["kind"] == "ack"):
            cur.update(mine=r["seq"], theirs=None, count=0)
        elif not mine and r["kind"] in REPLY_KINDS:
            cur.update(theirs=r, count=cur["count"] + 1)
    out = []
    for ent, cur in last.items():
        r = cur["theirs"]
        if r and r["seq"] > cur["mine"]:
            out.append({"entity": ent, "actor": r["actor"], "summary": r["summary"], "url": r["url"],
                        "ts": r["ts"], "seq": r["seq"], "count": cur["count"]})
    return sorted(out, key=lambda x: x["ts"])


WINDOW = 20000                                  # 只看回覆／ack 最新這麼多則（bus.query 一次最多 5000），日誌再大也不整份讀


def replies_view(path=None):
    """給 /api/open-items：回 (等你回的清單, 錯誤字串)。匯流不在／讀不到 → ([], 原因)，不擋清單其他部分。"""
    if bus is None:
        return [], IMPORT_ERROR
    if not os.path.exists(path or bus.db_path()):        # 讀不建檔：還沒有任何事件＝沒有等你回的
        return [], ""
    try:
        # 只看回覆與 ack 這兩種事件的最新 WINDOW 筆；以前是「最後 WINDOW 個 seq」，task／成本事件一多就把回覆擠出去。
        rows = bus.query(path, limit=WINDOW, kinds=REPLY_KINDS + ("ack",), newest=True)
    except Exception as exc:  # noqa: BLE001
        return [], f"事件匯流讀不到：{type(exc).__name__}: {exc}"
    return pending_replies(rows), ""


NOTIFY_SUBSCRIBER = "orchestrator"
NOTIFY_MAX_LINES = 5                            # 一輪最多投幾行；多的合成一行「另有 N 張單」


def notify_lines(rows, ignore=IGNORE_ACTORS):
    """匯流事件 → 給 orchestrator 的一行指標（同一張單合併成一行）。只挑 ClickUp 別人的 comment/reply。"""
    by_entity = {}
    for r in rows:
        if r["source"] != "clickup" or r["kind"] not in REPLY_KINDS or r["actor_self"]:
            continue
        if (r["actor"] or "").strip().lower() in ignore:
            continue
        by_entity.setdefault(r["entity"], []).append(r)
    lines = []
    for ent, evs in sorted(by_entity.items(), key=lambda kv: kv[1][-1]["seq"]):
        last, ticket = evs[-1], ent.split("/", 1)[-1]
        actors = "、".join(dict.fromkeys(e["actor"] or "?" for e in evs))
        lines.append(f"[事件 {last['seq']}] CU-{ticket}：{actors} 留言 {len(evs)} 則「{last['summary'][:80]}」→ {last['url']}"
                     "｜面板未結案已列「回覆」；要不要派工請先問 Leon（自動派工未授權）")
    if len(lines) > NOTIFY_MAX_LINES:
        rest = len(lines) - (NOTIFY_MAX_LINES - 1)
        lines = lines[:NOTIFY_MAX_LINES - 1] + [f"[事件] 另有 {rest} 張單有新留言：python3 {os.path.join(ORCH_DIR, 'event_bus.py')} read {NOTIFY_SUBSCRIBER}"]
    return lines


def notify_round(deliver, path=None, initialized=None):
    """訂閱者 orchestrator：讀游標之後的事件 → 投一行指標（deliver(text) → (ok, msg)）→ 成功才前進游標（至少一次）。

    第一次啟用：游標直接放到最新，不把歷史灌給 orchestrator。initialized＝呼叫端記的「已經啟用過」；
    None＝舊行為（游標是 0 就當第一次——啟用時匯流是空的會吞掉下一輪的事件，見 tracking_feed.feed_round）。
    回 (投了幾行, 錯誤字串)。"""
    if bus is None:
        return 0, IMPORT_ERROR
    try:
        last = bus.stats(path)["last_seq"]
        first = (bus.cursor(NOTIFY_SUBSCRIBER, path) == 0) if initialized is None else not initialized
        if first:
            bus.ack(NOTIFY_SUBSCRIBER, last, path)
            return 0, ""
        rows = bus.read(NOTIFY_SUBSCRIBER, path, limit=500)
        if not rows:
            return 0, ""
        sent = 0
        for line in notify_lines(rows):
            ok, msg = deliver(line)
            if not ok:
                return sent, f"投遞給 orchestrator 失敗（游標不前進，下一輪重送）：{msg}"
            sent += 1
        bus.ack(NOTIFY_SUBSCRIBER, rows[-1]["seq"], path)
        return sent, ""
    except Exception as exc:  # noqa: BLE001
        return 0, f"orchestrator 通知失敗：{type(exc).__name__}: {exc}"


ENTITY_ACK_RE = re.compile(r"^clickup:task/[0-9a-z]{6,20}$")


def ack(entity, seq, path=None, now=None):
    """面板「已處理」：寫一則 panel ack（不回 ClickUp，只是告訴投影你看過、不用回）。回 (ok, 訊息)。"""
    if bus is None:
        return False, IMPORT_ERROR
    if not ENTITY_ACK_RE.match(str(entity or "")) or not isinstance(seq, int) or seq <= 0:
        return False, "entity／seq 格式不對"
    fresh, bad = bus.append([{"source": "panel", "entity": entity, "kind": "ack", "actor": "leon", "actor_self": True,
                              "ts": now or time.time(), "dedup_key": f"panel:ack:{entity}:{seq}",
                              "summary": "Leon 在面板標成已處理"}], path=path)
    if bad:
        return False, bad[0][1]
    return True, "已標成已處理" if fresh else "本來就標過了"
