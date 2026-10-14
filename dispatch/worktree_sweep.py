#!/usr/bin/env python3
"""安全的 worktree 清理——這一版只有 dry-run（Leon 決策 fd5776238fea；規格 q-sweep.md）。

為什麼：cts-member-server 累積 158 個 worktree／52 GB；2026-10-01 用 --force 刪 worktree，連帶刪掉了
只存在 worktree 裡的報告（memory worktree_sweep_deletes_reports）。所以規則是「寧可留、不可錯刪」：

候選（**全部**成立才列為 remove）：
  1. 不是主 checkout、不是 git 標成 prunable（目錄已不在）的。
  2. 沒有被活著的 session 鎖住（`git worktree list` 的 locked … pid N，且該 pid 還在）。
  3. 對得到 session，而且那支 session 已結案（dispatch-closed.json）。對不到 → keep（不猜）。
  4. 沒有任何 commit 只存在本機（`rev-list HEAD --not --remotes` = 0）。
  5. 沒有未提交的追蹤檔變更。
  6. 報告類未追蹤檔（*.md、CLAIMS.jsonl、NEXT_ACTION.json）會先封存；**其他**未追蹤檔還在的話，
     `git worktree remove`（不加 --force）會拒絕 → 列為 manual，由人處理。
封存：報告放進 orch-mail 指標倉（REPORT-*.md／*.md）＋原檔複製到 ~/lab/worktree-archive/<repo>/<名稱>-<日期>/。

  worktree_sweep.py --repo <repo 路徑> [--json] [--no-size]     # dry-run：只讀，不刪、不封存
對應 session 用 dispatch-intent.json（slug＝worktree 名）與 jobs 目錄路徑；**不讀** ~/.claude/jobs/*/state.json（worker 契約第 5 條）。
"""
import argparse
import json
import os
import re
import subprocess
import sys

HOME = os.path.expanduser("~")
REPORT_RE = re.compile(r"(^|/)(REPORT[^/]*\.md|CLAIMS\.jsonl|NEXT_ACTION\.json|[^/]+\.md)$")
LOCK_PID_RE = re.compile(r"\bpid (\d+)\b")
JOB_PATH_RE = re.compile(r"/\.claude/jobs/([0-9a-f]{8})/")


# ── 純函式 ─────────────────────────────────────────────────
def parse_worktrees(porcelain):
    """`git worktree list --porcelain` → [{path, head, branch, detached, locked, prunable, main}]。第一個是主 checkout。"""
    out, cur = [], None
    for line in porcelain.splitlines():
        if line.startswith("worktree "):
            cur = {"path": line[9:], "head": "", "branch": "", "detached": False, "locked": None, "prunable": None}
            out.append(cur)
        elif cur is None:
            continue
        elif line.startswith("HEAD "):
            cur["head"] = line[5:]
        elif line.startswith("branch "):
            cur["branch"] = line[7:].replace("refs/heads/", "", 1)
        elif line == "detached":
            cur["detached"] = True
        elif line.startswith("locked"):
            cur["locked"] = line[7:] or "locked"
        elif line.startswith("prunable"):
            cur["prunable"] = line[9:] or "prunable"
    for i, w in enumerate(out):
        w["main"] = i == 0
    return out


def split_status(porcelain):
    """`git status --porcelain --ignored` → (追蹤檔變更數, 未追蹤檔清單, 被忽略檔清單)。

    被忽略的也要列：`git worktree remove`（不加 --force）會**默默刪掉被忽略的檔**。2026-10-14 實查：
    cts-member-server 的 chillwork worktree 裡，STATUS-chillwork.md 與 CLAIMS.jsonl 都是被忽略的——
    只看 `??` 的話，這兩份報告會在不被封存的情況下被刪，正是 10-01 的事故形狀。"""
    tracked, untracked, ignored = 0, [], []
    for line in porcelain.splitlines():
        if line.startswith("?? "):
            untracked.append(line[3:].strip('"'))
        elif line.startswith("!! "):
            ignored.append(line[3:].strip('"'))
        elif line.strip():
            tracked += 1
    return tracked, untracked, ignored


def sessions_for(w, intent):
    """worktree → 對得到的 session id（intent 的 slug＝worktree 名；或路徑在 ~/.claude/jobs/<id>/ 底下）。"""
    name = os.path.basename(w["path"].rstrip("/"))
    ids = {sid[:8] for sid, row in intent.items() if isinstance(row, dict) and row.get("slug") == name}
    m = JOB_PATH_RE.search(w["path"] + "/")
    if m:
        ids.add(m.group(1))
    return sorted(ids)


