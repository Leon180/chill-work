"""任務自動追蹤的「樹」：正規化 → Merkle 雜湊 → diff → 人看得懂的事件。

Leon 2026-09-11 的指示：**不要以 `date_updated` 當主要訊號**，改成「快照＋比對」——
自己存上一版、自己 diff，連不推進 `date_updated` 的操作（串內回覆增刪、留言改寫／刪除、
子任務新增）與內文被靜默改寫都抓得到。

## 樹的固定形狀（ClickUp 與 GitHub 共用）

    {"task":        {"title", "status", "assignees": [...], "description": [段落, ...]},
     "comments":    {<id>: {"author", "date", "text": [段落], "replies": {<id>: {"author", "date", "text"}}}},
     "subtasks":    {<id>: {"name", "status"}},            # ClickUp
     "attachments": {<id>: {"name", "size"}},              # ClickUp
     "reviews":     {<id>: {"author", "state", "date", "text"}},   # GitHub PR
     "ci":          {"sha", "verdict", "failed": [...]}}          # GitHub PR

**白名單不是黑名單**：樹只收上面這些欄位，其餘（檢視次數、`date_updated`、簽章網址、
`mergeable` 這種懶算欄位）根本進不來。白名單裡的文字欄位再過一次 `clean_text()`，
把內嵌的簽章網址查詢字串剝掉——那是「白名單欄位本身也會變」的唯一已知來源。
是否真的剔乾淨，靠「同一個沒動過的目標連抓兩次、根雜湊必須相同」的對照組驗（見 TRACKING.md）。

## Merkle

每個節點的雜湊由子節點的 (鍵, 雜湊) 組成。根沒變＝整個沒變，直接結束；
變了就只往雜湊不同的分支走，走到的每一個差異就是一筆變更。
"""
import difflib
import hashlib
import json
import re

TEXT_CAP = 20000          # 留言／回覆
DESC_CAP = 120000         # 描述：實測 86ep5b0dk 的 markdown 描述 34,528 字、純文字 19,577 字
# 簽章網址：S3／CloudFront／ClickUp 附件常見的查詢參數。只剝查詢字串，網址本體留著。
_SIGNED = re.compile(
    r"(https?://[^\s)\"'<>]+?)\?[^\s)\"'<>]*?(?:Expires|Signature|X-Amz-[A-Za-z]+|Key-Pair-Id|"
    r"Policy|token|sig|se|sp|sv)=[^\s)\"'<>]*", re.I)


def clean_text(text, cap=TEXT_CAP):
    t = ("" if text is None else str(text))[:cap]
    t = _SIGNED.sub(r"\1", t).replace("\r\n", "\n").replace("\r", "\n")
    return "\n".join(line.rstrip() for line in t.split("\n")).strip()


def paragraphs(text, cap=TEXT_CAP):
    t = clean_text(text, cap)
    return [p.strip() for p in re.split(r"\n\s*\n", t) if p.strip()] if t else []


def _h(data):
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def merkle(node):
    """回 {"h": 雜湊, "c": {鍵: 子樹}}（葉節點沒有 "c"）。"""
    if isinstance(node, dict):
        kids = {k: merkle(v) for k, v in node.items()}
        return {"h": _h([[k, kids[k]["h"]] for k in sorted(kids)]), "c": kids}
    return {"h": _h(node)}


def root_hash(tree):
    return merkle(tree)["h"]


def diff(old, new):
    """回變更清單 [(op, path, old, new)]，op ∈ added／removed／modified。只走雜湊不同的分支。"""
    out = []
    _walk(old, new, merkle(old), merkle(new), (), out)
    return out


def _walk(old, new, mo, mn, path, out):
    if mo["h"] == mn["h"]:
        return
    if isinstance(old, dict) and isinstance(new, dict):
        for k in sorted(set(old) | set(new), key=str):
            if k not in old:
                out.append(("added", path + (k,), None, new[k]))
            elif k not in new:
                out.append(("removed", path + (k,), old[k], None))
            else:
                _walk(old[k], new[k], mo["c"][k], mn["c"][k], path + (k,), out)
        return
    out.append(("modified", path, old, new))


# ── 變更 → 事件 ─────────────────────────────────────────
def _snip(text, n=200):
    t = "\n".join(text) if isinstance(text, list) else ("" if text is None else str(text))
    return t if len(t) <= n else t[:n] + "…"


def _para_changes(old, new):
    """描述的段落級 diff → ('第 3 段被改寫；新增第 5 段', 代表性的新段落)。"""
    sm = difflib.SequenceMatcher(a=old or [], b=new or [], autojunk=False)
    parts, sample = [], ""
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            continue
        rng = lambda a, b: f"第 {a + 1} 段" if b - a == 1 else f"第 {a + 1}–{b} 段"   # noqa: E731
        if op == "replace":
            parts.append(rng(j1, j2) + "被改寫")
        elif op == "insert":
            parts.append("新增" + rng(j1, j2))
        elif op == "delete":
            parts.append("刪除原" + rng(i1, i2))
        sample = sample or " ".join((new or [])[j1:j2])
    return "；".join(parts) or "空白或格式變動", sample


