#!/usr/bin/env python3
"""結案盤點的測試：規則（正反例＋讀不到）、事實收集（真的暫存 git repo）、批次結案、端點。

跑法：python3 -m unittest discover -s tests -p 'test_panel_close_sweep.py'

隔離：
  - **不准碰真的結案帳本**：inbox.CLOSED 指到暫存檔、mark_closed 一律 mock，
    模組結束時再比對一次真帳本的 mtime／大小沒變。
  - gh 一律假的（不打 GitHub）；git 用暫存目錄裡自己建的 repo。
"""
import importlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="panel-close-sweep-test-",
                        dir=os.path.join(os.environ["CLAUDE_JOB_DIR"], "tmp")
                        if os.environ.get("CLAUDE_JOB_DIR") else None)
REAL_CLOSED = os.path.expanduser("~/.claude/dispatch-closed.json")
panel = sweep = closer = probe = None


def setUpModule():
    """env 與 panel 系列模組**延到執行時**才設定／載入，不在檔案載入時做。

    ⚠️ 一次 discover 全部模組時，`panel_orch.REGISTRY`、orch.sh 路徑等是在「第一個 import panel
    的模組」載入時綁定的。本檔字母序最前，若在載入階段 import，就會搶走 test_panel_controls／
    test_panel_orch 自己設的暫存路徑（實測 28F+7E）。setUpModule 在所有模組載入完才跑。"""
    global panel, sweep, closer, probe
    os.environ.setdefault("PANEL_ORCH_REGISTRY", os.path.join(_TMP, "dispatch-orchestrators"))
    os.environ.setdefault("PANEL_NOTES_PATH", os.path.join(_TMP, "notes", "panel-notes.json"))
    os.environ.setdefault("PANEL_TRACKING_DIR", os.path.join(_TMP, "tracking"))
    os.environ.setdefault("PANEL_PROJECTS_DIR", os.path.join(_TMP, "projects"))
    os.environ.setdefault("PANEL_JOBS_DIR", os.path.join(_TMP, "jobs"))
    os.environ["PANEL_HEADLESS"] = "1"
    if not os.environ.get("PANEL_PORT"):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            os.environ["PANEL_PORT"] = str(sock.getsockname()[1])
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    panel = importlib.import_module("panel")
    sweep = importlib.import_module("panel_close_sweep")
    closer = importlib.import_module("panel_close_sweep_close")
    probe = importlib.import_module("panel_close_sweep_probe")


def _stat(path):
    try:
        st = os.stat(path)
        return (st.st_mtime, st.st_size)
    except OSError:
        return None


_REAL_BEFORE = _stat(REAL_CLOSED)


def tearDownModule():
    # ⚠️ 不刪 _TMP：一次 discover 全部模組時，上面的 PANEL_* setdefault 由**第一個載入的模組**決定，
    # 本檔字母序排最前面，刪了會讓 test_panel_controls／test_panel_orch 的暫存路徑消失（實測 28F+7E）。
    assert _stat(REAL_CLOSED) == _REAL_BEFORE, "真的結案帳本被動到了"


def ok_of(reason):
    return reason["ok"]


# ── 規則 ──────────────────────────────────────────

class DeliveryRule(unittest.TestCase):
    def test_output_present_is_ok_even_if_state_says_working(self):
        self.assertIs(ok_of(sweep.rule_delivery({"output": "交件"}, "working")), True)

    def test_blocked_is_hold(self):
        self.assertIs(ok_of(sweep.rule_delivery({"output": "x"}, "blocked")), False)

    def test_done_without_output_is_unknown(self):
        self.assertIsNone(ok_of(sweep.rule_delivery({"state": "done"}, "done")))

    def test_unreadable_job_is_unknown(self):
        self.assertIsNone(ok_of(sweep.rule_delivery({}, "done")))


