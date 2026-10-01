"""任務進度的 git 層：面板自己的 bare mirror＋「這個變更在不在某個 commit 裡」的唯讀判定。

## mirror 在哪、怎麼來

`~/.cat-cafe-panel/git/<repo>.git`（`PANEL_PROGRESS_MIRROR_DIR` 可改，測試用）。
第一次從本機的主 repo `git clone --bare`（同一個磁碟時 git 會用 hardlink，不多佔空間、不走網路），
再把 origin 指回 GitHub、只抓 `refs/heads/*` 與 `refs/tags/*`，之後每 5 分鐘最多 `git fetch --prune origin` 一次。

**主 repo 與任何 worktree 一個位元都不動**：不 checkout、不 fetch 進主 repo（主 repo 的 `origin/*`
是很多 session 共用的）、`merge-tree` 寫出來的暫時 tree 物件只落在 mirror 自己的物件庫。

## 包含判定（Leon 2026-09-15 定案，memory merge_tree_settles_squash_false_diffs）

main 是 squash merge、develop 是分支 merge 或 cherry-pick，**祖先判斷會誤判「沒進去」**。所以：

1. `merge-base --is-ancestor <tip> <target>` 是 → 包含（ancestor）。
2. 不是 → `merge-tree --write-tree --merge-base=<base> <target> <tip>`：把「base→tip 這段變更」三方合併進 target；
   結果樹＝target 的樹 ⇒ target 已經有這段內容（content）；不同 ⇒ 沒有；有衝突 ⇒ **判定不出（None）**，不是 False。

結果以 (base, tip, target) 三個 sha 為鍵快取——三個都是不可變的 commit，分支 tip 沒變就不重算。

## 只讀守門

`assert_git_allowed()` 是送出前最後一道：子指令白名單，其餘（checkout／reset／push／commit／update-ref／branch／tag／gc…）一律拒絕；
會寫東西的三個（clone／config／fetch）只准固定形狀，而且只能落在 mirror。
"""
import os
import re
import subprocess
import time

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
REF_RE = re.compile(r"^refs/(heads|tags)/[A-Za-z0-9._/-]{1,200}$")
FETCH_EVERY_S = 300
CACHE_KEEP = 20000
REFSPECS = ("+refs/heads/*:refs/heads/*", "+refs/tags/*:refs/tags/*")
READ_ONLY = frozenset({"rev-parse", "merge-base", "merge-tree", "for-each-ref", "cat-file", "rev-list", "diff-tree"})
# rev-parse／for-each-ref 會把帶 `--` 的值當成選項；這些旗標以外的 `-` 開頭參數一律拒絕
# （diff-tree 的 `--output=<檔>` 會寫檔——不在白名單，所以擋得住）
READ_FLAGS = frozenset({"--verify", "--quiet", "--is-ancestor", "--write-tree", "-e", "--contains", "--merged",
                        "--format=%(refname:short) %(objectname)", "--format=%(refname:short)", "--no-messages",
                        "--first-parent", "--timestamp", "-r", "--name-only", "--no-commit-id"})
VALUE_FLAGS = ("--merge-base=", "--since=")


class GitError(Exception):
    """git 失敗。訊息會顯示在面板上——呼叫端負責把本機路徑換掉（見 progress.scrub）。"""


def default_mirror_dir():
    base = os.path.expanduser(os.environ.get("PANEL_USER_DIR", "~/.cat-cafe-panel"))
    return os.path.expanduser(os.environ.get("PANEL_PROGRESS_MIRROR_DIR", os.path.join(base, "git")))


def assert_git_allowed(cmd, mirror):
    """cmd 是完整指令（含 "git"）。只准：
    - `git clone --bare --quiet <絕對路徑的本機 repo> <mirror>`
    - `git -C <mirror> config remote.origin.url <url>` ／ `config --add remote.origin.fetch <REFSPECS 之一>`
    - `git -C <mirror> fetch --prune --quiet origin`
    - `git -C <mirror> <READ_ONLY 子指令> …`（參數不能是白名單外的 `-` 開頭旗標）"""
    if not cmd or cmd[0] != "git":
        raise GitError(f"只准 git：{cmd[:1]!r}")
    if cmd[1:3] == ["clone", "--bare"]:
        if len(cmd) != 6 or cmd[3] != "--quiet" or not os.path.isabs(cmd[4]) or cmd[5] != mirror:
            raise GitError("clone 只准 `clone --bare --quiet <本機 repo> <mirror>`")
        return
    if cmd[1:3] != ["-C", mirror] or len(cmd) < 4:
        raise GitError("git 只准在面板自己的 mirror 裡跑（-C <mirror>）")
    sub, rest = cmd[3], cmd[4:]
    if sub == "config":
        ok = (len(rest) == 2 and rest[0] == "remote.origin.url" and not rest[1].startswith("-")) or \
             (len(rest) == 3 and rest[:2] == ["--add", "remote.origin.fetch"] and rest[2] in REFSPECS)
        if not ok:
            raise GitError("config 只准設 remote.origin.url／remote.origin.fetch")
        return
    if sub == "fetch":
        if rest != ["--prune", "--quiet", "origin"]:
            raise GitError("fetch 只准 `fetch --prune --quiet origin`")
        return
    if sub not in READ_ONLY:
        raise GitError(f"任務進度只讀，拒絕 git {sub}")
    for arg in rest:
        if arg.startswith("-") and arg not in READ_FLAGS and not arg.startswith(VALUE_FLAGS):
            raise GitError(f"任務進度只讀，拒絕旗標 {arg}")


