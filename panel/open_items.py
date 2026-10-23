"""未結案清單（PROPOSAL-panel-progress 方案 A-1，Leon 決策 4376f34a4115）：把面板已經拿得到、
但分散在四處的訊號，正規化成同一種列：

  {kind, ref, title, owner, next, since, age_s, severity, url, action}

owner ∈ you（卡在 Leon）／ci（CI 或部署，含基礎設施）／worker／external。
純函式：輸入是 panel 現有的資料（/api/state 的 cats＋groups.hidden、決策 listing、任務進度 snapshot、
dispatch-verify 結果），不打任何外部 API。排序：卡在你 → CI/部署 → worker → 外部；同組內停越久越前面。

刻意的缺口（A-1 不做，見提案 §3）：PR 的 review 狀態（需要新的 GitHub 呼叫）、「等外部回覆」
（tracking 只有變化事件，沒有「最後一則是誰」）。這兩類目前不會出現在清單裡，而不是被猜出來。
"""
import datetime
import re

OWNER_ORDER = {"you": 0, "ci": 1, "worker": 2, "external": 3}
SEVERITY_ORDER = {"red": 0, "orange": 1, "yellow": 2, "none": 3}

# 門檻（秒）。Leon 選預設：卡在你 >2h 橙、>24h 紅；CI／部署失敗立即紅；worker 沒動 >30m 黃、>2h 橙；外部 >3d 黃。
DEFAULT_THRESHOLDS = {
    "you": [(24 * 3600, "red"), (2 * 3600, "orange")],
    "worker": [(2 * 3600, "orange"), (30 * 60, "yellow")],
    "external": [(3 * 86400, "yellow")],
}

# CI 失敗 job 名稱分類（沿用 pr-unblock 的分法）。基礎設施 → rerun；規則（freshness）→ Leon rebase；其他 → 程式。
_INFRA = re.compile(r"disk|runner|no space|磁碟|timed? ?out|cancel", re.I)
_POLICY = re.compile(r"freshness|落後", re.I)


def _epoch(value):
    """ISO 字串或 epoch 數字 → epoch 秒；讀不懂回 None。"""
    if value in (None, ""):
        return None
    if isinstance(value, (int, float)):
        return float(value) / (1000.0 if value > 1e11 else 1.0)
    try:
        stamp = datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.astimezone()
    return stamp.timestamp()


def severity(owner, age_s, thresholds=None, failed=False):
    if failed:
        return "red"
    if age_s is None:
        return "none"
    for limit, level in (thresholds or DEFAULT_THRESHOLDS).get(owner, []):
        if age_s >= limit:
            return level
    return "none"


def classify_ci(failed_jobs):
    """回 (owner, next)。failed_jobs 是失敗 job 名稱清單。"""
    names = " ".join(str(j) for j in failed_jobs or [])
    if _INFRA.search(names):
        return "ci", "基礎設施失敗（runner／磁碟／逾時）→ rerun"
    if _POLICY.search(names):
        return "you", "落後太多（freshness）→ 合併前 rebase"
    return "worker", f"程式失敗（{names[:60] or '未知 job'}）→ 修"


def _item(kind, ref, title, owner, nxt, since, now, url="", action=None, failed=False, thresholds=None):
    age = None if since is None else max(0.0, now - since)
    return {"kind": kind, "ref": ref, "title": title, "owner": owner, "next": nxt,
            "since": since, "age_s": age, "severity": severity(owner, age, thresholds, failed),
            "url": url, "action": action or {}}


def from_decisions(decisions, now, thresholds=None):
    out = []
    for d in decisions or []:
        if d.get("status") != "open":
            continue
        item = _item("decision", d.get("id", ""), d.get("title", ""), "you",
                     "看報告、回覆決策" if d.get("mail") else "回覆決策",
                     _epoch(d.get("created_at")), now, action={"kind": "decision", "id": d.get("id", "")},
                     thresholds=thresholds)
        out.append({**item, "has_report": bool(d.get("mail"))})
    return out


def _cat_since(cat, now):
    inbox = cat.get("inbox") or {}
    if inbox.get("oldest_at"):
        return _epoch(inbox["oldest_at"])
    idle = (cat.get("alive") or {}).get("transcript_idle_s")
    if isinstance(idle, (int, float)):
        return now - idle
    if isinstance(cat.get("stale_h"), (int, float)):
        return now - cat["stale_h"] * 3600
    return None


