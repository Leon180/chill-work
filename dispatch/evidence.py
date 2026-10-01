#!/usr/bin/env python3
"""四項不依賴命名的檢查：判斷「這個修正是否真的不在 main 上」。

「我的分支沒進 main」是弱訊號，不足以斷定「沒人做」——別人可能用不同命名
實作、修在別處、或用設定/資料解掉（CF1010 的客戶端修復就是先補 system_config
資料）。四項全指向「行為不存在」才可標 P0；任一項不確定就標「需人工確認」。
"""
import re
import subprocess

import config

REPO = config.REPO

# 分支若新增這類識別碼，可以直接看該值在 main 上是否已被別人用掉
_ENUM_ASSIGN = re.compile(r"^\s*(?P<name>[A-Z]\w+)\s*=\s*(?P<value>-?\d+)")
_GENERATED = re.compile(r"wire_gen|/mock/|_mock\.go|\.pb\.go|^docs/|go\.sum")

# 每個功能都往同一位置 append 的共用檔案。在這些檔案裡命中關鍵字，對「這個
# 特定行為是否存在」沒有資訊量——它們幾乎必然命中。行為 grep 必須排除。
_APPEND_POINTS = config.APPEND_POINTS


def _git(args, cwd=REPO):
    try:
        out = subprocess.run(["git", *args], cwd=cwd, capture_output=True,
                             text=True, timeout=90)
        return out.stdout if out.returncode == 0 else ""
    except Exception:
        return ""


def _added_lines(worktree, base):
    raw = _git(["diff", base, "HEAD"], cwd=worktree)
    return [line[1:] for line in raw.splitlines()
            if line.startswith("+") and not line.startswith("+++")]


def check_enum_slot(worktree, base):
    """檢查 1：分支新增的識別碼槽位，在 main 上是否已被別人佔用。"""
    added = [ln for ln in _added_lines(worktree, base) if _ENUM_ASSIGN.match(ln)]
    if not added:
        return {"name": "識別碼槽位", "verdict": "n/a", "detail": "此分支未新增列舉值"}
    taken, free = [], []
    for line in added[:8]:
        matched = _ENUM_ASSIGN.match(line)
        value = matched.group("value")
        # 在 main 上找「= <同一個值」，看該槽位是否已被使用
        hit = _git(["grep", "-n", "-E", rf"=\s*{re.escape(value)}\s*($|//)",
                    "origin/main", "--", "model/enum/", "errs/"])
        (taken if hit.strip() else free).append(f"{matched.group('name')}={value}")
    if taken:
        return {"name": "識別碼槽位", "verdict": "occupied",
                "detail": f"main 上已被佔用：{', '.join(taken)}"}
    return {"name": "識別碼槽位", "verdict": "absent",
            "detail": f"main 上空著：{', '.join(free)}"}


def check_behavior_grep(worktree, base, keywords):
    """檢查 2：不限命名的行為 grep。keywords 是語意關鍵字，不是分支的符號名。"""
    if not keywords:
        return {"name": "行為 grep", "verdict": "n/a", "detail": "未提供語意關鍵字"}
    touched = [f for f in _git(["diff", "--name-only", base, "HEAD"], cwd=worktree).splitlines()
               if f.endswith(".go") and not _GENERATED.search(f) and f not in _APPEND_POINTS]
    if not touched:
        return {"name": "行為 grep", "verdict": "n/a",
                "detail": "無可判定的 Go 檔變更（已排除產生檔與 append-point 共用檔）"}
    pattern = "|".join(re.escape(k) for k in keywords)
    # 回報命中的「那一行」，不只是檔名——檔名對人判斷沒有用，行內容才有。
    hit = _git(["grep", "-n", "-E", pattern, "origin/main", "--", *touched[:20]])
    lines = [ln.strip() for ln in hit.splitlines() if ln.strip()][:6]
    if lines:
        return {"name": "行為 grep", "verdict": "present",
                "detail": f"main 命中 {len(hit.splitlines())} 行，前幾行：",
                "matches": lines}
    return {"name": "行為 grep", "verdict": "absent",
            "detail": f"main 在這些檔案中查無 {pattern}",
            "searched": touched[:20]}


