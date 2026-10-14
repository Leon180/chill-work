"""worktree_sweep：判定規則（純函式）＋用真的暫存 git repo 跑 gather（只讀）。

  python3 test_worktree_sweep.py
"""
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import worktree_sweep as ws  # noqa: E402

PORCELAIN = """worktree /r
HEAD aaa
branch refs/heads/develop

worktree /r/.claude/worktrees/is7752
HEAD bbb
branch refs/heads/fix/x
locked claude session is7752 (pid 64836 start Wed Oct 14 06:20:46 2026)

worktree /h/.claude/jobs/82b334bb/tmp/verify7822
HEAD ccc
detached

worktree /r/.claude/worktrees/gone
HEAD ddd
branch refs/heads/old
prunable gitdir file points to non-existent location
"""


def facts(**kw):
    base = {"main": False, "exists": True, "locked": None, "lock_alive": False, "prunable": None,
            "sessions": ["abcd1234"], "closed": True, "unpushed": 0, "tracked_changes": 0, "untracked": []}
    return {**base, **kw}


class ParseTest(unittest.TestCase):
    def test_porcelain(self):
        rows = ws.parse_worktrees(PORCELAIN)
        self.assertEqual([r["main"] for r in rows], [True, False, False, False])
        self.assertIn("pid 64836", rows[1]["locked"])
        self.assertTrue(rows[2]["detached"])
        self.assertTrue(rows[3]["prunable"])
        self.assertEqual(rows[1]["branch"], "fix/x")

    def test_sessions_from_intent_and_job_path(self):
        rows = ws.parse_worktrees(PORCELAIN)
        intent = {"9342a06b": {"slug": "is7752"}, "11112222": {"slug": "other"}}
        self.assertEqual(ws.sessions_for(rows[1], intent), ["9342a06b"])
        self.assertEqual(ws.sessions_for(rows[2], intent), ["82b334bb"])

    def test_split_status(self):
        self.assertEqual(ws.split_status(" M a.go\n?? REPORT-x.md\n?? bin/out\n!! CLAIMS.jsonl\n!! graft/\n"),
                         (1, ["REPORT-x.md", "bin/out"], ["CLAIMS.jsonl", "graft/"]))

    def test_ignored_reports_are_archived_ignored_junk_is_not_blocking(self):
        """2026-10-14 實查的形狀：報告被 gitignore 了。remove 會默默刪掉，所以一定要進封存清單。"""
        verdict, _, archive = ws.decide(facts(ignored=["STATUS-chillwork.md", "CLAIMS.jsonl", "graft/", "bin/app"]))
        self.assertEqual(verdict, "remove")
        self.assertEqual(archive, ["STATUS-chillwork.md", "CLAIMS.jsonl"])


class DecideTest(unittest.TestCase):
    def test_remove_only_when_everything_holds(self):
        verdict, _, archive = ws.decide(facts(untracked=["REPORT-a.md", "CLAIMS.jsonl", "notes/x.md"]))
        self.assertEqual(verdict, "remove")
        self.assertEqual(archive, ["REPORT-a.md", "CLAIMS.jsonl", "notes/x.md"])

    def test_each_rule_keeps(self):
        cases = {"session 還沒結案": facts(closed=False), "對不到 session": facts(sessions=[], closed=False),
                 "只在本機": facts(unpushed=2), "未提交": facts(tracked_changes=1),
                 "活著的 session 鎖住": facts(locked="claude session x (pid 1)", lock_alive=True),
                 "算不出": facts(unpushed=None), "讀不到 git status": facts(tracked_changes=None)}
        for needle, f in cases.items():
            with self.subTest(needle=needle):
                verdict, reasons, _ = ws.decide(f)
                self.assertEqual(verdict, "keep")
                self.assertTrue(any(needle in r for r in reasons), reasons)

    def test_other_untracked_means_manual(self):
        verdict, reasons, archive = ws.decide(facts(untracked=["REPORT.md", "build/app.bin"]))
        self.assertEqual(verdict, "manual")
        self.assertIn("build/app.bin", reasons[0])
        self.assertEqual(archive, ["REPORT.md"])

    def test_stale_lock_alone_is_manual(self):
        verdict, reasons, _ = ws.decide(facts(locked="claude session x (pid 99999)", lock_alive=False))
        self.assertEqual(verdict, "manual")
        self.assertIn("stale", reasons[0])

    def test_main_and_prunable(self):
        self.assertEqual(ws.decide(facts(main=True))[0], "keep")
        self.assertEqual(ws.decide(facts(prunable="gone"))[0], "prune")


