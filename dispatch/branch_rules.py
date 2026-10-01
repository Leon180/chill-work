#!/usr/bin/env python3
"""分支 base 決策與守門，依 config 指定的 wiki（repo.wiki + repo.wiki_workflow_doc）。

這個 repo 有兩條並行的版本線：main 線與 hotfix 線，各環境可能分屬不同線。
2026-08-31 實測：main 在 v2.39.0，prod 跑 2.31.8，而 v2.31.7 不在 main 上。
所以 hotfix 的 base 不能用「最新 tag」——必須用 prod 實際部署的那個。
"""
import json
import re
import subprocess

import config

REPO = config.REPO

# 【Manual approval required】Use Run Id(Image tag): 2.31.8 as image tag to deploy prod
_APPROVAL_TITLE = re.compile(
    r"Use Run Id\(Image tag\):\s*(?P<tag>\S+)\s+as image tag to deploy\s+(?P<env>\w+)",
    re.I,
)
# wiki 記載的核准／否決關鍵字
_APPROVE_WORDS = re.compile(r"^\s*(approved|approve|lgtm|yes|ok)\s*$", re.I | re.M)
_DENY_WORDS = re.compile(r"^\s*(denied|deny|no|reject)\s*$", re.I | re.M)

# 只有 stg / prod 需要人工核准；dev / test 不開核准 issue（實測 dev/test 各 0 張）
APPROVAL_ENVS = tuple(config.get("deploy.approval_envs", ("stg", "prod")))


def _gh(args):
    try:
        out = subprocess.run(["gh", *args], cwd=REPO, capture_output=True,
                             text=True, timeout=90)
        return out.stdout if out.returncode == 0 else ""
    except Exception:
        return ""


def _git(args, cwd=REPO):
    try:
        out = subprocess.run(["git", *args], cwd=cwd, capture_output=True,
                             text=True, timeout=90)
        return out.stdout.strip() if out.returncode == 0 else ""
    except Exception:
        return ""


def _approval_outcome(issue):
    """核准 issue 關閉 ≠ 核准通過——deny 也會關。看留言判定。"""
    bodies = "\n".join(c.get("body") or "" for c in issue.get("comments") or [])
    if _DENY_WORDS.search(bodies):
        return "denied"
    if _APPROVE_WORDS.search(bodies):
        return "approved"
    return "unknown"


def deployed_tags():
    """各環境最近一次核准通過的 image tag。回傳 {env: tag}（tag 不帶 v）。"""
    raw = _gh(["issue", "list", "--state", "all", "--limit", "60",
               "--search", "Manual approval required",
               "--json", "number,title,createdAt,comments"])
    try:
        issues = json.loads(raw) if raw.strip() else []
    except ValueError:
        return {}
    newest = {}
    for issue in sorted(issues, key=lambda i: i.get("createdAt") or ""):
        matched = _APPROVAL_TITLE.search(issue.get("title") or "")
        if not matched:
            continue
        env = matched.group("env").lower()
        if env not in APPROVAL_ENVS:
            continue
        if _approval_outcome(issue) == "denied":
            continue
        newest[env] = {
            "tag": matched.group("tag"),
            "issue": issue.get("number"),
            "at": (issue.get("createdAt") or "")[:10],
        }
    return newest


def _as_git_tag(image_tag):
    """image tag 不帶 v，git tag 帶。run-id 形式（純數字）沒有對應 git tag。"""
    if not image_tag or image_tag.isdigit():
        return None
    return image_tag if image_tag.startswith("v") else f"v{image_tag}"