class PendingRule(unittest.TestCase):
    def test_needs_is_hold(self):
        self.assertIs(ok_of(sweep.rule_pending({"needs": "要不要合？", "output": "x"})), False)

    def test_decision_words_in_output_is_hold(self):
        for text in ("還有 2 項待決", "需 Leon 或你決定 4 項策略值", "等 PM 確認規格", {"result": "open question: A or B"}):
            with self.subTest(text=text):
                self.assertIs(ok_of(sweep.rule_pending({"output": text})), False)

    def test_clean_output_is_ok(self):
        self.assertIs(ok_of(sweep.rule_pending({"output": "PR #1 已合併，測試全綠"})), True)

    def test_unreadable_job_is_unknown(self):
        self.assertIsNone(ok_of(sweep.rule_pending({})))


class WorktreeRule(unittest.TestCase):
    def facts(self, lines, err=""):
        return {"path": "/x", "exists": True, "dirty": lines, "dirty_err": err}

    def test_no_worktree_is_ok(self):
        self.assertIs(ok_of(sweep.rule_worktree({})), True)

    def test_missing_dir_is_unknown(self):
        self.assertIsNone(ok_of(sweep.rule_worktree({"path": "/gone", "exists": False})))

    def test_git_error_is_unknown(self):
        self.assertIsNone(ok_of(sweep.rule_worktree(self.facts([], "git status rc=128"))))

    def test_clean_is_ok(self):
        self.assertIs(ok_of(sweep.rule_worktree(self.facts([]))), True)

    def test_report_files_do_not_block(self):
        lines = ["?? PANEL-CLOSE-SWEEP.md", "?? CLAIMS.jsonl", "?? pkg/foo/x_repro_test.go"]
        r = sweep.rule_worktree(self.facts(lines))
        self.assertIs(ok_of(r), True)
        self.assertIn("報告檔", r["evidence"])

    def test_next_action_json_and_claims_are_both_ignorable(self):
        # ~/.claude/skills/dispatch/next_action.schema.md:8
        #   「`git status` 檢查時只忽略未追蹤的 `NEXT_ACTION.json` 與 `CLAIMS.jsonl`」
        for name in ("NEXT_ACTION.json", "CLAIMS.jsonl"):
            with self.subTest(name=name):
                self.assertTrue(sweep._ignorable("?? " + name))
        r = sweep.rule_worktree(self.facts(["?? NEXT_ACTION.json", "?? CLAIMS.jsonl"]))
        self.assertIs(ok_of(r), True)
        self.assertIn("報告檔", r["evidence"])

    def test_untracked_only_does_not_block(self):
        """結案只往帳本寫一筆，不刪檔、不碰 worktree → 未追蹤產物不會因結案而遺失。"""
        cases = {
            "96986288": ["?? NEXT_ACTION.json", "?? FONTSIZE-DARKMODE.md"],
            "8dcf608f": ["?? REVIEW-7103-comments.md", "?? REVIEW-7103.md"],
            "5eab1b98": ["?? GITHUB-TRACKING-shots/", "?? GITHUB-TRACKING.md"],
            "4e5991b9": ["?? DATA-permissions.jsonl", "?? METHOD.md", "?? RERUN.sh",
                         "?? snapshot-board-events.jsonl"],
            "3504198e": ["?? archguard/measure_synth_test.go", "?? lab-out/"],
            "5f4b00ec": ["?? archguard/adversary_cross_test.go", "?? archguard/adversary_git_test.go"],
        }
        for sid, lines in cases.items():
            with self.subTest(sid=sid):
                r = sweep.rule_worktree(self.facts(lines))
                self.assertIs(ok_of(r), True)
                self.assertIn("未追蹤", r["evidence"])

    def test_untracked_only_evidence_counts_and_names_what_is_left(self):
        # 非全部都在忽略清單裡 → 講清楚留了幾項、留了什麼，讓人看得到。
        r = sweep.rule_worktree(self.facts(["?? lab-out/", "?? METHOD.md", "?? RERUN.sh"]))
        self.assertIn("只剩未追蹤的產物（3 項", r["evidence"])
        self.assertIn("lab-out/", r["evidence"])

    def test_tracked_changes_still_block(self):
        """回歸：掉了就是把還在工作的 session 判成可結案。形狀取自 2026-09-17 實測。"""
        cases = {
            # 9299a9de：未追蹤 2 / 已追蹤異動 13
            "9299a9de": [" M docs/docs.go",
                         " M integration_test/travel/travel_prepay_test.go",
                         "?? PREPAY-ADJUSTMENT-TRAVEL.md", "?? CLAIMS.jsonl"],
            # c318a31b：未追蹤 3 / 已追蹤異動 2
            "c318a31b": [" M panel.html", " M tests/run-browser-engines.py",
                         "?? NEXT_ACTION.json", "?? PANEL-FONTSIZE.md"],
        }
        for sid, lines in cases.items():
            with self.subTest(sid=sid):
                r = sweep.rule_worktree(self.facts(lines))
                self.assertIs(ok_of(r), False)
                self.assertIn("已追蹤", r["evidence"])

    def test_every_tracked_porcelain_shape_blocks(self):
        for line in (" M panel.py", "M  panel.py", "MM panel.py", "A  new.go", " D gone.go",
                     "R  old.go -> new.go", "UU conflict.py", "AA both.py"):
            with self.subTest(line=line):
                self.assertIs(ok_of(sweep.rule_worktree(self.facts(["?? CLAIMS.jsonl", line]))), False)


