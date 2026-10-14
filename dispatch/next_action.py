#!/usr/bin/env python3
"""驗 worker 交出的結構化完工出口 `NEXT_ACTION.json`——**只驗、不執行**。

用法（放在 skill 目錄與 verify.py 並列）：
  python3 next_action.py check <job-id>            JSON 輸出
  python3 next_action.py check <job-id> --human    人可讀，ready 時附 orchestrator 該跑的步驟

結束碼：0 ready ／ 1 blocked（前提不成立）／ 2 unknown（讀不到或驗證器自己出錯）／ 64 用法錯

## 為什麼（研究 GOD-SESSION-RESEARCH §1 發現 3、§4.2、§4.3）

A 類提問幾乎都是「做完了，差 push／開 PR／合併」。與其讓 LLM 讀自由文字判斷算不算 A 類，
不如讓 worker 交出**封閉 schema** 的下一步請求，由程式驗前提，再由 orchestrator 依常駐授權執行。

## 三個硬決定

① **欄位封閉、不帶指令。** 同 verify.py 的述詞原則：資料由 worker 產生，能帶指令就等於讓
   worker 決定 orchestrator 執行什麼。未知欄位＝拒絕；每個值都有字元集白名單。
② **這支從不寫入。** 不 push、不開 PR、不合併、不重啟；`gh` 只用 `pr view`／`pr list`／`pr checks`。
   唯一的副作用是 A4 的 `git merge-tree --write-tree` 會在 object DB 留下無參照的 tree 物件。
③ **unknown 與 blocked 分開。** 讀不到、網路失敗、verify.py 自己炸掉＝`None`（unknown）；
   前提查得到而且不成立＝`False`（blocked）。memory worker_claim_verification ③：
   驗證器壞掉必須看得出是壞掉。
"""
import json
import os
import re
import subprocess
import sys

import verify_rules

FILENAME = "NEXT_ACTION.json"
SCHEMA_VERSION = 1
MAX_ACTIONS = 4
MAX_FILE_BYTES = 16 * 1024
SUMMARY_MAX = 200
CLAIMS_REF = "CLAIMS.jsonl"

A_ACTIONS = ("push", "open_pr", "merge_into", "panel_merge_restart")
ESCALATE_ACTIONS = ("post_draft",)   # A5：認得，但「Leon 看過」機器驗不了，一律升級

TOP_REQUIRED = {"version", "actions"}
TOP_OPTIONAL = {"summary"}
_COMMON = {"action", "repo", "branch", "head_sha", "claims_ref"}
ACTION_FIELDS = {
    "push": _COMMON,
    "open_pr": _COMMON | {"base"},
    "merge_into": _COMMON | {"base", "pr"},
    "panel_merge_restart": _COMMON | {"base"},
}

# 從 dispatch config 讀（verify_rules.setting）；沒設＝空＝對應的規則一律擋，並在 evidence 說是設定缺了。
REPO_OWNERS = tuple(verify_rules.setting("next_action.repo_owners", []) or ())
PANEL_REPO = verify_rules.setting("panel.repo", "") or ""
PANEL_MERGE_MODE = verify_rules.panel_merge_mode()   # "pr"（預設，含沒設）／"local"；只有 local 收 A4
PR_AUTHOR = (verify_rules.setting("next_action.pr_author", "")
             or verify_rules.setting("repo.gh_account", "") or "")
BRANCH_NAME = re.compile(r"^(fix|feat|merge)/LeonLi/[A-Za-z0-9._/-]+$")
OPEN_PR_BASES = ("develop", "main")
MERGE_BASES = ("develop",)          # 不含 main（研究 U86）；portal-api 的 dev 待 Leon 決定
FEATURE_BASES_FILE = "next_action_feature_bases.txt"   # skill 目錄；一行 `<owner/repo> <branch>`
# 未追蹤檔的排除清單在 verify_rules（K-2b：與 verify.py 的 clean_worktree 共用一份）

_REF = r"[A-Za-z0-9][A-Za-z0-9._/-]{0,199}"
PATTERNS = {
    "repo": re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$"),
    "branch": re.compile(rf"^{_REF}$"),
    "base": re.compile(rf"^{_REF}$"),
    "head_sha": re.compile(r"^[0-9a-f]{40}$"),
}
JOB_ID = re.compile(r"^[0-9a-f]{8}$")
ORIGIN_URL = re.compile(r"[:/]([A-Za-z0-9][A-Za-z0-9-]*)/([A-Za-z0-9._-]+?)(?:\.git)?/?$")


# ── 小工具 ─────────────────────────────────────────────────────
def _rule(rule, ok, evidence, index=None):
    return {"rule": rule, "action_index": index, "ok": ok, "evidence": evidence}


def _run(args, cwd=None, timeout=120, strip=True):
    """回 (rc, stdout, stderr)。不丟例外：執行失敗是 rc=-1，由呼叫端判成 unknown。"""
    try:
        proc = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return proc.returncode, proc.stdout.strip() if strip else proc.stdout, proc.stderr.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, "", f"<執行失敗: {exc}>"


def _git(worktree, *args, timeout=120):
    return _run(["git", "-C", worktree, *args], timeout=timeout)


def _tail(text, n=160):
    text = (text or "").replace("\n", " ⏎ ")
    return text[-n:]


def _jobs_dir():
    return os.path.join(os.path.expanduser("~"), ".claude", "jobs")


def _skill_dir():
    return os.path.dirname(os.path.abspath(__file__))


