#!/usr/bin/env python3
"""技術雷達單元測試。全部用 fixtures/ 與暫存目錄，不打網路、不呼叫模型、不碰真狀態。

  python3 orch-tools/radar/test_radar.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import fetch  # noqa: E402
import llm  # noqa: E402
import painpoints  # noqa: E402
import radar  # noqa: E402
import screen  # noqa: E402
import state  # noqa: E402

FX = HERE / "fixtures"
NOW = datetime(2026, 10, 5, tzinfo=timezone.utc)


def fx(name: str) -> str:
    return (FX / name).read_text(encoding="utf-8")


SOURCES = [
    {"id": "fx-releases", "kind": "github_releases", "repo": "example/agent"},
    {"id": "fx-changelog", "kind": "markdown_sections", "url": "https://example.com/CHANGELOG.md", "heading": "## ", "dated": False},
    {"id": "fx-notes", "kind": "markdown_sections", "url": "https://example.com/notes.md", "heading": "### ", "dated": True},
    {"id": "fx-index", "kind": "llms_index", "url": "https://example.com/llms.txt"},
    {"id": "fx-eng", "kind": "html_links", "url": "https://example.com/engineering", "base": "https://example.com",
     "link_pattern": "href=\"(/engineering/[a-z0-9\\-]+)\""},
    {"id": "fx-arxiv", "kind": "arxiv", "query": "abs:agent", "max_results": 5},
]

PAGES = {
    "https://api.github.com/repos/example/agent/releases?per_page=30": fx("releases.json"),
    "https://example.com/CHANGELOG.md": fx("changelog.md"),
    "https://example.com/notes.md": fx("release_notes.md"),
    "https://example.com/llms.txt": fx("llms.txt"),
    "https://example.com/engineering": fx("engineering_index.html"),
    "https://example.com/engineering/new-harness-article": fx("article_new.html"),
    "https://example.com/engineering/old-article": fx("article_old.html"),
    fetch.source_url(SOURCES[5]): fx("arxiv.xml"),
}


def fake_http(pages: dict):
    def http_get(url: str) -> str:
        if url not in pages:
            raise fetch.FetchError(f"HTTP 404 Not Found <- {url}")
        return pages[url]
    return http_get


def make_config(tmp: Path, sources=None) -> dict:
    return {
        "user_agent": "test", "timeout_seconds": 1, "first_run_lookback_days": 30,
        "first_run_max_items": 3, "shrink_ratio": 0.5, "sources": sources or SOURCES,
        "painpoints": {
            "eval_cycles_globs": [str(FX / "cycles" / "*.json")],
            "retractions": str(FX / "retractions.md"), "retractions_recent": 2,
            "verify_log": str(FX / "verify_log.jsonl"), "verify_window_days": 14,
            "gap_docs": [str(FX / "gaps.md")],
        },
        "prefilter": {"terms": ["agent", "verif", "stop hook", "stuck"]},
        "llm": {"screen_model": "claude-haiku-4-5-20251001", "deep_model": "claude-sonnet-5-5",
                "max_screen_items": 40, "max_deep_items": 8, "screen_text_chars": 6000,
                "deep_text_chars": 60000, "digest_max": 5},
    }


class ParserTests(unittest.TestCase):
    def parse(self, index: int):
        return fetch.fetch_source(SOURCES[index], fake_http(PAGES))

    def test_github_releases_skips_drafts(self):
        items = self.parse(0)
        self.assertEqual([i.item_id for i in items], ["v2.0.0", "v1.9.0"])
        self.assertEqual(items[0].published, "2026-10-01T10:00:00Z")

    def test_markdown_sections_split_on_exact_heading(self):
        changelog = self.parse(1)
        self.assertEqual([i.item_id for i in changelog], ["9.9.2", "9.9.1", "9.9.0"])
        notes = self.parse(2)
        self.assertEqual(notes[0].published, "2026-09-30T00:00:00Z")
        self.assertEqual(notes[0].url, "https://example.com/notes")  # .md 去掉，給人看的網址

    def test_llms_index_and_html_links(self):
        self.assertEqual(len(self.parse(3)), 2)
        links = self.parse(4)
        self.assertEqual([i.item_id for i in links], ["/engineering/new-harness-article", "/engineering/old-article"])
        self.assertFalse(links[0].hydrated)

    def test_arxiv_strips_version_and_whitespace(self):
        items = self.parse(5)
        self.assertEqual(items[0].item_id, "2610.00001")
        self.assertTrue(items[0].title.startswith("Bounded Self-Repair for Coding Agents"))

    def test_hydrate_extracts_text_and_date_without_scripts(self):
        link = self.parse(4)[0]
        full = fetch.hydrate(link, fake_http(PAGES))
        self.assertEqual(full.published, "2026-09-28T00:00:00Z")
        self.assertIn("runs the same checks a reviewer would run", full.text)
        self.assertNotIn("color:red", full.text)
        self.assertNotIn("menu", full.text)

    def test_bad_payloads_raise(self):
        with self.assertRaises(fetch.FetchError):
            fetch.parse_github_releases({"id": "x"}, "{not json")
        with self.assertRaises(fetch.FetchError):
            fetch.parse_arxiv({"id": "x"}, "<feed")
        with self.assertRaises(fetch.FetchError):
            fetch.fetch_source({"id": "x", "kind": "rss"}, fake_http({}))


class DiffTests(unittest.TestCase):
    def items(self, *pairs):
        return [fetch.Item("s", i, i, "u", "2026-10-01T00:00:00Z", t) for i, t in pairs]

    def diff(self, items, previous):
        return state.diff_source("s", items, previous, now=NOW, lookback_days=30, first_run_max=3, shrink_ratio=0.5)

    def test_new_changed_unchanged_vanished(self):
        first = self.diff(self.items(("a", "1"), ("b", "2"), ("c", "3")), None)
        prev = {"version": 1, "last_count": 3, "items": first.next_items}
        second = self.diff(self.items(("a", "1"), ("b", "2 edited"), ("d", "4")), prev)
        self.assertEqual([i.item_id for i in second.new], ["d"])
        self.assertEqual([i.item_id for i in second.changed], ["b"])
        self.assertEqual(second.vanished, ("c",))
        self.assertIn("c", second.next_items)  # 消失的保留，避免下輪又當新的

    def test_first_run_baselines_old_and_excess_undated(self):
        old = [fetch.Item("s", "old", "old", "u", "2025-01-01T00:00:00Z", "x")]
        undated = [fetch.Item("s", f"u{n}", "t", "u", None, str(n)) for n in range(5)]
        result = self.diff(old + undated, None)
        self.assertEqual(len(result.new), 2)  # index 1、2 在前 3 條內；index 0 是舊的
        self.assertEqual(result.baselined, 4)
        self.assertEqual(len(result.next_items), 6)  # 基準也寫進狀態

    def test_zero_items_after_nonempty_is_error(self):
        result = self.diff([], {"version": 1, "last_count": 5, "items": {"a": "h"}})
        self.assertEqual(result.status, "error")

    def test_shrink_is_error(self):
        result = self.diff(self.items(("a", "1")), {"version": 1, "last_count": 10, "items": {}})
        self.assertEqual(result.status, "error")

    def test_duplicate_ids_deduped_with_warning(self):
        result = self.diff(self.items(("a", "1"), ("a", "2")), None)
        self.assertEqual(result.total, 1)
        self.assertIn("重複", result.error)


class StateFileTests(unittest.TestCase):
    def test_corrupt_state_is_error_and_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.json"
            path.write_text("{broken", encoding="utf-8")
            with self.assertRaises(state.StateError):
                state.load_state(Path(tmp), "s")
            self.assertEqual(path.read_text(encoding="utf-8"), "{broken")

    def test_commit_skips_error_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            ok = state.SourceResult("ok", "ok", total=1, next_items={"a": "h"})
            bad = state.SourceResult("bad", "error", "boom")
            written = state.commit_states(Path(tmp), [ok, bad], NOW)
            self.assertEqual([Path(p).name for p in written], ["ok.json"])
            self.assertFalse((Path(tmp) / "bad.json").exists())
            self.assertEqual(state.load_state(Path(tmp), "ok")["last_count"], 1)


class PainPointTests(unittest.TestCase):
    def test_load_all_from_fixtures(self):
        points, errors = painpoints.load_all(make_config(Path("."))["painpoints"], NOW)
        ids = {p.pain_id for p in points}
        self.assertIn("eval:falsedone-verify_wrong_repo", ids)
        self.assertIn("eval:stuck-permission", ids)
        self.assertIn("retraction:R3", ids)
        self.assertNotIn("retraction:R1", ids)  # recent=2
        self.assertIn("retraction:mechanism", ids)
        self.assertIn("gap:G1", ids)
        self.assertIn("gap:C2", ids)
        checks = [p for p in points if p.pain_id.startswith("verify:checks_green")]
        self.assertEqual(checks[0].weight, 2.0)  # 兩次，數字被正規化掉
        self.assertFalse(any("太舊" in p.text for p in points))
        self.assertEqual(errors, ["verify log：1 行無法解析（略過）"])

    def test_missing_files_are_reported_not_silent(self):
        cfg = {"eval_cycles_globs": ["/nonexistent/*.json"], "retractions": "/nonexistent.md",
               "verify_log": "/nonexistent.jsonl", "gap_docs": ["/nonexistent-gap.md"]}
        points, errors = painpoints.load_all(cfg, NOW)
        self.assertEqual(points, [])
        self.assertEqual(len(errors), 4)

    def test_derived_terms(self):
        points, _ = painpoints.load_all(make_config(Path("."))["painpoints"], NOW)
        terms = painpoints.derived_terms(points)
        self.assertIn("checks_green", terms)
        self.assertIn("self-reachable", terms)


class ScreenTests(unittest.TestCase):
    def test_quote_must_be_verbatim(self):
        source = "Fixed `Stop` hook being **skipped** when a session resumes."
        self.assertTrue(screen.quote_in_source("Fixed Stop hook being skipped when a session", source))
        self.assertFalse(screen.quote_in_source("Fixed the Stop hook so it is never skipped", source))
        self.assertFalse(screen.quote_in_source("Stop", source))  # 太短不算

    def test_validate_deep_catches_problems(self):
        good = {"title_zh": "t", "slug": "ok-slug", "quote": "a quote that is long enough to count",
                "painpoint_ids": ["p"], "expected_effect": "e", "experiment": "x", "risks": "r",
                "cost": "c", "confidence": 0.5}
        text = "prefix a quote that is long enough to count suffix"
        self.assertIsNone(screen.validate_deep(good, text, {"p"}))
        self.assertIn("missing_fields", screen.validate_deep({**good, "risks": ""}, text, {"p"}))
        self.assertEqual(screen.validate_deep({**good, "painpoint_ids": ["q"]}, text, {"p"}), "unknown_painpoint: ['q']")
        self.assertEqual(screen.validate_deep({**good, "confidence": 3}, text, {"p"}), "confidence_out_of_range")
        self.assertEqual(screen.validate_deep({**good, "slug": "Bad Slug"}, text, {"p"}), "bad_slug")

    def test_extract_json(self):
        self.assertEqual(llm.extract_json('前言 {"a": 1} 後記'), {"a": 1})
        with self.assertRaises(llm.LLMError):
            llm.extract_json("no json here")

    def test_anthropic_backend_requires_key(self):
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            with self.assertRaises(llm.LLMNotConfigured):
                llm.make_backend("anthropic")


class FakeProc:
    def __init__(self, stdout="", returncode=0, stderr=""):
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr


class ClaudeCLIBackendTests(unittest.TestCase):
    """claude -p 後端：用假的 runner，不真的呼叫 CLI。"""

    def backend(self, proc):
        self.calls = []

        def runner(argv, **kwargs):
            self.calls.append((argv, kwargs))
            return proc
        return llm.ClaudeCLIBackend(runner=runner, binary="/fake/claude")

    def ok(self, result='{"keep": true}'):
        return FakeProc(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": result,
                                    "usage": {"input_tokens": 5, "output_tokens": 3}, "total_cost_usd": 0.001}))

    def test_argv_isolated_and_prompt_on_stdin(self):
        backend = self.backend(self.ok())
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-should-not-leak"}):
            self.assertEqual(backend.ask("screen", "claude-haiku-4-5", "SYS", "USER", 400, "k1"), {"keep": True})
        argv, kwargs = self.calls[0]
        self.assertEqual(argv[:8], ["/fake/claude", "-p", "--output-format", "json", "--model", "claude-haiku-4-5",
                                    "--system-prompt", "SYS"])
        for flag in ("--tools", "--disallowedTools", "--strict-mcp-config", "--setting-sources",
                     "--max-turns", "--no-session-persistence"):
            self.assertIn(flag, argv)
        self.assertEqual(argv[argv.index("--tools") + 1], "")
        self.assertNotIn("user", argv[argv.index("--setting-sources") + 1])
        self.assertNotIn("--bare", argv)
        self.assertEqual(kwargs["input"], "USER")
        self.assertNotIn("ANTHROPIC_API_KEY", kwargs["env"])
        self.assertFalse(os.path.exists(kwargs["cwd"]), "暫存 cwd 應已清掉")
        self.assertEqual(backend.usage[0]["total_cost_usd"], 0.001)

    def test_errors_raise_llm_error(self):
        for proc in (FakeProc("", 1, "auth failed"), FakeProc("not json"),
                     FakeProc(json.dumps({"is_error": True, "subtype": "error_max_turns"})),
                     self.ok("no json in result")):
            with self.subTest(stdout=proc.stdout[:40]), self.assertRaises(llm.LLMError):
                self.backend(proc).ask("deep", "m", "s", "u", 10, "k")

    def test_missing_binary_is_not_configured(self):
        with mock.patch.dict(os.environ, {"RADAR_CLAUDE_BIN": "/nonexistent/claude"}):
            with self.assertRaises(llm.LLMNotConfigured):
                llm.make_backend("claude-cli")


class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cfg = make_config(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    def run_radar(self, backend, pages=None, dry_run=False, emit=None):
        return radar.run(self.cfg, http_get=fake_http(pages or PAGES), backend=backend,
                         state_dir=self.root / "state", out_dir=self.root / "out", now=NOW,
                         dry_run=dry_run, emit_dir=emit)

    def test_file_backend_produces_validated_candidates(self):
        backend = llm.FileBackend(str(FX / "judgments.json"))
        record, code = self.run_radar(backend, emit=self.root / "proposals")
        self.assertEqual(code, 0)
        reasons = {j["key"]: j["reason"] for j in record["judgements"] if j["stage"] == "screen"}
        self.assertEqual(reasons["fx-notes::September 30, 2026"], "quote_not_in_source")
        self.assertTrue(reasons["fx-eng::/engineering/new-harness-article"].startswith("unknown_painpoint"))
        self.assertEqual(reasons["fx-changelog::9.9.2"], "")  # 反引號去掉後仍比對得上
        deep = {j["key"]: j for j in record["judgements"] if j["stage"] == "deep"}
        self.assertTrue(deep["fx-releases::v2.0.0"]["accepted"])
        self.assertFalse(deep["fx-arxiv::2610.00001"]["original_read"])  # 全文抓不到
        self.assertTrue(deep["fx-changelog::9.9.2"]["reason"].startswith("missing_fields"))
        run_dir = self.root / "out" / record["run_id"]
        candidate = (run_dir / "candidates" / "stuck-stop-rule.md").read_text(encoding="utf-8")
        for needle in ("source: radar", "status: candidate", "## 1. 來源原文引句＋URL", "## 2. 對應的痛點",
                       "## 3. 預期效果", "## 4. 對照實驗設計", "## 5. 風險", "## 6. 實作成本",
                       "https://github.com/example/agent/releases/tag/v2.0.0"):
            self.assertIn(needle, candidate)
        unread = (run_dir / "candidates" / "bounded-self-repair.md").read_text(encoding="utf-8")
        self.assertIn("未讀原文", unread)
        digest = json.loads((run_dir / "digest.json").read_text(encoding="utf-8"))
        self.assertEqual([t["slug"] for t in digest["top"]], ["stuck-stop-rule"])  # 未讀原文不進前 5
        emitted = sorted(p.name for p in (self.root / "proposals").iterdir())
        self.assertEqual(emitted, ["2026-10-05-radar-stuck-stop-rule.md"])
        self.assertTrue((self.root / "state" / "fx-releases.json").exists())

    def test_second_run_sees_no_changes_and_emit_is_idempotent(self):
        backend = llm.FileBackend(str(FX / "judgments.json"))
        self.run_radar(backend, emit=self.root / "proposals")
        record, code = self.run_radar(backend, emit=self.root / "proposals")
        self.assertEqual(record["counts"]["changed_items"], 0)
        self.assertEqual(len(list((self.root / "proposals").iterdir())), 1)

    def test_none_backend_fails_closed_without_candidates(self):
        record, code = self.run_radar(llm.NoneBackend(), dry_run=True)
        self.assertEqual(record["counts"]["deep_accepted"], 0)
        self.assertIn("略過", record["llm"])
        run_dir = self.root / "out" / record["run_id"]
        self.assertGreater(len(json.loads((run_dir / "shortlist.json").read_text())["items"]), 0)
        self.assertFalse((self.root / "state").exists())  # dry-run 不寫狀態

    def test_fetch_failure_keeps_state_and_exits_3(self):
        backend = llm.NoneBackend()
        self.run_radar(backend)
        before = (self.root / "state" / "fx-changelog.json").read_text(encoding="utf-8")
        pages = {k: v for k, v in PAGES.items() if k != "https://example.com/CHANGELOG.md"}
        record, code = self.run_radar(backend, pages=pages)
        self.assertEqual(code, 3)
        self.assertEqual(record["status"], "source_errors")
        self.assertEqual((self.root / "state" / "fx-changelog.json").read_text(encoding="utf-8"), before)
        digest_md = (self.root / "out" / record["run_id"] / "digest.md").read_text(encoding="utf-8")
        self.assertIn("HTTP 404", digest_md)

    def test_article_fetch_failure_fails_whole_link_source(self):
        pages = {k: v for k, v in PAGES.items() if not k.endswith("new-harness-article")}
        record, code = self.run_radar(llm.NoneBackend(), pages=pages)
        eng = [s for s in record["sources"] if s["source"] == "fx-eng"][0]
        self.assertEqual(eng["status"], "error")
        self.assertFalse((self.root / "state" / "fx-eng.json").exists())

    def test_no_painpoints_aborts(self):
        self.cfg = {**self.cfg, "painpoints": {"eval_cycles_globs": [], "retractions": "/no", "verify_log": "/no",
                                                "gap_docs": []}}
        record, code = self.run_radar(llm.NoneBackend())
        self.assertEqual(code, 4)


if __name__ == "__main__":
    unittest.main(verbosity=1)
