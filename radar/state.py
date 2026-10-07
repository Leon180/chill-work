"""hash 狀態與增量比對。fail-closed：異常一律變成 SourceResult.error，不當成「沒變動」。

狀態檔 state/<source_id>.json：{"version":1, "last_ok":"…", "items":{item_id: sha256}}
只有 commit_states() 會寫檔；寫入用暫存檔 + os.replace。
"""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

from fetch import Item, normalize_space

STATE_VERSION = 1


class StateError(Exception):
    pass


def content_hash(item: Item) -> str:
    # html_links（diff 時尚未 hydrate）只追連結本身，文章改字不算變動；其餘追正規化後的內文。
    basis = item.url if not item.hydrated else normalize_space(item.text)
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class SourceResult:
    source: str
    status: str  # ok | error
    error: str = ""  # status=error 時的原因；status=ok 時是警告（例如重複 id 已去重）
    new: tuple = ()
    changed: tuple = ()
    baselined: int = 0  # 第一輪直接寫成基準、不進篩選的條數
    vanished: tuple = ()
    total: int = 0
    first_run: bool = False
    next_items: dict = field(default_factory=dict)  # 要寫回的完整 {id: hash}


def load_state(state_dir: Path, source_id: str) -> Optional[dict]:
    """沒有狀態檔回 None（第一輪）；檔案壞了丟 StateError（不重建）。"""
    path = state_dir / f"{source_id}.json"
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise StateError(f"狀態檔讀不了：{path}：{type(error).__name__}: {error}") from error
    if not isinstance(data, dict) or data.get("version") != STATE_VERSION or not isinstance(data.get("items"), dict):
        raise StateError(f"狀態檔格式不符：{path}（version={data.get('version') if isinstance(data, dict) else '?'}）")
    return data


def _within_first_run(item: Item, index: int, now: datetime, lookback_days: int, max_items: int) -> bool:
    if item.published:
        published = datetime.fromisoformat(item.published.replace("Z", "+00:00"))
        return now - published <= timedelta(days=lookback_days)
    return index < max_items


def _dedupe(items: list[Item]) -> tuple[list[Item], list[str]]:
    seen: set = set()
    kept, duplicates = [], []
    for item in items:
        if item.item_id in seen:
            duplicates.append(item.item_id)
        else:
            seen.add(item.item_id)
            kept.append(item)
    return kept, duplicates


def diff_source(source_id: str, items: list[Item], previous: Optional[dict], *, now: datetime,
                lookback_days: int, first_run_max: int, shrink_ratio: float) -> SourceResult:
    prev_items: dict = (previous or {}).get("items", {})
    last_count = int((previous or {}).get("last_count") or 0)
    if last_count and not items:
        return SourceResult(source_id, "error", f"解析出 0 條，上一輪有 {last_count} 條（頁面可能改版）")
    if last_count and len(items) < last_count * shrink_ratio:
        return SourceResult(source_id, "error",
                            f"解析條數 {len(items)} < 上一輪 {last_count} 的 {shrink_ratio:.0%}（疑似截斷）")
    items, duplicate_ids = _dedupe(items)
    current = {item.item_id: content_hash(item) for item in items}
    first_run = previous is None
    new, changed, baselined = [], [], 0
    for index, item in enumerate(items):
        old = prev_items.get(item.item_id)
        if old == current[item.item_id]:
            continue
        if first_run and not _within_first_run(item, index, now, lookback_days, first_run_max):
            baselined += 1
        elif old is None:
            new.append(item)
        else:
            changed.append(item)
    vanished = tuple(sorted(set(prev_items) - set(current)))
    error = f"重複 id 已去重（保留第一個）：{duplicate_ids[:5]}" if duplicate_ids else ""
    # 消失的條目保留在狀態裡（頁面截斷常見），避免下一輪又被當成新的。
    next_items = {**{k: v for k, v in prev_items.items() if k in vanished}, **current}
    return SourceResult(source_id, "ok", error, tuple(new), tuple(changed), baselined, vanished,
                        len(items), first_run, next_items)


def commit_states(state_dir: Path, results: list[SourceResult], now: datetime) -> list[str]:
    """只寫 status=ok 的來源。回傳寫了哪些檔。"""
    state_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for result in results:
        if result.status != "ok":
            continue
        payload = {"version": STATE_VERSION, "last_ok": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                   "last_count": result.total, "items": result.next_items}
        target = state_dir / f"{result.source}.json"
        handle, tmp = tempfile.mkstemp(dir=state_dir, prefix=f".{result.source}.", suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, ensure_ascii=False, sort_keys=True, indent=0)
            os.replace(tmp, target)
        except OSError:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
        written.append(str(target))
    return written


def utc_now() -> datetime:
    return datetime.now(timezone.utc)