# ── schema ────────────────────────────────────────────────────
def _ref_ok(value):
    return (isinstance(value, str) and PATTERNS["branch"].match(value) is not None
            and ".." not in value and "//" not in value and "@{" not in value
            and not value.endswith((".lock", "/", ".")))


def _field_errors(action, index):
    errors = []
    for key, value in action.items():
        if key == "action":
            continue
        if key == "pr":
            if not isinstance(value, int) or isinstance(value, bool) or not 0 < value < 10**7:
                errors.append(f"actions[{index}].pr 必須是正整數")
        elif key == "claims_ref":
            if value != CLAIMS_REF:
                errors.append(f"actions[{index}].claims_ref 只能是 {CLAIMS_REF!r}")
        elif key in ("branch", "base"):
            if not _ref_ok(value):
                errors.append(f"actions[{index}].{key} 不是合法分支名（字元集或形狀）")
        elif not isinstance(value, str) or not PATTERNS[key].match(value):
            errors.append(f"actions[{index}].{key} 不符字元集")
    return errors


def _action_errors(action, index):
    if not isinstance(action, dict):
        return [f"actions[{index}] 不是物件"]
    name = action.get("action")
    if name not in ACTION_FIELDS:
        return []                      # 非 A1–A4：交給 A5.escalate，不在 schema 層拒
    want = ACTION_FIELDS[name]
    errors = [f"actions[{index}] 未知欄位 {k!r}" for k in sorted(set(action) - want)]
    errors += [f"actions[{index}] 缺欄位 {k!r}" for k in sorted(want - set(action))]
    return errors or _field_errors(action, index)


def _summary_errors(doc):
    summary = doc.get("summary")
    if summary is None:
        return []
    if not isinstance(summary, str) or len(summary) > SUMMARY_MAX:
        return [f"summary 必須是 ≤{SUMMARY_MAX} 字的字串"]
    if any(ord(ch) < 32 for ch in summary):
        return ["summary 不得含控制字元"]
    return []


def validate_schema(doc):
    """回錯誤清單（空＝通過）。只檢查形狀，不查任何外部狀態。"""
    if not isinstance(doc, dict):
        return ["頂層必須是 JSON 物件"]
    errors = [f"未知頂層欄位 {k!r}" for k in sorted(set(doc) - TOP_REQUIRED - TOP_OPTIONAL)]
    errors += [f"缺頂層欄位 {k!r}" for k in sorted(TOP_REQUIRED - set(doc))]
    if doc.get("version") != SCHEMA_VERSION:
        errors.append(f"version 必須是 {SCHEMA_VERSION}")
    actions = doc.get("actions")
    if not isinstance(actions, list) or not 1 <= len(actions) <= MAX_ACTIONS:
        errors.append(f"actions 必須是 1–{MAX_ACTIONS} 項的陣列")
        return errors
    for index, action in enumerate(actions):
        errors += _action_errors(action, index)
    return errors + _summary_errors(doc)


# ── 讀檔 ──────────────────────────────────────────────────────
def load_job(jid):
    path = os.path.join(_jobs_dir(), jid, "state.json")
    if not os.path.exists(path):
        return None, _rule("A0.job", False, f"查無 job：{path}")
    try:
        with open(path) as handle:
            job = json.load(handle)
    except (OSError, ValueError) as exc:
        return None, _rule("A0.job", None, f"讀不到 state.json：{exc}")
    worktree = job.get("worktreePath") if isinstance(job, dict) else None
    if not worktree or not os.path.isdir(worktree):
        return None, _rule("A0.job", False, f"job 沒有可用的 worktreePath（{worktree!r}）")
    return worktree, _rule("A0.job", True, f"worktree {worktree}")


def load_next_action(worktree):
    path = os.path.join(worktree, FILENAME)
    if not os.path.exists(path):
        return None, _rule("N0.file", False, f"沒有 {FILENAME}——worker 沒有宣告結構化出口")
    try:
        if os.path.getsize(path) > MAX_FILE_BYTES:
            return None, _rule("N0.file", False, f"{FILENAME} 超過 {MAX_FILE_BYTES} bytes")
        with open(path, encoding="utf-8") as handle:
            raw = handle.read()
    except (OSError, UnicodeDecodeError) as exc:
        return None, _rule("N0.file", None, f"讀不到 {path}：{exc}")
    try:
        return json.loads(raw), _rule("N0.file", True, path)
    except ValueError as exc:
        return None, _rule("N1.schema", False, f"不是合法 JSON：{exc}")


# ── 整份檔案只查一次的前提 ─────────────────────────────────────
VERIFY_UNCHECKED = re.compile(r"驗不動 (\d+)")


