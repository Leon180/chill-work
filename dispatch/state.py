#!/usr/bin/env python3
"""Canonical task state, platform adapters, and divergence detection.

事實來源（master）隨「開 GitHub issue」這個事件從 ClickUp 遷移到 GitHub；
其餘平台皆為 replica。GitHub 內部再分層：

    部署證據 > PR merge 狀態 > issue 狀態 > ClickUp 狀態

因此落差是機械比對，不需要人裁決「誰對」；人只核可「要不要寫回去」。

純函式，無 I/O。呼叫端負責取數。
"""

# ── Canonical states（Leon 定義的 8 個，順序即進度） ──────────────────
PENDING_SPEC = "pending spec"
PENDING_RD = "pending rd"
INVESTIGATING = "investigating"
DEVELOPING = "developing"
REVIEWING = "reviewing"
READY_DEV = "ready on dev"
# PR 已合併＝程式面完成，但還沒部署到任何測試環境。
# Leon 2026-08-31 追加：先前 on_main 直接判成 ready to prod，把「合併」
# 誤當成「待上 prod」，造成 86eyne7b4 被標成 ready to prod 而實際還在開發。
RD_REVIEWED = "rd reviewed"
READY_TEST = "ready on test"
# 部署三階一律 `ready on X`＝**已部署到該環境**（Leon 2026-08-31 定案）。
# 「待上」的語意留在 ClickUp 的狀態名裡：`ready **to** X` 表示已在前一個
# 環境、排隊等上 X，所以 ClickUp 的 `ready to prod` 對應 canonical 的
# `ready on stg`。canonical 只描述「證據支持到哪一階」，不描述排隊位置。
READY_STG = "ready on stg"
READY_PROD = "ready on prod"

CANONICAL = (
    PENDING_SPEC, PENDING_RD, INVESTIGATING, DEVELOPING, REVIEWING,
    READY_DEV, RD_REVIEWED, READY_TEST, READY_STG, READY_PROD,
)
_RANK = {name: index for index, name in enumerate(CANONICAL)}

# `ready on prod` 即終點，不另設 done；`blocked` 併入 `pending spec`（球不在 RD 手上）。

# ── ClickUp adapters ────────────────────────────────────────────────
# 兩個 list 的狀態集合不同，必須分開對照。ID 來自 config，不寫死在程式碼。
import config

BUG_WEB_LIST_ID = config.get("clickup.bug_web_list_id", "")
SPRINT_RD_SPACE_ID = config.get("clickup.sprint_rd_space_id", "")

_CLICKUP_BUG_WEB = {
    "new open": PENDING_RD,
    "test failed": PENDING_RD,
    "need pm": PENDING_SPEC,
    "fixing": DEVELOPING,
    "fixed in dev": READY_DEV,
    "ready on test": READY_TEST,
    # ready **to** X = 已在前一環境、待上 X
    "ready to staging": READY_TEST,
    "ready to prod": READY_STG,
    "pending": PENDING_SPEC,
    "improving list": PENDING_RD,
    "closed": READY_PROD,
    "complete": READY_PROD,
}

_CLICKUP_SPRINT_RD = {
    "open": PENDING_RD,
    "pm in progress": PENDING_SPEC,
    "pm in review": PENDING_SPEC,
    "pm completed": PENDING_SPEC,
    "designer in progress": PENDING_SPEC,
    "designer in review": PENDING_SPEC,
    "designer completed": PENDING_SPEC,
    "qa in design": PENDING_SPEC,
    "qa in review": PENDING_SPEC,
    "qa completed": PENDING_SPEC,
    "ready for development": PENDING_RD,
    "rd in progress": DEVELOPING,
    "rd in review": REVIEWING,
    "rd reviewed": RD_REVIEWED,
    "completed in dev env": READY_DEV,
    # 平台上就是這個拼字，勿「修正」
    "completeded in test env": READY_TEST,
    "blocked": PENDING_SPEC,
    "pending": PENDING_SPEC,
    "rejected": PENDING_SPEC,
    "need more information": PENDING_SPEC,
    "not a bug": READY_PROD,
    "new": PENDING_RD,
    "new open": PENDING_RD,
    "in progress": DEVELOPING,
    "fixing": DEVELOPING,
    "closed": READY_PROD,
}


