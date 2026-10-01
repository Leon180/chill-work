"""動態 ↔ 任務關聯（Leon 2026-09-15 追加：「動態有包含 github 了，但是動態上沒有連結到任務」）。

每則動態掛上 `task: {id, name?, url}`（有多張時另帶 `task_ids`），並把「綁定這張單的 session」補進 `cats`。

- ClickUp 的動態（鍵 `cu:<id>:…`）：單號就是鍵裡那個。
- GitHub 的動態（鍵 `gh:<owner>/<repo>#<n>:…`，**不限 repo**）：看事件的 `title`（PR／issue 標題）與 PR 的 head 分支。
  - `CU-<id>`：一律認。
  - 裸 `<id>`：**只認已知的單號**（綁定、任務進度清單裡的）——任意 9 碼英數字不當單號，不猜。
  - 前後不能緊鄰英數字（同 progress_stages.ticket_pattern），`86eytyhj80` 不會配到 `86eytyhj8`。
- 都沒有 → 不掛（不猜）。

**只改關聯欄位**：`task`／`task_ids`／`cats`。不動 key、read、read_at、at，不新增也不刪事件——舊事件下一輪補掛不會重發、不會改已讀。
"""
import re

import progress_stages as stg

_CU = re.compile(r"(?<![0-9A-Za-z])CU-([0-9A-Za-z]{6,12})(?![0-9A-Za-z])", re.I)
_CU_KEY = re.compile(r"^cu:([0-9a-z]{6,12}):")
_GH_KEY = re.compile(r"^(gh:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#[0-9]{1,7})(?::|$)")


def ticket_ids(text, patterns):
    """依出現位置排序的單號。patterns：{已知單號: 編譯好的比對式}。"""
    text = str(text or "")
    found = {}
    for m in _CU.finditer(text):
        tid = m.group(1).lower()
        if stg.TICKET_RE.match(tid):
            found.setdefault(tid, m.start())
    for tid, pat in patterns.items():
        m = pat.search(text)
        if m:
            found.setdefault(tid, m.start())
    return [tid for tid, _ in sorted(found.items(), key=lambda kv: (kv[1], kv[0]))]


def ids_for(event, patterns, heads):
    key = str(event.get("key") or "")
    m = _CU_KEY.match(key)
    if m:
        return [m.group(1)]
    m = _GH_KEY.match(key)
    if not m:
        return []
    head = heads.get(m.group(1).lower(), "")
    return ticket_ids(f"{event.get('title') or ''} {head}", patterns)


def apply(events, ctx):
    """ctx：{"known": 單號集合, "names": {單號: 名稱}, "cats": {單號: [cat]}, "heads": {gh 目標 id 小寫: head 分支}}。
    回 (新的事件清單, 改了幾則)。沒變的事件原物件照放。"""
    known = sorted({t for t in ctx.get("known") or () if stg.TICKET_RE.match(str(t))})
    patterns = {t: stg.ticket_pattern(t) for t in known}
    names, cats_of, heads = ctx.get("names") or {}, ctx.get("cats") or {}, ctx.get("heads") or {}
    out, changed = [], 0
    for e in events:
        ids = ids_for(e, patterns, heads)
        if not ids:
            out.append(e)
            continue
        task = {"id": ids[0], "url": f"https://app.clickup.com/t/{ids[0]}"}
        if names.get(ids[0]):
            task["name"] = str(names[ids[0]])[:200]
        cats = list(e.get("cats") or [])
        for tid in ids:
            cats += [c for c in cats_of.get(tid) or [] if c not in cats]
        new = {**e, "task": task, "cats": cats, **({"task_ids": ids} if len(ids) > 1 else {})}
        if len(ids) == 1:
            new.pop("task_ids", None)
        changed += new != e
        out.append(new if new != e else e)
    return out, changed