def check_verify(jid, worktree=None, actions=None, deferred=None):
    """verify.py：0＝全符（且驗不動 0），1＝有不符，2＝沒有 CLAIMS（沒驗＝不過）。其餘＝unknown。

    K-2 閘門修正：verify.py 給得出逐條結果（`--json`）時，不符的 claim 若屬 §2.1 的
    other-reachable、且本檔排定的動作做完它才可能成立，就**延後**而不擋（見 deferrable）。
    延後的條目放進 `deferred`，由 steps_for 要求動作完成後重驗。
    """
    script = os.path.join(_skill_dir(), "verify.py")
    rc, out, err = _run([sys.executable, script, jid, "--json"], cwd=_skill_dir(), timeout=600)
    if "Traceback" in err or rc not in (0, 1, 2):
        return _rule("A1.verify", None, f"verify.py 自己出錯（rc={rc}）：{_tail(err or out)}")
    if rc == 2:
        return _rule("A1.verify", False, "verify.py exit 2：沒有 CLAIMS.jsonl——沒驗視同不過")
    doc = _parse_verify_json(out)
    if doc is not None and worktree and actions is not None:
        return _judge_verify_doc(doc, worktree, actions, deferred if deferred is not None else [])
    # 讀不到逐條結果（舊版 verify.py、或輸出壞掉）→ 退回原本的整體判定：rc=1 一律擋。fail-closed。
    if rc == 1:
        return _rule("A1.verify", False, f"verify.py exit 1（有不符）：{_tail(out)}")
    found = VERIFY_UNCHECKED.findall(out)
    if not found:
        return _rule("A1.verify", None, f"verify.py exit 0 但讀不到總結行：{_tail(out)}")
    if int(found[-1]) > 0:
        return _rule("A1.verify", None, f"verify.py exit 0 但驗不動 {found[-1]} 項——驗不動不等於通過")
    return _rule("A1.verify", True, f"verify.py exit 0：{_tail(out, 60)}")


# ── K-2：推送前必然不符的 claim ─────────────────────────────────
# 分類表**照抄** LOOP-UNTIL-DONE.md §2.1，不另發明：
#   self-reachable  file_exists、clean_worktree、grep_absent、blob_equal（兩側都是本地 ref）
#   other-reachable no_unpushed、commit_on_remote、pr_state、checks_green、blob_equal（任一側是遠端 ref）
# 判斷依據只有兩個：**述詞種類**（verify.py 白名單轉出的 kind）與**執行端自己算的**
# ref 是否遠端。worker 在 claim 裡寫什麼標記都進不來（verify.py 的 _ECHO_FIELDS 不含它們）。
OTHER_REACHABLE = frozenset({"no_unpushed", "commit_on_remote", "pr_state", "checks_green"})


def _parse_verify_json(out):
    try:
        doc = json.loads(out)
    except ValueError:
        return None
    ok = isinstance(doc, dict) and isinstance(doc.get("results"), list) and isinstance(doc.get("missing"), list)
    return doc if ok else None


def _remote_names(worktree):
    rc, out, _ = _git(worktree, "remote")
    return [n for n in out.splitlines() if n] if rc == 0 else []


def _remote_branch(side, remotes):
    """`<ref>:<path>` 的 ref 若是遠端追蹤分支，回分支名（去掉 remote 前綴）；否則 None。"""
    ref = str(side).split(":", 1)[0]
    ref = ref[len("refs/remotes/"):] if ref.startswith("refs/remotes/") else ref
    for name in remotes:
        if ref.startswith(name + "/"):
            return ref[len(name) + 1:]
    return None


def reach_class(row, worktree):
    """回 'other' 或 'self'。只看 kind 與 ref 形狀，不看 claim 裡任何自述欄位。"""
    kind = row.get("kind")
    if kind in OTHER_REACHABLE:
        return "other"
    if kind == "blob_equal":
        remotes = _remote_names(worktree)
        if any(_remote_branch(row.get(s, ""), remotes) for s in ("a", "b")):
            return "other"
    return "self"


def _same_path(a, b):
    try:
        return os.path.realpath(os.path.expanduser(str(a))) == os.path.realpath(str(b))
    except (OSError, TypeError):
        return False


def deferrable(row, worktree, actions):
    """(可延後?, 理由)。可延後＝other-reachable **且** 本檔排定的某個動作做完它才可能成立。

    第二個條件是為了不讓「other-reachable」變成萬用豁免：例如動作只有 merge_into（已推過），
    那 no_unpushed 不符就是真的不符。錨點全由執行端從 git／NEXT_ACTION 算，不讀 claim 的自述。
    """
    if reach_class(row, worktree) != "other":
        return False, "self-reachable——worker 自己就做得到，不符就是不符"
    kind = row.get("kind")
    pushes = [a for a in actions if a.get("action") == "push"]
    merges = [a for a in actions if a.get("action") == "merge_into"]
    if kind == "no_unpushed":
        ok = bool(pushes) and _same_path(row.get("path", ""), worktree)
        return ok, "排定 push 且 path 是本 worktree" if ok else "沒有排定 push，或 path 不是本 worktree"
    if kind == "commit_on_remote":
        sha = str(row.get("sha", ""))
        hit = [a for a in pushes if re.fullmatch(r"[0-9a-f]{7,40}", sha)
               and _git(worktree, "merge-base", "--is-ancestor", sha, a["head_sha"])[0] == 0]
        return bool(hit), "sha 在排定 push 的 head 之內" if hit else "sha 不在任何排定 push 的 head 之內"
    if kind == "blob_equal":
        remotes = _remote_names(worktree)
        targets = {a["branch"] for a in pushes} | {a["base"] for a in merges}
        sides = {_remote_branch(row.get(s, ""), remotes) for s in ("a", "b")} - {None}
        ok = bool(sides) and sides <= targets
        return ok, f"遠端側 {sorted(sides)} {'⊆' if ok else '⊄'} 排定動作的分支 {sorted(targets)}"
    if kind == "pr_state":
        ok = str(row.get("state", "")).upper() == "MERGED" and any(a.get("pr") == row.get("pr") for a in merges)
        return ok, "宣稱 MERGED 且排定 merge_into 同一支 PR" if ok else "沒有排定合併這支 PR"
    if kind == "checks_green":
        return bool(pushes), "排定 push（CI 會對新 head 重跑）" if pushes else "沒有排定 push"
    return False, "未分類"


