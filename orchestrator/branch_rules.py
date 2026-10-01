#!/usr/bin/env python3
"""分支 base 決策與守門——**去單例化版本**（研究 §⑤階段 2）。

## v1 的 bug（讀碼確認，非推測）

    v1 branch_rules.py:14   REPO = config.REPO            ← import 時算好的常數
    v1 branch_rules.py:31   subprocess.run(["gh", *args], cwd=REPO, ...)
    v1 dispatch.sh:311      --repo)  _set_repo "$2"        ← 只覆寫 shell 變數

`dispatch.sh --repo` 覆寫的是 shell 的 `$REPO`，**覆寫不到 python module 的 `REPO`**。
所以跨 repo 派工時，分支／base／部署判定仍然在用 example-repo 的規則算，
而且**不會報錯**——它會安靜地回一個對 example-repo 為真、對目標 repo 為假的答案。

## 這不是理論風險，量得出來（2026-09-08 實測 origin/HEAD）

    example-portal-api   實際 default branch = dev
    example-pdfcpu                  實際 default branch = example
    example-text2sql                實際 default branch = master

v1 的 `base_for("fix")` 對這三個 repo 一律回 `origin/main`。
**6 個公司 repo 裡有 3 個會拿到錯的 base。**

## v2 的作法

每個函式都收 `project` 參數（登記名／路徑／None=預設專案），沒有任何 module-level
的 repo 常數。`base_for()` 的 fallback 從寫死的 `"origin/main"` 改成
`f"origin/{spec['main_branch']}"`。

hotfix 那條線的邏輯**只對登記表裡 `hotfix_line: true` 的專案成立**——
v1 把 example-repo 的雙版本線規則套到所有 repo 上，那也是同一個單例問題。
"""
import json
import re
import subprocess
import sys

import config

# 【Manual approval required】Use Run Id(Image tag): 2.31.8 as image tag to deploy prod
_APPROVAL_TITLE = re.compile(
    r"Use Run Id\(Image tag\):\s*(?P<tag>\S+)\s+as image tag to deploy\s+(?P<env>\w+)",
    re.I,
)
_APPROVE_WORDS = re.compile(r"^\s*(approved|approve|lgtm|yes|ok)\s*$", re.I | re.M)
_DENY_WORDS = re.compile(r"^\s*(denied|deny|no|reject)\s*$", re.I | re.M)

APPROVAL_ENVS = tuple(config.get("deploy.approval_envs", ("stg", "prod")))

# ⚠️ **v1 相容 shim，v2 自己一行都不用它。**
#
# 借用的 v1 `board.py:26` 寫著 `REPO = branch_rules.REPO`。單純刪掉這個常數，
# `orch.sh --doctor` 會在 import board 時炸 AttributeError——這正是它被寫出來要抓的
# 東西（2026-09-08 第一次跑 --doctor 就抓到了）。
#
# 保留它 ≠ 保留那個 bug：bug 不是「有一個叫 REPO 的常數」，是「**決策函式**
# 用它當隱含的 cwd，於是 --repo 覆寫不到」。v2 的每個決策函式都收 project 參數，
# 沒有一個讀這一行。這裡只是讓借用的舊模組拿到它預期的預設專案根目錄。
REPO = config.REPO


def _spec(project):
    """project 參數 → 登記表的那一列。查無此專案會拋 UnknownProject，**不 fallback**。"""
    return config.project(project)


def _gh(spec, args):
    try:
        out = subprocess.run(["gh", *args], cwd=spec["root"], capture_output=True,
                             text=True, timeout=90)
        return out.stdout if out.returncode == 0 else ""
    except Exception:
        return ""


def _git(spec, args, cwd=None):
    try:
        out = subprocess.run(["git", *args], cwd=cwd or spec["root"],
                             capture_output=True, text=True, timeout=90)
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


