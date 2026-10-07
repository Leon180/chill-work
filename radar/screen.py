"""三段篩選：關鍵字粗篩 → 初篩（Haiku）→ 深入（Sonnet）。

模型輸出一律重驗：引句必須逐字在原文裡、痛點 id 必須存在、欄位必須齊。
驗不過的不會變成「不相關」，而是帶著原因留在 rejected 清單裡。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

from fetch import Item, normalize_space
from llm import LLMError, LLMNotConfigured
from painpoints import PainPoint

DEEP_FIELDS = ("title_zh", "slug", "quote", "painpoint_ids", "expected_effect",
               "experiment", "risks", "cost", "confidence")


@dataclass(frozen=True)
class Judgement:
    item: Item
    stage: str  # screen | deep
    accepted: bool
    reason: str = ""
    data: dict = field(default_factory=dict)
    original_read: bool = True


def prefilter(items: list[Item], base_terms: list[str], pain_terms: list[str], limit: int) -> tuple[list[Item], list[Item]]:
    """回傳 (送初篩的, 沒命中或超出上限的)。排序：痛點衍生詞命中 ×2 ＋ 一般詞命中。"""
    scored = []
    for item in items:
        haystack = f"{item.title}\n{item.text}".lower()
        score = sum(2 for term in pain_terms if term in haystack) + sum(1 for term in base_terms if term.lower() in haystack)
        scored.append((score, item))
    hits = [pair for pair in scored if pair[0] > 0]
    hits.sort(key=lambda pair: -pair[0])
    selected = [item for _, item in hits[:limit]]
    chosen = {item.key for item in selected}
    return selected, [item for item in items if item.key not in chosen]


def _for_match(text: str) -> str:
    text = re.sub(r"[`*_>#]", "", text)
    text = text.replace("’", "'").replace("“", '"').replace("”", '"')
    return normalize_space(text)


def quote_in_source(quote: str, source_text: str) -> bool:
    quote_norm = _for_match(quote or "")
    return len(quote_norm) >= 20 and quote_norm in _for_match(source_text)


def pain_block(points: list[PainPoint]) -> str:
    return "\n".join(f"- [{p.pain_id}] {p.text}" for p in points)


SCREEN_SYSTEM = """你是技術雷達的初篩員。下面是我們自動化開發流程（Claude Code background workers + orchestrator + verify）目前的痛點清單。
你會收到一則外部一手來源的條目。判斷它是否提供了**可以直接處理某個痛點**的做法、機制或實證。
只回 JSON：{"relevant": true|false, "painpoint_ids": [...], "quote": "<條目原文中逐字複製、支持你判斷的一句，至少 20 字元>", "why": "<一句中文>"}
quote 必須是原文逐字片段，不可改寫、不可翻譯；找不到就 relevant=false。

痛點清單：
"""

DEEP_SYSTEM = """你是技術雷達的分析員。根據外部一手來源全文與我們的痛點，寫一份「候選提案」。這不是正式提案：它要先通過內部對照實驗。
只回 JSON，欄位：
- title_zh：一句中文標題
- slug：英文小寫連字號，≤40 字元
- quote：從全文逐字複製、最能支持本提案的一段（≥20 字元，不可改寫）
- painpoint_ids：對應的痛點 id 陣列（只能用清單裡有的）
- expected_effect：預期效果（指標名＋方向；能對到 false_done_rate、卡權限率、wake 分岔率等就寫出來）
- experiment：對照實驗設計（A/B 用 versions.jsonl 切期＋metrics.py --compare，或 shadow 只算不採用），含最小樣本
- risks：風險
- cost：實作成本（改哪些檔、是否動控制平面）
- confidence：0–1，此做法真的能處理該痛點的把握

痛點清單：
"""


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "\n…（截斷）"


def screen_item(backend, item: Item, points: list[PainPoint], cfg: dict) -> Judgement:
    pain_ids = {p.pain_id for p in points}
    user = f"來源：{item.source}\n標題：{item.title}\nURL：{item.url}\n日期：{item.published}\n\n{_clip(item.text, cfg['screen_text_chars'])}"
    try:
        answer = backend.ask("screen", cfg["screen_model"], SCREEN_SYSTEM + pain_block(points), user, 400, item.key)
    except LLMNotConfigured:
        raise
    except LLMError as error:
        return Judgement(item, "screen", False, f"screen_error: {error}")
    if not answer.get("relevant"):
        return Judgement(item, "screen", False, f"not_relevant: {answer.get('why', '')}", answer)
    if not quote_in_source(answer.get("quote", ""), item.text):
        return Judgement(item, "screen", False, "quote_not_in_source", answer)
    unknown = [pid for pid in answer.get("painpoint_ids", []) if pid not in pain_ids]
    if unknown or not answer.get("painpoint_ids"):
        return Judgement(item, "screen", False, f"unknown_painpoint: {unknown}", answer)
    return Judgement(item, "screen", True, "", answer)


def deep_item(backend, item: Item, full_text: str, original_read: bool,
              points: list[PainPoint], cfg: dict) -> Judgement:
    pain_ids = {p.pain_id for p in points}
    user = f"來源：{item.source}\n標題：{item.title}\nURL：{item.url}\n日期：{item.published}\n\n全文：\n{_clip(full_text, cfg['deep_text_chars'])}"
    try:
        answer = backend.ask("deep", cfg["deep_model"], DEEP_SYSTEM + pain_block(points), user, 2000, item.key)
    except LLMNotConfigured:
        raise
    except LLMError as error:
        return Judgement(item, "deep", False, f"deep_error: {error}", original_read=original_read)
    problem = validate_deep(answer, full_text, pain_ids)
    if problem:
        return Judgement(item, "deep", False, problem, answer, original_read)
    return Judgement(item, "deep", True, "", answer, original_read)


def validate_deep(answer: dict, full_text: str, pain_ids: set) -> Optional[str]:
    missing = [name for name in DEEP_FIELDS if answer.get(name) in (None, "", [])]
    if missing:
        return f"missing_fields: {missing}"
    if not quote_in_source(answer["quote"], full_text):
        return "quote_not_in_source"
    unknown = [pid for pid in answer["painpoint_ids"] if pid not in pain_ids]
    if unknown:
        return f"unknown_painpoint: {unknown}"
    try:
        confidence = float(answer["confidence"])
    except (TypeError, ValueError):
        return "confidence_not_number"
    if not 0 <= confidence <= 1:
        return "confidence_out_of_range"
    if not re.fullmatch(r"[a-z0-9][a-z0-9\-]{0,39}", str(answer["slug"])):
        return "bad_slug"
    return None
