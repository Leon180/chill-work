#!/usr/bin/env python3
"""K-2b：執行端判定用的固定規則。**只放這一份**，verify.py、next_action.py 都從這裡讀。

為什麼另開一個檔：K-2 上線第一天，三種「worker 做對了卻被隔離」都出在判定規則沒看
**這個 repo／這個派工**的結構（交件檔本來就不 commit、面板 repo 本來就只在本機合併）。
規則要由執行端決定，不能由 worker 在 claim 裡自標豁免（K-2 原則，test_k2 G3 守著）：

- 這個檔在 `~/.claude/skills/**`，worker 被 deny 寫入；
- 判定只讀三種執行端的資料：本檔常數（含同目錄 config.json 的登記值，同樣 deny worker 寫入）、派工方寫的 intent（`dispatch-intent.json`，
  K-2b 起同樣 deny worker 寫入）、git 自己回報的狀態。claim 裡的任何欄位都不參與。
"""
import os
import re


def setting(path, default):
    """讀 dispatch config（config.json 的點號路徑）。config 模組或檔案不在時回 default。

    呼叫端的 default 一律要是**安全**的值（空＝一律擋），不能是範例值：
    2026-10-14 前這些是寫死的常數，P2 scrub 把它們換成範例 org，裝到 live 會靜悄悄地做錯事。
    """
    try:
        import config
        value = config.get(path, default)
    except (ImportError, RuntimeError):
        return default
    return default if value is None else value

# ── ① clean_worktree：哪些**未追蹤**的檔不算「沒 commit」 ─────────────
# 流程產物：契約規定寫在 worktree 根目錄、而且**不 commit**（next_action.check_untracked 還會擋 commit 它）。
FLOW_ARTIFACTS = ("CLAIMS.jsonl", "NEXT_ACTION.json")
# 工具雜訊：graft 在每個 worktree 根目錄產生，不是 worker 產的。
# （主 repo 的 .git/info/exclude 已經藏了它們，面板 repo 沒有——同一個 worker 在兩邊結果不同。）
TOOL_NOISE_FILES = (".ignore",)
TOOL_NOISE_DIRS = ("graft/",)

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def job_key(sid):
    """jobs／intent 的 key：剝掉 ANSI 色碼與空白。

    2026-09-22 實測：`dispatch-intent.json` 199 筆裡 67 筆的 key 是 `\\x1b[36m6a627618\\x1b[39m`——
    orch.sh `_launch` 用 `awk '{print $3}'` 從 `claude --bg` 的彩色輸出取 id，沒剝色碼。
    於是 verify.required() 對這些 job 一律回空：expect 少列不會被抓，expect 排除也不會生效。
    """
    return _ANSI.sub("", str(sid or "")).strip()


def intent_expect(jid):
    """派工方在 intent 裡宣告的預期產物（原字串）。讀不到就是空——**少排除**，方向是嚴。"""
    try:
        import inbox
        return list(((inbox.intents() or {}).get(job_key(jid)) or {}).get("expect") or [])
    except (ImportError, OSError, ValueError, AttributeError):
        return []


def _real(path):
    return os.path.realpath(os.path.expanduser(str(path)))


def expect_relpaths(worktree, expect):
    """expect → 相對 worktree 根目錄的路徑集合。

    相對路徑照字面當作相對 worktree 根目錄（派工當下還不知道 worktree 在哪，所以常給相對的）；
    絕對路徑只收在 worktree 裡面的。**不用 basename 比對**：那會讓任何子目錄裡同名的檔也被放過。
    """
    root = _real(worktree)
    out = set()
    for item in expect or []:
        text = str(item or "").strip()
        if not text:
            continue
        if os.path.isabs(os.path.expanduser(text)):
            full = _real(text)
            if full.startswith(root + os.sep):
                out.add(os.path.relpath(full, root))
        else:
            out.add(os.path.normpath(text))
    return out


def exempt_reason(relpath, expect_rel):
    """未追蹤的 relpath 可以不算的理由；不可以就回 None。"""
    if relpath in FLOW_ARTIFACTS:
        return "流程產物"
    if relpath in TOOL_NOISE_FILES or any(relpath.startswith(d) for d in TOOL_NOISE_DIRS):
        return "工具雜訊"
    if relpath in expect_rel:
        return "派工 expect"
    return None


