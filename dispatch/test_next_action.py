#!/usr/bin/env python3
"""next_action.py 端到端測試：暫存 HOME、假 repo（本機 bare origin）、stub `gh` 與 stub `verify.py`。

  python3 test_next_action.py            跑全部案例
  python3 test_next_action.py --mutate   另外跑突變：每個突變都必須讓預期案例失敗

**不碰網路、不碰真的 gh**：PATH 只放 stub 目錄與系統目錄，開跑前斷言 `gh` 解析到 stub；
origin 的 url 寫成真的 GitHub 形狀，再用 repo 本地的 `url.<bare>.insteadOf` 導到暫存 bare repo。
fixture 建遠端狀態一律用 `git fetch` 寫進 bare repo，不用 push。
風格沿用 2026-09-15-dispatch-wake-stuck/out/test_wake_stuck.py。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
JID = "ab12cd34"
EMAIL = "leon@example.com"
BRANCH = "fix/LeonLi/TICKET-1-rounding"
TRIP_URL = "git@github.com:example-org/example-repo.git"
PANEL_URL = "git@github.com:example-org/chill-work.git"

GH_STUB = r"""#!/bin/bash
printf '%s\n' "$*" >> "$FIX/gh.log"
key="$1-$2"
[ -f "$FIX/gh.$key.err" ] && cat "$FIX/gh.$key.err" >&2
[ -f "$FIX/gh.$key.out" ] && cat "$FIX/gh.$key.out"
exit "$(cat "$FIX/gh.$key.rc" 2>/dev/null || echo 0)"
"""

VERIFY_STUB = r"""import os, sys
fix = os.environ["FIX"]
open(os.path.join(fix, "verify.log"), "a").write(" ".join(sys.argv[1:]) + "\n")
try:
    mode = open(os.path.join(fix, "verify.mode")).read().strip()
except FileNotFoundError:
    mode = "ok"
if mode == "crash":
    raise RuntimeError("verify 自己壞掉")
out = {"ok": ("  相符 3　不符 0　驗不動 0", 0), "bad": ("  相符 2　不符 1　驗不動 0", 1),
       "noclaims": ("❌ 沒有 CLAIMS.jsonl", 2), "unchecked": ("  相符 2　不符 0　驗不動 1", 0),
       "garbled": ("???", 0)}[mode]