# CS Team / Retrospective 共用的 9 狀態組
_CLICKUP_CS = {
    "open": PENDING_RD,
    "pending": PENDING_SPEC,
    "in progress": DEVELOPING,
    "in review": REVIEWING,
    "accepted": READY_PROD,
    "completed": READY_PROD,
    "rejected": PENDING_SPEC,
    "blocked": PENDING_SPEC,
    "closed": READY_PROD,
}

# SRE / EXAMPLE Go / QA Team space / Revenue 的小狀態組
_CLICKUP_SIMPLE = {
    "to do": PENDING_RD,
    "open": PENDING_RD,
    "in progress": DEVELOPING,
    "complete": READY_PROD,
    "closed": READY_PROD,
}

# 2026-08-31 實測：PM Team(43697237)／Design Team(60112329)／RD Team(60112439)／
# Product Group(66014205) **共用同一組 21 狀態**。原本只認 RD 的 space_id，
# 導致 PM 與 Design 的單完全對照不到（clickup_claim 一律 None）。
_SPRINT_LIKE_SPACES = ("43697237", "60112329", "60112439", "66014205")


def from_clickup(status, list_id=None, space_id=None):
    """ClickUp 狀態 → canonical。認不出來回 None，不猜。

    優先序：list 覆寫 → space 家族 → 全表查找（一致才採用）。
    list 會覆寫 space 的狀態集合（QA Team space 只有 to do/complete，
    但它底下的 Bug - Web list 有 12 個），所以 list 要先判。
    """
    if not status:
        return None
    key = status.strip().lower()
    if list_id == BUG_WEB_LIST_ID:
        return _CLICKUP_BUG_WEB.get(key)
    if space_id in _SPRINT_LIKE_SPACES:
        return _CLICKUP_SPRINT_RD.get(key)
    if space_id in ("60178951", "60281002"):
        return _CLICKUP_CS.get(key)
    # 來源不明：所有表都查，**全部一致才採用**——不一致代表這個詞在不同
    # 團隊語意不同，猜了就是製造假狀態
    hits = {table.get(key) for table in
            (_CLICKUP_BUG_WEB, _CLICKUP_SPRINT_RD, _CLICKUP_CS, _CLICKUP_SIMPLE)}
    hits.discard(None)
    return hits.pop() if len(hits) == 1 else None


# ── GitHub adapters ─────────────────────────────────────────────────

def from_github_pr(pr):
    """PR 狀態 → canonical。MERGED 不在此判定（落地與否交給部署證據）。"""
    if not pr:
        return None
    state = (pr.get("state") or "").upper()
    if state != "OPEN":
        return None
    if pr.get("draft"):
        return DEVELOPING
    if (pr.get("review_decision") or "").upper() == "APPROVED":
        return REVIEWING
    # 「有指定 reviewer」才算真的在等審；沒指定的 PR 開著也沒人會看
    return REVIEWING if pr.get("reviewers") else DEVELOPING


def from_github_issue(issue):
    """issue 只表達「是否還開著」，不表達進度——進度看程式碼。"""
    if not issue:
        return None
    return None if (issue.get("state") or "").upper() == "OPEN" else READY_PROD


# ── 由證據觀測實際狀態 ──────────────────────────────────────────────

def observe(*, has_branch, has_commit, on_develop, on_main, pr, deployed_envs,
            has_session=False):
    """回傳「證據支持的」canonical 狀態。

    deployed_envs: 該 commit 已被證實部署到的環境集合，例如 {"dev", "test"}。
                   由呼叫端從核准 issue（stg/prod）與 cd.yml run（test）推得。
    """
    for env, state in (("prod", READY_PROD), ("stg", READY_STG), ("test", READY_TEST)):
        if env in (deployed_envs or ()):
            return state
    if on_develop:
        return READY_DEV
    pr_state = from_github_pr(pr)
    if pr_state:
        return pr_state
    if on_main:
        # PR 已合併 = rd reviewed。**不是** ready to prod——後者要再部署到
        # test/stg 走完流程。合併只證明程式面完成。
        return RD_REVIEWED
    if has_branch and has_commit:
        return DEVELOPING
    if has_session:
        return INVESTIGATING
    return None


# ── 落差 ────────────────────────────────────────────────────────────
NONE = "NONE"
AHEAD = "AHEAD"
BEHIND = "BEHIND"
UNKNOWN = "UNKNOWN"