class GatherTest(unittest.TestCase):
    """真的 git repo＋三個 worktree（只讀地 gather，不刪任何東西）。"""

    def git(self, *args, cwd=None):
        subprocess.run(["git", *args], cwd=cwd or self.repo, check=True, capture_output=True,
                       env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                            "GIT_COMMITTER_EMAIL": "t@t"})

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.remote = os.path.join(self.tmp.name, "remote.git")
        self.repo = os.path.join(self.tmp.name, "repo")
        subprocess.run(["git", "init", "-q", "--bare", self.remote], check=True)
        os.makedirs(self.repo)
        self.git("init", "-q", "-b", "develop")
        with open(os.path.join(self.repo, "a.txt"), "w") as handle:
            handle.write("a\n")
        self.git("add", "a.txt")
        self.git("commit", "-q", "-m", "init")
        self.git("remote", "add", "origin", self.remote)
        self.git("push", "-q", "origin", "develop")
        wt = os.path.join(self.repo, ".claude", "worktrees")
        for name in ("clean", "local", "dirty"):
            self.git("worktree", "add", "-q", "-b", f"b-{name}", os.path.join(wt, name))
        with open(os.path.join(wt, "clean", "REPORT-x.md"), "w") as handle:
            handle.write("# 報告\n")
        # 被忽略的報告（chillwork 實際的形狀）：worktree 共用主 repo 的 info/exclude
        with open(os.path.join(self.repo, ".git", "info", "exclude"), "a") as handle:
            handle.write("STATUS-*.md\n")
        with open(os.path.join(wt, "clean", "STATUS-y.md"), "w") as handle:
            handle.write("# 被忽略的報告\n")
        with open(os.path.join(wt, "local", "b.txt"), "w") as handle:
            handle.write("b\n")
        self.git("add", "b.txt", cwd=os.path.join(wt, "local"))
        self.git("commit", "-q", "-m", "local only", cwd=os.path.join(wt, "local"))
        with open(os.path.join(wt, "dirty", "a.txt"), "a") as handle:
            handle.write("changed\n")

    def test_gather_verdicts(self):
        intent = {"aaaa0001": {"slug": "clean"}, "aaaa0002": {"slug": "local"}, "aaaa0003": {"slug": "dirty"}}
        closed = {"aaaa0001", "aaaa0002", "aaaa0003"}
        rows = {os.path.basename(r["path"]): r for r in ws.gather(self.repo, intent, closed, with_size=False)}
        self.assertEqual(rows["repo"]["verdict"], "keep")                   # 主 checkout
        self.assertEqual(rows["clean"]["verdict"], "remove", rows["clean"]["reasons"])
        self.assertEqual(sorted(rows["clean"]["archive"]), ["REPORT-x.md", "STATUS-y.md"])   # 被忽略的報告也在
        self.assertEqual(rows["local"]["verdict"], "keep")
        self.assertIn("只在本機", rows["local"]["reasons"][0])
        self.assertEqual(rows["dirty"]["verdict"], "keep")
        self.assertTrue(any("未提交" in r for r in rows["dirty"]["reasons"]))
        # 對照：同一個乾淨的 worktree，session 沒結案就 keep
        again = {os.path.basename(r["path"]): r for r in ws.gather(self.repo, intent, set(), with_size=False)}
        self.assertEqual(again["clean"]["verdict"], "keep")

    def test_apply_archives_then_removes_only_approved_and_still_remove(self):
        """暫存 repo 裡實測：核可的 clean 被封存（含被忽略的報告）後移除；
        核可後才變 dirty 的不刪；沒核可的不刪；git worktree remove 不加 --force。"""
        intent = {"aaaa0001": {"slug": "clean"}, "aaaa0002": {"slug": "local"}, "aaaa0003": {"slug": "dirty"}}
        closed = {"aaaa0001", "aaaa0002", "aaaa0003"}
        # git 回的是 realpath（macOS 的 /var → /private/var）；實際使用時核可清單來自同一份 git 輸出，所以一致
        wt = os.path.join(os.path.realpath(self.repo), ".claude", "worktrees")
        approved = {os.path.join(wt, "clean"), os.path.join(wt, "dirty")}      # dirty：假裝核可時還是乾淨的
        rows = ws.gather(self.repo, intent, closed, with_size=False)
        dest_root = os.path.join(self.tmp.name, "archive")
        puts = []
        result = ws.apply(self.repo, rows, approved, dest_root, "20261014",
                          put=lambda body, name, rel: puts.append((name, rel)) or f"[mail x] {rel}")
        removed = [os.path.basename(r["path"]) for r in result["removed"]]
        self.assertEqual(removed, ["clean"], result["failed"])
        self.assertFalse(os.path.exists(os.path.join(wt, "clean")))
        archived = os.path.join(dest_root, "clean-20261014")
        self.assertTrue(os.path.isfile(os.path.join(archived, "REPORT-x.md")))
        self.assertTrue(os.path.isfile(os.path.join(archived, "STATUS-y.md")))      # 被忽略的報告也封存了
        self.assertEqual(sorted(rel for _, rel in puts), ["REPORT-x.md", "STATUS-y.md"])
        why = {os.path.basename(e["path"]): e["why"] for e in result["excluded"]}
        self.assertIn("狀態變了", why["dirty"])                                    # 核可後變了 → 排除
        self.assertTrue(os.path.isdir(os.path.join(wt, "dirty")))
        self.assertTrue(os.path.isdir(os.path.join(wt, "local")))                  # 沒核可 → 不動
        self.assertEqual(result["prune"], "ok")

    def test_apply_skips_removal_when_archive_fails(self):
        intent = {"aaaa0001": {"slug": "clean"}}
        rows = [r for r in ws.gather(self.repo, intent, {"aaaa0001"}, with_size=False) if r["path"].endswith("clean")]
        rows[0]["archive"] = rows[0]["archive"] + ["MISSING-REPORT.md"]           # 封存清單裡有一份不見了
        result = ws.apply(self.repo, rows, {rows[0]["path"]}, os.path.join(self.tmp.name, "a"), "x")
        self.assertEqual(result["removed"], [])
        self.assertIn("不見了", result["failed"][0]["why"])
        self.assertTrue(os.path.isdir(rows[0]["path"]))                            # 封存失敗 → 不刪

    def test_render_has_summary_and_rows(self):
        rows = ws.gather(self.repo, {}, set(), with_size=False)
        text = ws.render(rows, self.repo)
        self.assertIn("| keep |", text)
        self.assertIn("對不到 session", text)


if __name__ == "__main__":
    unittest.main()
