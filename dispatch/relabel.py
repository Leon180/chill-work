#!/usr/bin/env python3
"""把 session id 與 PR 編號放進 session 標題的最前面。

## 為什麼

我在對話裡用 8 碼 id 稱呼 session（`3b3c5ce3`、`950bf3c9`），但 agent view 顯示的是
**名字**。人要在兩者之間手動對照，而清單一長就對不起來。把 id 放進名字，兩邊就同一個字串。

PR 編號同理：一支 worker 交出來的東西最後會變成一支 PR，但「哪支 session 對應哪支 PR」
目前只存在我的記憶裡。

## 機制（🟢 2026-09-07 實測）

名字存在 `~/.claude/sessions/<n>.json` 的 `name` 欄位。改寫該檔後
`claude agents --json` **立即**反映，已 done 與 still-working 的都可以改
（對一支 working 中的 session 改完，40 秒內三次查詢都沒有被蓋回去）。

🟡 **但 `nameSource` 是 `"peer"`** —— 名字的來源是 session 自己。我沒有窮舉過它會在
什麼時機重寫，所以這裡設計成**冪等且可重跑**：`--all` 再跑一次就會修好任何被還原的。
不要假設改一次就永久有效。

## 不做的事

不碰 `sessionId` / `cwd` / `status` 等任何其他欄位。這是 Claude Code 自己的狀態檔，
我們只借用一個純顯示用的欄位；動到別的等於改它的行為，那是另一回事。
"""
import glob
import json
import os
import re
import subprocess
import sys

SESSIONS = os.path.expanduser("~/.claude/sessions")
# 既有前綴的形狀，用來剝掉以免重複疊加：`a1b03ba0 · `、`a1b03ba0 · #7169 · `、`a1b03ba0 · 86eyw7ebc · #7169 · `
PREFIX = re.compile(r"^[0-9a-f]{8}\s·\s(?:[0-9a-z]{9}\s·\s)?(?:#\d+\s·\s)?")
INTENT = os.path.expanduser("~/.claude/dispatch-intent.json")
TICKET = re.compile(r"^[0-9a-z]{9}$")
ANSI = re.compile(r"\x1b\[[0-9;]*m")


def ticket_for(sid8):
    """意向書裡這支 session 的 ClickUp 單號，沒有或格式不對就回 None。

    Leon 找 session 靠的是單號，不是 8 碼 id；而單號只存在派工時的 `--ticket`。
    key 先剝 ANSI 色碼再比對：v2 的 orch.sh 在 2026-09-14 以前把色碼一起寫進了 key。
    """
    try:
        with open(INTENT) as handle:
            intents = json.load(handle)
    except (OSError, ValueError):
        return None
    if not isinstance(intents, dict):
        return None
    for key, value in intents.items():
        if ANSI.sub("", str(key)).startswith(sid8) and isinstance(value, dict):
            ticket = str(value.get("ticket") or "").strip()
            return ticket if TICKET.match(ticket) else None
    return None


def _entries():
    """回 [(path, dict)]。壞掉的檔案跳過——不要讓一個壞檔擋住整批改名。"""
    out = []
    if not os.path.isdir(SESSIONS):
        return out
    for name in os.listdir(SESSIONS):
        if not name.endswith(".json"):
            continue
        path = os.path.join(SESSIONS, name)
        try:
            with open(path) as handle:
                out.append((path, json.load(handle)))
        except (OSError, ValueError):
            continue
    return out


def base_name(name):
    """剝掉我們加的前綴，回原始標題。冪等的關鍵。"""
    return PREFIX.sub("", str(name or "")).strip()


def pr_for(worktree):
    """該 worktree 的工作對應的 OPEN PR 編號，沒有就回 None。

    ⚠️ **不能用本地分支名去查。** worktree 的本地分支叫 `worktree-tech-prepay-amount-fields`，
    而它被推上去時取的名字是 `docs/LeonLi/tech-prepay-amount-fields` —— 兩者不同，
    `gh pr list --head <本地分支>` 一律零命中（2026-09-07 第一版就是這樣全部漏掉）。

    改成問「HEAD 這個 commit 在哪些遠端分支上」，再拿那些去查 PR。
    **查不到與沒有 PR 都回 None** —— 只是顯示用，標錯編號比不標更糟。
    """
    if not worktree or not os.path.isdir(worktree):
        return None
    try:
        # ① HEAD 必須有**自己的** commit。沒有的話（cwd 是主 checkout、或這支 session
        #    根本沒 commit）HEAD 就落在 main/develop 上，而 `--contains HEAD` 會回
        #    幾十個遠端分支 —— 隨便挑一個就是隨機的錯答案。
        #    2026-09-07 第一版正是這樣：**同一個 #7167 被貼到三支互不相干的 session 上**，
        #    而我在同一個函式的 docstring 裡寫著「標錯編號比不標更糟」。
        own = subprocess.run(["/usr/bin/git", "-C", worktree, "log", "--oneline",
                              "HEAD", "--not", "origin/main", "origin/develop"],
                             capture_output=True, text=True, timeout=30).stdout.strip()
        if not own:
            return None
        refs = subprocess.run(["/usr/bin/git", "-C", worktree, "branch", "-r", "--contains", "HEAD"],
                              capture_output=True, text=True, timeout=30).stdout
        heads = []
        for line in refs.splitlines():
            ref = line.strip()
            if not ref or "->" in ref or ref.endswith(("/main", "/develop")):
                continue
            heads.append(ref.split("/", 1)[1] if "/" in ref else ref)
        for head in heads[:5]:
            out = subprocess.run(["gh", "pr", "list", "--head", head, "--state", "open",
                                  "--json", "number", "-q", ".[0].number"],
                                 capture_output=True, text=True, timeout=60, cwd=worktree).stdout.strip()
            if out.isdigit():
                return int(out)
        return None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