def _claim_label(row):
    anchor = row.get("path") or row.get("a") or row.get("sha") or row.get("pr") or ""
    return f"#{row.get('index')} {row.get('kind')} {str(anchor)[:60]}"


def ci_pending_only(row):
    """K-2b：checks_green 不符，而且**沒有失敗、只有待跑**。計數是 verify.py 的述詞從 gh 輸出算的
    （`ci` 不在 _ECHO_FIELDS，claim 裡寫同名欄位進不來）。"""
    ci = row.get("ci") if row.get("kind") == "checks_green" else None
    return (row.get("ok") is False and isinstance(ci, dict)
            and ci.get("failed") == 0 and isinstance(ci.get("pending"), int) and ci["pending"] > 0)


def _judge_verify_doc(doc, worktree, actions, deferred, awaiting=None):
    """awaiting 是 list 時（收工自動 verify），「CI 還在跑」的 checks_green 放進去、不算不符；
    是 None 時（閘門），照舊算不符——閘門要的是「現在能不能執行」，CI 沒跑完就是不能。"""
    if doc.get("missing"):
        miss = [f"{m.get('what')}:{m.get('value')}" for m in doc["missing"]][:4]
        return _rule("A1.verify", False, f"派工時指定的必備宣稱沒列（不可延後）：{miss}")
    hard, unchecked = [], []
    for row in doc["results"]:
        if row.get("ok") is True:
            continue
        can, why = deferrable(row, worktree, actions)
        if can:
            deferred.append({**{k: row.get(k) for k in ("index", "kind", "ok", "detail")}, "why_deferred": why})
        elif awaiting is not None and ci_pending_only(row):
            awaiting.append({**{k: row.get(k) for k in ("index", "kind", "ok", "detail", "pr")}, "ci": row["ci"]})
        elif row.get("ok") is False:
            hard.append(f"{_claim_label(row)}（{why}）")
        else:
            unchecked.append(_claim_label(row))
    total = len(doc["results"])
    if hard:
        return _rule("A1.verify", False, f"{len(hard)}/{total} 條不符且不可延後：{hard[:3]}")
    if unchecked:
        return _rule("A1.verify", None, f"驗不動 {len(unchecked)} 條——驗不動不等於通過：{unchecked[:3]}")
    note = f"；{len(deferred)} 條推送前類不符已延後，動作後必須重驗" if deferred else ""
    if awaiting:
        note += f"；{len(awaiting)} 條 CI 還在跑（失敗 0），待 CI 結束再判"
    return _rule("A1.verify", True, f"verify.py {total} 條：不可延後的全部相符{note}")


def check_clean(worktree, expect=()):
    """K-2b：排除規則與 verify.py 同一份（verify_rules.split_dirty）——只排除**未追蹤**的
    流程產物／工具雜訊／派工 expect；被修改的已追蹤檔一律照算。"""
    rc, out, err = _run(["git", "-C", worktree, *verify_rules.STATUS_ARGS], strip=False)
    if rc != 0:
        return _rule("A1.clean_worktree", None, f"git status 失敗（rc={rc}）：{_tail(err)}")
    dirty, exempt = verify_rules.split_dirty(out, worktree, expect)
    if dirty:
        return _rule("A1.clean_worktree", False, f"未提交 {len(dirty)} 檔：{dirty[0][0]} {dirty[0][1][:76]}")
    names = "、".join(p for p, _ in exempt[:4]) or "無"
    return _rule("A1.clean_worktree", True, f"乾淨（不算的未追蹤檔：{names}）")


def check_untracked(worktree):
    rc, _, err = _git(worktree, "ls-files", "--error-unmatch", "--", FILENAME)
    if rc == 0:
        return _rule("N2.not_committed", False, f"{FILENAME} 被加進 git 了——契約要求不 commit")
    if rc == 1:
        return _rule("N2.not_committed", True, "未追蹤")
    return _rule("N2.not_committed", None, f"git ls-files 失敗（rc={rc}）：{_tail(err)}")


def check_claims_ref(worktree, jid):
    candidates = [os.path.join(worktree, CLAIMS_REF), os.path.join(_jobs_dir(), jid, "claims.jsonl")]
    for path in candidates:
        if os.path.exists(path):
            return _rule("N3.claims_ref", True, path)
    return _rule("N3.claims_ref", False, f"claims_ref 指向的 {CLAIMS_REF} 不存在")


# ── git／gh 查詢 ──────────────────────────────────────────────
def origin_repos(worktree):
    """回 (集合, 錯誤, 本機合併說明或 None)。url 與 pushurl 都要算：push 走 pushurl。

    K-2b：面板 repo 的 pushurl 刻意設成 `DISABLED-use-personal`。執行端依登記表認得它
    （verify_rules.local_merge_repo：登記的 repo＋common dir＋pushurl 停用）就不算「看不懂」；
    其他 repo 的 pushurl 看不懂照舊回 unknown。
    """
    found, local = set(), None
    for key in ("remote.origin.url", "remote.origin.pushurl"):
        rc, out, err = _git(worktree, "config", "--get", key)
        if rc == 1 and key.endswith("pushurl"):
            continue
        if rc != 0:
            return None, f"git config {key} 失敗（rc={rc}）：{_tail(err)}", None
        matched = ORIGIN_URL.search(out)
        if not matched and key.endswith("pushurl"):
            repo, why = verify_rules.local_merge_repo(worktree, _git)
            if repo:
                local = why
                continue
        if not matched:
            return None, f"看不懂 {key}：{out[:80]}", None
        found.add(f"{matched.group(1)}/{matched.group(2)}".lower())
    return found, None, local