print(out[0]); sys.exit(out[1])
"""

GH_VERBS = {"pr view", "pr list", "pr checks"}


def _write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)
    if mode:
        os.chmod(path, mode)


def git(cwd, *args):
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "HOME": cwd, "GIT_TERMINAL_PROMPT": "0"}
    proc = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, env=env)
    if proc.returncode != 0:
        raise RuntimeError(f"fixture git {args} 失敗：{proc.stderr}")
    return proc.stdout.strip()


class World:
    """一個假 HOME：skill 目錄（next_action.py＋stub verify.py）、job、worktree、bare origin、stub gh。"""

    def __init__(self, sources, url=TRIP_URL):
        self.home = tempfile.mkdtemp(prefix="next-action-")
        self.fix = os.path.join(self.home, "fix")
        self.bin = os.path.join(self.home, "bin")
        self.skill = os.path.join(self.home, ".claude", "skills", "dispatch")
        for name, text in sources.items():
            _write(os.path.join(self.skill, name), text, 0o755)
        _write(os.path.join(self.skill, "verify.py"), VERIFY_STUB)
        _write(os.path.join(self.skill, "verify_rules.py"), _read("verify_rules.py"))   # K-2b：next_action 的相依
        # F4：擁有者／PR 作者／面板 repo 從 config 讀（2026-10-14 前是寫死的常數）；用 tracked 範本當 fixture
        _write(os.path.join(self.skill, "config.py"), _read("config.py"))
        _write(os.path.join(self.skill, "config.json"), _read("config.example.json"))
        _write(os.path.join(self.bin, "gh"), GH_STUB, 0o755)
        os.makedirs(self.fix)
        self._repos(url)
        _write(os.path.join(self.home, ".claude", "jobs", JID, "state.json"),
               json.dumps({"worktreePath": self.wt, "name": "測試貓"}))
        _write(os.path.join(self.wt, "CLAIMS.jsonl"), '{"kind":"clean_worktree","path":"x"}\n')

    def _repos(self, url):
        self.seed, self.bare, self.wt = (os.path.join(self.home, n) for n in ("seed", "origin.git", "wt"))
        os.makedirs(self.seed)
        git(self.seed, "init", "-q", "-b", "main")
        self._identity(self.seed)
        _write(os.path.join(self.seed, "a.txt"), "base\n")
        git(self.seed, "add", "a.txt")
        git(self.seed, "commit", "-qm", "base")
        git(self.seed, "branch", "develop")
        subprocess.run(["git", "clone", "-q", "--bare", self.seed, self.bare], check=True,
                       capture_output=True)
        subprocess.run(["git", "clone", "-q", self.bare, self.wt], check=True, capture_output=True)
        self._identity(self.wt)
        git(self.wt, "config", "remote.origin.url", url)
        git(self.wt, "config", f"url.{self.bare}.insteadOf", url)
        git(self.wt, "checkout", "-qb", BRANCH)
        self.head = self.commit("b.txt", "work\n")

    def _identity(self, repo):
        git(repo, "config", "user.email", EMAIL)
        git(repo, "config", "user.name", "Leon")

    def commit(self, name, text, email=None):
        _write(os.path.join(self.wt, name), text)
        git(self.wt, "add", name)
        extra = ["-c", f"user.email={email}"] if email else []
        git(self.wt, *extra, "commit", "-qm", f"edit {name}")
        return git(self.wt, "rev-parse", "HEAD")

    def remote_set(self, branch, ref):
        """把 worktree 的 ref 放到 bare origin 的 branch（fetch 寫入，不是 push），再 fetch 回來。"""
        git(self.bare, "fetch", "-q", self.wt, f"+{ref}:refs/heads/{branch}")
        git(self.wt, "fetch", "-q", "origin")

    def config(self, drop=(), put=None):
        """改 skill 目錄的 config.json：drop 是要拿掉的點號路徑、put 是 {點號路徑: 值}；drop=None 表示整份 config.json 不在。"""
        path = os.path.join(self.skill, "config.json")
        if drop is None:
            os.remove(path)
            return
        cfg = json.loads(_read("config.example.json"))
        for dotted in drop:
            *parents, leaf = dotted.split(".")
            node = cfg
            for part in parents:
                node = node[part]
            node.pop(leaf, None)
        for dotted, value in (put or {}).items():
            *parents, leaf = dotted.split(".")
            node = cfg
            for part in parents:
                node = node.setdefault(part, {})
            node[leaf] = value
        _write(path, json.dumps(cfg, ensure_ascii=False))

    def na(self, *actions, summary=None, **top):
        doc = {"version": 1, "actions": list(actions), **top}
        if summary is not None:
            doc["summary"] = summary
        _write(os.path.join(self.wt, "NEXT_ACTION.json"), json.dumps(doc, ensure_ascii=False))

    def act(self, action, **fields):
        base = {"action": action, "repo": "example-org/example-repo", "branch": BRANCH,
                "head_sha": self.head, "claims_ref": "CLAIMS.jsonl"}
        return {**base, **fields}

    def gh(self, key, out=None, rc=0, err=None):
        for suffix, value in (("out", out), ("err", err)):
            if value is not None:
                _write(os.path.join(self.fix, f"gh.{key}.{suffix}"),
                       value if isinstance(value, str) else json.dumps(value))
        _write(os.path.join(self.fix, f"gh.{key}.rc"), str(rc))

    def verify(self, mode):
        _write(os.path.join(self.fix, "verify.mode"), mode)

    def env(self):
        path = os.pathsep.join([self.bin, os.path.dirname(shutil.which("python3")),
                                "/usr/bin", "/bin", "/usr/sbin", "/sbin"])
        return {"HOME": self.home, "FIX": self.fix, "LANG": "en_US.UTF-8", "PATH": path,
                "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}

    def run(self, jid=JID, *extra):
        env = self.env()
        if shutil.which("gh", path=env["PATH"]) != os.path.join(self.bin, "gh"):
            raise SystemExit("中止：gh 沒有解析到 stub")
        proc = subprocess.run([sys.executable, os.path.join(self.skill, "next_action.py"), "check", jid,
                               *extra], env=env, capture_output=True, text=True, timeout=120)
        self.rc, self.out, self.err = proc.returncode, proc.stdout, proc.stderr
        try:
            self.result = json.loads(proc.stdout)
        except ValueError:
            self.result = None
        return self

    def rule(self, name, index=None):
        hits = [r for r in self.result["rules"] if r["rule"] == name
                and (index is None or r["action_index"] == index)]
        assert hits, f"沒有規則 {name}；有 {[r['rule'] for r in self.result['rules']]}"
        return hits[0]

    def gh_verbs(self):
        try:
            lines = open(os.path.join(self.fix, "gh.log")).read().splitlines()
        except FileNotFoundError:
            return set()
        return {" ".join(line.split()[:2]) for line in lines}

    def close(self):
        shutil.rmtree(self.home, ignore_errors=True)


# ── 斷言 ─────────────────────────────────────────────────────
def _verdict(w, summary, rc):
    assert w.result is not None, f"stdout 不是 JSON（rc={w.rc}）\n{w.out}\n{w.err}"
    assert w.result["summary"] == summary, f"應 {summary}，得到 {w.result['summary']}：\n" + json.dumps(
        [r for r in w.result["rules"] if r["ok"] is not True], ensure_ascii=False, indent=1)
    assert w.rc == rc, f"結束碼應 {rc}，得到 {w.rc}"
    assert w.result["executes"] is False
    assert w.gh_verbs() <= GH_VERBS, f"gh 只能 GET：{w.gh_verbs()}"


def ready(w):
    _verdict(w, "ready", 0)
    assert w.result["steps"], "ready 必須附步驟"


def blocked(w, rule, needle=""):
    _verdict(w, "blocked", 1)
    w.rule(rule)
    hit = next((r for r in w.result["rules"] if r["rule"] == rule and r["ok"] is False), None)
    assert hit, f"{rule} 應有一條 False：{[r for r in w.result['rules'] if r['rule'] == rule]}"
    assert needle in hit["evidence"], f"{rule} 證據缺 {needle!r}：{hit['evidence']}"
    assert not w.result["steps"], "blocked 不得附執行步驟"


def unknown(w, rule, needle=""):
    _verdict(w, "unknown", 2)
    hit = w.rule(rule)
    assert hit["ok"] is None, f"{rule} 應為 None（unknown）：{hit}"
    assert needle in hit["evidence"], f"{rule} 證據缺 {needle!r}：{hit['evidence']}"
    assert not any(r["ok"] is False for r in w.result["rules"]), "unknown 案例不該有 False"


def merge_ok(w, **pr):
    view = {"number": 7, "state": "OPEN", "author": {"login": "example-org"}, "headRefName": BRANCH,
            "headRefOid": w.head, "baseRefName": "develop", "mergeable": "MERGEABLE",
            "isCrossRepository": False, **pr}
    w.gh("pr-view", view)
    w.gh("pr-checks", [{"name": "build", "bucket": "pass"}, {"name": "lint", "bucket": "skipping"}])
    w.remote_set(BRANCH, "HEAD")


CASES = []


def case(name, url=TRIP_URL):
    def wrap(fn):
        CASES.append((name, fn, url))
        return fn
    return wrap


# ── A1 push ──────────────────────────────────────────────────
@case("1 push 新分支、全部成立 → ready，步驟含 push 與 pin")
def _(w):
    w.na(w.act("push"), summary="修四捨五入")
    w.run()
    ready(w)
    assert "push origin " + BRANCH in w.result["steps"][0], w.result["steps"]
    assert w.result["pins"][0]["sha"] is None and w.rule("A1.fast_forward")["ok"] is True
    assert w.gh_verbs() == set(), "push 不需要 gh"


@case("2 push 遠端已有舊 tip、fast-forward → ready，pin 記下遠端 tip")
def _(w):
    old = w.head
    w.remote_set(BRANCH, old)
    w.head = w.commit("c.txt", "more\n")
    w.na(w.act("push"))
    w.run()
    ready(w)
    assert w.result["pins"][0]["sha"] == old


@case("3 push 遠端 tip 不是祖先（非 fast-forward）→ blocked")
def _(w):
    git(w.wt, "checkout", "-qb", "side", "main")
    other = w.commit("z.txt", "diverged\n")
    w.remote_set(BRANCH, other)
    git(w.wt, "checkout", "-q", BRANCH)
    w.na(w.act("push"))
    w.run()
    blocked(w, "A1.fast_forward", "非 fast-forward")


@case("4 分支名不合（feature/…）→ blocked A1.branch_name")
def _(w):
    git(w.wt, "checkout", "-qb", "feature/x")
    w.na(w.act("push", branch="feature/x"))
    w.run()
    blocked(w, "A1.branch_name")


@case("5 prod／hotfix／release → blocked A0.not_reserved")
def _(w):
    git(w.wt, "checkout", "-qb", "hotfix/v2.3.1")
    w.na(w.act("push", branch="hotfix/v2.3.1"))
    w.run()
    blocked(w, "A0.not_reserved", "hotfix")


@case("5b open_pr base=release/2.3 → blocked A0.not_reserved")
def _(w):
    w.na(w.act("push"), w.act("open_pr", base="release/2.3"))
    w.run()
    blocked(w, "A0.not_reserved", "release")


@case("5c merge_into base=prod → blocked A0.not_reserved")
def _(w):
    merge_ok(w, baseRefName="prod")
    w.na(w.act("merge_into", base="prod", pr=7))
    w.run()
    blocked(w, "A0.not_reserved", "prod")


@case("6 未推 commit 有別人的作者 → blocked A1.author")
def _(w):
    w.head = w.commit("d.txt", "x\n", email="max@example.com")
    w.na(w.act("push"))
    w.run()
    blocked(w, "A1.author", "max@example.com")


@case("7 head_sha 不符（交件後又 commit）→ blocked A0.head_sha")
def _(w):
    w.na(w.act("push"))
    w.commit("late.txt", "after\n")
    w.run()
    blocked(w, "A0.head_sha", "交件後又被改")


@case("7b worktree 在別的分支 → blocked A0.head_sha")
def _(w):
    w.na(w.act("push"))
    git(w.wt, "checkout", "-qb", "fix/LeonLi/other")
    w.run()
    blocked(w, "A0.head_sha", "worktree 在 fix/LeonLi/other")


@case("8 repo 宣稱與 origin 不符 → blocked A0.repo")
def _(w):
    w.na(w.act("push", repo="example-org/other-repo"))
    w.run()
    blocked(w, "A0.repo", "origin")


@case("8b repo 擁有者不在清單（origin 也是它，只有擁有者這條會擋）→ blocked A0.repo",
      url="git@github.com:SomeoneElse/example-repo.git")
def _(w):
    w.na(w.act("push", repo="SomeoneElse/example-repo"))
    w.run()
    blocked(w, "A0.repo", "不在")


@case("8c config 沒設 next_action.repo_owners → blocked A0.repo（不退回任何寫死的擁有者）")
def _(w):
    w.config(drop=["next_action.repo_owners"])
    w.na(w.act("push"))
    w.run()
    blocked(w, "A0.repo", "repo_owners 未設定")


@case("8d config.json 整份不在 → blocked A0.repo，不是 crash")
def _(w):
    w.config(drop=None)
    w.na(w.act("push"))
    w.run()
    blocked(w, "A0.repo", "未設定")


@case("9 worktree 有未提交檔 → blocked A1.clean_worktree；NEXT_ACTION／CLAIMS 本身不算")
def _(w):
    _write(os.path.join(w.wt, "stray.txt"), "oops\n")
    w.na(w.act("push"))
    w.run()
    blocked(w, "A1.clean_worktree", "stray.txt")


@case("9b NEXT_ACTION.json 被 commit → blocked N2.not_committed")
def _(w):
    w.na(w.act("push"))
    git(w.wt, "add", "NEXT_ACTION.json")
    git(w.wt, "commit", "-qm", "oops")
    w.head = git(w.wt, "rev-parse", "HEAD")
    w.na(w.act("push"))
    w.run()
    blocked(w, "N2.not_committed")


# ── verify.py ────────────────────────────────────────────────
@case("10 verify.py exit 1（有不符）→ blocked A1.verify")
def _(w):
    w.verify("bad")
    w.na(w.act("push"))
    w.run()
    blocked(w, "A1.verify", "exit 1")


@case("10b verify.py exit 2（沒有 CLAIMS）→ blocked A1.verify")
def _(w):
    w.verify("noclaims")
    w.na(w.act("push"))
    w.run()
    blocked(w, "A1.verify", "沒驗視同不過")


@case("11 verify.py 自己炸掉（Traceback, rc=1）→ unknown，不是 blocked")
def _(w):
    w.verify("crash")
    w.na(w.act("push"))
    w.run()
    unknown(w, "A1.verify", "自己出錯")


@case("11b verify.py exit 0 但驗不動 1 → unknown")
def _(w):
    w.verify("unchecked")
    w.na(w.act("push"))
    w.run()
    unknown(w, "A1.verify", "驗不動 1")


@case("11c verify.py exit 0 但沒有總結行 → unknown")
def _(w):
    w.verify("garbled")
    w.na(w.act("push"))
    w.run()
    unknown(w, "A1.verify", "讀不到總結行")


# ── A2 open_pr ───────────────────────────────────────────────
@case("12 push＋open_pr（base develop）→ ready，head_on_remote 由前一步 push 滿足")
def _(w):
    w.gh("pr-list", [])
    w.na(w.act("push"), w.act("open_pr", base="develop"))
    w.run()
    ready(w)
    assert "由第 0 步 push" in w.rule("A2.head_on_remote")["evidence"]
    assert "gh pr create" in w.result["steps"][1] and "--base develop" in w.result["steps"][1]
    assert w.gh_verbs() == {"pr list"}


@case("12b 單獨 open_pr、遠端 tip = head_sha → ready")
def _(w):
    w.gh("pr-list", [])
    w.remote_set(BRANCH, "HEAD")
    w.na(w.act("open_pr", base="main"))
    w.run()
    ready(w)


@case("12c 單獨 open_pr、遠端沒有 head 分支 → blocked A2.head_on_remote")
def _(w):
    w.gh("pr-list", [])
    w.na(w.act("open_pr", base="develop"))
    w.run()
    blocked(w, "A2.head_on_remote", "不存在")


@case("13 open_pr base=dev（portal-api 待決）→ blocked A2.base_allowed")
def _(w):
    git(w.bare, "branch", "dev", "main")
    w.gh("pr-list", [])
    w.na(w.act("push"), w.act("open_pr", base="dev"))
    w.run()
    blocked(w, "A2.base_allowed", "dev")


@case("13b feature 分支登記在表上 → ready；base 不存在於遠端 → blocked A2.base_exists")
def _(w):
    feat = "feature/202608/dev-feeLeon"
    _write(os.path.join(w.skill, "next_action_feature_bases.txt"),
           f"# repo branch\nexample-org/example-repo {feat}\n")
    w.gh("pr-list", [])
    w.na(w.act("push"), w.act("open_pr", base=feat))
    w.run()
    blocked(w, "A2.base_exists", feat)
    git(w.bare, "branch", feat, "main")
    w.run()
    ready(w)


@case("14 已有 open PR → blocked A2.no_open_pr")
def _(w):
    w.gh("pr-list", [{"number": 7001}])
    w.na(w.act("push"), w.act("open_pr", base="develop"))
    w.run()
    blocked(w, "A2.no_open_pr", "#7001")


# ── A3 merge_into ────────────────────────────────────────────
@case("15 merge_into develop、checks 綠、MERGEABLE → ready，pin 目標 tip")
def _(w):
    merge_ok(w)
    w.na(w.act("merge_into", base="develop", pr=7))
    w.run()
    ready(w)
    develop = git(w.bare, "rev-parse", "refs/heads/develop")
    assert {"ref": "origin/develop", "sha": develop} .items() <= w.result["pins"][0].items(), w.result["pins"]
    assert "--match-head-commit " + w.head in w.result["steps"][0]


@case("16 merge_into base=main → blocked A3.base_allowed")
def _(w):
    merge_ok(w, baseRefName="main")
    w.na(w.act("merge_into", base="main", pr=7))
    w.run()
    blocked(w, "A3.base_allowed", "main")


@case("17 checks 有 pending → blocked A3.checks_green（gh rc=8 但 stdout 是資料）")
def _(w):
    merge_ok(w)
    w.gh("pr-checks", [{"name": "build", "bucket": "pass"}, {"name": "test", "bucket": "pending"}], rc=8)
    w.na(w.act("merge_into", base="develop", pr=7))
    w.run()
    blocked(w, "A3.checks_green", "test")


@case("17b checks 有 fail → blocked")
def _(w):
    merge_ok(w)
    w.gh("pr-checks", [{"name": "lint", "bucket": "fail"}], rc=1)
    w.na(w.act("merge_into", base="develop", pr=7))
    w.run()
    blocked(w, "A3.checks_green", "lint")


@case("17c 沒有任何 check → blocked（不能以 CI 為準）")
def _(w):
    merge_ok(w)
    w.gh("pr-checks", "", rc=1, err="no checks reported on the 'fix' branch")
    w.na(w.act("merge_into", base="develop", pr=7))
    w.run()
    blocked(w, "A3.checks_green", "沒有任何 CI check")


@case("17d checks 回空陣列 → blocked（同 17c，走另一條路徑）")
def _(w):
    merge_ok(w)
    w.gh("pr-checks", [])
    w.na(w.act("merge_into", base="develop", pr=7))
    w.run()
    blocked(w, "A3.checks_green", "沒有任何 CI check")


@case("18 CONFLICTING → blocked A3.mergeable")
def _(w):
    merge_ok(w, mergeable="CONFLICTING")
    w.na(w.act("merge_into", base="develop", pr=7))
    w.run()
    blocked(w, "A3.mergeable", "衝突")


@case("18b mergeable=UNKNOWN → unknown")
def _(w):
    merge_ok(w, mergeable="UNKNOWN")
    w.na(w.act("merge_into", base="develop", pr=7))
    w.run()
    unknown(w, "A3.mergeable", "UNKNOWN")


@case("19 PR 作者不是 example-org、或 PR head sha 不符 → blocked A3.pr_matches")
def _(w):
    merge_ok(w, author={"login": "teammate-x"}, headRefOid="0" * 40)
    w.na(w.act("merge_into", base="develop", pr=7))
    w.run()
    blocked(w, "A3.pr_matches", "teammate-x")
    assert "headRefOid" in w.rule("A3.pr_matches")["evidence"]


@case("19b config 沒設 pr_author 也沒設 repo.gh_account → blocked A3.pr_matches，不打 gh")
def _(w):
    merge_ok(w)
    w.config(drop=["next_action.pr_author", "repo.gh_account"])
    w.na(w.act("merge_into", base="develop", pr=7))
    w.run()
    blocked(w, "A3.pr_matches", "pr_author")
    assert "pr view" not in w.gh_verbs(), w.gh_verbs()


@case("20 gh pr view 網路失敗（rc=1、stderr、無 stdout）→ unknown，不是 blocked")
def _(w):
    merge_ok(w)
    w.gh("pr-view", "", rc=1, err="HTTP 502: Bad Gateway (https://api.github.com/graphql)")
    w.na(w.act("merge_into", base="develop", pr=7))
    w.run()
    unknown(w, "A3.pr_matches", "HTTP 502")


@case("20b git ls-remote 失敗（origin 導不到）→ unknown")
def _(w):
    git(w.wt, "config", f"url.{w.home}/nowhere.git.insteadOf", TRIP_URL)
    git(w.wt, "config", "--unset", f"url.{w.bare}.insteadOf")
    w.na(w.act("push"))
    w.run()
    unknown(w, "A1.fast_forward", "ls-remote 失敗")


# ── A4 panel ─────────────────────────────────────────────────
@case("21 panel_merge_restart（merge_mode=local）：與 main 無衝突 → ready，pin main tip", url=PANEL_URL)
def _(w):
    w.config(put={"panel.merge_mode": "local"})
    w.na(w.act("panel_merge_restart", repo="example-org/chill-work", base="main"))
    w.run()
    ready(w)
    assert w.result["pins"][0]["ref"] == "main" and "8787" in w.result["steps"][0]
    assert w.rule("A4.merge_mode")["ok"] is True


@case("21b panel 與 main 衝突 → blocked A4.merge_sim", url=PANEL_URL)
def _(w):
    w.config(put={"panel.merge_mode": "local"})
    git(w.wt, "checkout", "-q", "main")
    w.commit("b.txt", "main 也改了這行\n")
    git(w.wt, "checkout", "-q", BRANCH)
    w.na(w.act("panel_merge_restart", repo="example-org/chill-work", base="main"))
    w.run()
    blocked(w, "A4.merge_sim", "b.txt")


@case("21c panel 動作但 repo 不是面板 → blocked A4.target")
def _(w):
    w.na(w.act("panel_merge_restart", base="main"))
    w.run()
    blocked(w, "A4.target", "chill-work")


@case("21d config 沒設 panel.repo → panel 動作 blocked A4.target（不退回寫死的面板 repo）", url=PANEL_URL)
def _(w):
    w.config(drop=["panel.repo"])
    w.na(w.act("panel_merge_restart", repo="example-org/chill-work", base="main"))
    w.run()
    blocked(w, "A4.target", "panel.repo 未設定")


@case("21e J6 merge_mode=pr → blocked A4.merge_mode，提示走 PR、不做模擬合併", url=PANEL_URL)
def _(w):
    w.config(put={"panel.merge_mode": "pr"})
    w.na(w.act("panel_merge_restart", repo="example-org/chill-work", base="main"))
    w.run()
    blocked(w, "A4.merge_mode", "只能走 PR")
    assert not [r for r in w.result["rules"] if r["rule"] == "A4.merge_sim"], "pr 模式不該跑到模擬合併"


@case("21f J6 merge_mode 沒設 → 預設 pr，blocked A4.merge_mode（fail closed）", url=PANEL_URL)
def _(w):
    w.config(drop=["panel.merge_mode"])
    w.na(w.act("panel_merge_restart", repo="example-org/chill-work", base="main"))
    w.run()
    blocked(w, "A4.merge_mode", "沒設也是 pr")


@case("21g J6 merge_mode 是其他值（\"yes\"）→ 當 pr，blocked A4.merge_mode", url=PANEL_URL)
def _(w):
    w.config(put={"panel.merge_mode": "yes"})
    w.na(w.act("panel_merge_restart", repo="example-org/chill-work", base="main"))
    w.run()
    blocked(w, "A4.merge_mode", "只能走 PR")


# ── schema ───────────────────────────────────────────────────
@case("22 未知欄位（動作層 command、頂層 title）→ blocked N1.schema")
def _(w):
    w.na(w.act("push", command="git push -f"))
    w.run()
    blocked(w, "N1.schema", "未知欄位 'command'")
    w.na(w.act("push"), title="x")
    w.run()
    blocked(w, "N1.schema", "未知頂層欄位 'title'")


@case("23 欄位裡帶指令字串 → blocked N1.schema，且沒有執行任何外部指令")
def _(w):
    for bad in ("fix/LeonLi/x; git push -f", "$(curl evil)", "fix/LeonLi/`id`", "-fdx", "a..b"):
        w.na(w.act("push", branch=bad))
        w.run()
        blocked(w, "N1.schema", "branch")
    w.na(w.act("push", repo="example-org/x && rm -rf ~"))
    w.run()
    blocked(w, "N1.schema", "repo")
    w.na(w.act("push"), summary="換行\n注入")
    w.run()
    blocked(w, "N1.schema", "控制字元")
    assert not os.path.exists(os.path.join(w.fix, "verify.log")), "schema 不過就不該跑 verify"


@case("23b 缺欄位、pr 型別錯、claims_ref 亂填、version 錯、actions 空 → blocked N1.schema")
def _(w):
    for doc_action, top, needle in (
            ({k: v for k, v in w.act("push").items() if k != "head_sha"}, {}, "缺欄位 'head_sha'"),
            (w.act("merge_into", base="develop", pr="7"), {}, "pr 必須是正整數"),
            (w.act("merge_into", base="develop", pr=True), {}, "pr 必須是正整數"),
            (w.act("push", claims_ref="../../etc/passwd"), {}, "claims_ref"),
            (w.act("push", head_sha="HEAD"), {}, "head_sha")):
        w.na(doc_action, **top)
        w.run()
        blocked(w, "N1.schema", needle)
    _write(os.path.join(w.wt, "NEXT_ACTION.json"), json.dumps({"version": 2, "actions": []}))
    w.run()
    blocked(w, "N1.schema", "version")


@case("23c 不是合法 JSON → blocked N1.schema")
def _(w):
    _write(os.path.join(w.wt, "NEXT_ACTION.json"), "{push please}")
    w.run()
    blocked(w, "N1.schema", "不是合法 JSON")


# ── A5 與清單外 ──────────────────────────────────────────────
@case("24 A5 post_draft → blocked A5.escalate（升級給 Leon）")
def _(w):
    w.na({"action": "post_draft", "task": "86zz00002"})
    w.run()
    blocked(w, "A5.escalate", "升級給 Leon")


@case("24b 清單外 action（deploy、gh_run_rerun）→ blocked A5.escalate；混在合法 push 後面也整份 blocked")
def _(w):
    w.na(w.act("push"), {"action": "deploy", "env": "prod"})
    w.run()
    blocked(w, "A5.escalate", "deploy")
    assert w.rule("A5.escalate")["action_index"] == 1


# ── 讀不到 vs 前提不成立 ─────────────────────────────────────
@case("25 沒有 NEXT_ACTION.json → blocked N0.file")
def _(w):
    w.run()
    blocked(w, "N0.file", "沒有")


@case("25b job 不存在 → blocked A0.job；state.json 壞掉 → unknown A0.job")
def _(w):
    w.run("ffffffff")
    blocked(w, "A0.job", "查無 job")
    _write(os.path.join(w.home, ".claude", "jobs", JID, "state.json"), "{broken")
    w.run()
    unknown(w, "A0.job", "讀不到 state.json")


@case("26 用法錯（job id 不是 8 碼 hex）→ rc 64，不輸出判定")
def _(w):
    w.run("../../etc")
    assert w.rc == 64 and w.result is None, (w.rc, w.out)


@case("27 --human：ready 印步驟、blocked 印升級、unknown 印驗證器問題")
def _(w):
    w.na(w.act("push"))
    w.run(JID, "--human")
    assert w.rc == 0 and "orchestrator 應執行（本工具不執行）" in w.out, w.out
    w.verify("crash")
    w.run(JID, "--human")
    assert w.rc == 2 and "不是「前提不成立」" in w.out, w.out
    w.verify("bad")
    w.run(JID, "--human")
    assert w.rc == 1 and "升級給 Leon" in w.out, w.out


# ── inbox.report 接線 ────────────────────────────────────────
INBOX_CONFIG = "def get(key, default=''):\n    return default\nREPO = ''\n"
NA_STUB = r"""import json, os, sys
mode = open(os.path.join(os.environ["FIX"], "na.mode")).read().strip()
if mode == "crash":
    raise SystemExit(3)
