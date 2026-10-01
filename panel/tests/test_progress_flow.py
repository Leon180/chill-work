"""變更流向（progress_flow）：A／B／C 三張表、排除規則、停留時間、unknown 路徑。每條規則配對照組。

**不打任何網路**：git 對暫存目錄裡的 fixture repo（commit 時間逐一指定），環境版本直接給 tag 的 sha。

    python3 -m unittest tests/test_progress_flow.py -v
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import progress_flow as pf       # noqa: E402
import progress_git as pg        # noqa: E402

SLUG = "Acme/app"
NOW = pf.parse_iso("2026-09-15T00:00:00Z")


def sh(repo, *args, at="2026-09-10T00:00:00Z"):
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@x", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@x",
               GIT_AUTHOR_DATE=at, GIT_COMMITTER_DATE=at, GIT_CONFIG_GLOBAL="/dev/null")
    out = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, env=env)
    if out.returncode != 0:
        raise RuntimeError(f"git {args}: {out.stderr}")
    return out.stdout.strip()


def put(repo, name, text, msg, at):
    path = os.path.join(repo, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as fh:
        fh.write(text)
    sh(repo, "add", name)
    sh(repo, "commit", "-q", "-m", msg, at=at)
    return sh(repo, "rev-parse", "HEAD")


def merge_into_develop(w, branch, at):
    sh(w, "checkout", "-q", "develop")
    sh(w, "merge", "-q", "--no-ff", "-m", f"Merge {branch} into develop", branch, at=at)
    return sh(w, "rev-parse", "HEAD")


def build(root):
    """main 是 squash（每支 PR 一個 commit）；develop 用 cherry-pick／merge 拿內容。時間都是 UTC。"""
    w = os.path.join(root, "work")
    os.makedirs(w)
    sh(w, "init", "-q", "-b", "main")
    ids = {"c0": put(w, "k.txt", "k0\n", "c0", "2026-09-10T00:00:00Z")}
    sh(w, "tag", "v1.0.0")
    sh(w, "branch", "develop")
    sh(w, "branch", "hotfix/v1.0.0")
    sh(w, "checkout", "-q", "develop")
    ids["D_pre"] = put(w, "pre.txt", "pre\n", "develop 先有 pre", "2026-09-10T01:00:00Z")
    ids["D_k"] = put(w, "k.txt", "k-dev\n", "develop 改 k", "2026-09-10T03:00:00Z")
    sh(w, "checkout", "-q", "main")
    ids["A4"] = put(w, "pre.txt", "pre\n", "A4：develop 早就有", "2026-09-10T02:00:00Z")
    ids["A1"] = put(w, "a1.txt", "a1\n", "A1：之後由 develop PR #50 帶進（30h）", "2026-09-10T10:00:00Z")
    ids["A2"] = put(w, "a2.txt", "a2\n", "A2：develop 一直沒有", "2026-09-10T11:00:00Z")
    ids["A3"] = put(w, "a3.txt", "a3\n", "A3：本機 merge 直接推（2h）", "2026-09-10T12:00:00Z")
    ids["GH"] = put(w, ".github/workflows/x.yml", "on: push\n", "ci：只改 .github", "2026-09-10T12:10:00Z")
    ids["RP"] = put(w, "CHANGELOG.md", "## 1.1.0\n", "chore(main): release 1.1.0", "2026-09-10T12:20:00Z")
    ids["LB"] = put(w, "lb.txt", "main only\n", "帶 sync-develop: n/a", "2026-09-10T12:30:00Z")
    ids["AK"] = put(w, "k.txt", "k-main\n", "AK：與 develop 衝突", "2026-09-10T12:40:00Z")
    sh(w, "tag", "v1.1.0")
    # A3：本機 cherry-pick 後 merge --no-ff 推上 develop（沒有 PR）
    sh(w, "checkout", "-q", "-b", "local/a3", ids["D_k"])
    sh(w, "cherry-pick", ids["A3"], at="2026-09-10T13:50:00Z")
    ids["D_a3"] = merge_into_develop(w, "local/a3", "2026-09-10T14:00:00Z")
    # A1：develop PR #50（sync/a1）09-11 16:00 合併
    sh(w, "checkout", "-q", "-b", "sync/a1", "develop")
    sh(w, "cherry-pick", ids["A1"], at="2026-09-11T15:00:00Z")
    ids["D_a1"] = merge_into_develop(w, "sync/a1", "2026-09-11T16:00:00Z")
    # hotfix 線：H 與 A1 同內容（hotfix 帶上 prod）、H2 只在 hotfix（沒回 main 線）
    sh(w, "checkout", "-q", "hotfix/v1.0.0")
    ids["H"] = put(w, "a1.txt", "a1\n", "H：A1 的 hotfix", "2026-09-11T00:00:00Z")
    ids["H2"] = put(w, "h2.txt", "h2\n", "H2：只在 hotfix", "2026-09-11T01:00:00Z")
    sh(w, "tag", "v1.0.1")
    # C：base main 的 PR 沒合，但分支被 merge 進 develop；X：base main、哪都沒有（對照）
    sh(w, "checkout", "-q", "-b", "fix/c", "v1.0.0")
    ids["Cc"] = put(w, "c.txt", "c\n", "C：只合了 develop", "2026-09-12T00:00:00Z")
    ids["D_c"] = merge_into_develop(w, "fix/c", "2026-09-12T01:00:00Z")
    sh(w, "checkout", "-q", "-b", "fix/x", "main")
    ids["X"] = put(w, "x.txt", "x\n", "X：開著、哪都沒有", "2026-09-12T02:00:00Z")
    sh(w, "checkout", "-q", "-b", "fix/kc", "v1.0.0")
    ids["KC"] = put(w, "k.txt", "k-open\n", "KC：開著、與 develop 衝突", "2026-09-12T03:00:00Z")
    sh(w, "checkout", "-q", "main")
    for name in ("develop", "main", "v1.0.1", "v1.1.0"):
        ids[name] = sh(w, "rev-parse", name)
    return w, ids


def pr(number, base, merged_sha="", head_sha="", merged_at="", title="t", head="", labels=(), state="closed",
       updated="2026-09-14T00:00:00Z"):
    return {"number": number, "title": title, "state": state, "merged": bool(merged_sha), "merged_at": merged_at,
            "base": base, "head": head or f"fix/{number}", "head_sha": head_sha, "merge_commit_sha": merged_sha,
            "created_at": "2026-09-09T00:00:00Z", "updated_at": updated, "labels": list(labels)}


class FlowFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="progress-flow-")
        cls.work, cls.ids = build(cls.tmp)
        cls.git = pg.GitMirror(os.path.join(cls.tmp, "mirror", "app.git"), cls.work, cls.work)
        cls.git.ensure()
        cls.git.fetch_if_due(force=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def env(self, **over):
        i = self.ids
        base = {"develop": i["develop"], "main": i["main"], "main_line_tags": self.git.tags_merged_into("refs/heads/main"),
                "test": {"sha": i["v1.1.0"], "version": "1.1.0"}, "stg": {"error": "視窗內沒有讀得出版本的成功 Deploy to stg K8s"},
                "prod": {"sha": i["v1.0.1"], "version": "1.0.1"}}
        return {**base, **over}

    def prs(self):
        i = self.ids
        m = lambda n, key, at, **kw: pr(n, "main", i[key], i[key], at, **kw)   # noqa: E731
        return [m(1, "A1", "2026-09-10T10:00:00Z", title="A1"), m(2, "A2", "2026-09-10T11:00:00Z", title="A2"),
                m(3, "A3", "2026-09-10T12:00:00Z", title="A3"), m(4, "A4", "2026-09-10T02:00:00Z", title="A4"),
                m(5, "GH", "2026-09-10T12:10:00Z", title="ci: x"),
                m(6, "RP", "2026-09-10T12:20:00Z", title="chore(main): release 1.1.0", head="release-please--branches--main"),
                m(7, "LB", "2026-09-10T12:30:00Z", title="main only", labels=["Sync-Develop: N/A"]),
                m(8, "AK", "2026-09-10T12:40:00Z", title="AK"),
                pr(50, "develop", i["D_a1"], i["D_a1"], "2026-09-11T16:00:00Z", title="sync A1"),
                pr(60, "hotfix/v1.0.0", i["H"], i["H"], "2026-09-11T00:00:00Z", title="H"),
                pr(61, "hotfix/v1.0.0", i["H2"], i["H2"], "2026-09-11T01:00:00Z", title="H2"),
                pr(70, "main", head_sha=i["Cc"], title="C", head="fix/c", state="open"),
                pr(71, "main", head_sha=i["X"], title="X", head="fix/x", state="open"),
                pr(80, "main", "f" * 40, "f" * 40, "2026-09-12T00:00:00Z", title="mirror 沒有"),
                pr(90, "main", i["A2"], i["A2"], "2026-08-01T00:00:00Z", title="視窗外")]

    def flow(self, env=None, prs=None, memo=None, **kw):
        return pf.compute(prs or self.prs(), env or self.env(), self.git, {} if memo is None else memo, NOW, SLUG, **kw)


class TableATest(FlowFixture):
    def test_only_the_pr_develop_never_got_is_listed(self):
        a = {r["number"]: r for r in self.flow()["A"]}
        self.assertEqual(sorted(a), [2, 8], "A2 沒進；AK 判不出也照列（unknown）")
        self.assertEqual(a[2]["develop"]["state"], "pending")
        self.assertEqual((a[2]["lag"]["kind"], a[2]["lag"]["over"]), ("waiting", True))
        self.assertEqual(a[2]["lag"]["lag_s"], NOW - pf.parse_iso("2026-09-10T11:00:00Z"))

    def test_squash_then_cherry_pick_counts_as_in_develop(self):
        out = self.flow()
        self.assertNotIn(1, [r["number"] for r in out["A"]], "A1 在 main 是 squash、develop 是 cherry-pick：內容比對算已含")
        self.assertNotIn(3, [r["number"] for r in out["A"]])

    def test_conflict_is_unknown_with_reason_not_false(self):
        ak = next(r for r in self.flow()["A"] if r["number"] == 8)
        self.assertEqual(ak["develop"]["state"], "unknown")
        self.assertIn("衝突", ak["develop"]["reason"])
        self.assertIsNone(ak["lag"], "判不出就不算停留時間")

    def test_sibling_develop_pr_is_a_hint_not_a_verdict(self):
        sib = pr(51, "develop", self.ids["D_c"], self.ids["D_c"], "2026-09-12T01:00:00Z", title="merge(develop): A2（#2） (#51)")
        a = {r["number"]: r for r in self.flow(prs=self.prs() + [sib])["A"]}
        self.assertEqual((a[2]["mentioned_by"], a[2]["develop"]["state"]), ([51], "pending"), "線索不改判定")
        self.assertEqual(a[8]["mentioned_by"], [], "對照組：沒人提到")

    def test_mentions_boundaries(self):
        prs = [{"number": 10, "merged": True, "base": "develop", "title": "sync (#7486) and #74860 (#10)"},
               {"number": 11, "merged": True, "base": "main", "title": "(#7486)"},
               {"number": 12, "merged": False, "base": "develop", "title": "(#7486)"}]
        self.assertEqual(pf.mentions_index(prs), {7486: [10], 74860: [10]}, "自己的號碼不算；base main／沒合併的不算")
        self.assertNotIn(748, pf.mentions_index(prs), "#7486 不會配到 #748")

    def test_missing_commit_goes_to_unknown_list(self):
        unk = {r["number"]: r["reason"] for r in self.flow()["unknown"]}
        self.assertIn("mirror 裡沒有 merge commit", unk[80])

    def test_window(self):
        out = self.flow()
        self.assertNotIn(90, [r["number"] for r in out["A"] + out["unknown"] + out["excluded"]], "視窗外的不算")
        wide = pf.compute([pr(90, "main", self.ids["A2"], self.ids["A2"], "2026-08-01T00:00:00Z")], self.env(), self.git, {}, NOW, SLUG, days=60)
        self.assertEqual([r["number"] for r in wide["A"]], [90], "對照組：視窗放大就算")


class LagTest(FlowFixture):
    def test_arrival_by_develop_pr_is_that_prs_merge_time_and_over_threshold(self):
        slow = {r["number"]: r for r in self.flow()["slow"]}
        self.assertEqual(list(slow), [1], "只有 A1（30h）超過 24h")
        self.assertEqual((slow[1]["arrival"]["kind"], slow[1]["arrival"]["by"]), ("pr_merged", 50))
        self.assertEqual(slow[1]["lag"]["lag_s"], 30 * 3600)

    def test_threshold_is_configurable(self):
        self.assertEqual([r["number"] for r in self.flow(lag_hours=48)["slow"]], [], "門檻 48h：30h 不標")
        slow = {r["number"]: r for r in self.flow(lag_hours=1)["slow"]}
        self.assertEqual(sorted(slow), [1, 3], "門檻 1h：A3（2h）也標")
        self.assertEqual((slow[3]["arrival"]["kind"], slow[3]["lag"]["lag_s"]), ("commit_time", 2 * 3600), "沒有 PR：commit 時間（下限）")

    def test_before_main_is_zero_and_never_flagged(self):
        memo = {}
        self.flow(memo=memo, lag_hours=1)
        self.assertEqual(memo["develop"][self.ids["A4"]]["kind"], "before_main")
        self.assertEqual(pf.lag_of("2026-09-10T02:00:00Z", memo["develop"][self.ids["A4"]], NOW, 1), {"lag_s": 0, "kind": "before_main", "over": False})

    def test_memo_skips_recompute(self):
        memo = {}
        self.flow(memo=memo)
        before = self.git.calls
        self.flow(memo=memo)
        again = self.git.calls - before
        self.assertLess(again, 60, "已到 develop 的不再二分")

    def test_lower_bound_only_flags_when_certain(self):
        arr = {"at": "2026-09-10T12:30:00Z", "kind": "commit_time"}
        self.assertFalse(pf.lag_of("2026-09-10T12:00:00Z", arr, NOW, 3600)["over"], "下限 30 分鐘 < 1h：不宣稱超過")
        self.assertTrue(pf.lag_of("2026-09-10T10:00:00Z", arr, NOW, 3600)["over"], "下限 2.5h > 1h：真值只會更大")


class TableBTest(FlowFixture):
    def test_release_tag_prs_with_env_states(self):
        b = {r["number"]: r for r in self.flow()["B"]}
        self.assertEqual(b[1]["release"], "v1.1.0（main 線）")
        self.assertEqual({k: v["state"] for k, v in b[1]["envs"].items()}, {"test": "done", "stg": "unknown", "prod": "done"},
                         "A1 由 hotfix H 帶上 prod（內容比對）；stg 讀不到是 unknown 不是 false")
        self.assertIn("內容已含", b[1]["envs"]["prod"]["detail"])
        self.assertIn("Deploy to stg K8s", b[1]["envs"]["stg"]["reason"])
        self.assertEqual(b[2]["envs"]["prod"]["state"], "pending", "對照組：A2 沒有 hotfix，prod 不含")

    def test_hotfix_line_pr_not_back_in_main_line(self):
        b = {r["number"]: r for r in self.flow()["B"]}
        self.assertEqual(b[61]["release"], "v1.0.1（hotfix 線）")
        self.assertEqual((b[61]["envs"]["prod"]["state"], b[61]["envs"]["test"]["state"]), ("done", "pending"),
                         "H2 在 prod，但 test 跑的 main 線 1.1.0 沒有")
        self.assertEqual(b[60]["envs"]["test"]["state"], "done", "對照組：H 的內容 main 線本來就有（A1）")

    def test_all_envs_have_it_is_not_listed(self):
        i = self.ids
        env = self.env(stg={"sha": i["v1.1.0"], "version": "1.1.0"})
        self.assertNotIn(1, [r["number"] for r in self.flow(env=env)["B"]], "三個環境都含：不列")

    def test_untagged_and_develop_base_are_not_in_b(self):
        nums = [r["number"] for r in self.flow()["B"]]
        self.assertNotIn(50, nums, "base develop 不走 release")
        self.assertNotIn(71, nums)


class TableCTest(FlowFixture):
    def test_develop_has_it_main_does_not(self):
        c = {r["number"]: r for r in self.flow()["C"]}
        self.assertEqual(list(c), [70])
        self.assertEqual((c[70]["develop"]["state"], c[70]["main"]["state"]), ("done", "pending"))

    def test_negative_control_open_pr_nowhere(self):
        self.assertNotIn(71, [r["number"] for r in self.flow()["C"]], "X 哪都沒有：不是「只合了 develop」")

    def test_unverifiable_goes_to_unknown_list_not_c(self):
        gone = pr(72, "main", head_sha="e" * 40, title="分支刪了", state="closed")
        out = self.flow(prs=self.prs() + [gone])
        self.assertNotIn(72, [r["number"] for r in out["C"]], "develop 含不含判不出：不宣稱是 C")
        unk = {r["number"]: r for r in out["unknown"]}
        self.assertEqual(unk[72]["table"], "C")
        self.assertIn("分支可能已刪", unk[72]["reason"])

    def test_develop_conflict_is_unknown_not_c(self):
        i = self.ids
        conflict = pr(73, "main", head_sha=i["KC"], title="KC", head="fix/kc", state="open")   # k.txt 與 develop 衝突
        out = self.flow(prs=[conflict])
        self.assertEqual((out["C"], out["unknown"][0]["table"]), ([], "C"))
        self.assertIn("衝突", out["unknown"][0]["reason"])

    def test_feature_base_prs_are_out_of_scope(self):
        out = self.flow(prs=[pr(74, "feature/x", "f" * 40, "f" * 40, "2026-09-12T00:00:00Z")])
        self.assertEqual(out["unknown"], [], "base feature 的 PR 不屬於任何一張表，mirror 缺 commit 也不列")


class ExclusionTest(FlowFixture):
    def test_rules_and_where_they_land(self):
        ex = {(r["number"], r["table"]): r["rule"] for r in self.flow()["excluded"]}
        self.assertEqual(ex[(5, "A")], "github_only")
        self.assertEqual(ex[(6, "A")], "release_pr")
        self.assertEqual(ex[(7, "A")], "label_na")
        self.assertIn((6, "B"), ex, "Release PR 也不列在 B")
        self.assertNotIn((7, "B"), ex, "label 只管 develop 同步：B 照列")
        self.assertIn(7, [r["number"] for r in self.flow()["B"]])

    def test_pure_rules(self):
        base = {"title": "fix", "head": "fix/x", "labels": []}
        self.assertIsNone(pf.exclusion(base, ["a.go"], "A"), "預設全部都要同步")
        self.assertIsNone(pf.exclusion(base, [".github/x.yml", "a.go"], "A"), "混了別的檔就不排除")
        self.assertIsNone(pf.exclusion(base, None, "A"), "讀不到檔案清單：不套 github_only")
        self.assertIsNone(pf.exclusion(base, [], "A"), "空的變更不算只改 .github")
        self.assertEqual(pf.exclusion(base, [".github/workflows/ci.yml"], "B")[0], "github_only")
        self.assertEqual(pf.exclusion({**base, "head": "release-please--branches--main"}, ["x"], "C")[0], "release_pr")
        self.assertIsNone(pf.exclusion({**base, "title": "chore(develop): release 1.0"}, ["x"], "A"), "只認 chore(main): release")
        self.assertIsNone(pf.exclusion({**base, "labels": ["sync-develop"]}, ["x"], "A"), "label 要完全相同")
        self.assertIsNone(pf.exclusion({**base, "labels": ["sync-develop: n/a"]}, ["x"], "B"))

    def test_rules_table_is_the_single_source(self):
        self.assertEqual([k for k, _, _ in pf.EXCLUSIONS], ["release_pr", "github_only", "label_na"])


class GitGuardTest(unittest.TestCase):
    def test_new_read_commands_allowed_and_writers_still_blocked(self):
        m = "/tmp/m.git"
        pg.assert_git_allowed(["git", "-C", m, "rev-list", "--first-parent", "--timestamp", "--since=1757462400", "refs/heads/develop"], m)
        pg.assert_git_allowed(["git", "-C", m, "diff-tree", "-r", "--name-only", "--no-commit-id", "a" * 40, "b" * 40], m)
        for bad in (["diff-tree", "--output=/tmp/x", "a", "b"], ["rev-list", "--all", "--output=/tmp/x"], ["update-ref", "x", "y"]):
            with self.assertRaises(pg.GitError, msg=bad):
                pg.assert_git_allowed(["git", "-C", m, *bad], m)


if __name__ == "__main__":
    unittest.main()