class LandedRule(unittest.TestCase):
    base = {"path": "/x", "exists": True, "is_panel": False, "branch": "b", "prs": [], "pr_err": "",
            "target": "origin/main", "cherry": [], "cherry_err": ""}

    def f(self, **kw):
        return dict(self.base, **kw)

    def test_no_worktree_is_ok_and_missing_dir_unknown(self):
        self.assertIs(ok_of(sweep.rule_landed({})), True)
        self.assertIsNone(ok_of(sweep.rule_landed({"path": "/gone", "exists": False})))

    def test_panel_branch_ahead_zero_ok_ahead_two_hold_error_unknown(self):
        self.assertIs(ok_of(sweep.rule_landed(self.f(is_panel=True, panel_ahead=0, panel_err=""))), True)
        r = sweep.rule_landed(self.f(is_panel=True, panel_ahead=2, panel_err=""))
        self.assertIs(ok_of(r), False)
        self.assertIn("領先 main 2", r["evidence"])
        self.assertIsNone(ok_of(sweep.rule_landed(self.f(is_panel=True, panel_ahead=None, panel_err="rc=128"))))

    def test_merged_pr_is_ok_even_if_cherry_unmatched(self):
        r = self.f(prs=[{"number": 7, "state": "MERGED"}], cherry=[("+", "feat: x")])
        self.assertIs(ok_of(sweep.rule_landed(r)), True)

    def test_all_equivalent_or_docs_only_is_ok(self):
        self.assertIs(ok_of(sweep.rule_landed(self.f(cherry=[("-", "fix: a"), ("-", "feat: b")]))), True)
        r = sweep.rule_landed(self.f(cherry=[("-", "fix: a"), ("+", "docs(report): 補")]))
        self.assertIs(ok_of(r), True)
        self.assertIn("docs", r["evidence"])

    def test_unmatched_code_with_open_pr_is_hold_with_ci(self):
        pr = {"number": 9, "state": "OPEN", "statusCheckRollup": [{"status": "COMPLETED", "conclusion": "FAILURE"}]}
        r = sweep.rule_landed(self.f(prs=[pr], cherry=[("+", "fix: a")]))
        self.assertIs(ok_of(r), False)
        self.assertIn("CI 紅 1", r["evidence"])

    def test_unmatched_code_without_pr_is_hold(self):
        self.assertIs(ok_of(sweep.rule_landed(self.f(cherry=[("+", "fix: a")]))), False)

    def test_cherry_error_is_unknown(self):
        self.assertIsNone(ok_of(sweep.rule_landed(self.f(cherry_err="找不到比對目標"))))

    def test_gh_error_with_unmatched_code_is_unknown_not_hold(self):
        self.assertIsNone(ok_of(sweep.rule_landed(self.f(pr_err="gh rc=1: rate limit", cherry=[("+", "fix")]))))

    def test_ci_summary(self):
        self.assertEqual(sweep._ci({"statusCheckRollup": []}), "無 CI")
        self.assertEqual(sweep._ci({"statusCheckRollup": [{"status": "IN_PROGRESS"}]}), "CI 進行中 1")
        self.assertEqual(sweep._ci({"statusCheckRollup": [{"status": "COMPLETED", "conclusion": "SUCCESS"},
                                                          {"state": "SUCCESS"}]}), "CI 綠")


