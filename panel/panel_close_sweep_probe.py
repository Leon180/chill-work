"""結案盤點的**事實收集**：git／gh／transcript mtime。規則判定在 panel_close_sweep.py。

這一檔只回「看到了什麼」（原始數字、行、錯誤原文），不下結論——
結論集中在規則那一檔，才測得到「讀不到＝unknown，不是可結」。

- 每個外部呼叫都有逾時；失敗一律帶錯誤原文回去，不回 0。
- `git --no-optional-locks`：`git status` 預設會順手刷新 index（寫 .git/index.lock），
  唯讀盤點不該在別人的 worktree 裡留下寫入。
- gh 有 TTL 快取（gh 會被限流；盤點可能一次掃十幾支）。不用 ClickUp，本功能不需要。
- transcript 只 stat（mtime），**不讀內容**。
"""
import json
import os
import re
import subprocess
import threading
import time

import panel_inbox
import panel_resources

GIT_TIMEOUT_S = float(os.environ.get("PANEL_SWEEP_GIT_TIMEOUT_S") or 20)
GH_TIMEOUT_S = float(os.environ.get("PANEL_SWEEP_GH_TIMEOUT_S") or 30)
GH_TTL_S = float(os.environ.get("PANEL_SWEEP_GH_TTL_S") or 300)
CLAUDE_BIN = os.environ.get("PANEL_CLAUDE_BIN") or "claude"
GH_BIN = os.environ.get("PANEL_GH_BIN") or "gh"
PANEL_REPO = os.path.expanduser(os.environ.get("PANEL_REPO") or "~/cat-cafe-panel")
PANEL_MAIN = os.environ.get("PANEL_MAIN_BRANCH") or "main"
_BRANCH_RE = re.compile(r"^[A-Za-z0-9._/@+-]{1,200}$")


def run(argv, cwd=None, timeout=GIT_TIMEOUT_S):
    """回 (stdout, 錯誤原文)。錯誤原文非空＝這個事實讀不到。"""
    try:
        r = subprocess.run(argv, cwd=cwd, capture_output=True, text=True,
                           timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        return "", f"{type(exc).__name__}: {exc}"
    if r.returncode != 0:
        return "", f"{' '.join(argv[:4])} rc={r.returncode}：{(r.stderr or r.stdout).strip()[:300]}"
    return r.stdout, ""


def git(path, *args):
    return run(["git", "--no-optional-locks", "-C", path, *args])


class TtlCache:
    def __init__(self, ttl_s):
        self.ttl_s, self._data, self._lock = ttl_s, {}, threading.Lock()

    def get(self, key, build, now=None):
        now = time.time() if now is None else now
        with self._lock:
            hit = self._data.get(key)
            if hit and now - hit[0] < self.ttl_s:
                return hit[1]
        value = build()
        # 失敗的結果不快取：gh 暫時性失敗不該讓之後五分鐘都是 unknown
        if not value[1]:
            with self._lock:
                self._data[key] = (now, value)
        return value

    def clear(self):
        with self._lock:
            self._data.clear()


GH_CACHE = TtlCache(GH_TTL_S)


def pr_for_branch(path, branch, common_dir):
    """回 (PR 清單, 錯誤原文)。清單是 gh 的原始 JSON（number/state/baseRefName/url/statusCheckRollup）。"""
    def build():
        out, err = run([GH_BIN, "pr", "list", "--head", branch, "--state", "all", "--limit", "5",
                        "--json", "number,state,baseRefName,url,statusCheckRollup"],
                       cwd=path, timeout=GH_TIMEOUT_S)
        if err:
            return [], err
        try:
            data = json.loads(out or "[]")
        except ValueError as exc:
            return [], f"gh 回傳不是 JSON：{exc}"
        return (data, "") if isinstance(data, list) else ([], "gh 回傳不是清單")
    return GH_CACHE.get((common_dir, branch), build)


def _target(path, prs):
    """cherry 要比對的目標分支：PR 的 base 優先，其次 origin 的預設分支。"""
    for pr in prs:
        base = pr.get("baseRefName") if isinstance(pr, dict) else None
        if isinstance(base, str) and _BRANCH_RE.match(base):
            return "origin/" + base, ""
    out, err = git(path, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    if not err and out.strip():
        return out.strip(), ""
    return "", "找不到比對目標（沒有 PR base，也沒有 origin/HEAD）：" + (err or "空白")


def _cherry(path, target):
    """回 ([(sign, subject)], 錯誤)。`-`＝目標已有等價 commit，`+`＝沒有。"""
    out, err = git(path, "cherry", "-v", target, "HEAD")
    if err:
        return [], err
    rows = []
    for line in out.splitlines():
        parts = line.split(" ", 2)
        if len(parts) >= 2 and parts[0] in "+-":
            rows.append((parts[0], parts[2] if len(parts) > 2 else ""))
    return rows, ""


def worktree_facts(path):
    """一支 worktree 的原始事實。每個欄位旁邊有 *_err，非空＝那一項讀不到。"""
    facts = {"path": path or "", "exists": bool(path) and os.path.isdir(path or "")}
    if not facts["exists"]:
        return facts
    out, facts["dirty_err"] = git(path, "status", "--porcelain")
    facts["dirty"] = out.splitlines()
    out, err = git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    common = out.strip()
    facts["is_panel"] = (not err) and os.path.realpath(common) == os.path.realpath(
        os.path.join(PANEL_REPO, ".git"))
    out, err = git(path, "rev-parse", "--abbrev-ref", "HEAD")
    branch = out.strip()
    facts["branch"] = branch if (not err and branch != "HEAD" and _BRANCH_RE.match(branch)) else ""
    if facts["is_panel"]:
        out, facts["panel_err"] = git(path, "rev-list", "--count", f"{PANEL_MAIN}..HEAD")
        facts["panel_ahead"] = int(out.strip()) if out.strip().isdigit() else None
        return facts
    prs, facts["pr_err"] = (pr_for_branch(path, facts["branch"], common) if facts["branch"]
                            else ([], "detached HEAD，查不了 PR"))
    facts["prs"] = prs
    target, err = _target(path, prs)
    facts["target"] = target
    facts["cherry"], facts["cherry_err"] = _cherry(path, target) if target else ([], err)
    return facts


def transcript_age_s(sid, jobs_dir, projects_dir, now=None):
    """transcript（含 subagents/*.jsonl）距上次變動幾秒；找不到回 None。只 stat 不讀。"""
    now = time.time() if now is None else now
    job = panel_resources.read_job(jobs_dir, sid)
    path = panel_resources.transcript_path(job, job.get("sessionId") or "", projects_dir)
    newest = panel_inbox._newest_mtime(path) if path else None
    return None if newest is None else max(0, round(now - newest))


def agents_all():
    """`claude agents --json --all` 的 background 列。讀不到回 (None, 錯誤原文)。"""
    out, err = run([CLAUDE_BIN, "agents", "--json", "--all"], timeout=30)
    if err:
        return None, err
    try:
        data = json.loads(out)
    except ValueError as exc:
        return None, f"claude agents 回傳不是 JSON：{exc}"
    if not isinstance(data, list):
        return None, "claude agents 回傳不是清單"
    return [r for r in data if isinstance(r, dict) and r.get("kind") == "background"], ""