def remote_tip(worktree, branch):
    """回 (sha 或 '' 表示遠端沒有這支, 錯誤)。"""
    rc, out, err = _git(worktree, "ls-remote", "--heads", "origin", f"refs/heads/{branch}")
    if rc != 0:
        return None, f"git ls-remote 失敗（rc={rc}）：{_tail(err)}"
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        if ref == f"refs/heads/{branch}":
            return sha, None
    return "", None


def _gh_json(args):
    rc, out, err = _run(["gh", *args], timeout=120)
    try:
        return json.loads(out), rc, err
    except ValueError:
        return None, rc, err


def feature_bases():
    path = os.path.join(_skill_dir(), FEATURE_BASES_FILE)
    try:
        with open(path) as handle:
            rows = [line.split() for line in handle if line.strip() and not line.startswith("#")]
    except FileNotFoundError:
        return set()
    return {(row[0].lower(), row[1]) for row in rows if len(row) == 2}


# ── 每個動作都要過的前提 ──────────────────────────────────────
def _is_reserved(ref):
    return any(seg == "prod" or seg.startswith(("hotfix", "release")) for seg in ref.lower().split("/"))


def check_reserved(action, index):
    bad = [action[k] for k in ("branch", "base") if k in action and _is_reserved(action[k])]
    if bad:
        return _rule("A0.not_reserved", False, f"prod／hotfix／release 一律升級：{bad}", index)
    return _rule("A0.not_reserved", True, "branch／base 都不是 prod／hotfix／release", index)


def check_repo(action, worktree, index):
    owner = action["repo"].split("/")[0]
    if not REPO_OWNERS:
        return _rule("A0.repo", False, "config next_action.repo_owners 未設定——一律擋", index)
    if owner not in REPO_OWNERS:
        return _rule("A0.repo", False, f"repo 擁有者 {owner} 不在 {REPO_OWNERS}", index)
    repos, error, local = origin_repos(worktree)
    if error:
        return _rule("A0.repo", None, error, index)
    if repos != {action["repo"].lower()}:
        return _rule("A0.repo", False, f"worktree 的 origin 是 {sorted(repos)}，宣稱 {action['repo']}", index)
    if local and action.get("action") != "panel_merge_restart":
        # pushurl 停用＝這個 repo 不推 origin。push／open_pr／merge_into 在這裡本來就做不到。
        return _rule("A0.repo", False, f"{local}——{action.get('action')} 不適用，只收 panel_merge_restart", index)
    if local:
        return _rule("A0.repo", True, f"origin url = {action['repo']}；{local}", index)
    return _rule("A0.repo", True, f"origin（url／pushurl）= {action['repo']}", index)


def check_branch_tip(action, worktree, index):
    """branch 必須是 worktree 目前所在分支，且 tip = head_sha（防交件後又被改）。"""
    rc, out, err = _git(worktree, "symbolic-ref", "--short", "HEAD")
    if rc != 0:
        return _rule("A0.head_sha", None, f"讀不到目前分支（rc={rc}）：{_tail(err)}", index)
    if out != action["branch"]:
        return _rule("A0.head_sha", False, f"worktree 在 {out}，宣稱 {action['branch']}", index)
    rc, tip, err = _git(worktree, "rev-parse", "--verify", f"refs/heads/{action['branch']}^{{commit}}")
    if rc != 0:
        return _rule("A0.head_sha", None, f"rev-parse 失敗（rc={rc}）：{_tail(err)}", index)
    if tip != action["head_sha"]:
        return _rule("A0.head_sha", False, f"分支 tip {tip[:12]} ≠ 宣稱 {action['head_sha'][:12]}（交件後又被改？）", index)
    return _rule("A0.head_sha", True, f"{action['branch']} tip = {tip[:12]}", index)


def check_branch_name(action, index):
    if BRANCH_NAME.match(action["branch"]):
        return _rule("A1.branch_name", True, action["branch"], index)
    return _rule("A1.branch_name", False, f"{action['branch']} 不符 ^(fix|feat|merge)/LeonLi/", index)


# ── A1 push ──────────────────────────────────────────────────
def check_author(worktree, index):
    rc, me, err = _git(worktree, "config", "--get", "user.email")
    if rc != 0 or not me:
        return _rule("A1.author", None, f"讀不到 user.email（rc={rc}）：{_tail(err)}", index)
    rc, out, err = _git(worktree, "log", "--format=%ae", "HEAD", "--not", "--remotes")
    if rc != 0:
        return _rule("A1.author", None, f"git log 失敗（rc={rc}）：{_tail(err)}", index)
    others = sorted({a for a in out.splitlines() if a and a != me})
    if others:
        return _rule("A1.author", False, f"未推的 commit 有別人的作者：{others[:3]}", index)
    return _rule("A1.author", True, f"未推 {len(out.splitlines())} 個 commit，作者皆為 {me}", index)


