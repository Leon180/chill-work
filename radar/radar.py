#!/usr/bin/env python3
"""技術雷達一輪：抓 → diff → 痛點 → 粗篩 → 初篩 → 深入 → 候選＋週報。

  python3 radar.py --llm claude-cli                      # 正式（每週排程用；claude -p headless）
  python3 radar.py --llm anthropic                       # Messages API（需 ANTHROPIC_API_KEY）
  python3 radar.py --llm none --dry-run                  # 只抓與比對，不呼叫模型、不寫狀態
  python3 radar.py --llm file --judgments j.json         # 用預先寫好的判讀（測試、試跑）
  python3 radar.py --llm anthropic --emit-proposals ~/lab/orch-tools/eval/proposals

結束碼：0 正常；3 有來源失敗（報告照寫，失敗來源的狀態不前進）；4 沒有任何痛點；5 LLM 後端設定錯誤。
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import candidates  # noqa: E402
import painpoints  # noqa: E402
import screen  # noqa: E402
from fetch import FetchError, fetch_full_text, fetch_source, hydrate, make_http_get  # noqa: E402
from llm import LLMNotConfigured, make_backend  # noqa: E402
from state import SourceResult, StateError, commit_states, diff_source, load_state, utc_now  # noqa: E402

HERE = Path(__file__).resolve().parent


def collect_source(src: dict, cfg: dict, http_get, state_dir: Path, now: datetime) -> SourceResult:
    try:
        previous = load_state(state_dir, src["id"])
        items = fetch_source(src, http_get)
        result = diff_source(src["id"], items, previous, now=now,
                             lookback_days=int(cfg["first_run_lookback_days"]),
                             first_run_max=int(cfg["first_run_max_items"]),
                             shrink_ratio=float(cfg["shrink_ratio"]))
        if src["kind"] == "html_links" and result.status == "ok":
            return _hydrate_result(result, src, cfg, http_get, now)
        return result
    except (FetchError, StateError) as error:
        return SourceResult(src["id"], "error", str(error))


def _hydrate_result(result: SourceResult, src: dict, cfg: dict, http_get, now: datetime) -> SourceResult:
    """html_links：新連結抓全文取日期。任一篇抓不到就整個來源 error（不前進狀態）。
    第一輪：抓到日期後，超出回看期的改列基準。"""
    hydrated = [hydrate(item, http_get) for item in result.new + result.changed]
    changed_ids = {item.item_id for item in result.changed}
    if not result.first_run:
        return replace(result, new=tuple(i for i in hydrated if i.item_id not in changed_ids),
                       changed=tuple(i for i in hydrated if i.item_id in changed_ids))
    cutoff = now - timedelta(days=int(cfg["first_run_lookback_days"]))
    recent = tuple(i for i in hydrated if i.published and datetime.fromisoformat(i.published.replace("Z", "+00:00")) >= cutoff)
    return replace(result, new=recent, baselined=result.baselined + len(hydrated) - len(recent))


def screen_stage(backend, changed: list, points: list, cfg: dict, llm_cfg: dict):
    base_terms = cfg["prefilter"]["terms"]
    pain_terms = painpoints.derived_terms(points)
    shortlist, _ = screen.prefilter(changed, base_terms, pain_terms, int(llm_cfg["max_screen_items"]))
    try:
        screened = [screen.screen_item(backend, item, points, llm_cfg) for item in shortlist]
    except LLMNotConfigured as error:
        return shortlist, [], str(error)
    return shortlist, screened, ""


def deep_stage(backend, screened: list, points: list, kinds: dict, http_get, llm_cfg: dict, pains: dict):
    passed = [j for j in screened if j.accepted]
    passed.sort(key=lambda j: -sum(pains[p].weight for p in j.data.get("painpoint_ids", []) if p in pains))
    results = []
    for judgement in passed[: int(llm_cfg["max_deep_items"])]:
        full_text, original_read = fetch_full_text(judgement.item, kinds[judgement.item.source], http_get)
        results.append(screen.deep_item(backend, judgement.item, full_text, original_read, points, llm_cfg))
    return results


def _item_brief(item) -> dict:
    return {"key": item.key, "title": item.title, "url": item.url, "published": item.published,
            "text_head": item.text[:1200]}


def _judgement_brief(judgement) -> dict:
    return {"key": judgement.item.key, "stage": judgement.stage, "accepted": judgement.accepted,
            "reason": judgement.reason, "original_read": judgement.original_read}


def run(cfg: dict, *, http_get, backend, state_dir: Path, out_dir: Path, now: datetime,
        dry_run: bool, emit_dir: Path | None = None) -> tuple[dict, int]:
    points, pain_errors = painpoints.load_all(cfg["painpoints"], now)
    if not points:
        return {"status": "no_painpoints", "painpoint_errors": pain_errors}, 4
    run_id = now.strftime("%Y%m%dT%H%M%SZ")
    results = [collect_source(src, cfg, http_get, state_dir, now) for src in cfg["sources"]]
    changed = [item for r in results if r.status == "ok" for item in r.new + r.changed]
    llm_cfg = cfg["llm"]
    shortlist, screened, llm_skip = screen_stage(backend, changed, points, cfg, llm_cfg)
    pains = candidates.pains_by_id(points)
    kinds = {src["id"]: src["kind"] for src in cfg["sources"]}
    deep = [] if llm_skip else deep_stage(backend, screened, points, kinds, http_get, llm_cfg, pains)
    ranked = candidates.rank([j for j in deep if j.accepted], pains)
    run_record = _run_record(run_id, results, points, pain_errors, changed, shortlist, screened, deep,
                             backend, llm_skip)
    _write_outputs(out_dir / run_id, run_record, shortlist, ranked, pains, llm_cfg)
    if not dry_run:
        run_record["state_written"] = commit_states(state_dir, results, now)
        if emit_dir is not None:
            run_record["emitted"] = candidates.emit_proposals(ranked, pains, run_id, emit_dir, now)
        candidates.write_json(out_dir / run_id / "run.json", run_record)
    return run_record, (3 if any(r.status == "error" for r in results) else 0)


def _run_record(run_id, results, points, pain_errors, changed, shortlist, screened, deep, backend, llm_skip) -> dict:
    return {
        "run_id": run_id,
        "status": "source_errors" if any(r.status == "error" for r in results) else "ok",
        "llm": backend.name + (f"（略過：{llm_skip}）" if llm_skip else ""),
        "painpoint_errors": pain_errors,
        "painpoints": [asdict(p) for p in points],
        "sources": [{"source": r.source, "status": r.status, "error": r.error, "total": r.total,
                     "first_run": r.first_run, "new": len(r.new), "changed": len(r.changed),
                     "baselined": r.baselined, "vanished": len(r.vanished)} for r in results],
        "counts": {"changed_items": len(changed), "new": sum(len(r.new) for r in results),
                   "changed": sum(len(r.changed) for r in results),
                   "baselined": sum(r.baselined for r in results), "prefiltered": len(shortlist),
                   "screen_accepted": sum(j.accepted for j in screened),
                   "deep_accepted": sum(j.accepted for j in deep)},
        "judgements": [_judgement_brief(j) for j in screened + deep],
        "usage": list(getattr(backend, "usage", [])),
        "state_written": [],
    }


def _write_outputs(run_dir: Path, run_record: dict, shortlist, ranked, pains, llm_cfg) -> None:
    (run_dir / "candidates").mkdir(parents=True, exist_ok=True)
    for judgement in ranked:
        path = run_dir / "candidates" / f"{judgement.data['slug']}.md"
        path.write_text(candidates.render_candidate(judgement, pains, run_record["run_id"]), encoding="utf-8")
    digest = candidates.build_digest(run_record, ranked, pains, int(llm_cfg["digest_max"]))
    candidates.write_json(run_dir / "digest.json", digest)
    (run_dir / "digest.md").write_text(candidates.render_digest_md(digest, run_record), encoding="utf-8")
    candidates.write_json(run_dir / "shortlist.json", {"items": [_item_brief(i) for i in shortlist]})
    candidates.write_json(run_dir / "run.json", run_record)


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", default=str(HERE / "sources.json"))
    parser.add_argument("--state-dir", default=str(HERE / "state"))
    parser.add_argument("--out-dir", default=str(HERE / "out"))
    parser.add_argument("--llm", choices=["claude-cli", "anthropic", "file", "none"], default="none")
    parser.add_argument("--judgments", default="")
    parser.add_argument("--dry-run", action="store_true", help="不寫狀態、不 emit；報告照寫")
    parser.add_argument("--emit-proposals", default="", help="把候選寫進這個 proposals 目錄（source: radar）")
    args = parser.parse_args(argv)
    try:
        cfg = json.loads(Path(args.config).read_text(encoding="utf-8"))
        backend = make_backend(args.llm, args.judgments)
    except LLMNotConfigured as error:
        print(f"LLM 後端設定錯誤：{error}", file=sys.stderr)
        return 5
    except (OSError, json.JSONDecodeError) as error:
        print(f"設定檔讀不了：{args.config}：{error}", file=sys.stderr)
        return 2
    http_get = make_http_get(cfg["user_agent"], float(cfg["timeout_seconds"]))
    emit_dir = Path(args.emit_proposals).expanduser() if args.emit_proposals else None
    record, code = run(cfg, http_get=http_get, backend=backend, state_dir=Path(args.state_dir),
                       out_dir=Path(args.out_dir), now=utc_now(), dry_run=args.dry_run, emit_dir=emit_dir)
    print(json.dumps({k: record.get(k) for k in ("run_id", "status", "llm", "counts", "painpoint_errors")},
                     ensure_ascii=False, indent=2))
    for source in record.get("sources", []):
        if source["status"] == "error":
            print(f"來源失敗 {source['source']}：{source['error']}", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
