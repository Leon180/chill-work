#!/usr/bin/env python3
"""event-bus：各來源的異動正規化成同一種事件，寫進本機只追加的事件日誌；訂閱者各自記游標。

第一期（2026-10-14，Leon：「bus, queue, cache liked thing to deal with different source message」）只接
既有的兩個來源——面板追蹤引擎的 ClickUp／GitHub 事件（panel/tracking_bus.py 轉接）。其餘設計見
DESIGN-worker-task-model.md〈事件匯流〉。

  event_bus.py tail   [--source S] [--entity E] [--limit N]
  event_bus.py read   <訂閱者> [--limit N]          # 讀游標之後的事件（不前進游標）
  event_bus.py ack    <訂閱者> <seq>                # 游標前進到 seq（只會往前）
  event_bus.py stats
  event_bus.py stream <task:id>                   # 一個串流的事件（含 payload）
  event_bus.py backup [--dir D] [--keep 14]       # 線上備份（sqlite3 backup API），留最近 N 份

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
- **串流**（第 1a 期，DESIGN-worker-task-model §4.3）：系統紀錄（task:<id>）走 `append_stream`——同一串流的第幾筆
  （stream_ver）由寫入者在**產生事件時**決定，寫入時「先查 dedup_key、再查版本」：重送＝已寫過；別人先寫＝Conflict。
  觀測事件（clickup／github）沒有 stream，照舊 `append`。
- 耐久：`synchronous=FULL`（WAL＋NORMAL 在斷電時可能回滾最後幾筆，sqlite.org/pragma.html）；每日 `backup`。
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
          "payload_ref", "ingested_at", "payload", "stream", "stream_ver", "writer")
SCHEMA_VERSION = 1
# v0 → v1：系統紀錄需要放內容（契約、diff、條件表）與串流版本（預期版本 append）。可重跑：看 user_version。
MIGRATIONS = {1: """
ALTER TABLE events ADD COLUMN payload TEXT NOT NULL DEFAULT '';
ALTER TABLE events ADD COLUMN stream TEXT;
ALTER TABLE events ADD COLUMN stream_ver INTEGER;
ALTER TABLE events ADD COLUMN writer TEXT NOT NULL DEFAULT '';
CREATE UNIQUE INDEX IF NOT EXISTS events_stream_ver ON events(stream, stream_ver) WHERE stream IS NOT NULL;
"""}
STREAM_RE = re.compile(r"^task:[a-z0-9][a-z0-9-]{0,63}$")
PAYLOAD_MAX = 16 * 1024
NAME_RE = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
ENTITY_RE = re.compile(r"^[a-z]+:\S{1,200}$")
SUMMARY_MAX = 200


class BusError(Exception):
    pass


class Conflict(BusError):
    """預期版本對不上：別人先寫了這個串流。呼叫端要重讀、重驗、產生新事件（不能原樣重送）。"""

    def __init__(self, stream, expected, current):
        super().__init__(f"{stream}：預期版本 {expected}，目前是 {current}")
        self.stream, self.expected, self.current = stream, expected, current


def db_path():
    """EVENT_BUS_DB → 呼叫者的實例（instances.py 的 bus_path；2026-10-14 實例隔離）→ 舊的單一 DB。"""
    if os.environ.get("EVENT_BUS_DB"):
        return os.path.expanduser(os.environ["EVENT_BUS_DB"])
    here = os.path.dirname(os.path.abspath(__file__))
    for cand in (os.environ.get("ORCH_INSTANCES_LIB"), os.path.join(here, os.pardir, "dispatch"),
                 os.path.expanduser("~/.claude/skills/dispatch")):
        if cand and os.path.exists(os.path.join(cand, "instances.py")):
            if cand not in sys.path:
                sys.path.insert(0, cand)
            try:
                import instances
                return instances.get(instances.current())["bus_path"]
            except Exception:  # noqa: BLE001 — 設定壞了：退回單一 DB，不擋寫入
                break
    return os.path.expanduser("~/.claude/event-bus.sqlite3")


def connect(path=None):
    path = path or db_path()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    # IMMEDIATE：寫入交易一開始就拿寫鎖（sqlite.org/lang_transaction.html：WAL 下讀升寫可能 SQLITE_BUSY）
    conn = sqlite3.connect(path, timeout=5, isolation_level="IMMEDIATE")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=FULL")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn):
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    for target in range(version + 1, SCHEMA_VERSION + 1):
        conn.executescript("BEGIN IMMEDIATE;" + MIGRATIONS[target] + f"PRAGMA user_version = {target}; COMMIT;")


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
    payload = ev.get("payload")
    if payload in (None, ""):
        payload = ""
    elif not isinstance(payload, str):
        payload = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    if len(payload.encode("utf-8")) > PAYLOAD_MAX:
        raise BusError(f"payload 超過 {PAYLOAD_MAX} bytes：放進 orch-mail，payload 只留 ref")
    writer = str(ev.get("writer") or "")
    if writer and not NAME_RE.match(writer):
        raise BusError(f"writer 格式不對：{writer!r}")
    return {"source": ev["source"], "entity": ev["entity"], "kind": ev["kind"], "payload": payload, "writer": writer,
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
                    " payload_ref, ingested_at, payload, writer) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (r["source"], r["entity"], r["kind"], r["actor"], r["actor_self"], r["ts"], r["dedup_key"],
                     r["summary"], r["url"], r["payload_ref"], now, r["payload"], r["writer"]))
                if cur.rowcount:
                    fresh.append(cur.lastrowid)
    finally:
        conn.close()
    return fresh, bad


def stream_version(stream, path=None, conn=None):
    own = conn is None
    conn = conn or connect(path)
    try:
        return int(conn.execute("SELECT COALESCE(MAX(stream_ver), 0) FROM events WHERE stream = ?", (stream,)).fetchone()[0])
    finally:
        if own:
            conn.close()


def append_stream(ev, expected, path=None, now=None):
    """系統紀錄的預期版本 append。ev 的 dedup_key 與 stream_ver（＝expected+1）由呼叫端在產生事件時決定。

    回 (seq, "written"｜"duplicate")；版本對不上丟 Conflict。順序：先查 dedup_key（重送＝上次其實成功了），
    再查版本（反過來的話，成功過的重送會被當成衝突）。"""
    stream = str(ev.get("stream") or "")
    if not STREAM_RE.match(stream):
        raise BusError(f"stream 格式不對：{stream!r}")
    if not isinstance(expected, int) or expected < 0:
        raise BusError("expected 要是 ≥0 的整數")
    row = validate(ev)
    conn = connect(path)
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            hit = conn.execute("SELECT seq FROM events WHERE dedup_key = ?", (row["dedup_key"],)).fetchone()
            if hit:
                conn.commit()
                return int(hit[0]), "duplicate"
            current = stream_version(stream, conn=conn)
            if current != expected:
                raise Conflict(stream, expected, current)
            cur = conn.execute(
                "INSERT INTO events (source, entity, kind, actor, actor_self, ts, dedup_key, summary, url, payload_ref,"
                " ingested_at, payload, stream, stream_ver, writer) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (row["source"], row["entity"], row["kind"], row["actor"], row["actor_self"], row["ts"], row["dedup_key"],
                 row["summary"], row["url"], row["payload_ref"], now or time.time(), row["payload"], stream,
                 expected + 1, row["writer"]))
            conn.commit()
            return int(cur.lastrowid), "written"
        except BaseException:
            conn.rollback()
            raise
    finally:
        conn.close()


def read_stream(stream, path=None):
    conn = connect(path)
    try:
        return _rows(conn.execute(f"SELECT {', '.join(FIELDS)} FROM events WHERE stream = ? ORDER BY stream_ver",
                                  (stream,)))
    finally:
        conn.close()


def _default_backup_dir():
    """orchestrator 設定的 paths.bus_backups；設定載不到時用同一個預設值（備份不能因為設定壞了就不做）。"""
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import config
        return config.path("paths.bus_backups")
    except (ImportError, RuntimeError, KeyError, ValueError):
        return os.path.expanduser("~/lab/backups")


def backup(dest_dir, path=None, keep=14, now=None, name="event-bus"):
    """線上備份（sqlite3 backup API，WAL 下安全）到 dest_dir/<name>-YYYYMMDD.sqlite3；同一天重跑覆蓋；
    同一個 name 留最近 keep 份（每個實例各自的 name，互不刪到對方的）。回 (備份檔路徑, 刪掉的舊檔)。"""
    if not re.match(r"^[a-z][a-z0-9-]{0,63}$", name):
        raise BusError(f"備份名稱不對：{name!r}")
    os.makedirs(dest_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%d", time.localtime(now or time.time()))
    target = os.path.join(dest_dir, f"{name}-{stamp}.sqlite3")
    tmp = target + ".tmp"
    src = connect(path)
    try:
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
            ok = dst.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            dst.close()
    finally:
        src.close()
    if ok != "ok":
        os.unlink(tmp)
        raise BusError(f"備份檔 integrity_check 失敗：{ok}")
    os.replace(tmp, target)
    olds = sorted(n for n in os.listdir(dest_dir) if re.match(rf"^{re.escape(name)}-\d{{8}}\.sqlite3$", n))
    removed = []
    for name in olds[:-keep] if keep > 0 else []:
        os.unlink(os.path.join(dest_dir, name))
        removed.append(name)
    return target, removed


def _rows(cur):
    return [dict(zip(FIELDS, row)) for row in cur.fetchall()]


def query(path=None, source=None, entity=None, after=0, limit=200, kinds=None, newest=False):
    """newest=True：符合條件的**最新** limit 筆（仍照 seq 由舊到新回傳）。只要最近幾筆某種事件時用它，
    不要用「最後 N 個 seq」當視窗——別種事件一多，要的那種就被擠出視窗（PLAN-P1 PR-4：replies_view）。"""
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
        cap = [max(1, min(int(limit), 5000))]
        if newest:
            return list(reversed(_rows(conn.execute(sql + " ORDER BY seq DESC LIMIT ?", args + cap))))
        return _rows(conn.execute(sql + " ORDER BY seq LIMIT ?", args + cap))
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
    st = sub.add_parser("stream")
    st.add_argument("stream")
    bk = sub.add_parser("backup")
    bk.add_argument("--dir", default=None, help="預設：orchestrator 設定的 paths.bus_backups")
    bk.add_argument("--keep", type=int, default=14)
    bk.add_argument("--name", default="event-bus", help="備份檔名前綴（每個實例一個，例 event-bus-work）")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "tail":
            rows = query(source=args.source, entity=args.entity, limit=100000)[-args.limit:]
        elif args.cmd == "read":
            rows = read(args.subscriber, limit=args.limit)
        elif args.cmd == "stream":
            rows = read_stream(args.stream)
        elif args.cmd == "backup":
            target, removed = backup(args.dir or _default_backup_dir(), keep=args.keep, name=args.name)
            print(target + (f"（清掉舊的 {len(removed)} 份）" if removed else ""))
            return 0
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
