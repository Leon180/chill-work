"""GitHub 通知來源：從 Leon 的 GitHub 通知找出「該追的 PR／issue」。

起因（2026-09-15）：portal-api issue #140 一位同事回了「VCC 可以繼續」，面板沒提示——
那一串沒有綁定任何 session，而面板只追有綁定的。

這支只負責**發現目標**；抓內容、比對、產生動態沿用既有的樹與事件（tracking_poll.py）。
官方文件原文與取捨見 TRACKING.md「GitHub 通知來源」。

**只讀**：只打 `GET notifications`（`gh api -i`，不帶 `-X`／`-f`／`-F`）。
面板的已讀是面板自己的；GitHub 上的通知狀態維持原樣——不呼叫 `PATCH /notifications`、
`PATCH /notifications/threads/<id>`、`PUT …/subscription` 這類會改狀態的端點。
"""
import calendar
import re
import time

LIST_PATH = "notifications?all=true&per_page=50"   # 網址固定，If-Modified-Since 才是文件講的語意
PAGE_SIZE = 50                  # 文件：per_page 上限 50
PAGE_CAP = 5                    # 一次最多翻 5 頁（250 串）
MIN_POLL_S = 60                 # 沒給 X-Poll-Interval 時的保底（實測標頭值就是 60）
FIRST_LOOKBACK_S = 3 * 86400    # 第一次輪詢只看最近 3 天
BACKFILL_S = 3600               # 新發現的目標：補列通知時間往前 1 小時內建立的留言／review
ACTIVE_CAP = 100                # 通知帶進來、還沒停追的目標最多幾個

# reason → 面板上的中文。只收這幾種（取捨見 TRACKING.md）
REASONS = {
    "mention": "被提及", "team_mention": "團隊被提及", "review_requested": "被要求 review",
    "assign": "被指派", "author": "你開的", "comment": "你留過言", "state_change": "你改過狀態",
    "manual": "你手動訂閱",
}
# 首次發現時另出一則「通知」動態的 reason：這幾種是「有人要你做事」，即使沒有新留言也要看得到
ASK = frozenset({"mention", "team_mention", "review_requested", "assign"})
CLOSED = frozenset({"closed", "merged"})

SUBJECT_RE = re.compile(r"^https://api\.github\.com/repos/([A-Za-z0-9](?:[A-Za-z0-9-]{0,38}))/"
                        r"((?!\.\.?$)[A-Za-z0-9._-]{1,100})/(pulls|issues)/([1-9][0-9]{0,6})$")


def _d(v):
    return v if isinstance(v, dict) else {}


def _s(v, n):
    return ("" if v is None else str(v))[:n]


def iso_epoch(value):
    """`2026-09-15T04:15:48Z` → epoch 秒。格式不對回 None（不猜）。"""
    try:
        return float(calendar.timegm(time.strptime(str(value or ""), "%Y-%m-%dT%H:%M:%SZ")))
    except ValueError:
        return None


def parse_thread(item, orgs):
    """一則通知 → (tid, spec) 或 (None, 略過原因)。外部資料逐欄驗。"""
    item = _d(item)
    full = _s(_d(item.get("repository")).get("full_name"), 170)
    owner = full.split("/", 1)[0] if "/" in full else ""
    if owner.lower() not in {o.lower() for o in orgs}:
        return None, "org"
    reason = _s(item.get("reason"), 40)
    if reason not in REASONS:
        return None, "reason"
    subject = _d(item.get("subject"))
    kind = {"PullRequest": "pr", "Issue": "issue"}.get(subject.get("type"))
    if not kind:
        return None, "type"
    m = SUBJECT_RE.match(_s(subject.get("url"), 300))
    if not m or f"{m.group(1)}/{m.group(2)}" != full or (m.group(3) == "pulls") != (kind == "pr"):
        return None, "url"
    updated = iso_epoch(item.get("updated_at"))
    if updated is None:
        return None, "updated_at"
    number = int(m.group(4))
    return f"gh:{full}#{number}", {"repo": full, "kind": kind, "number": number, "reason": reason,
                                   "title": _s(subject.get("title"), 300), "updated_at": updated}