class ActivityRule(unittest.TestCase):
    def test_cases(self):
        self.assertIsNone(ok_of(sweep.rule_activity(None, 3600)))
        self.assertIs(ok_of(sweep.rule_activity(600, 3600)), False)
        self.assertIs(ok_of(sweep.rule_activity(7200, 3600)), True)


class Verdict(unittest.TestCase):
    def r(self, *oks):
        return [{"ok": ok} for ok in oks]

    def test_any_false_hold_else_any_none_unknown_else_suggest(self):
        self.assertEqual(sweep.verdict(self.r(True, None, False)), sweep.HOLD)
        self.assertEqual(sweep.verdict(self.r(True, None, True)), sweep.UNKNOWN)
        self.assertEqual(sweep.verdict(self.r(True, True)), sweep.SUGGEST)

    def test_evaluate_shapes_and_summary_only_ok_evidence(self):
        item = sweep.evaluate({"id": "abcd1234", "name": "n", "state": "done"},
                              {"output": "完成"}, {}, 99999, 3600)
        self.assertEqual(item["verdict"], sweep.SUGGEST)
        self.assertEqual([r["rule"] for r in item["reasons"]],
                         ["delivery", "pending", "worktree", "landed", "activity"])
        self.assertTrue(item["summary"].startswith("結案盤點："))
        held = sweep.evaluate({"id": "abcd1234", "state": "done"}, {"output": "完成"}, {}, 10, 3600)
        self.assertEqual(held["verdict"], sweep.HOLD)
        self.assertNotIn("分鐘前還有動靜", held["summary"])


class FakeSources:
    def __init__(self, agents, closed=None, orch=(), jobs=None, facts=None, ages=None, closed_err=""):
        self._agents, self._closed, self._orch = agents, closed, orch
        self._jobs, self._facts, self._ages, self._closed_err = jobs or {}, facts or {}, ages or {}, closed_err

    def agents(self):
        return (self._agents, "") if self._agents is not None else (None, "claude agents rc=1：boom")

    def closed(self):
        return (None, self._closed_err) if self._closed_err else (self._closed or {}, "")

    def orch_ids(self):
        return set(self._orch)

    def job(self, sid):
        return self._jobs.get(sid, {})

    def facts(self, path):
        return self._facts.get(path, {})

    def age(self, sid):
        return self._ages.get(sid)


