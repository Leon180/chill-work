"""從我們自己的檔案讀痛點清單。每輪重讀，不寫死。

每個 loader 回傳 (痛點列表, 錯誤列表)。讀不到就記錯誤——不默默回空清單，
否則「沒有痛點」和「痛點檔不見了」在報告裡長得一樣。
"""
from __future__ import annotations

import glob
import json
import os
import re
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path


@dataclass(frozen=True)
class PainPoint:
    pain_id: str
    origin: str  # 來自哪個檔
    text: str
    weight: float


def _expand(path: str) -> str:
    return os.path.expanduser(path)


_NOTE = re.compile(r"^(?P<topic>[\w\-]+)（全期 (?P<a>\d+)／(?P<b>\d+)，修好可翻 (?P<flip>\d+)；最近 (?P<recent>\d+)")


def load_eval_cycles(globs: list[str]) -> tuple[list[PainPoint], list[str]]:
    paths = sorted(p for pattern in globs for p in glob.glob(_expand(pattern)))
    if not paths:
        return [], [f"eval cycles：找不到任何檔（{globs}）"]
    latest = max(paths, key=lambda p: Path(p).name)
    try:
        data = json.loads(Path(latest).read_text(encoding="utf-8"))
        proposal = data["proposal"]
    except (OSError, json.JSONDecodeError, KeyError, TypeError) as error:
        return [], [f"eval cycles：{latest} 讀不了：{type(error).__name__}: {error}"]
    points = []
    if proposal.get("topic"):
        points.append(PainPoint(
            f"eval:{proposal['topic']}", latest,
            f"false_done 分類 {proposal['topic']}：受影響 {proposal.get('affected')}／{proposal.get('denominator')}，"
            f"{proposal.get('metric')} {proposal.get('now')} → 修好後 {proposal.get('if_fixed')}（本輪已提案）",
            float(proposal.get("affected") or 1)))
    for note in proposal.get("notes", []):
        match = _NOTE.match(note)
        if match:
            points.append(PainPoint(f"eval:{match['topic']}", latest, note, float(match["flip"]) + 0.5 * float(match["recent"])))
    return points, []


_RETRACTION = re.compile(r"^## (R(?P<num>\d+))\. (?P<title>.+)$")


def load_retractions(path: str, recent: int) -> tuple[list[PainPoint], list[str]]:
    try:
        lines = Path(_expand(path)).read_text(encoding="utf-8").splitlines()
    except OSError as error:
        return [], [f"RETRACTIONS：{path} 讀不了：{error}"]
    entries = [(int(m["num"]), m.group(1), m["title"]) for m in map(_RETRACTION.match, lines) if m]
    if not entries:
        return [], [f"RETRACTIONS：{path} 沒有任何 `## R<n>.` 標題（格式變了？）"]
    entries.sort(reverse=True)
    points = [PainPoint(f"retraction:{rid}", path, f"{rid}. {title}", 1.0) for _, rid, title in entries[:recent]]
    mechanism = _section(lines, re.compile(r"^## .*共同機制"))
    if mechanism:
        points.append(PainPoint("retraction:mechanism", path, mechanism[:1500], 2.0))
    return points, []


def _section(lines: list[str], start: re.Pattern) -> str:
    out, inside = [], False
    for line in lines:
        if start.match(line):
            inside = True
        elif inside and line.startswith("## "):
            break
        if inside:
            out.append(line)
    return "\n".join(out).strip()


_FAIL_ITEM = re.compile(r"#\d+ (?P<kind>[a-z_]+) [^（]*（(?P<reason>[^）]+)）")


def _normalize_reason(reason: str) -> str:
    reason = re.sub(r"/\S+", "<path>", reason)
    reason = re.sub(r"\d+", "N", reason)
    return reason.strip()[:80]


def load_verify_log(path: str, window_days: int, now: datetime,
                    statuses: tuple = ("fail", "blocked")) -> tuple[list[PainPoint], list[str]]:
    try:
        raw_lines = Path(_expand(path)).read_text(encoding="utf-8").splitlines()
    except OSError as error:
        return [], [f"verify log：{path} 讀不了：{error}"]
    # log 的 at 是本地時間、不帶時區
    cutoff = (now.astimezone() - timedelta(days=window_days)).replace(tzinfo=None)
    counter: Counter = Counter()
    bad_lines = 0
    for line in raw_lines:
        try:
            record = json.loads(line)
            at = datetime.fromisoformat(record["at"]).replace(tzinfo=None)
        except (json.JSONDecodeError, KeyError, ValueError, TypeError):
            bad_lines += 1
            continue
        if record.get("status") not in statuses or at < cutoff:
            continue
        found = _FAIL_ITEM.findall(record.get("detail", ""))
        for kind, reason in found or [("unparsed", record.get("detail", "")[:60])]:
            counter[(kind, _normalize_reason(reason))] += 1
    errors = [f"verify log：{bad_lines} 行無法解析（略過）"] if bad_lines else []
    points = [PainPoint(f"verify:{kind}:{reason}", path,
                        f"verify {kind} 不符：{reason}（近 {window_days} 天 {count} 次）", float(count))
              for (kind, reason), count in counter.most_common(15)]
    return points, errors


_GAP_ROW = re.compile(r"^\|\s*(?P<id>[GC]\d+)\s*\|(?P<body>.+)\|\s*$")


def load_gap_docs(paths: list[str]) -> tuple[list[PainPoint], list[str]]:
    points, errors = [], []
    for path in paths:
        try:
            lines = Path(_expand(path)).read_text(encoding="utf-8").splitlines()
        except OSError as error:
            errors.append(f"缺口文件：{path} 讀不了：{error}")
            continue
        rows = [m for m in map(_GAP_ROW.match, lines) if m]
        if not rows:
            errors.append(f"缺口文件：{path} 沒有 G<n>／C<n> 表列（格式變了？）")
        points.extend(PainPoint(f"gap:{m['id']}", path, normalize_cells(m["body"]), 1.0) for m in rows)
    return points, errors


def normalize_cells(body: str) -> str:
    return " — ".join(cell.strip() for cell in body.split("|") if cell.strip())


def load_all(config: dict, now: datetime) -> tuple[list[PainPoint], list[str]]:
    loaders = [
        lambda: load_eval_cycles(config["eval_cycles_globs"]),
        lambda: load_retractions(config["retractions"], int(config.get("retractions_recent", 12))),
        lambda: load_verify_log(config["verify_log"], int(config.get("verify_window_days", 14)), now,
                                tuple(config.get("verify_statuses", ["fail", "blocked"]))),
        lambda: load_gap_docs(config["gap_docs"]),
    ]
    points: list[PainPoint] = []
    errors: list[str] = []
    for loader in loaders:
        found, problems = loader()
        points.extend(found)
        errors.extend(problems)
    return _dedupe_by_id(points), errors


def _dedupe_by_id(points: list[PainPoint]) -> list[PainPoint]:
    best: dict = {}
    for point in points:
        if point.pain_id not in best or point.weight > best[point.pain_id].weight:
            best[point.pain_id] = point
    return list(best.values())


_IDENT = re.compile(r"[A-Za-z][A-Za-z0-9_\-]{4,}")
_STOP = {"false", "true", "claude", "proposal", "worker", "should"}


def derived_terms(points: list[PainPoint]) -> list[str]:
    """從痛點原文抽英文識別字當粗篩關鍵字（checks_green、self-reachable…）。"""
    terms = {token.lower() for point in points for token in _IDENT.findall(point.text)}
    return sorted(term for term in terms if term not in _STOP and not term.startswith("http"))
