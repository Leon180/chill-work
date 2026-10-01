#!/usr/bin/env python3
"""projects 登記表的檢視與漂移偵測（研究 §②）。

兩件事，界線要畫清楚：

  登記表 = 權威。因為有些欄位**掃不出來**：hotfix/** 是保留前綴、PR gate 只在
           target=main 時跑、gh 帳號每個 turn 會 auto-revert、wiki 在別的 repo。
           這些沒有一個能從 .git 掃出來。

  掃描   = 漂移偵測器。`find <root> -maxdepth N -name .git` 跟登記表 diff，
           **只印不寫**（研究 §⑥7）。理由不是保守：我 2026-09-08 的掃描實際掃到
           `example-repo-wt-j1-filters`（一個 linked worktree，不是專案）
           與 `~/example/auth/example-auth`（真的漏登記）。**兩者長得一模一樣**，
           差別只有 `.git` 是檔案還是目錄。自動加會把第一個當成專案。

`cwd_valid` 這個欄位抄自 munder-difflin 的 `registry.json`（研究 §④）：
登記表會過期，而過期是靜默的——root 被砍掉之後，派工才會失敗。
"""
import json
import os
import subprocess
import sys

import config


def _git(root, *args):
    try:
        out = subprocess.run(["git", "-C", root, *args],
                             capture_output=True, text=True, timeout=30)
        return out.stdout.strip() if out.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _origin_default_branch(root):
    """origin/HEAD 指到哪。回 None 代表本機沒有這個 ref（不是「沒有預設分支」）。"""
    ref = _git(root, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    return ref.split("/", 1)[1] if ref.startswith("origin/") else None


def _slug_from_url(url):
    """git remote url → owner/repo。支援 ssh://、scp-like、https。

    ⚠️ 這台機器的 remote 走的是 `github.com` 這個 ssh host alias，
    不是 `github.com`——用 host 判斷是不是 GitHub 會全部漏掉。只取路徑尾兩段。
    """
    if not url:
        return None
    tail = url.rsplit(":", 1)[-1] if "://" not in url else url.split("://", 1)[1]
    tail = tail.split("/", 1)[-1] if "://" in url else tail
    tail = tail[:-4] if tail.endswith(".git") else tail
    parts = [p for p in tail.split("/") if p]
    return "/".join(parts[-2:]) if len(parts) >= 2 else None


def registered():
    """登記表 + 每一列的即時健康狀態。"""
    rows = []
    for name, spec in sorted(config.projects().items()):
        root = spec["root"]
        exists = os.path.isdir(root)
        dotgit = os.path.join(root, ".git")
        is_repo = os.path.isdir(dotgit) or os.path.isfile(dotgit)
        actual_default = _origin_default_branch(root) if is_repo else None
        actual_slug = _slug_from_url(_git(root, "remote", "get-url", "origin")) if is_repo else None
        rows.append({
            "name": name,
            "root": root,
            "cwd_valid": exists and is_repo,
            "declared_main_branch": spec.get("main_branch"),
            "actual_default_branch": actual_default,
            "branch_drift": bool(actual_default and spec.get("main_branch")
                                 and actual_default != spec.get("main_branch")),
            "declared_slug": spec.get("slug"),
            "actual_slug": actual_slug,
            "slug_drift": bool(actual_slug and spec.get("slug")
                               and actual_slug.lower() != spec.get("slug").lower()),
            "outside_root": bool(spec.get("outside_root")),
        })
    return rows


def _excluded(path):
    for frag in config.get("scan.exclude_path_contains", []):
        if frag in path:
            return True
    return False


def scan():
    """掃描 scan.roots 底下的 .git，跟登記表 diff。**只回結果，不寫任何東西。**"""
    roots = [os.path.expanduser(r) for r in config.get("scan.roots", [])]
    depth = config.get("scan.max_depth", 3)
    found = {}
    for root in roots:
        if not os.path.isdir(root):
            continue
        try:
            out = subprocess.run(
                ["find", root, "-maxdepth", str(depth), "-name", ".git"],
                capture_output=True, text=True, timeout=60).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        for line in out.splitlines():
            line = line.strip()
            if not line or _excluded(line):
                continue
            repo_root = os.path.dirname(line)
            # .git 是**檔案** = linked worktree，不是專案。這是唯一可靠的判準：
            # 路徑上看不出來（worktree 可以開在任何地方）。
            found[repo_root] = "worktree" if os.path.isfile(line) else "repo"

    registered_roots = {os.path.realpath(r["root"]): r["name"] for r in registered()}
    unregistered, worktrees = [], []
    for path, kind in sorted(found.items()):
        real = os.path.realpath(path)
        if kind == "worktree":
            worktrees.append({"path": path, "of": _git(path, "rev-parse", "--git-common-dir")})
            continue
        if real in registered_roots:
            continue
        unregistered.append({
            "path": path,
            "slug": _slug_from_url(_git(path, "remote", "get-url", "origin")),
            "default_branch": _origin_default_branch(path),
        })

    missing = [r for r in registered() if not r["cwd_valid"]]
    return {"scanned_roots": roots, "max_depth": depth,
            "unregistered": unregistered, "worktrees": worktrees,
            "missing": missing,
            "drift": [r for r in registered() if r["branch_drift"] or r["slug_drift"]]}


def print_table():
    print("=== projects 登記表 ===")
    print(f"{'專案':32} {'base':10} {'origin/HEAD':12} {'slug':44} cwd")
    print("─" * 118)
    for r in registered():
        mark = "✓" if r["cwd_valid"] else "✗"
        drift = ""
        if r["branch_drift"]:
            drift += "  ⚠️ base 與 origin/HEAD 不一致"
        if r["slug_drift"]:
            drift += f"  ⚠️ slug 實際為 {r['actual_slug']}"
        out_of_root = "  (root 外)" if r["outside_root"] else ""
        print(f"{r['name']:32} {str(r['declared_main_branch']):10} "
              f"{str(r['actual_default_branch']):12} {str(r['declared_slug']):44} {mark}"
              f"{out_of_root}{drift}")
    print(f"\n預設專案：{config.default_project()}"
          f"　（`repo.*` 是它的別名：repo.root = {config.get('repo.root')}）")


def print_scan():
    result = scan()
    print("=== 漂移偵測（只印不寫，研究 §⑥7）===")
    print(f"掃描根目錄：{', '.join(result['scanned_roots'])}　深度 {result['max_depth']}")

    print(f"\n[1] 掃到但沒登記的 repo（{len(result['unregistered'])} 個）")
    if not result["unregistered"]:
        print("    （無）")
    for item in result["unregistered"]:
        print(f"    {item['path']}")
        print(f"        slug={item['slug']}  default_branch={item['default_branch']}")
    if result["unregistered"]:
        print("    ↑ **不會自動加進登記表。** 要加就自己編 config.json——")
        print("      因為 slug / base 掃得出來，但保留前綴、CI 閘門、gh 帳號掃不出來。")

    print(f"\n[2] linked worktree（{len(result['worktrees'])} 個，**不是專案**）")
    if not result["worktrees"]:
        print("    （無）")
    for item in result["worktrees"]:
        print(f"    {item['path']}")
    if result["worktrees"]:
        print("    ↑ 判準是 `.git` 為檔案而非目錄。路徑上看不出來，")
        print("      而自動掃描把它當專案登記過（研究 §⑥7 的 example-repo-wt-j1-filters）。")

    print(f"\n[3] 登記了但 root 不存在／不是 repo（{len(result['missing'])} 個）")
    if not result["missing"]:
        print("    （無）")
    for item in result["missing"]:
        print(f"    {item['name']}  →  {item['root']}")

    print(f"\n[4] 登記值與實況不符（{len(result['drift'])} 個）")
    if not result["drift"]:
        print("    （無）")
    for item in result["drift"]:
        if item["branch_drift"]:
            print(f"    {item['name']}: 登記 base={item['declared_main_branch']}，"
                  f"origin/HEAD={item['actual_default_branch']}")
        if item["slug_drift"]:
            print(f"    {item['name']}: 登記 slug={item['declared_slug']}，"
                  f"實際={item['actual_slug']}")
    print("\n※ 這支指令不修改任何檔案。**掃描結果不得直接驅動派工。**")


if __name__ == "__main__":
    if "--json" in sys.argv:
        payload = {"registered": registered()}
        if "--scan" in sys.argv:
            payload["scan"] = scan()
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    elif "--scan" in sys.argv:
        print_scan()
    else:
        print_table()