class Sweep(unittest.TestCase):
    def test_excludes_closed_and_orchestrator_and_bad_ids_sorts_by_verdict(self):
        agents = [{"id": i, "name": i, "state": "done"} for i in
                  ("aaaa0001", "bbbb0002", "cccc0003", "dddd0004", "not-an-id")]
        src = FakeSources(agents, closed={"cccc0003": {}}, orch={"dddd0004"},
                          jobs={"aaaa0001": {"output": "x"}, "bbbb0002": {"output": "x"}},
                          ages={"aaaa0001": 10, "bbbb0002": 99999})
        result = sweep.sweep(src)
        self.assertEqual([i["id"] for i in result["items"]], ["bbbb0002", "aaaa0001"])
        self.assertEqual([i["verdict"] for i in result["items"]], [sweep.SUGGEST, sweep.HOLD])
        self.assertEqual(result["excluded"], {"closed": 1, "orchestrator": 1})

    def test_unreadable_agents_or_ledger_returns_no_items(self):
        self.assertEqual(sweep.sweep(FakeSources(None))["items"], [])
        self.assertTrue(sweep.sweep(FakeSources(None))["errors"])
        res = sweep.sweep(FakeSources([{"id": "aaaa0001"}], closed_err="結案帳本讀不到"))
        self.assertEqual((res["items"], res["errors"]), ([], ["結案帳本讀不到"]))

    def test_ledger_reader_missing_file_is_empty_corrupt_is_error(self):
        path = os.path.join(_TMP, "closed.json")
        if os.path.exists(path):
            os.remove(path)
        with mock.patch.object(sweep, "CLOSED_PATH", path):
            self.assertEqual(sweep.Sources.closed(), ({}, ""))
            with open(path, "w") as fh:
                fh.write("{bad")
            data, err = sweep.Sources.closed()
        self.assertIsNone(data)
        self.assertIn("結案帳本讀不到", err)
        os.remove(path)


# ── 事實收集：真的 git repo ─────────────────────────

