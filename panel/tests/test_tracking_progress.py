"""任務進度的單元測試：單號 ↔ PR、git 包含判定（真的 git，暫存 fixture repo）、階段、部署、prod 版本、事件、只讀守門。

**不打任何網路**：GitHub 用 tests/test_tracking.py 的 FakeGhServer，kubectl 用假的 runner，git 對暫存目錄裡的 fixture repo。
每條規則配對照組。

    python3 -m unittest tests/test_tracking_progress.py -v
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
sys.path.insert(0, HERE)
import progress_git as pg        # noqa: E402
import progress_sources as ps    # noqa: E402
import progress_stages as stg    # noqa: E402
import tracking_sources as src   # noqa: E402
from test_tracking import FakeGhServer   # noqa: E402

GIT_ENV = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@x", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@x",
               GIT_AUTHOR_DATE="2026-09-15T00:00:00Z", GIT_COMMITTER_DATE="2026-09-15T00:00:00Z", GIT_CONFIG_GLOBAL="/dev/null")


def sh(repo, *args):
    out = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, env=GIT_ENV)
    if out.returncode != 0:
        raise RuntimeError(f"git {args}: {out.stderr}")
    return out.stdout.strip()


def commit_file(repo, name, text, msg):
    with open(os.path.join(repo, name), "w") as fh:
        fh.write(text)
    sh(repo, "add", name)
    sh(repo, "commit", "-q", "-m", msg)
    return sh(repo, "rev-parse", "HEAD")


def build_fixture(root):
    """今天那幾張單的形狀：
    - S（#7315 形狀）：squash 進 main；develop 用 cherry-pick 拿到同樣內容（非祖先）；不在任何 tag；prod（hotfix 線 v1.0.1）沒有。
    - M2＋H（CF1017 形狀）：M2 在 main（tag v1.1.0），H 是同內容的 hotfix（hotfix/v1.0.0 → tag v1.0.1＝prod）。
    - X：開著的 PR，哪裡都沒有。
    - P：base 是 feature 分支的 PR，feature 分支再用 merge commit 推進 develop。
    - K：與 develop 衝突的變更（判定不出）。
    """
    w = os.path.join(root, "work")
    os.makedirs(w)
    sh(w, "init", "-q", "-b", "main")
    ids = {"c0": commit_file(w, "a.txt", "base\n", "c0")}
    commit_file(w, "b.txt", "b0\n", "b0")
    commit_file(w, "k.txt", "k0\n", "k0")
    sh(w, "tag", "v1.0.0")
    sh(w, "branch", "develop")
    sh(w, "branch", "hotfix/v1.0.0")
    ids["M2"] = commit_file(w, "b.txt", "b-fixed\n", "fix b [CU-86zz00013]")
    sh(w, "tag", "v1.1.0")
    ids["S"] = commit_file(w, "a.txt", "base\nzh-tw\n", "fix(supplier): [CU-86zz00015] (#7315)")
    sh(w, "checkout", "-q", "hotfix/v1.0.0")
    ids["H"] = commit_file(w, "b.txt", "b-fixed\n", "fix b hotfix [CU-86zz00013]")
    sh(w, "tag", "v1.0.1")
    sh(w, "checkout", "-q", "develop")
    commit_file(w, "dev.txt", "d1\n", "develop only")
    sh(w, "cherry-pick", ids["M2"])
    sh(w, "cherry-pick", ids["S"])
    ids["K"] = None
    commit_file(w, "k.txt", "k-develop\n", "develop edits k")
    sh(w, "checkout", "-q", "-b", "feature/x")
    ids["P"] = commit_file(w, "f.txt", "feature\n", "feat [CU-86zz00002]")
    sh(w, "checkout", "-q", "develop")
    sh(w, "merge", "-q", "--no-ff", "-m", "Merge feature/x into develop", "feature/x")
    ids["develop_before_feature"] = sh(w, "rev-parse", "HEAD^1")
    sh(w, "checkout", "-q", "-b", "fix/open", "main")
    ids["X"] = commit_file(w, "x.txt", "never\n", "open pr")
    sh(w, "checkout", "-q", "-b", "fix/conflict", "v1.0.0")
    ids["K"] = commit_file(w, "k.txt", "k-mine\n", "conflicting")
    sh(w, "checkout", "-q", "main")
    for name in ("develop", "main", "hotfix/v1.0.0", "feature/x", "fix/open", "fix/conflict"):
        ids[name] = sh(w, "rev-parse", name)
    ids["v1.0.1"], ids["v1.1.0"] = sh(w, "rev-parse", "v1.0.1"), sh(w, "rev-parse", "v1.1.0")
    return w, ids


class Fixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="progress-git-")
        cls.work, cls.ids = build_fixture(cls.tmp)
        cls.git = pg.GitMirror(os.path.join(cls.tmp, "mirror", "app.git"), cls.work, cls.work)
        cls.git.ensure()
        cls.git.fetch_if_due(force=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def change(self, key):
        tip = self.ids[key]
        return self.git.first_parent(tip), tip


# ── 單號 ↔ PR ───────────────────────────────────────────
class MatchTest(unittest.TestCase):
    PRS = [{"number": 7315, "title": "fix(supplier): [CU-86zz00015] 繁中", "head": "fix/LeonLi/x"},
           {"number": 7080, "title": "fix", "head": "fix/LeonLi/cu-86ZZ00015-header"},
           {"number": 7100, "title": "chore 86zz00015 mentioned bare", "head": "x"},
           {"number": 1, "title": "[CU-86zz000150] 多一碼", "head": "x"},
           {"number": 2, "title": "x86zz00015 前面黏字", "head": "fix/86zz0001"},
           {"number": 3, "title": "chore(main): release 2.50.2", "head": "release-please--branches--main"}]

    def test_title_branch_case_insensitive_and_near_misses(self):
        got = [p["number"] for p in stg.match_prs("86zz00015", self.PRS)]
        self.assertEqual(got, [7080, 7100, 7315])
        self.assertEqual([p["number"] for p in stg.match_prs("86zz0001", self.PRS)], [2],
                         "少一碼的單號只配到分支剛好是 fix/86zz0001 的那支，不能配到 86zz00015 的 PR")
        self.assertEqual([p["number"] for p in stg.match_prs("86zz000150", self.PRS)], [1], "對照組：多一碼的那張自己配得到")

    def test_bad_ticket_id_matches_nothing(self):
        self.assertEqual(stg.match_prs(".*", self.PRS), [])
        self.assertEqual(stg.match_prs("", self.PRS), [])

    def test_tickets_in_requires_cu_prefix(self):
        self.assertEqual(stg.tickets_in("fix [CU-86zz00013] and cu-86ZZ00020"), ["86zz00013", "86zz00020"])
        self.assertEqual(stg.tickets_in("release 2.46.4 86zz00013"), [], "沒有 CU- 前綴不當單號")


# ── git 包含判定 ────────────────────────────────────────
class ContainsTest(Fixture):
    def test_ancestor(self):
        base, tip = self.change("S")
        self.assertEqual(self.git.contains(base, tip, self.ids["main"]), (True, "ancestor"))

    def test_squash_cherry_pick_is_content_not_ancestor__7315(self):
        base, tip = self.change("S")
        self.assertFalse(self.git.is_ancestor(tip, self.ids["develop"]), "前提：develop 不是祖先關係")
        self.assertEqual(self.git.contains(base, tip, self.ids["develop"]), (True, "content"))

    def test_really_absent(self):
        base, tip = self.change("X")
        self.assertEqual(self.git.contains(base, tip, self.ids["develop"]), (False, "absent"))
        base, tip = self.change("S")
        self.assertEqual(self.git.contains(base, tip, self.ids["v1.0.1"]), (False, "absent"), "#7315 形狀：prod 不含")

    def test_feature_base_pr_reaches_develop_through_merge(self):
        head = self.ids["P"]
        base = self.git.merge_base(self.ids["develop_before_feature"], head)
        self.assertTrue(self.git.contains(base, head, self.ids["develop"])[0])
        self.assertFalse(self.git.contains(base, head, self.ids["main"])[0])

    def test_conflict_is_unknown_not_false(self):
        base, tip = self.change("K")
        self.assertEqual(self.git.contains(base, tip, self.ids["develop"]), (None, "conflict"))

    def test_result_is_cached_by_three_shas(self):
        base, tip = self.change("S")
        self.git.contains(base, tip, self.ids["develop"])
        before = self.git.calls
        self.git.contains(base, tip, self.ids["develop"])
        self.assertEqual(self.git.calls, before, "三個 sha 沒變就不再跑 git")
        self.git.contains(base, tip, self.ids["v1.1.0"])
        self.assertGreater(self.git.calls, before, "對照組：換了 target 會重算")

    def test_tags_and_lines(self):
        self.assertEqual(sorted(t for t, _ in self.git.tags_containing(self.ids["H"])), ["v1.0.1"])
        main_line = self.git.tags_merged_into("refs/heads/main")
        self.assertIn("v1.1.0", main_line)
        self.assertNotIn("v1.0.1", main_line)


class GitGuardTest(unittest.TestCase):
    M = "/m/app.git"

    def test_reads_allowed(self):
        for args in (["rev-parse", "--verify", "--quiet", "x^{commit}"], ["merge-base", "--is-ancestor", "a", "b"],
                     ["merge-tree", "--write-tree", "--no-messages", "--merge-base=a", "b", "c"],
                     ["for-each-ref", "--format=%(refname:short)", "--merged", "refs/heads/main", "refs/tags/v*"],
                     ["cat-file", "-e", "a^{commit}"], ["fetch", "--prune", "--quiet", "origin"],
                     ["config", "remote.origin.url", "ssh://x/y.git"], ["config", "--add", "remote.origin.fetch", pg.REFSPECS[0]]):
            pg.assert_git_allowed(["git", "-C", self.M, *args], self.M)
        pg.assert_git_allowed(["git", "clone", "--bare", "--quiet", "/abs/repo", self.M], self.M)

    def test_writes_rejected(self):
        bad = [["checkout", "main"], ["reset", "--hard", "x"], ["push", "origin", "main"], ["commit", "-m", "x"],
               ["update-ref", "refs/heads/main", "x"], ["tag", "-d", "v1"], ["branch", "-D", "x"], ["gc"],
               ["fetch", "origin", "+refs/heads/*:refs/heads/*"], ["fetch", "--prune", "--quiet", "evil"],
               ["config", "core.hooksPath", "/tmp"], ["merge-tree", "--trivial-merge", "a", "b", "c"],
               ["for-each-ref", "--shell", "refs"], ["rev-parse", "--git-path", "x"]]
        for args in bad:
            with self.assertRaises(pg.GitError, msg=args):
                pg.assert_git_allowed(["git", "-C", self.M, *args], self.M)
        with self.assertRaises(pg.GitError):
            pg.assert_git_allowed(["git", "-C", "/Users/me/example/example-repo", "rev-parse", "HEAD"], self.M)
        with self.assertRaises(pg.GitError):
            pg.assert_git_allowed(["git", "clone", "--bare", "--quiet", "/abs/repo", "/elsewhere"], self.M)

    def test_mirror_runner_goes_through_guard(self):
        ran = []
        g = pg.GitMirror(self.M, runner=lambda cmd, **kw: ran.append(cmd) or types.SimpleNamespace(returncode=0, stdout="", stderr=""))
        with self.assertRaises(pg.GitError):
            g._git("checkout", "main")
        self.assertEqual(ran, [], "被擋的指令一支都不能跑出去")