def _fetch(gh, state, first, base):
    """回 (status, items, headers, pages)。第一頁帶 If-Modified-Since；後面的頁不帶（沒有對應的 Last-Modified）。"""
    status, data, _, headers = gh.get(LIST_PATH, modified_since=None if first else state.get("last_modified"))
    if status == 304:
        return 304, [], headers, 1
    items = list(data) if isinstance(data, list) else []
    page, pages = items, 1
    # 列表不是嚴格依 updated_at 遞減（實測），所以「整頁都比水位舊」才停，不是看到第一則舊的就停
    while len(page) >= PAGE_SIZE and pages < PAGE_CAP and \
            any((iso_epoch(_d(i).get("updated_at")) or 0) >= base for i in page):
        pages += 1
        _, data, _, _ = gh.get(f"{LIST_PATH}&page={pages}")
        page = list(data) if isinstance(data, list) else []
        items += page
    return 200, items, headers, pages


def _merge(threads, tid, spec, first, now, report, live):
    old = threads.get(tid)
    if old is None:
        if live >= ACTIVE_CAP:
            report["over_cap"] += 1
            return live
        threads[tid] = {**spec, "reasons": [spec["reason"]], "first_at": now, "status": "active",
                        "stopped_at": None,
                        # 第一次輪詢（剛開啟）不補列、不出通知動態：那時看到的都是舊的，比照「第一次開啟不補列」
                        "backfill_since": None if first else spec["updated_at"] - BACKFILL_S,
                        "announce": (not first) and spec["reason"] in ASK}
        report["added"].append(tid)
        return live + 1
    reasons = old.get("reasons") or []
    merged = {**old, "reason": spec["reason"], "title": spec["title"],
              "updated_at": max(float(old.get("updated_at") or 0), spec["updated_at"]),
              "reasons": reasons + [spec["reason"]] if spec["reason"] not in reasons else list(reasons)}
    if old.get("status") == "stopped" and spec["updated_at"] > float(old.get("stopped_at") or 0):
        merged = {**merged, "status": "active", "stopped_at": None}     # 停追之後又有新動靜（例：重新打開）
        report["reactivated"].append(tid)
    threads[tid] = merged
    return live


def poll(gh, state, orgs, now):
    """回 (新 state, report)。不改傳進來的 state。

    state = {"threads": {tid: {...}}, "watermark", "last_modified", "poll_after", "poll_interval_s", "last_ok_at"}
    """
    state = dict(state or {})
    threads = {k: dict(v) for k, v in _d(state.get("threads")).items() if isinstance(v, dict)}
    first = not state.get("watermark")
    report = {"polled": False, "not_modified": False, "first": first, "pages": 0, "added": [],
              "reactivated": [], "skipped": {}, "over_cap": 0}
    if now < float(state.get("poll_after") or 0):          # 照 X-Poll-Interval：還沒到就不打
        return {**state, "threads": threads}, report
    base = float(state.get("watermark") or (now - FIRST_LOOKBACK_S))
    status, items, headers, pages = _fetch(gh, state, first, base)
    interval = max(MIN_POLL_S, _int(headers.get("x-poll-interval")))
    report.update(polled=True, pages=pages, not_modified=status == 304)
    new_state = {**state, "poll_after": now + interval, "poll_interval_s": interval, "last_ok_at": now}
    if status == 304:
        return {**new_state, "threads": threads}, report
    newest, live = base, sum(1 for t in threads.values() if t.get("status") != "stopped")
    for item in items:
        updated = iso_epoch(_d(item).get("updated_at")) or 0
        newest = max(newest, updated)
        tid, spec = parse_thread(item, orgs) if updated >= base else (None, "old")
        if tid is None:
            report["skipped"][spec] = report["skipped"].get(spec, 0) + 1
            continue
        live = _merge(threads, tid, spec, first, now, report, live)
    return {**new_state, "threads": threads, "watermark": newest,
            "last_modified": headers.get("last-modified") or state.get("last_modified")}, report


def _int(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def lifecycle(thread, target_status, now):
    """只由通知帶進來的目標：關閉後再追一輪收尾，然後停追。回新的 thread（不改傳進來的）。

    active --看到 closed/merged--> closing --下一輪再抓一次--> stopped
    closing 那一輪若又變回 open（重新打開）→ 回到 active。
    """
    status = thread.get("status")
    if status == "stopped":
        return thread
    if target_status in CLOSED:
        return {**thread, "status": "closing"} if status == "active" else \
            {**thread, "status": "stopped", "stopped_at": now}
    return {**thread, "status": "active"} if status == "closing" else thread