def deployed_tags(project=None):
    """各環境最近一次核准通過的 image tag。回 {env: {...}}（tag 不帶 v）。"""
    spec = _spec(project)
    raw = _gh(spec, ["issue", "list", "--state", "all", "--limit", "60",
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
        newest[env] = {"tag": matched.group("tag"), "issue": issue.get("number"),
                       "at": (issue.get("createdAt") or "")[:10]}
    return newest


def _as_git_tag(image_tag):
    """image tag 不帶 v，git tag 帶。run-id 形式（純數字）沒有對應 git tag。"""
    if not image_tag or image_tag.isdigit():
        return None
    return image_tag if image_tag.startswith("v") else f"v{image_tag}"


def hotfix_base(project=None):
    """hotfix 主分支該從哪切：prod 實際部署的那個 tag，不是最新 tag。

    v2 新增的前置檢查：這個專案有沒有 hotfix 線。沒有就明講「不適用」，
    不要回一個看起來像答案的東西。
    """
    spec = _spec(project)
    if not spec.get("hotfix_line"):
        return {"ok": False, "project": spec["name"],
                "reason": f"{spec['name']} 沒有 hotfix 線（登記表 hotfix_line=false）——"
                          f"這個專案不走雙版本線，base 用 origin/{spec.get('main_branch')}"}
    prod = deployed_tags(project).get("prod")
    if not prod:
        return {"ok": False, "project": spec["name"], "reason": "查不到核准通過的 deploy prod issue"}
    tag = _as_git_tag(prod["tag"])
    if not tag:
        return {"ok": False, "project": spec["name"],
                "reason": f"prod 用的是 run-id 形式（{prod['tag']}），無對應 git tag", "prod": prod}
    if not _git(spec, ["rev-parse", "-q", "--verify", tag]):
        return {"ok": False, "project": spec["name"],
                "reason": f"{tag} 在本機不存在，先 git fetch --tags", "prod": prod}
    main_ref = f"origin/{spec.get('main_branch', 'main')}"
    on_main = subprocess.run(["git", "merge-base", "--is-ancestor", tag, main_ref],
                             cwd=spec["root"], capture_output=True).returncode == 0
    return {
        "ok": True, "project": spec["name"], "base": tag,
        "prod_image_tag": prod["tag"], "approval_issue": prod["issue"], "on_main": on_main,
        "warning": None if on_main else
                   f"{tag} 不在 {main_ref} 上——這是維護線，PR 不能照常送 {spec.get('main_branch')}；"
                   f"合併順序為 {spec.get('dev_branch')} → hotfix → {spec.get('main_branch')}",
    }


def base_for(kind, *, project=None, hotfix_line=False, stack_on=None):
    """kind ∈ fix | feat | chore | docs | hotfix。回傳 base 與需要人核可的點。

    **v1 的 fallback 寫死 `"origin/main"`；v2 讀登記表。** 這是整個 v2 最實際的差異：
    對 portal-api 應回 origin/dev、對 pdfcpu 應回 origin/example、
    對 text2sql 應回 origin/master。
    """
    spec = _spec(project)
    main_branch = spec.get("main_branch") or "main"
    if kind == "hotfix":
        return hotfix_base(project)
    if hotfix_line:
        if not spec.get("hotfix_line"):
            return {"ok": False, "project": spec["name"],
                    "reason": f"{spec['name']} 沒有 hotfix 線，不能指定 --hotfix-line"}
        branch = current_hotfix_branch(project)
        if not branch:
            return {"ok": False, "project": spec["name"], "reason": "找不到現行的 hotfix/vX.X.X 主分支"}
        return {"ok": True, "project": spec["name"], "base": branch,
                "note": "個別修復分支必須用 fix/** 命名——用 hotfix/** 會觸發 CI/CD；"
                        f"合併順序 {spec.get('dev_branch')} → hotfix → {main_branch}"}
    if stack_on:
        return {"ok": True, "project": spec["name"], "base": stack_on, "needs_approval": True,
                "note": f"疊在未合併的 {stack_on} 上，需 Leon 核可"}
    return {"ok": True, "project": spec["name"], "base": f"origin/{main_branch}",
            "source": "登記表 projects.%s.main_branch" % spec["name"]}


def current_hotfix_branch(project=None):
    """wiki：同時只能存在一個 hotfix/vX.X.X 主分支。取版本最大的那條。"""
    spec = _spec(project)
    if not spec.get("hotfix_line"):
        return None
    raw = _git(spec, ["ls-remote", "--heads", "origin", "refs/heads/hotfix/v*"])
    names = [line.split("refs/heads/")[-1] for line in raw.splitlines() if line.strip()]
    if not names:
        return None

    def version_key(name):
        nums = re.findall(r"\d+", name)
        return tuple(int(n) for n in nums) if nums else (0,)

    return sorted(names, key=version_key)[-1]


def violations(project=None, owner=None):
    """分支規則違規。只看指定 owner 自己的分支——別人的不點名。

    v2 差別：保留前綴改成讀登記表的 `reserved_branch_prefixes`，沒登記的專案
    就不套 hotfix 規則（v1 把 example-repo 的規則套到每個 repo 上）。
    """
    spec = _spec(project)
    owner = owner or spec.get("branch_owner") or ""
    if "hotfix/**" not in (spec.get("reserved_branch_prefixes") or []):
        return []
    found = []
    raw = _git(spec, ["ls-remote", "--heads", "origin", "refs/heads/hotfix/*"])
    names = [line.split("refs/heads/")[-1] for line in raw.splitlines() if line.strip()]
    mine = [n for n in names if owner and owner in n]
    for name in mine:
        # wiki §4：切勿使用 hotfix/** 命名個別修復分支，會觸發 CI/CD
        if not re.fullmatch(r"hotfix/v[\d.]+", name):
            found.append({"project": spec["name"], "branch": name,
                          "rule": "個別修復分支不可用 hotfix/** 命名，會觸發 CI/CD"})
    version_lines = [n for n in names if re.fullmatch(r"hotfix/v[\d.]+", n)]
    if len(version_lines) > 1:
        found.append({"project": spec["name"], "branch": None,
                      "rule": f"同時只能有一個 hotfix/vX.X.X 主分支，現有 {len(version_lines)} 個",
                      "detail": sorted(version_lines), "owner": "全隊（不只 Leon）"})
    return found


def _demo():
    """展示去單例化的效果：同一支函式對每個專案給出不同（且正確）的 base。"""
    print("=== base_for('fix') 逐專案（不打網路，純登記表查表）===")
    print(f"{'專案':32} {'v2 回傳':24} {'v1 會回傳':16} 一致？")
    print("─" * 92)
    for name in sorted(config.projects()):
        got = base_for("fix", project=name)
        v1_would = "origin/main"
        same = "✓" if got.get("base") == v1_would else "✗ v1 會給錯的 base"
        print(f"{name:32} {str(got.get('base')):24} {v1_would:16} {same}")
    print("\n=== 查無此專案時的行為 ===")
    try:
        base_for("fix", project="does-not-exist")
        print("  ✗ 沒有拋錯——這就是 v1 的靜默 fallback 行為，不該發生")
    except config.UnknownProject as exc:
        print("  ✓ 拋 UnknownProject，不靜默 fallback：")
        for line in str(exc).splitlines():
            print(f"    {line}")


if __name__ == "__main__":
    if "--demo" in sys.argv or len(sys.argv) == 1:
        _demo()
    else:
        proj = sys.argv[1]
        print(f"=== {proj} ===")
        print("base_for('fix')     ", json.dumps(base_for("fix", project=proj), ensure_ascii=False))
        print("hotfix_base()       ", json.dumps(hotfix_base(proj), ensure_ascii=False))
        print("current_hotfix      ", current_hotfix_branch(proj))
        for v in violations(proj):
            print("violation           ", json.dumps(v, ensure_ascii=False))
