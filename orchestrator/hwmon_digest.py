"""hwmon 同類警示批次摘要（純函式）。

為什麼：去抖動（`debounce_s`，同類別 30 分鐘一次）擋不住隔幾十分鐘就重來的事件。
2026-10-14 01:25→10:31 一晚送了 12 則 sleep_wake、每則 interrupted 都是 0（live events.jsonl 實查），
pressure 則每 30 分鐘一則——全部逐則灌進 orchestrator 的 context。

規則（`digest` 設定區，沒有或 `enabled: false` → 維持逐則送）：
- 某類別 `quiet_s` 內沒出現過 → **立即送**（讓 orchestrator 知道開始了），開一個「事件段」。
- 段內再出現 → 不送，記進 pending（次數、首末時間、最近幾則說明）。
- pending 在下列任一成立時**合成一則摘要**送出：最早一筆距今 ≥ `flush_s`；或該類別已 `quiet_s` 沒再出現。
- `urgent` 類別（呼叫端判定，例如 sleep_wake 且有 worker 仍停在錯誤）一律立即送，不進摘要。
state 形狀：`{類別: {"last_seen": epoch, "pending": null | {"count", "first", "last", "first_at", "last_at", "notes"}}}`。
"""

NOTE_KEEP = 5


def settings(cfg):
    digest = cfg.get("digest") or {}
    if not digest.get("enabled"):
        return None
    return {"quiet_s": float(digest.get("quiet_s", 21600)), "flush_s": float(digest.get("flush_s", 21600))}


def _pend(pending, now, at, note):
    if not pending:
        return {"count": 1, "first": now, "last": now, "first_at": at, "last_at": at, "notes": [note]}
    return {**pending, "count": pending["count"] + 1, "last": now, "last_at": at,
            "notes": (pending["notes"] + [note])[-NOTE_KEEP:]}


def split(due, breach, now, at, digest, opts, urgent=()):
    """回 (立即送的類別, 新 digest state)。opts=None（停用）→ 全部立即送、state 不變。"""
    if opts is None:
        return list(due), digest
    send, out = [], dict(digest)
    for cat in due:
        prev = out.get(cat) or {}
        fresh = not prev or now - float(prev.get("last_seen") or 0) >= opts["quiet_s"]
        if cat in urgent or fresh:
            send.append(cat)
            out[cat] = {"last_seen": now, "pending": prev.get("pending")}
        else:
            out[cat] = {"last_seen": now, "pending": _pend(prev.get("pending"), now, at, str(breach.get(cat, "")))}
    return send, out


def flush(digest, now, opts):
    """回 ({類別: pending}, 新 digest state)：到期的 pending 取出、清空。"""
    if opts is None:
        return {}, digest
    ready, out = {}, dict(digest)
    for cat, entry in digest.items():
        pending = (entry or {}).get("pending")
        if not pending:
            continue
        aged = now - float(pending["first"]) >= opts["flush_s"]
        quiet = now - float(entry.get("last_seen") or 0) >= opts["quiet_s"]
        if aged or quiet:
            ready[cat] = pending
            out[cat] = {**entry, "pending": None}
    return ready, out


def render(ready, summary_line, config_hint):
    """摘要訊息本文（Markdown）。"""
    title = "、".join(f"{cat} ×{p['count']}" for cat, p in sorted(ready.items()))
    lines = [f"# hwmon 摘要：{title}", "",
             "同類警示在事件段內不逐則送，這裡合成一則（第一則已即時送過）。", ""]
    for cat, pending in sorted(ready.items()):
        lines.append(f"## {cat}：{pending['count']} 次，{pending['first_at']} → {pending['last_at']}")
        lines += [f"- {note}" for note in pending["notes"]]
        if pending["count"] > len(pending["notes"]):
            lines.append(f"- （只列最近 {len(pending['notes'])} 則）")
        lines.append("")
    lines += ["目前：" + summary_line, "", config_hint]
    return "\n".join(lines) + "\n"