def _names(v):
    return v if isinstance(v, list) else []


REVIEW = {"APPROVED": "核准", "CHANGES_REQUESTED": "要求修改", "COMMENTED": "review 留言",
          "DISMISSED": "review 被撤銷"}


def events_from(changes, old_tree, new_tree):
    """把 diff 的結果翻成事件 [{kind, head, text, author, path}]。path 用來組去重鍵與連結。"""
    evs = []

    def ev(kind, head, text="", author="", path=()):
        evs.append({"kind": kind, "head": head, "text": _snip(text, 400), "author": str(author or "")[:60],
                    "path": "/".join(str(p) for p in path)})

    for op, path, old, new in changes:
        top = path[0] if path else ""
        if top == "task" and len(path) >= 2:
            field = path[1]
            if field == "description":
                what, sample = _para_changes(old, new) if op == "modified" else (
                    "描述被加上" if op == "added" else "描述被清空", _snip(new))
                ev("description", "描述被改寫", f"{what}\n{sample}".strip(), path=path)
            elif field == "assignees":
                was, now = set(_names(old)), set(_names(new))
                ev("assignees", "指派變更", "、".join([f"+{a}" for a in sorted(now - was)]
                                                  + [f"−{a}" for a in sorted(was - now)]) or "名單變動", path=path)
            elif field in ("status", "state"):
                ev("status", "狀態變更", f"{old or '（無）'} → {new or '（無）'}", path=path)
            elif field == "title":
                ev("title", "標題改了", f"{old} → {new}", path=path)
            else:
                ev("field", f"{field} 變更", f"{_snip(old, 80)} → {_snip(new, 80)}", path=path)
        elif top == "comments":
            _comment_events(ev, op, path, old, new, old_tree, new_tree)
        elif top == "subtasks" and len(path) >= 2:
            node = new if op != "removed" else old
            name = (node or {}).get("name") if len(path) == 2 else \
                ((new_tree.get("subtasks") or {}).get(path[1]) or {}).get("name")
            if op == "added" and len(path) == 2:
                ev("subtask", "子任務新增", name, path=path)
            elif op == "removed" and len(path) == 2:
                ev("subtask", "子任務被移除", name, path=path)
            else:
                ev("subtask", "子任務變更", f"{name}：{_snip(old, 60)} → {_snip(new, 60)}", path=path)
        elif top == "attachments" and len(path) >= 2:
            node = (new if op == "added" else old) or {}
            if len(path) == 2:
                ev("attachment", "附件新增" if op == "added" else "附件被移除" if op == "removed" else "附件變更",
                   node.get("name") if isinstance(node, dict) else "", path=path)
            else:
                ev("attachment", "附件變更", f"{_snip(old, 60)} → {_snip(new, 60)}", path=path)
        elif top == "reviews" and len(path) >= 2:
            node = (new if op != "removed" else old) or {}
            if len(path) == 2 and op == "added":
                ev("review", REVIEW.get(node.get("state"), node.get("state") or "review"), node.get("text"),
                   node.get("author"), path)
            elif len(path) == 2 and op == "removed":
                ev("review", "review 消失", node.get("text"), node.get("author"), path)
            else:
                full = (new_tree.get("reviews") or {}).get(path[1]) or {}
                ev("review", "review 被修改", full.get("text"), full.get("author"), path[:2])
        elif top == "ci":
            ci = new_tree.get("ci") or {}
            if ci.get("verdict") in ("failure", "success"):
                ev("ci", "CI 失敗" if ci["verdict"] == "failure" else "CI 通過",
                   ("失敗：" + "、".join(ci.get("failed") or [])) if ci["verdict"] == "failure"
                   else f"head {str(ci.get('sha') or '')[:7]} 的 check 全過", path=("ci",))
        else:
            ev("other", "有變更", "/".join(str(p) for p in path), path=path)
    return _dedupe_paths(evs)