def check_push_ff(action, worktree, index, pins):
    tip, error = remote_tip(worktree, action["branch"])
    if error:
        return _rule("A1.fast_forward", None, error, index)
    pins.append({"action_index": index, "ref": f"origin/{action['branch']}", "sha": tip or None,
                 "why": "push 前再查一次；不同就停下重跑 check"})
    if not tip:
        return _rule("A1.fast_forward", True, "遠端尚無此分支（新分支）", index)
    rc, _, err = _git(worktree, "merge-base", "--is-ancestor", tip, action["head_sha"])
    if rc == 0:
        return _rule("A1.fast_forward", True, f"遠端 {tip[:12]} 是 head 的祖先（fast-forward）", index)
    if rc == 1:
        return _rule("A1.fast_forward", False, f"遠端 {tip[:12]} 不是 head 的祖先——非 fast-forward", index)
    return _rule("A1.fast_forward", None, f"merge-base 失敗（rc={rc}，可能要先 fetch）：{_tail(err)}", index)


def checks_push(action, worktree, index, context):
    return [check_branch_name(action, index), check_author(worktree, index),
            check_push_ff(action, worktree, index, context["pins"])]


# ── A2 open_pr ───────────────────────────────────────────────
def check_base_allowed(action, index, allowed, rule):
    registry = feature_bases()
    if action["base"] in allowed or (action["repo"].lower(), action["base"]) in registry:
        return _rule(rule, True, f"base {action['base']} 在白名單", index)
    return _rule(rule, False, f"base {action['base']} 不在 {list(allowed)}＋feature 登記表（{len(registry)} 筆）", index)


def check_base_exists(action, worktree, index, pins):
    tip, error = remote_tip(worktree, action["base"])
    if error:
        return _rule("A2.base_exists", None, error, index)
    if not tip:
        return _rule("A2.base_exists", False, f"遠端沒有 base 分支 {action['base']}", index)
    pins.append({"action_index": index, "ref": f"origin/{action['base']}", "sha": tip, "why": "base tip 紀錄"})
    return _rule("A2.base_exists", True, f"origin/{action['base']} = {tip[:12]}", index)


def check_head_on_remote(action, worktree, index, prior):
    pushed_before = [i for i, a in prior if a.get("action") == "push" and a.get("branch") == action["branch"]]
    if pushed_before:
        return _rule("A2.head_on_remote", True, f"由第 {pushed_before[-1]} 步 push 送上去", index)
    tip, error = remote_tip(worktree, action["branch"])
    if error:
        return _rule("A2.head_on_remote", None, error, index)
    if tip != action["head_sha"]:
        return _rule("A2.head_on_remote", False, f"遠端 {action['branch']} = {tip[:12] or '不存在'}，≠ head_sha", index)
    return _rule("A2.head_on_remote", True, f"遠端 tip = head_sha {tip[:12]}", index)


def check_no_open_pr(action, index):
    data, rc, err = _gh_json(["pr", "list", "--repo", action["repo"], "--head", action["branch"],
                              "--state", "open", "--json", "number"])
    if rc != 0 or not isinstance(data, list):
        return _rule("A2.no_open_pr", None, f"gh pr list 失敗（rc={rc}）：{_tail(err)}", index)
    if data:
        return _rule("A2.no_open_pr", False, f"已有 open PR #{data[0].get('number')}", index)
    return _rule("A2.no_open_pr", True, "沒有同 head 的 open PR", index)


def checks_open_pr(action, worktree, index, context):
    return [check_branch_name(action, index),
            check_base_allowed(action, index, OPEN_PR_BASES, "A2.base_allowed"),
            check_base_exists(action, worktree, index, context["pins"]),
            check_head_on_remote(action, worktree, index, context["prior"]),
            check_no_open_pr(action, index)]


# ── A3 merge_into ────────────────────────────────────────────
PR_FIELDS = "number,state,author,headRefName,headRefOid,baseRefName,mergeable,isCrossRepository"


def _pr_mismatches(action, pr):
    expect = [("state", pr.get("state"), "OPEN"),
              ("author", (pr.get("author") or {}).get("login"), PR_AUTHOR),
              ("headRefName", pr.get("headRefName"), action["branch"]),
              ("baseRefName", pr.get("baseRefName"), action["base"]),
              ("headRefOid", pr.get("headRefOid"), action["head_sha"]),
              ("isCrossRepository", pr.get("isCrossRepository"), False)]
    return [f"{name}={got!r}≠{want!r}" for name, got, want in expect if got != want]


def check_pr(action, index):
    """回 (pr_matches 規則, mergeable 規則)。"""
    if not PR_AUTHOR:
        why = "config next_action.pr_author（或 repo.gh_account）未設定——一律擋"
        return _rule("A3.pr_matches", False, why, index), _rule("A3.mergeable", None, why, index)
    pr, rc, err = _gh_json(["pr", "view", str(action["pr"]), "--repo", action["repo"], "--json", PR_FIELDS])
    if rc != 0 or not isinstance(pr, dict):
        why = f"gh pr view 失敗（rc={rc}）：{_tail(err)}"
        return _rule("A3.pr_matches", None, why, index), _rule("A3.mergeable", None, why, index)
    bad = _pr_mismatches(action, pr)
    matches = (_rule("A3.pr_matches", False, "；".join(bad), index) if bad else
               _rule("A3.pr_matches", True, f"#{action['pr']} OPEN、作者 {PR_AUTHOR}、head/base/sha 相符", index))
    state = pr.get("mergeable")
    if state == "MERGEABLE":
        return matches, _rule("A3.mergeable", True, "MERGEABLE", index)
    if state == "CONFLICTING":
        return matches, _rule("A3.mergeable", False, "CONFLICTING——有衝突一律升級（研究 U64）", index)
    return matches, _rule("A3.mergeable", None, f"mergeable={state!r}（GitHub 還沒算完？）", index)