def sh(*argv, cwd=None):
    r = subprocess.run(argv, cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        raise AssertionError(f"{argv} rc={r.returncode}: {r.stderr}")
    return r.stdout


def commit(repo, name, msg):
    with open(os.path.join(repo, name), "w") as fh:
        fh.write(msg)
    sh("git", "-C", repo, "add", name)
    sh("git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", msg)


class ProbeGit(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="git-", dir=_TMP)
        probe.GH_CACHE.clear()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_panel_worktree_ahead_counts_against_main(self):
        repo = os.path.join(self.root, "panel")
        sh("git", "init", "-q", "-b", "main", repo)
        commit(repo, "a", "init")
        wt = os.path.join(self.root, "wt")
        sh("git", "-C", repo, "worktree", "add", "-q", "-b", "feat", wt)
        commit(wt, "b", "feat: b")
        with mock.patch.object(probe, "PANEL_REPO", repo):
            facts = probe.worktree_facts(wt)
            self.assertEqual((facts["is_panel"], facts["panel_ahead"], facts["branch"]), (True, 1, "feat"))
            self.assertIs(ok_of(sweep.rule_landed(facts)), False)
            sh("git", "-C", repo, "merge", "-q", "feat")
            facts = probe.worktree_facts(wt)
            self.assertEqual(facts["panel_ahead"], 0)
            self.assertIs(ok_of(sweep.rule_landed(facts)), True)
        self.assertFalse(os.path.exists(os.path.join(repo, ".git", "worktrees", "wt", "index.lock")))

    def test_other_repo_cherry_equivalent_vs_unmatched_and_dirty(self):
        origin = os.path.join(self.root, "origin.git")
        sh("git", "init", "-q", "--bare", "-b", "main", origin)
        clone = os.path.join(self.root, "clone")
        sh("git", "clone", "-q", origin, clone)
        commit(clone, "a", "init")
        sh("git", "-C", clone, "push", "-q", "origin", "HEAD:main")
        sh("git", "-C", clone, "remote", "set-head", "origin", "main")
        sh("git", "-C", clone, "checkout", "-qb", "fix/x")
        commit(clone, "b", "fix: b")
        sha = sh("git", "-C", clone, "rev-parse", "HEAD").strip()
        # 對照組：main 上還沒有等價 commit → + → hold
        with mock.patch.object(probe, "pr_for_branch", return_value=([], "")):
            facts = probe.worktree_facts(clone)
        self.assertEqual((facts["is_panel"], facts["target"]), (False, "origin/main"))
        self.assertEqual(facts["cherry"], [("+", "fix: b")])
        self.assertIs(ok_of(sweep.rule_landed(facts)), False)
        # 在 main 上 cherry-pick（不同 sha、同 patch）→ -
        other = os.path.join(self.root, "other")
        sh("git", "clone", "-q", origin, other)
        sh("git", "-C", other, "fetch", "-q", clone, "fix/x")
        sh("git", "-C", other, "-c", "user.name=u", "-c", "user.email=u@u", "cherry-pick", sha)
        sh("git", "-C", other, "push", "-q", "origin", "HEAD:main")
        sh("git", "-C", clone, "fetch", "-q", "origin")
        with open(os.path.join(clone, "CLAIMS.jsonl"), "w") as fh:
            fh.write("{}")
        with mock.patch.object(probe, "pr_for_branch", return_value=([], "")):
            facts = probe.worktree_facts(clone)
        self.assertEqual(facts["cherry"], [("-", "fix: b")])
        self.assertIs(ok_of(sweep.rule_landed(facts)), True)
        self.assertIs(ok_of(sweep.rule_worktree(facts)), True)
        with open(os.path.join(clone, "b"), "a") as fh:
            fh.write("more")
        facts = probe.worktree_facts(clone)
        self.assertIs(ok_of(sweep.rule_worktree(facts)), False)

    def test_no_target_is_cherry_error_unknown(self):
        repo = os.path.join(self.root, "lonely")
        sh("git", "init", "-q", "-b", "main", repo)
        commit(repo, "a", "init")
        with mock.patch.object(probe, "pr_for_branch", return_value=([], "")):
            facts = probe.worktree_facts(repo)
        self.assertTrue(facts["cherry_err"])
        self.assertIsNone(ok_of(sweep.rule_landed(facts)))

    def test_missing_worktree_path(self):
        self.assertEqual(probe.worktree_facts(os.path.join(self.root, "nope"))["exists"], False)


class ProbeMisc(unittest.TestCase):
    def test_run_reports_error_text_and_timeout(self):
        out, err = probe.run(["git", "--no-such-flag"])
        self.assertEqual(out, "")
        self.assertIn("rc=", err)
        out, err = probe.run(["sleep", "5"], timeout=0.2)
        self.assertIn("TimeoutExpired", err)
        _, err = probe.run(["definitely-not-a-binary-xyz"])
        self.assertIn("FileNotFoundError", err)

    def test_gh_cache_hits_success_and_skips_failures(self):
        cache, calls = probe.TtlCache(100), []

        def good():
            calls.append(1)
            return ([1], "")
        cache.get("k", good, now=0)
        cache.get("k", good, now=50)
        self.assertEqual(len(calls), 1)
        cache.get("k", good, now=200)
        self.assertEqual(len(calls), 2)
        bad = []
        for _ in range(2):
            cache.get("e", lambda: bad.append(1) or ([], "rate limited"), now=0)
        self.assertEqual(len(bad), 2)

    def test_pr_for_branch_uses_fake_gh_and_parses(self):
        fake = os.path.join(_TMP, "gh-fake")
        with open(fake, "w") as fh:
            fh.write('#!/bin/bash\necho \'[{"number":3,"state":"MERGED","baseRefName":"dev"}]\'\n')
        os.chmod(fake, 0o755)
        probe.GH_CACHE.clear()
        with mock.patch.object(probe, "GH_BIN", fake):
            prs, err = probe.pr_for_branch(_TMP, "b", "common")
        self.assertEqual((prs[0]["number"], err), (3, ""))
        with open(fake, "w") as fh:
            fh.write("#!/bin/bash\necho not-json\n")
        probe.GH_CACHE.clear()
        with mock.patch.object(probe, "GH_BIN", fake):
            prs, err = probe.pr_for_branch(_TMP, "b", "common")
        self.assertIn("不是 JSON", err)

    def test_transcript_age_uses_newest_of_main_and_subagents(self):
        jobs, projects = os.path.join(_TMP, "tj"), os.path.join(_TMP, "tp")
        uuid = "abcd1234-3456-4789-8abc-def012345678"
        main = os.path.join(projects, "k", uuid + ".jsonl")
        sub = os.path.join(projects, "k", uuid, "subagents", "s.jsonl")
        for path, mtime in ((main, 1000), (sub, 1500)):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as fh:
                fh.write("SECRET")
            os.utime(path, (mtime, mtime))
        os.makedirs(os.path.join(jobs, "abcd1234"), exist_ok=True)
        with open(os.path.join(jobs, "abcd1234", "state.json"), "w") as fh:
            json.dump({"sessionId": uuid, "linkScanPath": main}, fh)
        self.assertEqual(probe.transcript_age_s("abcd1234", jobs, projects, now=2000), 500)
        self.assertIsNone(probe.transcript_age_s("ffff0000", jobs, projects, now=2000))


# ── 批次結案 ─────────────────────────────────────

class CloseBatch(unittest.TestCase):
    def call(self, body, agents=(("aaaa0001",), ), closed=None, orch=(), mark=None):
        listed = None if agents is None else [{"id": i} for i in agents[0]]
        writes = []
        mark = mark or (lambda sid, why: writes.append((sid, why)))
        code, payload = closer.close_batch(body, agents=lambda: listed, closed=lambda: closed or {},
                                           orch_ids=lambda: set(orch), mark_closed=mark)
        return code, payload, writes

    def test_parse_rejects_malformed(self):
        bad = [[], {"ids": ["aaaa0001"]}, {"items": []}, {"items": "x"},
               {"items": [{"id": "aaaa0001"}]}, {"items": [{"id": "AAAA0001", "reason": "r"}]},
               {"items": [{"id": "aaaa0001", "reason": 1}]},
               {"items": [{"id": "aaaa0001", "reason": "r", "extra": 1}]},
               {"items": [{"id": "aaaa0001", "reason": "r"}, {"id": "aaaa0001", "reason": "r"}]},
               {"items": [{"id": "aaaa0001", "reason": "r"}] * 51},
               {"items": [{"id": "aaaa0001", "reason": "r"}], "force": True}]
        for body in bad:
            with self.subTest(body=str(body)[:80]):
                code, payload, writes = self.call(body)
                self.assertEqual((code, writes), (400, []))

    def test_unreadable_agents_rejects_whole_batch(self):
        code, payload, writes = self.call({"items": [{"id": "aaaa0001", "reason": "r"}]}, agents=None)
        self.assertEqual((code, writes), (503, []))

    def test_each_item_validated_separately(self):
        body = {"items": [{"id": "aaaa0001", "reason": "PR 已合併"},
                          {"id": "dddd0004", "reason": "r"},
                          {"id": "eeee0005", "reason": "r"},
                          {"id": "cccc0003", "reason": "r"},
                          {"id": "bbbb0002", "reason": "  "}]}
        code, payload, writes = self.call(body, agents=(("aaaa0001", "bbbb0002", "cccc0003", "dddd0004"),),
                                          closed={"cccc0003": {"at": "old", "reason": "keep"}}, orch={"dddd0004"})
        self.assertEqual(code, 200)
        self.assertEqual(writes, [("aaaa0001", "結案盤點：PR 已合併")])
        res = {r["id"]: r for r in payload["results"]}
        self.assertTrue(res["aaaa0001"]["ok"])
        self.assertIn("orch.sh --reopen aaaa0001", res["aaaa0001"]["message"])
        self.assertIn("orchestrator", res["dddd0004"]["message"])
        self.assertIn("查無", res["eeee0005"]["message"])
        self.assertIn("已經結案", res["cccc0003"]["message"])
        self.assertIn("理由是空的", res["bbbb0002"]["message"])
        self.assertEqual((payload["ok"], payload["closed"]), (False, 1))

    def test_prefix_not_doubled_and_reason_capped(self):
        body = {"items": [{"id": "aaaa0001", "reason": "結案盤點：" + "字" * 2000}]}
        _, _, writes = self.call(body)
        self.assertEqual(len(writes[0][1]), closer.MAX_REASON)
        self.assertFalse(writes[0][1].startswith("結案盤點：結案盤點："))

    def test_write_failure_reported_not_raised(self):
        def boom(sid, why):
            raise PermissionError("read-only")
        code, payload, _ = self.call({"items": [{"id": "aaaa0001", "reason": "r"}]}, mark=boom)
        self.assertEqual((code, payload["results"][0]["ok"]), (200, False))
        self.assertIn("PermissionError", payload["results"][0]["message"])


# ── 端點 ─────────────────────────────────────────

class Endpoints(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = panel.ThreadingHTTPServer(("127.0.0.1", panel.PORT), panel.Handler)
        cls.base = f"http://127.0.0.1:{panel.PORT}"
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        self.writes = []
        patches = [
            mock.patch.object(panel.inbox, "CLOSED", os.path.join(_TMP, "endpoint-closed.json")),
            mock.patch.object(panel.inbox, "_agents_all", return_value=[{"id": "aaaa0001"}, {"id": "dddd0004"}]),
            mock.patch.object(panel.inbox, "closed", return_value={}),
            mock.patch.object(panel.inbox, "mark_closed", side_effect=lambda s, w: self.writes.append((s, w))),
            mock.patch.object(panel, "_orchestrator_ids", return_value={"dddd0004"}),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def request(self, path, body=None, token=True, origin="default", host=None):
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.base + path, data=data, method="POST" if body is not None else "GET")
        req.add_header("Content-Type", "application/json")
        if token:
            req.add_header("X-Panel-Token", panel.TOKEN)
        if origin:
            req.add_header("Origin", self.base if origin == "default" else origin)
        if host:
            req.add_header("Host", host)
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def test_close_ok_and_orchestrator_refused(self):
        code, payload = self.request("/api/close-sweep/close", {"items": [
            {"id": "aaaa0001", "reason": "已合併"}, {"id": "dddd0004", "reason": "x"}]})
        self.assertEqual(code, 200)
        self.assertEqual(self.writes, [("aaaa0001", "結案盤點：已合併")])
        self.assertFalse(payload["results"][1]["ok"])

    def test_close_guards_origin_token_host_same_as_other_posts(self):
        body = {"items": [{"id": "aaaa0001", "reason": "r"}]}
        for kw in ({"origin": "http://evil.example"}, {"token": False}, {"host": "evil.example"}, {"origin": "null"}):
            with self.subTest(**kw):
                code, _ = self.request("/api/close-sweep/close", body, **kw)
                self.assertEqual(code, 403)
        self.assertEqual(self.writes, [])

    def test_get_sweep_returns_json_and_is_local_only(self):
        fake = {"at": "t", "items": [], "excluded": {}, "errors": []}
        with mock.patch.object(panel.panel_close_sweep, "sweep", return_value=fake) as called:
            code, payload = self.request("/api/close-sweep", origin=None)
            self.assertEqual((code, payload), (200, fake))
            with mock.patch.object(panel, "_is_loopback", return_value=False):
                code, payload = self.request("/api/close-sweep", origin=None)
            self.assertEqual((code, payload.get("error")), (403, "local only"))
            code, _ = self.request("/api/close-sweep", origin=None, host="evil.example")
            self.assertEqual(code, 403)
            self.assertEqual(called.call_count, 1)

    def test_js_file_is_served(self):
        with urllib.request.urlopen(self.base + "/js/close-sweep.js", timeout=10) as r:
            self.assertIn(b"PanelCloseSweep", r.read())


if __name__ == "__main__":
    unittest.main()
