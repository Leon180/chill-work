#!/usr/bin/env python3
"""event-bus：各來源的異動正規化成同一種事件，寫進本機只追加的事件日誌；訂閱者各自記游標。

第一期（2026-10-14，Leon：「bus, queue, cache liked thing to deal with different source message」）只接
既有的兩個來源——面板追蹤引擎的 ClickUp／GitHub 事件（panel/tracking_bus.py 轉接）。其餘設計見
DESIGN-worker-task-model.md〈事件匯流〉。

  event_bus.py tail   [--source S] [--entity E] [--limit N]
  event_bus.py read   <訂閱者> [--limit N]          # 讀游標之後的事件（不前進游標）
  event_bus.py ack    <訂閱者> <seq>                # 游標前進到 seq（只會往前）
  event_bus.py stats

## 事件格式（對照 CloudEvents：id／source／type／subject／time／dataref）
  seq          單調遞增（SQLite AUTOINCREMENT：不重用、不倒退）＝訂閱者的游標
  source       clickup | github | panel | …           （CloudEvents source）
  entity       clickup:task/86eyuzf78、github:org/repo#123   （subject：同一個實體的事件可以投影成狀態）
  kind         comment | reply | status | description | ci | review | notification | ack | …   （type）
  actor        誰做的（顯示名）；actor_self＝是不是 Leon 自己（含用他的帳號在跑的 worker）
  ts           來源端偵測到的時間（epoch 秒）
  dedup_key    來源端的去重鍵（UNIQUE）：同一筆重送＝INSERT OR IGNORE，**至少一次投遞＋冪等**
  summary      一行（≤200 字）；url；payload_ref 指回原始資料（快照／指標倉），內容不進日誌

## 規則
- 只追加：不 UPDATE、不 DELETE 事件。訂閱者的游標只會往前。
- 去重靠 dedup_key UNIQUE；append 回「新寫入的 seq」，重送回 None。
- fail-open：寫不進去不擋來源（呼叫端記錯誤、下一輪重送，dedup 保證不重複）。
- 單一寫入者為主（面板追蹤執行緒）；WAL＋busy_timeout 讓 CLI 讀者不擋寫；只放本機磁碟（WAL 不支援網路檔案系統）。
"""
import argparse
import json
import os
import re
import sqlite3
import sys
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL, entity TEXT NOT NULL, kind TEXT NOT NULL,
  actor TEXT NOT NULL DEFAULT '', actor_self INTEGER NOT NULL DEFAULT 0,
  ts REAL NOT NULL, dedup_key TEXT NOT NULL UNIQUE,
  summary TEXT NOT NULL DEFAULT '', url TEXT NOT NULL DEFAULT '', payload_ref TEXT NOT NULL DEFAULT '',
  ingested_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS events_entity ON events(entity, seq);
