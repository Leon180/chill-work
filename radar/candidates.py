"""把通過深入分析的判讀寫成候選提案、週報，以及（選擇性）放進 eval 的 proposals 目錄。"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from painpoints import PainPoint
from screen import Judgement


def score(judgement: Judgement, pains: dict) -> float:
    weight = sum(pains[pid].weight for pid in judgement.data["painpoint_ids"] if pid in pains)
    return round(weight * float(judgement.data["confidence"]), 3)


def render_candidate(judgement: Judgement, pains: dict, run_id: str) -> str:
    data, item = judgement.data, judgement.item
    pain_lines = "\n".join(
        f"- `{pid}`：{pains[pid].text.splitlines()[0][:300]}（出自 `{pains[pid].origin}`）"
        for pid in data["painpoint_ids"] if pid in pains)
    read_note = "" if judgement.original_read else "\n> ⚠️ **未讀原文**（只讀到摘要）：不得作為依據，升級前必須讀全文。\n"
    return f"""source: radar
status: candidate
needs_leon: false
original_read: {str(judgement.original_read).lower()}
radar_run: {run_id}
item: {item.key}

# 候選：{data['title_zh']}
{read_note}
**本檔是候選，不是正式提案。** 要先跑完下面的對照實驗、結果寫回本檔「實驗結果」段，有效才升級（status: proposal、needs_leon: true），由 Leon 決定。radar 不套用任何東西。

## 1. 來源原文引句＋URL
> {data['quote']}

— [{item.title}]({item.url})（{item.source}，{item.published or '日期不明'}）。引句已由程式逐字比對原文。

## 2. 對應的痛點
{pain_lines}

## 3. 預期效果
{data['expected_effect']}

## 4. 對照實驗設計
{data['experiment']}

## 5. 風險
{data['risks']}

## 6. 實作成本
{data['cost']}

## 實驗結果
（尚未進行）

---
判讀信心 {data['confidence']}；排序分數 {score(judgement, pains)}。
"""


def rank(accepted: list[Judgement], pains: dict) -> list[Judgement]:
    return sorted(accepted, key=lambda j: (j.original_read, score(j, pains)), reverse=True)


def build_digest(run: dict, ranked: list[Judgement], pains: dict, limit: int) -> dict:
    top = [j for j in ranked if j.original_read][:limit]
    return {
        "status": run["status"],
        "run_id": run["run_id"],
        "degraded": bool(run["painpoint_errors"]),
        "painpoint_errors": run["painpoint_errors"],
        "source_errors": {s["source"]: s["error"] for s in run["sources"] if s["status"] == "error"},
        "llm": run["llm"],
        "candidates_total": len(ranked),
        "top": [{"title": j.data["title_zh"], "slug": j.data["slug"], "url": j.item.url,
                 "source": j.item.source, "painpoint_ids": j.data["painpoint_ids"],
                 "score": score(j, pains), "quote": j.data["quote"]} for j in top],
        # 送不送決策由 orchestrator 決定；這裡只說「有沒有東西值得看」
        "needs_decision": bool(top),
    }


def render_digest_md(digest: dict, run: dict) -> str:
    lines = [f"# 技術雷達週報 {digest['run_id']}", ""]
    if digest["source_errors"]:
        lines.append("**⚠️ 本輪有來源抓取失敗（fail-closed：這些來源的狀態沒有前進，下輪會重抓）：**")
        lines += [f"- `{sid}`：{err}" for sid, err in digest["source_errors"].items()]
        lines.append("")
    if digest["degraded"]:
        lines.append("**⚠️ 痛點來源不完整（degraded）：**")
        lines += [f"- {err}" for err in digest["painpoint_errors"]]
        lines.append("")
    counts = run["counts"]
    lines.append(f"變動條目 {counts['changed_items']}（新 {counts['new']}、改 {counts['changed']}；第一輪基準 {counts['baselined']}）→ "
                 f"粗篩 {counts['prefiltered']} → 初篩通過 {counts['screen_accepted']} → 深入通過 {counts['deep_accepted']}。"
                 f"LLM 後端：`{digest['llm']}`。")
    lines.append("")
    if not digest["top"]:
        lines.append("本週沒有候選。")
    for index, entry in enumerate(digest["top"], 1):
        lines += [f"## {index}. {entry['title']}",
                  f"- 來源：[{entry['source']}]({entry['url']})　分數 {entry['score']}",
                  f"- 痛點：{', '.join(entry['painpoint_ids'])}",
                  f"- 原文：「{entry['quote']}」", ""]
    lines.append("送不送決策由 orchestrator 決定。候選檔都在本輪目錄的 `candidates/`。")
    return "\n".join(lines) + "\n"


def emit_proposals(ranked: list[Judgement], pains: dict, run_id: str, target: Path, today: datetime) -> list[str]:
    """寫進 eval 的 proposals 目錄。同 slug 已有 radar 檔就跳過（冪等）。只送 original_read=true 的。"""
    target.mkdir(parents=True, exist_ok=True)
    written = []
    for judgement in ranked:
        if not judgement.original_read:
            continue
        slug = judgement.data["slug"]
        if list(target.glob(f"*-radar-{slug}.md")):
            continue
        path = target / f"{today.strftime('%Y-%m-%d')}-radar-{slug}.md"
        path.write_text(render_candidate(judgement, pains, run_id), encoding="utf-8")
        written.append(str(path))
    return written


def write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def pains_by_id(points: list[PainPoint]) -> dict:
    return {p.pain_id: p for p in points}