def _delivered_next(cat, verify):
    status = (verify or {}).get("status")
    if status == "fail":
        return "you", "驗收：auto-verify 宣稱不符", True
    if status == "awaiting_ci":
        return "ci", "等 CI 結果才能驗收", False
    if status in ("no_claims", "unverifiable"):
        return "you", f"驗收（auto-verify：{status}，要人看）", False
    nxt = (cat.get("next_action") or {}).get("summary") if isinstance(cat.get("next_action"), dict) else ""
    return "you", nxt or "驗收交件", False


def from_cats(cats, hidden, verify, now, thresholds=None):
    """worker：waiting／blocked／delivered／stopped 都算未結案；working 只在沒動時列出（交給 severity 判斷）。"""
    out = []
    for cat in cats or []:
        group, cid = cat.get("group"), cat.get("id", "")
        title, since = cat.get("name") or cid, _cat_since(cat, now)
        act = {"kind": "session", "id": cid}
        if group == "waiting":
            out.append(_item("session", cid, title, "you", "回覆 worker 的提問", since, now, action=act, thresholds=thresholds))
        elif group == "blocked":
            tool = (cat.get("pending_tool") or {}).get("name") if isinstance(cat.get("pending_tool"), dict) else ""
            out.append(_item("session", cid, title, "you", f"核可權限{f'（{tool}）' if tool else ''}", since, now,
                             action=act, thresholds=thresholds))
        elif group == "delivered":
            owner, nxt, failed = _delivered_next(cat, (verify or {}).get(cid[:8]))
            out.append(_item("session", cid, title, owner, nxt, since, now, action=act, failed=failed, thresholds=thresholds))
        elif group == "stopped":
            out.append(_item("session", cid, title, "you", "停住了：叫醒或結案", since, now, action=act, thresholds=thresholds))
        elif group == "working" and since is not None:
            out.append(_item("session", cid, title, "worker", "工作中（看 transcript 尾段）", since, now,
                             action=act, thresholds=thresholds))
    backlog = _hidden_backlog(hidden, now, thresholds)
    return out + ([backlog] if backlog else [])


def from_unattributed(rows, now, thresholds=None):
    """歸不到實例的 session 合成**一列**（同 hidden backlog 的做法）：不混進主清單，也不藏起來。"""
    rows = [r for r in rows or [] if r.get("id")]
    if not rows:
        return []
    names = "、".join(str(r.get("name") or r["id"])[:24] for r in rows[:3]) + ("…" if len(rows) > 3 else "")
    return [_item("unattributed", f"unattributed×{len(rows)}", f"{len(rows)} 支 session 歸不到實例（{names}）", "you",
                  "確認屬於哪個實例：python3 ~/.claude/skills/dispatch/untagged_report.py", None, now,
                  action={"kind": "unattributed"}, thresholds=thresholds)]


def _hidden_backlog(hidden, now, thresholds):
    """交件超過 48h（主畫面隱藏的）合成**一列**，不是一支一列。

    2026-10-14 對 live 資料實跑：32 支、最舊 690h，逐列列出時佔滿清單頂端、把當天的卡點全壓下去。
    它們多半是該結案沒結，下一步是結案盤點，不是逐支驗收。"""
    rows = [r for r in hidden or [] if isinstance(r.get("stale_h"), (int, float))]
    if not rows and not hidden:
        return None
    oldest = max((r["stale_h"] for r in rows), default=None)
    since = None if oldest is None else now - oldest * 3600
    return _item("backlog", f"hidden-delivered×{len(hidden)}", f"{len(hidden)} 支交件超過 48h 未結案", "you",
                 "跑結案盤點，該結的結掉", since, now, action={"kind": "close-sweep"}, thresholds=thresholds)


def _pr_item(pr, number, now, thresholds):
    """CI verdict 的字彙來自 tracking_tree.ci_verdict：failure／success／pending／none（另有 unknown）。
    2026-10-14 第一版寫成 "fail"，live 資料一筆都沒對到——fixture 要用真實字彙。"""
    title, since, url = f"#{number} {pr.get('title', '')}", _epoch(pr.get("updated_at")), pr.get("url", "")
    ci, act = pr.get("ci") or {}, {"kind": "link", "url": pr.get("url", "")}
    verdict = ci.get("verdict")
    if verdict == "failure":
        owner, nxt = classify_ci(ci.get("failed"))
        return _item("pr", f"#{number}", title, owner, nxt, since, now, url=url, action=act, failed=True, thresholds=thresholds)
    if verdict == "pending":
        return _item("pr", f"#{number}", title, "ci", "CI 跑中", since, now, url=url, action=act, thresholds=thresholds)
    nxt = "review 後取消 draft" if pr.get("draft") else "review／合併（review 狀態未接，可能在等別人）"
    return _item("pr", f"#{number}", title, "you", nxt, since, now, url=url, action=act, thresholds=thresholds)