# 需要「部署證據」才能證偽的狀態。證據來源：
#   ready on dev   → commit 在 origin/develop（可證）
#   ready on test  → **無可靠來源**：cd.yml 用 tag 部署，run 的 head_sha 是 dispatch
#                     當下 main 的 HEAD 而非實際部署的 commit（2026-08-31 實測）
#   ready on stg / prod → 核准 issue 的 tag（可證）
# 只有這兩個真的需要部署證據：ready to * 是「待上」，程式在 main 就夠了。
# 三個部署階都要證據——證明不了就回 UNKNOWN，不宣告落差。
_NEEDS_DEPLOY_PROOF = (READY_TEST, READY_STG, READY_PROD)


def divergence(claim, evidence, provable_envs=()):
    """claim（平台宣稱）相對 evidence（證據）的偏離。

    AHEAD  = 平台宣稱的進度高於證據，**且我們有能力證偽**
    BEHIND = 平台落後證據（安全，列入回寫清單）
    UNKNOWN = 無法判定——包含「宣稱某環境但我們沒有該環境的證據來源」

    provable_envs: 這次盤點實際取得證據的環境集合，例如 {"stg","prod"}。
                   宣稱的環境不在其中時一律回 UNKNOWN——證明不了就不宣告落差，
                   否則會製造系統性假警報（2026-08-31 因此誤標 4 筆）。
    """
    if claim is None or evidence is None:
        return UNKNOWN
    if claim in (PENDING_SPEC, PENDING_RD):
        # 這兩個狀態 git 無從證偽，不製造假警報
        return NONE
    _ENV_OF = {READY_TEST: "test", READY_STG: "stg", READY_PROD: "prod"}
    if claim in _NEEDS_DEPLOY_PROOF and _ENV_OF[claim] not in (provable_envs or ()):
        return UNKNOWN
    claim_rank, evidence_rank = _RANK.get(claim), _RANK.get(evidence)
    if claim_rank is None or evidence_rank is None:
        return UNKNOWN
    if claim_rank > evidence_rank:
        return AHEAD
    if claim_rank < evidence_rank:
        return BEHIND
    return NONE


# 反向映射：canonical → 平台狀態。不是 1:1（多個平台狀態映到同一 canonical），
# 所以每格挑一個「回寫時最不會誤導」的代表值。
_TO_BUG_WEB = {
    PENDING_SPEC: "need pm", PENDING_RD: "new open", INVESTIGATING: "new open",
    DEVELOPING: "fixing", REVIEWING: "fixing", RD_REVIEWED: "fixed in dev",
    READY_DEV: "fixed in dev", READY_TEST: "ready on test",
    READY_STG: "ready to prod", READY_PROD: "Closed",
}
_TO_SPRINT_RD = {
    PENDING_SPEC: "blocked", PENDING_RD: "ready for development",
    INVESTIGATING: "rd in progress", DEVELOPING: "rd in progress",
    REVIEWING: "rd in review", RD_REVIEWED: "rd reviewed",
    READY_DEV: "completed in dev env",
    READY_TEST: "completeded in test env",
    READY_STG: "ready to prod", READY_PROD: "Closed",
}


def to_clickup(canonical, list_id=None, space_id=None):
    """canonical → ClickUp 狀態。認不出目標 list 就回 None，不亂寫。"""
    if list_id == BUG_WEB_LIST_ID:
        return _TO_BUG_WEB.get(canonical)
    if space_id == SPRINT_RD_SPACE_ID:
        return _TO_SPRINT_RD.get(canonical)
    return None


def rank(name):
    """狀態在流程上的位置。認不出來回 -1，永遠不會贏過已知狀態。"""
    return _RANK.get(name, -1)


def master_of(has_issue):
    """事實來源隨交接遷移：開了 issue 就換 GitHub 當家。"""
    return "github" if has_issue else "clickup"


if __name__ == "__main__":
    import sys
    # 自我檢查：CF1009 是已知答案的迴歸案例
    # CF1009：票稱 ready to prod（= 待上 prod），程式已合併進 main。
    # 這**不是**落差——先前誤判為 P0 的根因之一就是把「待上」讀成「已上」。
    claim = from_clickup("ready to prod", list_id=BUG_WEB_LIST_ID)
    evidence = observe(has_branch=True, has_commit=True, on_develop=False,
                       on_main=True, pr=None, deployed_envs=set())
    verdict = divergence(claim, evidence, provable_envs={"prod"})
    ok = (claim == READY_STG and evidence == RD_REVIEWED and verdict == UNKNOWN)
    print(f"CF1009  claim={claim!r}  evidence={evidence!r}  divergence={verdict}")
    print("PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)