print(json.dumps({"summary": "blocked", "counts": {"ok": 3, "failed": 1, "unknown": 0},
                  "actions": [{"action": "push"}],
                  "rules": [{"rule": "A1.verify", "ok": False, "evidence": "verify.py exit 1"}]}))
"""


def inbox_report(w, mode, with_file):
    skill = os.path.join(w.home, "inbox-skill")
    _write(os.path.join(skill, "inbox.py"), INBOX_SOURCE)
    _write(os.path.join(skill, "config.py"), INBOX_CONFIG)
    _write(os.path.join(skill, "next_action.py"), NA_STUB)
    _write(os.path.join(w.fix, "na.mode"), mode)
    if with_file:
        w.na(w.act("push"))
    proc = subprocess.run([sys.executable, "-c", f"import inbox; inbox.report({JID!r})"], cwd=skill,
                          env=w.env(), capture_output=True, text=True, timeout=60)
    return proc.stdout + proc.stderr


@case("28 inbox.report：有 NEXT_ACTION.json → 顯示摘要與總結；沒有 → 不顯示")
def _(w):
    out = inbox_report(w, "ok", with_file=False)
    assert "完工出口" not in out and "Traceback" not in out, out
    out = inbox_report(w, "ok", with_file=True)
    assert "完工出口: push → blocked" in out and "A1.verify" in out and "--human" in out, out


@case("28b inbox.report：驗證器炸掉 → 印「驗證器出錯」，不印 blocked")
def _(w):
    out = inbox_report(w, "crash", with_file=True)
    assert "驗證器出錯" in out and "→ blocked" not in out and "Traceback" not in out, out


# ── 執行 ─────────────────────────────────────────────────────
def run_cases(sources, only=None, quiet=False):
    failed = []
    for name, fn, url in CASES:
        if only and name.split()[0] not in only:
            continue
        w = World(sources, url)
        try:
            fn(w)
            quiet or print(f"  ✅ {name}")
        except AssertionError as error:
            failed.append(name)
            quiet or print(f"  ❌ {name}：{error}")
        finally:
            w.close()
    return failed


def _read(name):
    with open(os.path.join(HERE, name)) as handle:
        return handle.read()


SOURCES = {"next_action.py": _read("next_action.py")}
INBOX_SOURCE = _read("inbox.py")

# (說明, 原字串, 突變後, 預期會抓到它的案例)
MUTATIONS = [
    ("不擋未知欄位", 'errors = [f"actions[{index}] 未知欄位 {k!r}" for k in sorted(set(action) - want)]',
     "errors = []", {"22"}),
    ("分支不驗字元集", "            if not _ref_ok(value):", "            if False:", {"23"}),
    ("summary 不擋控制字元", "if any(ord(ch) < 32 for ch in summary):", "if False:", {"23"}),
    ("不比對 head_sha", 'if tip != action["head_sha"]:\n        return _rule("A0.head_sha", False',
     'if False:\n        return _rule("A0.head_sha", False', {"7"}),
    ("不比對目前分支", 'if out != action["branch"]:', "if False:", {"7b"}),
    ("分支命名放寬", r'BRANCH_NAME = re.compile(r"^(fix|feat|merge)/LeonLi/[A-Za-z0-9._/-]+$")',
     'BRANCH_NAME = re.compile(r".*")', {"4"}),
    ("不擋 prod/hotfix/release", 'return any(seg == "prod" or seg.startswith(("hotfix", "release"))',
     'return False and any(seg == "prod" or seg.startswith(("hotfix", "release"))', {"5", "5b", "5c"}),
    ("不驗 origin", 'if repos != {action["repo"].lower()}:', "if False:", {"8"}),
    ("不驗擁有者", "if owner not in REPO_OWNERS:", "if False:", {"8b"}),
    ("不驗乾淨", "    if dirty:", "    if False:", {"9"}),
    ("不擋被 commit 的出口檔", 'return _rule("N2.not_committed", False', 'return _rule("N2.not_committed", True', {"9b"}),
    ("不驗作者", "    if others:", "    if False:", {"6"}),
    ("非 fast-forward 放行", 'return _rule("A1.fast_forward", False', 'return _rule("A1.fast_forward", True', {"3"}),
    ("verify 炸掉當成 blocked", 'if "Traceback" in err or rc not in (0, 1, 2):', "if rc not in (0, 1, 2):", {"11"}),
    ("驗不動當通過", "if int(found[-1]) > 0:", "if False:", {"11b"}),
    ("verify exit 2 當通過", 'if rc == 2:\n        return _rule("A1.verify", False',
     'if rc == 2:\n        return _rule("A1.verify", True', {"10b"}),
    ("unknown 併進 blocked", 'verdict = "blocked" if failed else "unknown" if unknown else "ready"',
     'verdict = "blocked" if failed or unknown else "ready"', {"11", "18b", "20", "20b"}),
    ("unknown 當 ready", 'verdict = "blocked" if failed else "unknown" if unknown else "ready"',
     'verdict = "blocked" if failed else "ready"', {"11", "18b", "20"}),
    ("A3 base 允許 main", 'MERGE_BASES = ("develop",)', 'MERGE_BASES = ("develop", "main")', {"16"}),
    ("A2 base 允許 dev", 'OPEN_PR_BASES = ("develop", "main")', 'OPEN_PR_BASES = ("develop", "main", "dev")', {"13"}),
    ("不讀 feature 登記表", "return {(row[0].lower(), row[1]) for row in rows if len(row) == 2}",
     "return set()", {"13b"}),
    ("遠端沒有 base 也放行", 'return _rule("A2.base_exists", False', 'return _rule("A2.base_exists", True', {"13b"}),
    ("已有 PR 放行", 'return _rule("A2.no_open_pr", False', 'return _rule("A2.no_open_pr", True', {"14"}),
    ("遠端沒 head 也放行", 'return _rule("A2.head_on_remote", False', 'return _rule("A2.head_on_remote", True', {"12c"}),
    ("checks 不看 bucket", 'bad = [c.get("name") for c in data if c.get("bucket") not in ("pass", "skipping")]',
     "bad = []", {"17", "17b"}),
    ("沒有 check 當綠", '    if not data:\n        return _rule("A3.checks_green", False',
     '    if not data:\n        return _rule("A3.checks_green", True', {"17d"}),
    ("no checks reported 當查不動", 'if "no checks reported" in (err or ""):', "if False:", {"17c"}),
    ("衝突不擋", 'if state == "CONFLICTING":', "if False:", {"18"}),
    ("不驗 PR 內容", "    bad = _pr_mismatches(action, pr)", "    bad = []", {"19"}),
    ("gh 失敗當 blocked", 'return _rule("A3.pr_matches", None, why, index), _rule("A3.mergeable", None, why, index)',
     'return _rule("A3.pr_matches", False, why, index), _rule("A3.mergeable", None, why, index)', {"20"}),
    ("ls-remote 失敗當新分支", '        return None, f"git ls-remote 失敗', '        return "", None\n        return None, f"git ls-remote 失敗', {"20b"}),
    ("不做模擬合併", 'main_tip, action["head_sha"])', "main_tip, main_tip)", {"21b"}),
    ("面板不驗 repo", '    if action["repo"] != PANEL_REPO:\n        bad.append', '    if False:\n        bad.append', {"21c"}),
    ("A5 放行", '_rule("A5.escalate", False', '_rule("A5.escalate", True', {"24", "24b"}),
    # 對照組：等同修正前（A4 不看 merge_mode）——pr／沒設的情境必須失敗
    ("面板不看 merge_mode（修正前）", '    if PANEL_MERGE_MODE != "local":\n        return _rule("A4.merge_mode", False',
     '    if False:\n        return _rule("A4.merge_mode", False', {"21e", "21f", "21g"}),
]

INBOX_MUTATIONS = [
    ("report 不呼叫出口顯示", '        _print_next_action(jid, job["worktreePath"])', "        pass", {"28"}),
    ("驗證器出錯吞掉", '        print(f"  完工出口: {NEXT_ACTION_FILE} 在，但驗證器出錯', '        return\n        print(f"', {"28b"}),
]


def run_mutations():
    survived = 0
    plans = [("next_action.py", m) for m in MUTATIONS] + [("inbox.py", m) for m in INBOX_MUTATIONS]
    for fname, (desc, old, new, expect) in plans:
        global INBOX_SOURCE
        src = SOURCES[fname] if fname == "next_action.py" else INBOX_SOURCE
        assert src.count(old) == 1, f"突變錨點不唯一或不存在：{desc}（{src.count(old)} 次）"
        original_inbox = INBOX_SOURCE
        sources = dict(SOURCES)
        if fname == "next_action.py":
            sources[fname] = src.replace(old, new)
        else:
            INBOX_SOURCE = src.replace(old, new)
        try:
            caught = set(n.split()[0] for n in run_cases(sources, only=expect, quiet=True))
        finally:
            INBOX_SOURCE = original_inbox
        missed = expect - caught
        survived += bool(missed)
        print(f"  {'✅ 抓到' if not missed else '❌ 存活'} 突變「{desc}」→ 失敗案例 {sorted(caught)}"
              + (f"，預期卻沒失敗 {sorted(missed)}" if missed else ""))
    return survived, len(plans)


if __name__ == "__main__":
    failed = run_cases(SOURCES)
    print(f"\n{len(CASES) - len(failed)}/{len(CASES)} 通過")
    survived = 0
    if "--mutate" in sys.argv:
        print("\n突變：")
        survived, total = run_mutations()
        print(f"\n{total - survived}/{total} 突變被抓到")
    sys.exit(1 if failed or survived else 0)