JOBS = os.path.expanduser("~/.claude/jobs")


def _targets(sid8):
    """名字有**兩個**存放處，要一起改：

    - `~/.claude/sessions/<n>.json` —— 只有行程還在的 session 才有
    - `~/.claude/jobs/<id>/state.json` —— 每一支都有，**包含 blocked / stopped 的**

    2026-09-07 實測：`claude agents` 回 15 列，而 `sessions/` 只有 13 個檔。少的三支
    全部是 blocked —— 而 `3b3c5ce3`（Leon 說他在 UI 找不到的那一支）正是其中之一。
    只改第一處，最需要被標記的那幾支剛好標不到。
    """
    out = [(p, d) for p, d in _entries() if str(d.get("sessionId", "")).startswith(sid8)]
    job = os.path.join(JOBS, sid8, "state.json")
    if os.path.exists(job):
        try:
            with open(job) as handle:
                out.append((job, json.load(handle)))
        except (OSError, ValueError):
            pass
    return out


def label(sid8, pr=None, with_pr=False):
    """把 `<8碼id> · [#PR · ] <原名>` 寫回去（兩個存放處都寫）。回 (改了嗎, 新名字)。"""
    targets = _targets(sid8)
    if not targets:
        return False, None
    base = next((base_name(d.get("name")) for _, d in targets if base_name(d.get("name"))), "")
    if not base:
        return False, None
    if pr is None and with_pr:
        cwd = next((d.get("worktreePath") or d.get("cwd") for _, d in targets
                    if d.get("worktreePath") or d.get("cwd")), None)
        pr = pr_for(cwd)
    ticket = ticket_for(sid8)
    parts = [sid8]
    if ticket and ticket not in base:   # 標題本來就寫了單號就不重複
        parts.append(ticket)
    if pr and f"#{pr}" not in base:     # 同理：標題已有 PR 編號就不重複
        parts.append(f"#{pr}")
    new = " · ".join(parts + [base])
    changed = False
    for path, data in targets:
        if data.get("name") == new:
            continue
        data["name"] = new
        try:
            with open(path, "w") as handle:
                json.dump(data, handle, ensure_ascii=False)
            changed = True
        except OSError:
            continue
    return changed, new


def relabel_all(with_pr=True, only_active=True):
    """對每一支 background session 重跑一次。回 [(sid, new_name, changed)]。

    `only_active` 預設 True：已完成很久的 session 改名沒有意義，而 `pr_for()` 每支
    要一次 `gh` 呼叫，全量跑會很慢。
    """
    try:
        raw = subprocess.run(["claude", "agents", "--json"] + ([] if only_active else ["--all"]),
                             capture_output=True, text=True, timeout=60).stdout
        rows = json.loads(raw)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    out = []
    for row in rows:
        sid = str(row.get("id") or "")[:8]
        if not sid or row.get("kind") == "interactive":
            continue
        changed, new = label(sid, with_pr=with_pr)
        if new:
            out.append((sid, new, changed))
    return out


if __name__ == "__main__":
    if "--strip" in sys.argv:
        # 反路：把前綴全部拿掉。加東西的工具一定要有拿掉的那條路，
        # 否則「試試看」就變成不可逆的決定。
        n = 0
        paths = [p for p, _ in _entries()] + glob.glob(os.path.join(JOBS, "*", "state.json"))
        for path in paths:
            try:
                with open(path) as handle:
                    data = json.load(handle)
            except (OSError, ValueError):
                continue
            base = base_name(data.get("name"))
            if base and base != data.get("name"):
                data["name"] = base
                with open(path, "w") as handle:
                    json.dump(data, handle, ensure_ascii=False)
                n += 1
        print(f"已還原 {n} 支")
        raise SystemExit(0)
    rows = relabel_all(with_pr="--no-pr" not in sys.argv, only_active="--all" not in sys.argv)
    if rows is None:
        print("數不到 session（claude agents 沒回）——沒有改任何東西。")
        raise SystemExit(1)
    for sid, new, changed in rows:
        print(f"  {'改' if changed else '  '}  {new}")
    print(f"\n共 {len(rows)} 支，其中 {sum(1 for r in rows if r[2])} 支有變動")