def parse_porcelain_z(raw):
    """`git status --porcelain=v1 -z` → [(XY, path)]。rename／copy 的第二欄（原路徑）跳過。"""
    tokens = raw.split("\0")
    out, i = [], 0
    while i < len(tokens):
        entry = tokens[i]
        i += 1
        if len(entry) < 4:
            continue
        code, path = entry[:2], entry[3:]
        if code[0] in "RC":
            i += 1
        out.append((code, path))
    return out


def split_dirty(raw, worktree, expect):
    """回 (真正不乾淨的 [(XY, path)], 被排除的 [(path, 理由)])。

    **只有未追蹤（`??`）才可能被排除。** 被修改／刪除／加進 index 的已追蹤檔一律照算——
    就算它的名字剛好是 CLAIMS.jsonl 或在 expect 裡（那代表它被 commit 過，是另一回事）。
    """
    expect_rel = expect_relpaths(worktree, expect)
    dirty, exempt = [], []
    for code, path in parse_porcelain_z(raw):
        why = exempt_reason(path, expect_rel) if code == "??" else None
        if why:
            exempt.append((path, why))
        else:
            dirty.append((code, path))
    return dirty, exempt


STATUS_ARGS = ("status", "--porcelain=v1", "-z", "--untracked-files=all")


# ── ③ 只在本機合併的 repo（面板）────────────────────────────────
# repo → 它的主 checkout 的 git common dir。**三個條件都成立**才算：
#   1. origin url 指向登記的 repo；
#   2. worktree 的 git common dir 就是登記的那一個（worker 改得到自己 worktree 的 git config，
#      但改不了自己在哪個 repo 裡——只看 url 的話，主 repo 的 worker 改一行 config 就能豁免）；
#   3. origin 的 pushurl 被設成「不是 URL」的值（`DISABLED-use-personal`）。
#      有人把 pushurl 改回能推，這個 repo 就回到一般規則。
# 來源：config 的 panel.repo（owner/name）＋ panel.local_git_dir＋ panel.merge_mode=local。
# 任一不成立＝登記表為空＝沒有 repo 享有豁免。
def panel_merge_mode():
    """面板合進 main 的方式：只有明確寫 "local" 才允許本機合併＋重啟；沒設或其他值一律 "pr"（fail closed）。"""
    return "local" if setting("panel.merge_mode", "") == "local" else "pr"


def _local_merge_repos():
    repo, git_dir = setting("panel.repo", ""), setting("panel.local_git_dir", "")
    if panel_merge_mode() != "local":
        return {}
    return {str(repo).lower(): str(git_dir)} if repo and git_dir else {}


LOCAL_MERGE_REPOS = _local_merge_repos()
_URL_REPO = re.compile(r"[:/]([A-Za-z0-9][A-Za-z0-9-]*)/([A-Za-z0-9._-]+?)(?:\.git)?/?$")


def repo_of(url):
    matched = _URL_REPO.search(str(url or ""))
    return f"{matched.group(1)}/{matched.group(2)}".lower() if matched else None


def pushurl_disabled(value):
    """刻意停用的 pushurl：非空、而且既不像 URL 也不像路徑。"""
    text = str(value or "").strip()
    return bool(text) and ":" not in text and "/" not in text


def local_merge_repo(worktree, git):
    """(repo 或 None, 說明)。git(worktree, *args) → (rc, out, err)。任何一步查不到＝不是（照一般規則）。"""
    rc, url, _ = git(worktree, "config", "--get", "remote.origin.url")
    repo = repo_of(url) if rc == 0 else None
    if repo not in LOCAL_MERGE_REPOS:
        return None, "不在只本機合併的登記表"
    rc, common, _ = git(worktree, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if rc != 0 or _real(common) != _real(LOCAL_MERGE_REPOS[repo]):
        return None, f"{repo} 的 git common dir 不是登記的 {LOCAL_MERGE_REPOS[repo]}（{common[:80]}）"
    rc, push, _ = git(worktree, "config", "--get", "remote.origin.pushurl")
    if rc != 0 or not pushurl_disabled(push):
        return None, f"{repo} 的 origin pushurl 沒有停用（{push[:60]!r}）——照一般規則"
    return repo, f"{repo} 只在本機合併（origin pushurl={push[:40]!r}，common dir 符合登記）"