def hotfix_base():
    """hotfix 主分支該從哪切：prod 實際部署的那個 tag，不是最新 tag。"""
    prod = deployed_tags().get("prod")
    if not prod:
        return {"ok": False, "reason": "查不到核准通過的 deploy prod issue"}
    tag = _as_git_tag(prod["tag"])
    if not tag:
        return {"ok": False, "reason": f"prod 用的是 run-id 形式（{prod['tag']}），無對應 git tag",
                "prod": prod}
    exists = _git(["rev-parse", "-q", "--verify", tag])
    if not exists:
        return {"ok": False, "reason": f"{tag} 在本機不存在，先 git fetch --tags", "prod": prod}
    on_main = subprocess.run(["git", "merge-base", "--is-ancestor", tag, "origin/main"],
                             cwd=REPO, capture_output=True).returncode == 0
    return {
        "ok": True,
        "base": tag,
        "prod_image_tag": prod["tag"],
        "approval_issue": prod["issue"],
        "on_main": on_main,
        # wiki：main 線與 hotfix 線並行，各環境可能分屬不同線
        "warning": None if on_main else
                   f"{tag} 不在 main 上——這是維護線，PR 不能照常送 main；"
                   f"合併順序為 develop → hotfix → main",
    }


def base_for(kind, *, hotfix_line=False, stack_on=None):
    """kind ∈ fix | feat | chore | docs | hotfix。回傳 base 與需要人核可的點。"""
    if kind == "hotfix":
        return hotfix_base()
    if hotfix_line:
        branch = current_hotfix_branch()
        if not branch:
            return {"ok": False, "reason": "找不到現行的 hotfix/vX.X.X 主分支"}
        return {"ok": True, "base": branch,
                "note": "個別修復分支必須用 fix/** 命名——用 hotfix/** 會觸發 CI/CD；"
                        "合併順序 develop → hotfix → main"}
    if stack_on:
        return {"ok": True, "base": stack_on, "needs_approval": True,
                "note": f"疊在未合併的 {stack_on} 上，需 Leon 核可"}
    return {"ok": True, "base": "origin/main"}


def current_hotfix_branch():
    """wiki：同時只能存在一個 hotfix/vX.X.X 主分支。取版本最大的那條。"""
    raw = _git(["ls-remote", "--heads", "origin", "refs/heads/hotfix/v*"])
    names = [line.split("refs/heads/")[-1] for line in raw.splitlines() if line.strip()]
    if not names:
        return None
    def version_key(name):
        nums = re.findall(r"\d+", name)
        return tuple(int(n) for n in nums) if nums else (0,)
    return sorted(names, key=version_key)[-1]


def violations(owner=None):
    owner = owner or config.get("repo.branch_owner", "")
    """分支規則違規。只看 Leon 自己的分支——別人的不點名。"""
    found = []
    raw = _git(["ls-remote", "--heads", "origin", "refs/heads/hotfix/*"])
    names = [line.split("refs/heads/")[-1] for line in raw.splitlines() if line.strip()]
    mine = [n for n in names if owner in n]
    for name in mine:
        # wiki：切勿使用 hotfix/** 命名個別修復分支，會觸發 CI/CD
        if not re.fullmatch(r"hotfix/v[\d.]+", name):
            found.append({"branch": name, "rule": "個別修復分支不可用 hotfix/** 命名，會觸發 CI/CD"})
    version_lines = [n for n in names if re.fullmatch(r"hotfix/v[\d.]+", n)]
    if len(version_lines) > 1:
        found.append({"branch": None, "rule": f"同時只能有一個 hotfix/vX.X.X 主分支，現有 {len(version_lines)} 個",
                      "detail": sorted(version_lines), "owner": "全隊（不只 Leon）"})
    return found


if __name__ == "__main__":
    print("=== 各環境最近核准通過的 tag ===")
    for env, info in sorted(deployed_tags().items()):
        print(f"  {env:5} {info['tag']:12} #{info['issue']}  {info['at']}")
    print("\n=== hotfix base 決策 ===")
    print(" ", json.dumps(hotfix_base(), ensure_ascii=False))
    print("\n=== 現行 hotfix 主分支 ===")
    print(" ", current_hotfix_branch())
    print("\n=== 分支規則違規（僅 Leon） ===")
    for v in violations():
        print(" ", json.dumps(v, ensure_ascii=False))