def check_checks_green(action, index):
    data, rc, err = _gh_json(["pr", "checks", str(action["pr"]), "--repo", action["repo"],
                              "--json", "name,bucket"])
    # rc=1（有失敗）與 rc=8（pending）時 stdout 仍是資料——以能不能解析為準，同 verify.py c_checks_green
    if not isinstance(data, list):
        if "no checks reported" in (err or ""):
            return _rule("A3.checks_green", False, "沒有任何 CI check——不能以 CI 為準，升級", index)
        return _rule("A3.checks_green", None, f"gh pr checks 失敗（rc={rc}）：{_tail(err)}", index)
    if not data:
        return _rule("A3.checks_green", False, "沒有任何 CI check——不能以 CI 為準，升級", index)
    bad = [c.get("name") for c in data if c.get("bucket") not in ("pass", "skipping")]
    if bad:
        return _rule("A3.checks_green", False, f"{len(bad)}/{len(data)} 項不是綠：{bad[:3]}", index)
    return _rule("A3.checks_green", True, f"{len(data)} 項全綠（pass／skipping）", index)


def check_base_tip(action, worktree, index, pins, rule):
    tip, error = remote_tip(worktree, action["base"])
    if error:
        return _rule(rule, None, error, index)
    if not tip:
        return _rule(rule, False, f"遠端沒有目標分支 {action['base']}", index)
    pins.append({"action_index": index, "ref": f"origin/{action['base']}", "sha": tip,
                 "why": "合併前再查一次；前進了就停下，重新合、重跑驗證（常駐授權 #3）"})
    return _rule(rule, True, f"origin/{action['base']} = {tip[:12]}（已記錄）", index)


def checks_merge(action, worktree, index, context):
    matches, mergeable = check_pr(action, index)
    return [check_branch_name(action, index),
            check_base_allowed(action, index, MERGE_BASES, "A3.base_allowed"),
            matches, mergeable, check_checks_green(action, index),
            check_base_tip(action, worktree, index, context["pins"], "A3.base_tip")]


# ── A4 panel_merge_restart ───────────────────────────────────
def check_panel_target(action, index):
    bad = []
    if action["repo"] != PANEL_REPO:
        bad.append(f"repo 必須是 {PANEL_REPO or '（config panel.repo 未設定）'}")
    if action["base"] != "main":
        bad.append("base 必須是 main")
    if bad:
        return _rule("A4.target", False, "；".join(bad), index)
    return _rule("A4.target", True, f"{PANEL_REPO} → main", index)


def check_panel_merge_sim(action, worktree, index, pins):
    rc, main_tip, err = _git(worktree, "rev-parse", "--verify", "refs/heads/main^{commit}")
    if rc != 0:
        return _rule("A4.merge_sim", None, f"讀不到面板 main（rc={rc}）：{_tail(err)}", index)
    pins.append({"action_index": index, "ref": "main", "sha": main_tip,
                 "why": "合併前再查一次；前進了就停下重跑 check"})
    rc, out, err = _git(worktree, "merge-tree", "--write-tree", "--name-only", main_tip, action["head_sha"])
    if rc == 0:
        return _rule("A4.merge_sim", True, f"與 main {main_tip[:12]} 模擬合併無衝突", index)
    if rc == 1:
        files = out.splitlines()[1:3]
        return _rule("A4.merge_sim", False, f"與 main 模擬合併有衝突：{files}——升級", index)
    return _rule("A4.merge_sim", None, f"merge-tree 失敗（rc={rc}）：{_tail(err)}", index)


def check_panel_merge_mode(index):
    """J6：panel.merge_mode 不是 local（含沒設）＝面板只能走 PR 進 main，不給本機合併＋重啟。"""
    if PANEL_MERGE_MODE != "local":
        return _rule("A4.merge_mode", False,
                     "config panel.merge_mode=pr（沒設也是 pr）：面板只能走 PR 進 main——"
                     "改交 push＋open_pr（base main），合併升級給 Leon", index)
    return _rule("A4.merge_mode", True, "config panel.merge_mode=local：允許本機合併＋重啟", index)


def checks_panel(action, worktree, index, context):
    rules = [check_panel_target(action, index), check_panel_merge_mode(index)]
    if any(r["ok"] is False for r in rules):
        return rules
    return rules + [check_panel_merge_sim(action, worktree, index, context["pins"])]


PER_ACTION = {"push": checks_push, "open_pr": checks_open_pr,
              "merge_into": checks_merge, "panel_merge_restart": checks_panel}


# ── 組合 ─────────────────────────────────────────────────────
def _summarize(rules):
    failed = sum(r["ok"] is False for r in rules)
    unknown = sum(r["ok"] is None for r in rules)
    verdict = "blocked" if failed else "unknown" if unknown else "ready"
    return verdict, {"ok": sum(r["ok"] is True for r in rules), "failed": failed, "unknown": unknown}


def _action_rules(action, worktree, index, context):
    name = action.get("action")
    if name not in PER_ACTION:
        label = "A5（貼草稿）" if name in ESCALATE_ACTIONS else f"不在清單的 action {str(name)[:40]!r}"
        return [_rule("A5.escalate", False, f"{label}——一律升級給 Leon", index)]
    rules = [check_reserved(action, index), check_repo(action, worktree, index),
             check_branch_tip(action, worktree, index)]
    return rules + PER_ACTION[name](action, worktree, index, context)