def check_recent_commits(worktree, base, limit=4):
    """檢查 3：相關檔案在 main 的近期 commit 是誰、在做什麼。"""
    touched = [f for f in _git(["diff", "--name-only", base, "HEAD"], cwd=worktree).splitlines()
               if f.endswith(".go") and not _GENERATED.search(f)]
    if not touched:
        return {"name": "近期 commit", "verdict": "n/a", "detail": "無相關檔案"}
    lines = _git(["log", "origin/main", f"-{limit}", "--format=%ad %an %s",
                  "--date=short", "--", *touched[:10]]).strip().splitlines()
    if not lines:
        return {"name": "近期 commit", "verdict": "absent",
                "detail": "main 上這些檔案沒有任何 commit"}
    # 這項只提供脈絡供人判斷，不參與 gating（見 assess）
    return {"name": "近期 commit", "verdict": "context",
            "detail": lines[:limit]}


def check_file_exists(worktree, base):
    """檢查 4：分支新建的檔案在 main 上存不存在。"""
    raw = _git(["diff", "--name-status", base, "HEAD"], cwd=worktree)
    created = [line.split("\t", 1)[1] for line in raw.splitlines()
               if line.startswith("A\t") and line.endswith(".go")]
    created = [f for f in created if not _GENERATED.search(f) and not f.endswith("_test.go")]
    if not created:
        return {"name": "新建檔案", "verdict": "n/a", "detail": "此分支未新建非測試 Go 檔"}
    missing = [f for f in created if not _git(["cat-file", "-e", f"origin/main:{f}"])
               and subprocess.run(["git", "cat-file", "-e", f"origin/main:{f}"],
                                  cwd=REPO, capture_output=True).returncode != 0]
    if missing:
        return {"name": "新建檔案", "verdict": "absent",
                "detail": f"main 上不存在：{', '.join(missing[:3])}"}
    return {"name": "新建檔案", "verdict": "present", "detail": "新建的檔在 main 上都有"}


def assess(worktree, base, keywords=()):
    """跑四項檢查，回傳可否標 P0。

    四項全指向「不存在」→ p0；任一項不確定 → needs_human。
    """
    checks = [
        check_enum_slot(worktree, base),
        check_behavior_grep(worktree, base, keywords),
        check_recent_commits(worktree, base),
        check_file_exists(worktree, base),
    ]
    # "context" 只供人閱讀，不參與 gating
    gating = [c for c in checks if c["verdict"] not in ("n/a", "context")]
    contradicts = [c for c in gating if c["verdict"] in ("occupied", "present")]
    if contradicts:
        return {"verdict": "not_p0",
                "reason": "有證據顯示行為可能已存在於 main：" +
                          "；".join(c["detail"] for c in contradicts),
                "checks": checks}
    if not gating:
        return {"verdict": "needs_human",
                "reason": "四項檢查都不適用於這條分支，無法自動判定", "checks": checks}
    if len(gating) < 2:
        return {"verdict": "needs_human",
                "reason": f"只有 {len(gating)} 項可判定，證據不足以標 P0", "checks": checks}
    return {"verdict": "p0",
            "reason": f"{len(gating)} 項可判定的檢查全部指向行為不存在於 main",
            "checks": checks}


if __name__ == "__main__":
    import json, sys
    wt = sys.argv[1] if len(sys.argv) > 1 else \
        f"{REPO}/.claude/worktrees/issue6772-incr-quota-holder"
    kw = sys.argv[2:] or ["Archived", "use_status", "CardIssuanceRecipient"]
    base = subprocess.run(["git", "-C", wt, "merge-base", "HEAD", "origin/main"],
                          capture_output=True, text=True).stdout.strip()
    print(json.dumps(assess(wt, base, kw), ensure_ascii=False, indent=2))