def from_progress(snapshot, now, thresholds=None):
    """開著的 PR（CI 紅、draft）＋各環境最近一次部署失敗。"""
    out, seen = [], set()
    for ticket in (snapshot or {}).get("tickets") or []:
        for pr in ticket.get("prs") or []:
            number = pr.get("number")
            if pr.get("state") != "open" or pr.get("merged") or number in seen:
                continue
            seen.add(number)
            out.append(_pr_item(pr, number, now, thresholds))
    for env, fail in ((snapshot or {}).get("env") or {}).get("deploy_failed", {}).items():
        out.append(_item("deploy", f"{env}:run {fail.get('run', '')}", f"部署 {env} 失敗", "ci",
                         f"修好後重跑 cd.yml（{env}）", _epoch(fail.get("at")), now,
                         url=fail.get("url", ""), action={"kind": "link", "url": fail.get("url", "")}, failed=True,
                         thresholds=thresholds))
    return out


def sort_items(items):
    return sorted(items, key=lambda i: (OWNER_ORDER.get(i["owner"], 9), SEVERITY_ORDER.get(i["severity"], 9),
                                        i["since"] if i["since"] is not None else float("inf")))


def from_replies(replies, now, thresholds=None):
    """別人在追蹤中的 ClickUp 單上留言、你還沒回（tracking_bus.pending_replies）→ 卡在你。"""
    out = []
    for r in replies or []:
        ticket = r["entity"].split("/", 1)[-1]
        more = f"（共 {r['count']} 則）" if r.get("count", 1) > 1 else ""
        out.append(_item("reply", f"CU-{ticket}", r.get("summary") or "新留言", "you",
                         f"回覆 {r.get('actor') or '對方'}{more}", r.get("ts"), now, url=r.get("url", ""),
                         action={"kind": "reply", "url": r.get("url", ""), "entity": r["entity"], "seq": r["seq"]},
                         thresholds=thresholds))
    return out


_NAME_RE = re.compile(r"^\d+\.\d+\.\d+\+[0-9a-f]{12}$")


def from_releases(rel, now, thresholds=None):
    """有比本實例面板新、沒被標 bad 的 release → 一列「新版可用」（DESIGN-release-deploy §7）。
    控制平面的版本只提示、要 Leon 按兩次；純 UI 的也一樣要按（auto_ui 預設關）。"""
    rel = rel or {}
    mine = rel.get("version") or {}
    links = rel.get("links") or {}
    target = mine.get("instance") if f"current-{mine.get('instance')}" in links else "work"
    linked = links.get(f"current-{target}", "")
    newer = [r for r in rel.get("releases") or [] if r.get("newer") and not r.get("bad")
             and _NAME_RE.match(str(r.get("name") or "")) and r.get("name") != linked and r.get("name") != mine.get("release")]
    if not newer:
        return []
    top = newer[-1]
    what = "只動面板畫面（UI）" if top.get("kind") == "ui" else "動到控制平面（dispatch／orchestrator／hooks）"
    return [_item("release", top["name"], f"新版 {top.get('version') or top['name']} 可用：{what}", "you",
                  f"看變更（{top.get('changed', 0)} 檔），確認後切換 {target}", _epoch(top.get("built_at")), now,
                  action={"kind": "release", "name": top["name"], "target": target}, thresholds=thresholds)]


def build(now, state=None, decisions=None, progress=None, verify=None, thresholds=None, replies=None, releases=None):
    """/api/open-items 的本體。回 {at, counts{owner: n}, items[...]}。"""
    state = state or {}
    items = (from_decisions(decisions, now, thresholds)
             + from_releases(releases, now, thresholds)
             + from_replies(replies, now, thresholds)
             + from_cats(state.get("cats"), (state.get("groups") or {}).get("hidden"), verify, now, thresholds)
             + from_progress(progress, now, thresholds)
             + from_unattributed((state.get("groups") or {}).get("unattributed"), now, thresholds))
    items = sort_items(items)
    counts = {owner: sum(1 for i in items if i["owner"] == owner) for owner in OWNER_ORDER}
    # 報告不單獨成列：報告是交付物不是回覆請求，只有「掛在未回覆決策上」（attached＋open）才算 Leon 待辦。
    counts["reports_pending"] = sum(1 for i in items if i.get("has_report"))
    return {"at": now, "counts": counts, "items": items,
            "gaps": ["PR review 狀態未接（需要新的 GitHub 呼叫）", "等外部回覆未接（tracking 只有變化事件）"]}