def _comment_events(ev, op, path, old, new, old_tree, new_tree):
    cid = path[1] if len(path) > 1 else ""
    parent = (new_tree.get("comments") or {}).get(cid) or (old_tree.get("comments") or {}).get(cid) or {}
    if len(path) == 2:
        node = (new if op == "added" else old) or {}
        if op == "added":
            ev("comment", "新留言", node.get("text"), node.get("author"), path)
            for rid, r in sorted((node.get("replies") or {}).items()):
                ev("reply", "串內回覆", r.get("text"), r.get("author"), path + ("replies", rid))
        else:
            ev("comment_deleted", "留言被刪除", node.get("text"), node.get("author"), path)
        return
    if path[2] == "text":
        ev("comment_edited", "留言被改寫", new, parent.get("author"), path[:2])
    elif path[2] == "replies" and len(path) >= 4:
        rid = path[3]
        whose = f"（在 {parent.get('author') or '某人'} 的留言下）"
        if len(path) == 4 and op == "added":
            ev("reply", "串內回覆", f"{whose}\n{_snip((new or {}).get('text'))}", (new or {}).get("author"), path)
        elif len(path) == 4 and op == "removed":
            ev("reply_deleted", "串內回覆被刪除", f"{whose}\n{_snip((old or {}).get('text'))}",
               (old or {}).get("author"), path)
        else:
            r = ((parent.get("replies") or {}).get(rid)) or {}
            ev("reply_edited", "串內回覆被改寫", f"{whose}\n{_snip(r.get('text'))}", r.get("author"), path[:4])
    elif path[2] == "replies":            # replies 整個出現或消失（形狀轉換時）
        for rid, r in sorted(((new if op == "added" else old) or {}).items()):
            ev("reply" if op == "added" else "reply_deleted", "串內回覆" if op == "added" else "串內回覆被刪除",
               r.get("text"), r.get("author"), path + (rid,))
    else:
        ev("comment_edited", "留言有變更", "/".join(str(p) for p in path[2:]), parent.get("author"), path[:2])


def _dedupe_paths(evs):
    """同一個節點的多筆葉變更（例：留言的 text 與 date 都變）只留第一筆。"""
    seen, out = set(), []
    for e in evs:
        k = (e["kind"], e["path"])
        if k not in seen:
            seen.add(k)
            out.append(e)
    return out


# ── 正規化：ClickUp ─────────────────────────────────────
def _s(v, n=200):
    return ("" if v is None else str(v))[:n]


def _d(v):
    return v if isinstance(v, dict) else {}


def _l(v):
    return v if isinstance(v, list) else []


def _person(u):
    u = _d(u)
    return _s(u.get("username") or u.get("login") or u.get("email") or u.get("id"), 80)


def clickup_tree(task, comments, replies, prev_tree=None, window_complete=False):
    """ClickUp REST 回應 → 樹。

    replies: {comment_id: [reply, ...]}，只含**這一輪真的抓了**的串。
    沒抓的串、沒出現在這一頁的舊留言，都從 prev_tree 帶過來——淺抓時「沒看到」不等於「被刪了」。
    window_complete=True（深抓、已翻完所有頁）時，不在清單上的留言才真的算被刪除。
    """
    task = _d(task)
    prev = _d(prev_tree)
    prev_comments = _d(prev.get("comments"))
    out_comments = {}
    dates = [int(_s(_d(c).get("date"), 20)) for c in _l(comments) if _s(_d(c).get("date"), 20).isdigit()]
    oldest = min(dates) if dates else None
    for c in _l(comments):
        c = _d(c)
        cid = _s(c.get("id"), 40)
        if not cid:
            continue
        date = _s(c.get("date"), 20)
        if cid in replies:
            reps = {_s(_d(r).get("id"), 40): {"author": _person(_d(r).get("user")), "date": _s(_d(r).get("date"), 20),
                                              "text": paragraphs(_d(r).get("comment_text"))}
                    for r in _l(replies[cid]) if _s(_d(r).get("id"), 40)}
        else:
            reps = _d(_d(prev_comments.get(cid)).get("replies"))
            if int(c.get("reply_count") or 0) == 0:
                reps = {}
        out_comments[cid] = {"author": _person(c.get("user")), "date": date,
                             "text": paragraphs(c.get("comment_text")), "replies": reps}
    if not window_complete:
        for cid, node in prev_comments.items():
            if cid in out_comments:
                continue
            d = _s(_d(node).get("date"), 20)
            # 比這一頁最舊那則還舊的：不在視窗內，照舊保留；在視窗內卻不見了：真的被刪了。
            # 這一頁是空的（oldest is None）：看不出視窗，全部保留，等深抓再判
            if oldest is None or (d.isdigit() and int(d) < oldest):
                out_comments[cid] = node
    return {
        "task": {"title": _s(task.get("name"), 300), "status": _s(_d(task.get("status")).get("status"), 80),
                 "assignees": sorted(_person(a) for a in _l(task.get("assignees"))),
                 "description": paragraphs(task.get("text_content") or task.get("description"), DESC_CAP)},
        "comments": out_comments,
        "subtasks": {_s(_d(s).get("id"), 40): {"name": _s(_d(s).get("name"), 200),
                                              "status": _s(_d(_d(s).get("status")).get("status"), 80)}
                     for s in _l(task.get("subtasks")) if _s(_d(s).get("id"), 40)},
        "attachments": {_s(_d(a).get("id"), 60): {"name": _s(_d(a).get("title") or _d(a).get("name"), 200),
                                                 "size": _s(_d(a).get("size"), 20)}
                        for a in _l(task.get("attachments")) if _s(_d(a).get("id"), 60)},
    }