def evaluate(jid):
    result = {"job": jid, "file": FILENAME, "executes": False, "rules": [], "pins": [], "steps": [],
              "deferred_claims": []}
    worktree, job_rule = load_job(jid)
    result["rules"].append(job_rule)
    if worktree:
        result["worktree"] = worktree
        doc, file_rule = load_next_action(worktree)
        result["rules"].append(file_rule)
        if doc is not None:
            _evaluate_doc(jid, worktree, doc, result)
    result["summary"], result["counts"] = _summarize(result["rules"])
    if result["summary"] == "ready":
        result["steps"] = steps_for(jid, worktree, result["actions"], result["pins"],
                                    result["deferred_claims"])
    return result


def _evaluate_doc(jid, worktree, doc, result):
    errors = validate_schema(doc)
    if errors:
        result["rules"].append(_rule("N1.schema", False, "；".join(errors[:6])))
        return
    result["rules"].append(_rule("N1.schema", True, f"{len(doc['actions'])} 個動作，欄位封閉"))
    result["actions"] = doc["actions"]
    result["display_summary"] = doc.get("summary")
    result["rules"] += [check_untracked(worktree), check_claims_ref(worktree, jid),
                        check_clean(worktree, verify_rules.intent_expect(jid)),
                        check_verify(jid, worktree, doc["actions"], result["deferred_claims"])]
    context = {"pins": result["pins"], "prior": []}
    for index, action in enumerate(doc["actions"]):
        result["rules"] += _action_rules(action, worktree, index, context)
        context["prior"].append((index, action))


# ── orchestrator 該跑的步驟（人可讀；這支不執行任何一步）──────────
def _pin_line(pins, index):
    return "；".join(f"{p['ref']} 仍為 {(p['sha'] or '不存在')[:12]}" for p in pins if p["action_index"] == index)


def _step(jid, worktree, index, action, pins):
    name, repo, branch = action["action"], action["repo"], action["branch"]
    guard = f"先確認 {_pin_line(pins, index)}，不同就停下重跑 check" if _pin_line(pins, index) else ""
    if name == "push":
        body = f"git -C {worktree} push origin {branch}"
    elif name == "open_pr":
        body = f"gh pr create --repo {repo} --head {branch} --base {action['base']}（標題／內文由 orchestrator 依 commit 撰寫）"
    elif name == "merge_into":
        body = (f"gh pr merge {action['pr']} --repo {repo} --match-head-commit {action['head_sha']}"
                "（合併方式照該 repo 既有慣例）")
    else:
        body = f"合進面板 main（branch {branch}，head {action['head_sha'][:12]}）→ 照面板既有程序重啟 8787"
    return f"{index + 1}. [{name}] {guard + ' → ' if guard else ''}{body}"


def steps_for(jid, worktree, actions, pins, deferred=()):
    lines = [_step(jid, worktree, i, a, pins) for i, a in enumerate(actions)]
    if deferred:
        # 延後不是通過。動作做完它們就必須成立；不成立代表 worker 的宣稱是假的，停下升級。
        kinds = "、".join(sorted({d["kind"] for d in deferred}))
        lines.append(f"{len(lines) + 1}. [reverify] 動作完成後重跑 verify.py {jid}：延後的 {len(deferred)} 條"
                     f"（{kinds}）必須轉為相符，否則停下升級給 Leon")
    return lines + ["做完在回覆裡列出 commit／push 範圍、PR 連結與本檢查的 rules（常駐授權：先做後報）"]


# ── CLI ──────────────────────────────────────────────────────
MARK = {True: "✅", False: "❌", None: "⚠️ "}


def print_human(result):
    print(f"NEXT_ACTION {result['job']}：{result['summary']}　{result['counts']}")
    if result.get("display_summary"):
        print(f"  worker 摘要（只顯示）：{result['display_summary']}")
    for r in result["rules"]:
        where = "" if r["action_index"] is None else f"[{r['action_index']}] "
        print(f"  {MARK[r['ok']]} {where}{r['rule']:<20} {r['evidence']}")
    if result["summary"] == "ready":
        print("\norchestrator 應執行（本工具不執行）：")
        for line in result["steps"]:
            print(f"  {line}")
    elif result["summary"] == "blocked":
        print("\n→ 前提不成立：升級給 Leon，或把不符項目送回 worker。")
    else:
        print("\n→ 驗證器讀不到／出錯：不是「前提不成立」，先修驗證環境再重跑。")


def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    if len(args) != 2 or args[0] != "check" or not JOB_ID.match(args[1]):
        print("用法: next_action.py check <8碼 job-id> [--human]", file=sys.stderr)
        return 64
    try:
        result = evaluate(args[1])
    except Exception as exc:          # 驗證器自己的 bug 必須看得出是 bug，不能變成 blocked
        result = {"job": args[1], "summary": "unknown", "executes": False,
                  "rules": [_rule("N9.internal", None, f"驗證器內部錯誤：{type(exc).__name__}: {exc}")],
                  "counts": {"ok": 0, "failed": 0, "unknown": 1}, "pins": [], "steps": []}
    if "--human" in argv:
        print_human(result)
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return {"ready": 0, "blocked": 1}.get(result["summary"], 2)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