CREATE TABLE IF NOT EXISTS cursors (subscriber TEXT PRIMARY KEY, seq INTEGER NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS dead (subscriber TEXT NOT NULL, seq INTEGER NOT NULL, error TEXT NOT NULL, at REAL NOT NULL,
  PRIMARY KEY (subscriber, seq));
"""
FIELDS = ("seq", "source", "entity", "kind", "actor", "actor_self", "ts", "dedup_key", "summary", "url",
          "payload_ref", "ingested_at")
NAME_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
ENTITY_RE = re.compile(r"^[a-z]+:\S{1,200}$")
SUMMARY_MAX = 200


class BusError(Exception):
    pass


def db_path():
    return os.path.expanduser(os.environ.get("EVENT_BUS_DB") or "~/.claude/event-bus.sqlite3")


def connect(path=None):
    path = path or db_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    # IMMEDIATE：寫入交易一開始就拿寫鎖（sqlite.org/lang_transaction.html：WAL 下讀升寫可能 SQLITE_BUSY）
    conn = sqlite3.connect(path, timeout=5, isolation_level="IMMEDIATE")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    return conn


def _clip(value, limit):
    return " ".join(str(value or "").split())[:limit]


def validate(ev):
    """回正規化後的事件 dict；不合格丟 BusError（呼叫端決定略過或記錯）。"""
    if not isinstance(ev, dict):
        raise BusError("事件要是 dict")
    for key in ("source", "kind"):
        if not NAME_RE.match(str(ev.get(key) or "")):
            raise BusError(f"{key} 格式不對：{ev.get(key)!r}")
    if not ENTITY_RE.match(str(ev.get("entity") or "")):
        raise BusError(f"entity 格式不對：{ev.get('entity')!r}")
    key = str(ev.get("dedup_key") or "")
    if not key or len(key) > 300:
        raise BusError("dedup_key 必填、≤300 字")
    try:
        ts = float(ev.get("ts"))
    except (TypeError, ValueError) as exc:
        raise BusError("ts 要是 epoch 秒") from exc
    url = str(ev.get("url") or "")
    return {"source": ev["source"], "entity": ev["entity"], "kind": ev["kind"],
            "actor": _clip(ev.get("actor"), 80), "actor_self": 1 if ev.get("actor_self") else 0, "ts": ts,
            "dedup_key": key, "summary": _clip(ev.get("summary"), SUMMARY_MAX),
            "url": url if re.match(r"^https://", url) else "", "payload_ref": _clip(ev.get("payload_ref"), 300)}


def append(events, path=None, now=None):
    """寫入一批事件（同一個交易）。回 (新寫入的 seq 清單, 不合格的 [(dedup_key, 原因)])。重送的不算新、也不算錯。"""
    now = now or time.time()
    fresh, bad = [], []
    rows = []
    for ev in events:
        try:
            rows.append(validate(ev))
        except BusError as exc:
            bad.append((str((ev or {}).get("dedup_key", "")) if isinstance(ev, dict) else "", str(exc)))
    conn = connect(path)
    try:
        with conn:
            for r in rows:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO events (source, entity, kind, actor, actor_self, ts, dedup_key, summary, url,"
                    " payload_ref, ingested_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                    (r["source"], r["entity"], r["kind"], r["actor"], r["actor_self"], r["ts"], r["dedup_key"],
                     r["summary"], r["url"], r["payload_ref"], now))
                if cur.rowcount:
                    fresh.append(cur.lastrowid)
    finally:
        conn.close()
    return fresh, bad


def _rows(cur):
    return [dict(zip(FIELDS, row)) for row in cur.fetchall()]


def query(path=None, source=None, entity=None, after=0, limit=200, kinds=None):
    sql, args = f"SELECT {', '.join(FIELDS)} FROM events WHERE seq > ?", [int(after)]
    if source:
        sql, args = sql + " AND source = ?", args + [source]
    if entity:
        sql, args = sql + " AND entity = ?", args + [entity]
    if kinds:
        sql += f" AND kind IN ({','.join('?' * len(kinds))})"
        args += list(kinds)
    conn = connect(path)
    try:
        return _rows(conn.execute(sql + " ORDER BY seq LIMIT ?", args + [max(1, min(int(limit), 5000))]))
    finally:
        conn.close()


def cursor(subscriber, path=None):
    if not NAME_RE.match(subscriber or ""):
        raise BusError(f"訂閱者名稱不對：{subscriber!r}")
    conn = connect(path)
    try:
        row = conn.execute("SELECT seq FROM cursors WHERE subscriber = ?", (subscriber,)).fetchone()
        return int(row[0]) if row else 0
    finally:
        conn.close()


def read(subscriber, path=None, limit=100):
    """游標之後的事件（不前進游標）。處理完再 ack——中途掛掉下次會重讀（至少一次）。"""
    return query(path, after=cursor(subscriber, path), limit=limit)


def ack(subscriber, seq, path=None, now=None):
    """游標前進到 seq（只會往前；比現在小就不動）。回新游標。"""
    current = cursor(subscriber, path)
    target = max(current, int(seq))
    conn = connect(path)
    try:
        with conn:
            conn.execute("INSERT INTO cursors (subscriber, seq, at) VALUES (?,?,?) ON CONFLICT(subscriber) "
                         "DO UPDATE SET seq = excluded.seq, at = excluded.at WHERE excluded.seq > cursors.seq",
                         (subscriber, target, now or time.time()))
    finally:
        conn.close()
    return target


def dead_letter(subscriber, seq, error, path=None, now=None):
    """訂閱者處理不了的事件：記下來（不擋游標前進），人工看。"""
    cursor(subscriber, path)                                   # 驗名稱
    conn = connect(path)
    try:
        with conn:
            conn.execute("INSERT OR REPLACE INTO dead (subscriber, seq, error, at) VALUES (?,?,?,?)",
                         (subscriber, int(seq), _clip(error, 500), now or time.time()))
    finally:
        conn.close()


def stats(path=None):
    conn = connect(path)
    try:
        by_source = dict(conn.execute("SELECT source, COUNT(*) FROM events GROUP BY source").fetchall())
        last = conn.execute("SELECT MAX(seq) FROM events").fetchone()[0] or 0
        cursors = {s: q for s, q in conn.execute("SELECT subscriber, seq FROM cursors").fetchall()}
        dead = conn.execute("SELECT COUNT(*) FROM dead").fetchone()[0]
    finally:
        conn.close()
    return {"path": path or db_path(), "last_seq": last, "by_source": by_source,
            "lag": {s: last - q for s, q in cursors.items()}, "dead": dead}


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tail")
    t.add_argument("--source")
    t.add_argument("--entity")
    t.add_argument("--limit", type=int, default=20)
    r = sub.add_parser("read")
    r.add_argument("subscriber")
    r.add_argument("--limit", type=int, default=50)
    a = sub.add_parser("ack")
    a.add_argument("subscriber")
    a.add_argument("seq", type=int)
    sub.add_parser("stats")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "tail":
            rows = query(source=args.source, entity=args.entity, limit=100000)[-args.limit:]
        elif args.cmd == "read":
            rows = read(args.subscriber, limit=args.limit)
        elif args.cmd == "ack":
            print(ack(args.subscriber, args.seq))
            return 0
        else:
            print(json.dumps(stats(), ensure_ascii=False, indent=1))
            return 0
        for row in rows:
            print(json.dumps(row, ensure_ascii=False))
        return 0
    except (BusError, sqlite3.Error, OSError) as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