# ── 正規化：GitHub ──────────────────────────────────────
def github_tree(kind, main, comments, reviews, checks):
    main = _d(main)
    state = _s(main.get("state"), 20)
    if kind == "pr" and main.get("merged_at"):
        state = "merged"
    elif kind == "pr" and state == "open" and main.get("draft"):
        state = "draft"
    tree = {
        "task": {"title": _s(main.get("title"), 300), "status": state,
                 "assignees": sorted(_person(a) for a in _l(main.get("assignees"))),
                 "description": paragraphs(main.get("body"), DESC_CAP)},
        "comments": {str(c.get("id")): {"author": _person(c.get("user")), "date": _s(c.get("created_at"), 30),
                                        "text": paragraphs(c.get("body")), "replies": {}}
                     for c in map(_d, _l(comments)) if c.get("id") is not None},
    }
    if kind == "pr":
        tree["reviews"] = {str(r.get("id")): {"author": _person(r.get("user")), "state": _s(r.get("state"), 30),
                                              "date": _s(r.get("submitted_at"), 30), "text": paragraphs(r.get("body"))}
                           for r in map(_d, _l(reviews)) if r.get("id") is not None and r.get("state") != "PENDING"}
        sha = _s(_d(main.get("head")).get("sha"), 40)
        verdict, failed = ci_verdict(_d(checks).get("check_runs") if checks else None)
        tree["ci"] = {"sha": sha, "verdict": verdict, "failed": failed}
    return tree


def ci_verdict(runs):
    """check runs → (failure／success／pending／none, 失敗的名字)。任一失敗立刻算 failure。"""
    runs = [_d(r) for r in _l(runs)]
    if not runs:
        return "none", []
    bad = sorted(_s(r.get("name"), 80) for r in runs if r.get("status") == "completed"
                 and r.get("conclusion") in ("failure", "timed_out", "cancelled", "action_required"))
    if bad:
        return "failure", bad
    if all(r.get("status") == "completed" for r in runs):
        return "success", []
    return "pending", []


# ── 補列：新目標第一次建基準線時 ───────────────────────────
BACKFILL_CAP = 10


def _epoch(value):
    """留言時間 → epoch 秒。ClickUp 是毫秒字串，GitHub 是 ISO；認不得回 None（不列）。"""
    s = str(value or "").strip()
    if s.isdigit():
        v = float(s)
        return v / 1000 if v > 1e11 else v
    try:
        from datetime import datetime
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def backfill(tree, since, cap=BACKFILL_CAP):
    """新目標建基準線時，把「建立時間晚於 session 開始」的留言、串內回覆、review 列成事件。

    只列**有時間戳**的東西：狀態、描述、指派沒有歷史（ClickUp 沒有公開的 task history API），
    列不出「什麼時候變的」，就不列。超過 cap 則只列最新的 cap 則，另補一則「還有 N 則」。
    """
    if not since:
        return []
    found = []
    for cid, c in sorted((tree.get("comments") or {}).items()):
        ts = _epoch(c.get("date"))
        if ts and ts > since:
            found.append((ts, "comment", "新留言", c.get("text"), c.get("author"), f"comments/{cid}"))
        for rid, r in sorted((c.get("replies") or {}).items()):
            ts = _epoch(r.get("date"))
            if ts and ts > since:
                found.append((ts, "reply", "串內回覆",
                              f"（在 {c.get('author') or '某人'} 的留言下）\n{_snip(r.get('text'))}",
                              r.get("author"), f"comments/{cid}/replies/{rid}"))
    for rid, r in sorted((tree.get("reviews") or {}).items()):
        ts = _epoch(r.get("date"))
        if ts and ts > since:
            found.append((ts, "review", REVIEW.get(r.get("state"), r.get("state") or "review"), r.get("text"),
                          r.get("author"), f"reviews/{rid}"))
    found.sort(key=lambda x: x[0], reverse=True)
    evs = [{"kind": k, "head": h, "text": _snip(t, 400), "author": str(a or "")[:60], "path": p}
           for _, k, h, t, a, p in found[:cap]]
    if len(found) > cap:
        evs.append({"kind": "backfill_more", "head": "還有較早的留言沒列出", "author": "", "path": "backfill",
                    "text": f"session 開始後共 {len(found)} 則，這裡只補列最新 {cap} 則；其餘到單上看"})
    return evs