class GitMirror:
    """runner 可注入（測試用）；預設 subprocess.run。所有指令先過 assert_git_allowed。"""

    def __init__(self, mirror_dir, seed_repo="", origin_url="", runner=None, clock=None, timeout=120):
        self.dir = mirror_dir
        self.seed = seed_repo
        self.url = origin_url
        self._run = runner or subprocess.run
        self.now = clock or time.time
        self.timeout = timeout
        self.cache = {}
        self.calls = 0
        self.fetched_at = 0.0
        self._trees = {}
        self._known = set()
        self._round, self._sticky = {}, {}

    # ── 執行 ────────────────────────────────────────────
    def _git(self, *args, check=True, timeout=None):
        cmd = ["git", "-C", self.dir, *args]
        return self._exec(cmd, check, timeout)

    def _exec(self, cmd, check=True, timeout=None):
        assert_git_allowed(cmd, self.dir)
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_SSH_COMMAND="ssh -o BatchMode=yes -o ConnectTimeout=15",
                   LC_ALL="C")
        self.calls += 1
        try:
            proc = self._run(cmd, capture_output=True, text=True, timeout=timeout or self.timeout, env=env)
        except subprocess.TimeoutExpired:
            raise GitError(f"git {cmd[3] if len(cmd) > 3 else cmd[1]} 逾時") from None
        except OSError as exc:
            raise GitError(f"git 執行失敗：{exc}") from None
        if check and proc.returncode != 0:
            last = ((proc.stderr or "").strip().splitlines() or ["（無訊息）"])[-1][:200]
            raise GitError(f"git {cmd[3] if len(cmd) > 3 else cmd[1]} rc={proc.returncode}：{last}")
        return proc

    # ── mirror ──────────────────────────────────────────
    def ensure(self):
        """沒有 mirror 就建。回說明字串（新建時）或空字串。"""
        if os.path.isfile(os.path.join(self.dir, "HEAD")):
            return ""
        if not self.url:
            raise GitError("推不出 origin 網址，建不了 mirror")
        if not (self.seed and os.path.isdir(self.seed)):
            raise GitError("找不到本機的主 repo 可以當 mirror 的種子")
        os.makedirs(os.path.dirname(self.dir), exist_ok=True)
        self._exec(["git", "clone", "--bare", "--quiet", os.path.abspath(self.seed), self.dir], timeout=600)
        self._git("config", "remote.origin.url", self.url)
        for spec in REFSPECS:
            self._git("config", "--add", "remote.origin.fetch", spec)
        return "已建立 mirror（從本機主 repo 複製，之後只從 GitHub fetch）"

    def fetch_if_due(self, force=False):
        """回 True＝這一輪真的 fetch 了。"""
        if not force and self.now() - self.fetched_at < FETCH_EVERY_S:
            return False
        self._git("fetch", "--prune", "--quiet", "origin", timeout=600)
        self.fetched_at = self.now()
        self._trees = {}
        self._round = {}
        return True

    def _memo(self, key, fn, sticky=False):
        """sticky：只依不可變 sha 的結果（parent、merge-base），永久記；其餘（ref tip、tag 清單）fetch 後清掉。"""
        store = self._sticky if sticky else self._round
        if key not in store:
            store[key] = fn()
        return store[key]

    def tip(self, ref):
        if not REF_RE.match(ref):
            raise GitError(f"不合法的 ref：{ref!r}")

        def run():
            proc = self._git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False)
            sha = (proc.stdout or "").strip()
            return sha if SHA_RE.match(sha) else ""
        return self._memo(("tip", ref), run)

    def has(self, sha):
        """commit 不可變：看過「有」就記住（「沒有」不記，fetch 後可能就有了）。"""
        if not SHA_RE.match(str(sha or "")):
            return False
        if sha in self._known:
            return True
        ok = self._git("cat-file", "-e", f"{sha}^{{commit}}", check=False).returncode == 0
        if ok:
            self._known.add(sha)
        return ok

    def first_parent(self, sha):
        def run():
            proc = self._git("rev-parse", "--verify", "--quiet", f"{sha}^1", check=False)
            out = (proc.stdout or "").strip()
            return out if SHA_RE.match(out) else ""
        return self._memo(("parent", sha), run, sticky=SHA_RE.match(str(sha)) is not None)

    def merge_base(self, a, b):
        def run():
            proc = self._git("merge-base", a, b, check=False)
            out = (proc.stdout or "").strip().splitlines()
            return out[0] if out and SHA_RE.match(out[0]) else ""
        return self._memo(("mb", a, b), run, sticky=bool(SHA_RE.match(str(a)) and SHA_RE.match(str(b))))

    def is_ancestor(self, a, b):
        rc = self._git("merge-base", "--is-ancestor", a, b, check=False).returncode
        if rc not in (0, 1):
            raise GitError(f"merge-base --is-ancestor rc={rc}")
        return rc == 0

    def tree_of(self, sha):
        if sha not in self._trees:
            self._trees[sha] = (self._git("rev-parse", "--verify", f"{sha}^{{tree}}").stdout or "").strip()
        return self._trees[sha]

    # ── 判定 ────────────────────────────────────────────
    def contains(self, base, tip, target):
        """回 (True/False/None, how)。how ∈ ancestor／content／absent／conflict／missing。"""
        if not all(SHA_RE.match(str(x or "")) for x in (base, tip, target)):
            return None, "missing"
        key = f"{base}:{tip}:{target}"
        if key in self.cache:
            return tuple(self.cache[key])
        result = self._contains(base, tip, target)
        if result[1] != "missing":
            self.cache[key] = list(result)
            if len(self.cache) > CACHE_KEEP:
                for k in list(self.cache)[: len(self.cache) - CACHE_KEEP]:
                    self.cache.pop(k, None)
        return result

    def _contains(self, base, tip, target):
        if not (self.has(tip) and self.has(target) and self.has(base)):
            return None, "missing"
        if self.is_ancestor(tip, target):
            return True, "ancestor"
        proc = self._git("merge-tree", "--write-tree", "--no-messages", f"--merge-base={base}", target, tip, check=False)
        if proc.returncode == 1:
            return None, "conflict"
        if proc.returncode != 0:
            raise GitError(f"merge-tree rc={proc.returncode}：{(proc.stderr or '').strip()[:200]}")
        tree = ((proc.stdout or "").strip().splitlines() or [""])[0]
        return (True, "content") if tree == self.tree_of(target) else (False, "absent")

    def tags_containing(self, tip):
        """含這個 commit（祖先關係）的 v* tag → [(tag, sha)]。"""
        def run():
            proc = self._git("for-each-ref", "--format=%(refname:short) %(objectname)", "--contains", tip, "refs/tags/v*")
            return [tuple(line.split(" ", 1)) for line in (proc.stdout or "").splitlines() if " " in line]
        return self._memo(("tags", tip), run)

    def tags_merged_into(self, ref):
        proc = self._git("for-each-ref", "--format=%(refname:short)", "--merged", ref, "refs/tags/v*")
        return {line.strip() for line in (proc.stdout or "").splitlines() if line.strip()}

    def changed_files(self, base, tip):
        """base→tip 改了哪些檔（`diff-tree -r --name-only`）。兩個都是不可變 sha：永久記。"""
        if not (SHA_RE.match(str(base or "")) and SHA_RE.match(str(tip or ""))):
            raise GitError("changed_files 只收 40 碼 sha")

        def run():
            proc = self._git("diff-tree", "-r", "--name-only", "--no-commit-id", base, tip)
            return [line for line in (proc.stdout or "").splitlines() if line]
        return self._memo(("files", base, tip), run, sticky=True)

    def first_parent_since(self, ref, since_ts):
        """ref 的 first-parent 歷史中、commit 時間 >= since_ts 的 commit，**時間遞增**：[(sha, ts)]。"""
        if not REF_RE.match(ref):
            raise GitError(f"不合法的 ref：{ref!r}")

        def run():
            proc = self._git("rev-list", "--first-parent", "--timestamp", f"--since={int(since_ts)}", ref)
            rows = [line.split(" ", 1) for line in (proc.stdout or "").splitlines() if " " in line]
            return [(sha, int(ts)) for ts, sha in reversed(rows) if SHA_RE.match(sha) and ts.isdigit()]
        return self._memo(("fp", ref, int(since_ts)), run)

    def tag_sha(self, tag):
        if not re.match(r"^v[0-9]+\.[0-9]+\.[0-9]+$", tag):
            return ""
        return self.tip(f"refs/tags/{tag}")


def version_key(tag):
    m = re.match(r"^v?([0-9]+)\.([0-9]+)\.([0-9]+)$", str(tag or ""))
    return tuple(int(x) for x in m.groups()) if m else None