def decide(f):
    """f：一個 worktree 的事實。回 (verdict, reasons, archive)。verdict ∈ remove／keep／manual／prune。"""
    if f["main"]:
        return "keep", ["主 checkout"], []
    if f.get("prunable") or not f.get("exists", True):
        return "prune", ["目錄已不在（git worktree prune 即可，不會刪任何檔）"], []
    reasons = []
    if f.get("locked"):
        reasons.append("被活著的 session 鎖住" if f.get("lock_alive") else "有鎖但 pid 已不在（stale lock，要先 unlock）")
    if not f["sessions"]:
        reasons.append("對不到 session（不猜，留著）")
    elif not f["closed"]:
        reasons.append("session 還沒結案：" + ", ".join(f["sessions"]))
    if f["unpushed"] is None:
        reasons.append("算不出未推的 commit（git 失敗）")
    elif f["unpushed"] > 0:
        reasons.append(f"有 {f['unpushed']} 個 commit 只在本機")
    if f["tracked_changes"] is None:
        reasons.append("讀不到 git status")
    elif f["tracked_changes"] > 0:
        reasons.append(f"有 {f['tracked_changes']} 個未提交的追蹤檔變更")
    # 報告類：未追蹤或被忽略的都要封存（被忽略的會被 remove 默默刪掉）。其他被忽略檔（建置產物、快取）可以跟著刪；
    # 其他**未追蹤**檔則會讓 remove 拒絕 → manual。被忽略的整個目錄（例如 graft/）不往裡面找，見 README 的限制。
    archive = [p for p in (f.get("untracked") or []) + (f.get("ignored") or []) if REPORT_RE.search(p)]
    other = [p for p in f.get("untracked") or [] if not REPORT_RE.search(p)]
    if reasons:
        stale = f.get("locked") and not f.get("lock_alive") and len(reasons) == 1
        return ("manual" if stale else "keep"), reasons, archive
    if other:
        return "manual", [f"封存報告後仍有 {len(other)} 個其他未追蹤檔（remove 不加 --force 會拒絕）：" + ", ".join(other[:3])], archive
    return "remove", ["已結案、沒有未推 commit、沒有未提交變更" + (f"；先封存 {len(archive)} 個報告檔" if archive else "")], archive


# ── I/O（全部唯讀）──────────────────────────────────────────
def _git(path, *args):
    try:
        proc = subprocess.run(["git", "-C", path, *args], capture_output=True, text=True, timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return proc.stdout if proc.returncode == 0 else None


def _pid_alive(locked):
    m = LOCK_PID_RE.search(locked or "")
    if not m:
        return False
    try:
        os.kill(int(m.group(1)), 0)
        return True
    except PermissionError:
        return True
    except (OSError, ValueError):
        return False


def _size_kb(path):
    try:
        proc = subprocess.run(["du", "-sk", path], capture_output=True, text=True, timeout=300, check=False)
        return int(proc.stdout.split()[0]) if proc.stdout else None
    except (OSError, subprocess.TimeoutExpired, ValueError, IndexError):
        return None


def _load(path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def gather(repo, intent, closed, with_size=True):
    porcelain = _git(repo, "worktree", "list", "--porcelain")
    if porcelain is None:
        raise SystemExit(f"讀不到 {repo} 的 worktree 清單")
    rows = []
    for w in parse_worktrees(porcelain):
        f = {**w, "exists": os.path.isdir(w["path"]), "sessions": sessions_for(w, intent)}
        f["closed"] = bool(f["sessions"]) and all(s in closed for s in f["sessions"])
        f["lock_alive"] = _pid_alive(w["locked"]) if w["locked"] else False
        if f["exists"] and not w["main"]:
            status = _git(w["path"], "status", "--porcelain", "--ignored")
            f["tracked_changes"], f["untracked"], f["ignored"] = split_status(status) if status is not None else (None, [], [])
            unpushed = _git(w["path"], "rev-list", "--count", "HEAD", "--not", "--remotes")
            f["unpushed"] = int(unpushed.strip()) if unpushed and unpushed.strip().isdigit() else None
        else:
            f["tracked_changes"], f["untracked"], f["ignored"], f["unpushed"] = 0, [], [], 0
        f["size_kb"] = _size_kb(w["path"]) if with_size and f["exists"] and not w["main"] else None
        f["verdict"], f["reasons"], f["archive"] = decide(f)
        rows.append(f)
    return rows


def render(rows, repo):
    order = {"remove": 0, "manual": 1, "prune": 2, "keep": 3}
    total = {}
    for r in rows:
        total[r["verdict"]] = total.get(r["verdict"], 0) + (r["size_kb"] or 0)
    head = [f"# worktree 清理 dry-run：{repo}", "",
            "| 判定 | 個數 | 大小 |", "|---|---|---|"]
    for v in ("remove", "manual", "prune", "keep"):
        n = sum(1 for r in rows if r["verdict"] == v)
        head.append(f"| {v} | {n} | {total.get(v, 0) / 1048576:.1f} GB |")
    head += ["", "| worktree | 判定 | 大小 | 原因 | 會先封存 |", "|---|---|---|---|---|"]
    for r in sorted(rows, key=lambda r: (order[r["verdict"]], -(r["size_kb"] or 0))):
        size = f"{(r['size_kb'] or 0) / 1024:.0f} MB" if r["size_kb"] is not None else "—"
        name = os.path.relpath(r["path"], HOME) if r["path"].startswith(HOME) else r["path"]
        head.append(f"| `~/{name}` | {r['verdict']} | {size} | {'；'.join(r['reasons'])} | {len(r['archive'])} |")
    return "\n".join(head) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--repo", required=True)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--no-size", action="store_true")
    args = ap.parse_args(argv)
    intent = _load(os.path.join(HOME, ".claude", "dispatch-intent.json"))
    closed = {k[:8] for k in _load(os.path.join(HOME, ".claude", "dispatch-closed.json"))}
    rows = gather(os.path.abspath(args.repo), intent, closed, not args.no_size)
    print(json.dumps(rows, ensure_ascii=False, indent=1) if args.json else render(rows, args.repo))
    return 0


if __name__ == "__main__":
    sys.exit(main())
