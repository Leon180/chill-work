"""變更流向：以 **PR** 為主體的漏網清單（任務進度以單為主，沒帶單號的 PR 會漏）。純函式，不打網路；git 由呼叫端注入。

Leon 2026-09-22：要追「合進 main 但沒進 develop」「合進 main 但還沒部署到 test／stg／prod」，並看停留時間。

## 三張表（範圍：最近 N 天合併的 PR；C 看最近 N 天有更新、base main、沒合併的 PR）

| 表 | 條件 |
|---|---|
| A | base `main`、已合併、develop tip **不含**這段變更（progress_git.contains：祖先 → merge-tree 內容比對） |
| B | base `main` 或 `hotfix/*`、已合併、已進 release tag（progress_stages.release_stage），test／stg／prod 任一**不是已含** |
| C | base `main`、**沒合併**（開著或關了）、develop **驗到含**、main 不是已含（「只合了 develop 忘了 main」）；develop 判不出的進 unknown 清單 |

判不出（衝突、mirror 缺 commit、環境版本讀不到）是 unknown＋原因，**照樣列出來**——不是 false、也不藏起來。

## 排除規則（EXCLUSIONS 是唯一一份；預設全部都要同步，只有例外要排除）

| 規則 | 條件 | 套用的表 |
|---|---|---|
| release_pr | 標題以 `chore(main): release` 開頭，或 head 以 `release-please--` 開頭 | A B C |
| github_only | 變更的檔案全部在 `.github/` 底下（`diff-tree` base→tip） | A B C |
| label_na | 有 label `sync-develop: n/a`（不分大小寫） | A C（這個 label 講的是 develop 同步，跟部署無關） |

被排除的 PR 不消失：列在「已排除」並寫是哪一條。

## 停留時間（main 合併 → develop 含有）

- 還沒進 develop：`now − merged_at`（merged_at 來自 GitHub，develop 不含是剛驗過的）。
- 已進 develop：在 develop 的 first-parent 歷史（merged_at 之後）二分找**最早含有**的 commit（含不含對時間單調，同 dev 階段）。
  - 那個 commit 是某支 base develop 的 PR 的 merge commit → 時間＝那支 PR 的 merged_at（🟢 GitHub 的時間）。
  - 否則（本機 merge 後直接推）→ 時間＝commit 的 committer 時間：**只是下限**（推上去可能更晚）。
- **超過門檻才標**，而且只在「一定為真」的方向標：用下限算出來已經超過，真值只會更大；沒超過**不**宣稱「沒超過」。

## 判不出時的線索（不改判定）

A 表 develop ❔ 時，附上「標題提到 `#<這支>` 的已合併 base develop PR」（團隊慣例 `merge(develop): …（#7486） (#7508)`）。
🟢 2026-09-22 真資料：A 的 3 支 ❔ 裡 #7486／#7491 都是這樣——develop 早就經 #7508／#7505 拿到，之後 develop 又改了同一支測試檔，
merge-tree 才衝突。**這只是線索，不算已含**（標題是人寫的，內容可能不同）：狀態照樣是 ❔。
"""
import calendar
import re
import time

import progress_stages as stages

DEFAULT_DAYS = 30
DEFAULT_LAG_HOURS = 24
SYNC_NA_LABEL = "sync-develop: n/a"
DONE, PENDING, UNKNOWN = stages.DONE, stages.PENDING, stages.UNKNOWN

EXCLUSIONS = (
    ("release_pr", "Release PR（release-please）", ("A", "B", "C")),
    ("github_only", "只改 .github/**", ("A", "B", "C")),
    ("label_na", f"label「{SYNC_NA_LABEL}」", ("A", "C")),
)


# ── 排除 ────────────────────────────────────────────────
def exclusion(pr, files, table):
    """回 (規則鍵, 說明) 或 None。files 為 None＝讀不到改了哪些檔：不套 github_only（寧可多列，不要漏）。"""
    hits = {
        "release_pr": str(pr.get("title") or "").startswith("chore(main): release")
        or str(pr.get("head") or "").startswith("release-please--"),
        "github_only": bool(files) and all(str(f).startswith(".github/") for f in files),
        "label_na": SYNC_NA_LABEL in {str(x).strip().lower() for x in pr.get("labels") or []},
    }
    for key, text, tables in EXCLUSIONS:
        if table in tables and hits[key]:
            return key, text
    return None


# ── 時間 ────────────────────────────────────────────────
def parse_iso(iso):
    try:
        return calendar.timegm(time.strptime(str(iso)[:19], "%Y-%m-%dT%H:%M:%S"))
    except (ValueError, OverflowError):
        return 0


def iso_of(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts)) if ts else ""


# ── 範圍 ────────────────────────────────────────────────
def in_scope(prs, now_ts, days):
    """回 (merged, unmerged_main)：最近 days 天合併的；最近 days 天有更新、base main、沒合併的。依號碼排序。"""
    since = now_ts - days * 86400
    merged = [p for p in prs if p.get("merged") and parse_iso(p.get("merged_at")) >= since]
    unmerged = [p for p in prs if not p.get("merged") and p.get("base") == "main"
                and parse_iso(p.get("updated_at") or p.get("created_at")) >= since]
    return sorted(merged, key=lambda p: p["number"]), sorted(unmerged, key=lambda p: p["number"])


# ── 每支 PR ─────────────────────────────────────────────
def _st(state, detail="", reason=""):
    return {"state": state, "detail": detail, "reason": reason}


def contains_state(git, change, target, what):
    if not target:
        return _st(UNKNOWN, reason=f"mirror 沒有 {what}")
    ok, how = git.contains(change["base"], change["tip"], target)
    if ok is True:
        return _st(DONE, "祖先" if how == "ancestor" else "內容已含（非祖先）")
    if ok is False:
        return _st(PENDING)
    return _st(UNKNOWN, reason={"conflict": f"合併模擬有衝突，判定不出是否已在 {what}",
                                "missing": f"mirror 裡找不到需要的 commit（{what}）"}.get(how, how))


def files_of(git, change):
    try:
        return git.changed_files(change["base"], change["tip"])
    except Exception:                                  # noqa: BLE001 讀不到就不套 github_only，呼叫端照列
        return None


def develop_arrival(git, change, merged_ts, by_merge_sha):
    """develop 最早含有這段變更的時間。回 {"at", "kind": "pr_merged"|"commit_time"|"before_main", "by", "sha"} 或 None（判不出）。"""
    commits = git.first_parent_since("refs/heads/develop", merged_ts)
    test = lambda c: git.contains(change["base"], change["tip"], c[0])   # noqa: E731
    first = stages._earliest(commits, test) if commits else None
    if first in (None, "unknown"):
        return None if commits else {"at": "", "kind": "before_main", "by": 0, "sha": ""}
    if first == 0:
        prev = git.first_parent(commits[0][0])
        if prev and git.contains(change["base"], change["tip"], prev)[0] is True:
            return {"at": "", "kind": "before_main", "by": 0, "sha": prev}
    sha, ts = commits[first]
    carrier = by_merge_sha.get(sha)
    if carrier and carrier.get("merged_at"):
        return {"at": carrier["merged_at"], "kind": "pr_merged", "by": carrier["number"], "sha": sha}
    return {"at": iso_of(ts), "kind": "commit_time", "by": 0, "sha": sha}


def lag_of(merged_at, arrival, now_ts, threshold_s):
    """回 {"lag_s", "kind", "over"}。over 只在一定為真時為 True（見模組說明）。"""
    start = parse_iso(merged_at)
    if arrival is None:
        return {"lag_s": now_ts - start, "kind": "waiting", "over": now_ts - start > threshold_s}
    if arrival["kind"] == "before_main":
        return {"lag_s": 0, "kind": "before_main", "over": False}
    lag = max(0, parse_iso(arrival["at"]) - start)
    return {"lag_s": lag, "kind": arrival["kind"], "over": lag > threshold_s}


def mentions_index(prs):
    """已合併、base develop 的 PR 標題裡提到的 `#<號碼>` → [那支 develop PR 的號碼]。前後不能黏數字。"""
    out = {}
    for p in prs:
        if p.get("merged") and p.get("base") == "develop":
            for n in {int(m) for m in re.findall(r"#([0-9]{1,7})(?![0-9])", str(p.get("title") or ""))}:
                if n != p["number"]:
                    out[n] = sorted(set(out.get(n, [])) | {p["number"]})
    return out


def row_of(pr, slug):
    return {"number": pr["number"], "title": pr.get("title", "")[:200], "base": pr.get("base", ""), "head": pr.get("head", "")[:120],
            "state": stages.pr_state(pr), "merged_at": pr.get("merged_at", ""), "updated_at": pr.get("updated_at", ""),
            "url": f"https://github.com/{slug}/pull/{pr['number']}"}


def table_a(pr, change, env, git, memo, ctx):
    """回 A 表那一列（未進 develop）或 ("slow", 列)（已進但超過門檻）或 None。memo 以 merge sha 記住已到的結果（develop 不會倒退）。"""
    key = change["tip"]
    arrived = memo.get(key)
    if arrived is None:
        dev = contains_state(git, change, env.get("develop"), "develop")
        if dev["state"] != DONE:
            lag = lag_of(pr["merged_at"], None, ctx["now"], ctx["threshold_s"]) if dev["state"] == PENDING else None
            return "A", {**row_of(pr, ctx["slug"]), "develop": dev, "lag": lag, "mentioned_by": ctx["mentions"].get(pr["number"], [])}
        arrived = develop_arrival(git, change, parse_iso(pr["merged_at"]), ctx["by_merge_sha"]) or {"kind": "unknown"}
        memo[key] = arrived
    if arrived.get("kind") == "unknown":
        return None
    lag = lag_of(pr["merged_at"], arrived, ctx["now"], ctx["threshold_s"])
    return ("slow", {**row_of(pr, ctx["slug"]), "arrival": arrived, "lag": lag}) if lag["over"] else None


def table_b(pr, change, env, git, memo, ctx):
    key = change["tip"]
    rel = memo.get(key)
    if rel is None:
        st = stages.release_stage(pr, change, env, git)
        if st["state"] != DONE:
            return None
        rel = memo[key] = st["detail"]
    envs = {name: {k: v for k, v in stages.env_stage(change, env, git, name).items() if k != "at"}
            for name in stages.ENV_STAGES}
    if all(v["state"] == DONE for v in envs.values()):
        return None
    return {**row_of(pr, ctx["slug"]), "release": rel, "envs": envs}


def table_c(pr, env, git, ctx):
    """回 (列, change, 判不出的原因)。C 的前提是「develop 含」——**要驗到含**才列；判不出的進 unknown 清單，
    不列進 C（2026-09-22 真資料：沒合的 base main PR 多半跟 develop 合併模擬衝突，全列進 C 會淹掉真的那幾支）。"""
    change, why = stages.change_of({**pr, "state": "open", "merged": False}, git)
    if not change:
        return None, None, why
    dev = contains_state(git, change, env.get("develop"), "develop")
    if dev["state"] == UNKNOWN:
        return None, change, dev["reason"]
    if dev["state"] != DONE:
        return None, change, ""
    main = contains_state(git, change, env.get("main"), "main")
    if main["state"] == DONE:
        return None, change, ""
    return {**row_of(pr, ctx["slug"]), "develop": dev, "main": main}, change, ""


def compute(prs, env, git, memo, now_ts, slug, days=DEFAULT_DAYS, lag_hours=DEFAULT_LAG_HOURS, deadline=None):
    """prs：PR 索引的 slim PR（含 labels）。env：develop／main／main_line_tags／test／stg／prod（同 progress_stages）。
    memo：{"develop": {}, "release": {}}（呼叫端保存，跨輪沿用）。deadline：time.time() 上限，超過的 PR 標 unknown。
    回 {"A", "slow", "B", "C", "excluded", "unknown", "counts", "days", "lag_hours"}。"""
    merged, unmerged = in_scope(prs, now_ts, days)
    ctx = {"now": now_ts, "threshold_s": lag_hours * 3600, "slug": slug,
           "by_merge_sha": {p["merge_commit_sha"]: p for p in prs if p.get("merged") and p.get("base") == "develop"
                            and p.get("merge_commit_sha")}, "mentions": mentions_index(prs)}
    out = {"A": [], "slow": [], "B": [], "C": [], "excluded": [], "unknown": [], "days": days, "lag_hours": lag_hours}
    dmemo, rmemo = memo.setdefault("develop", {}), memo.setdefault("release", {})
    late = []
    for pr in merged + unmerged:
        if deadline and time.time() > deadline:
            late.append(pr)
            continue
        try:
            _one(pr, env, git, dmemo, rmemo, ctx, out)
        except Exception as exc:                       # noqa: BLE001 一支 PR 壞掉不擋整張表；原因照列
            out["unknown"].append({**row_of(pr, slug), "table": "", "reason": f"{type(exc).__name__}: {str(exc)[:160]}"})
    out["unknown"] += [{**row_of(p, slug), "table": "", "reason": "本輪時間預算用完，下一輪接著算"} for p in late]
    out["counts"] = {"merged": len(merged), "unmerged_main": len(unmerged), **{k: len(out[k]) for k in
                                                                             ("A", "slow", "B", "C", "excluded", "unknown")}}
    return out


def _one(pr, env, git, dmemo, rmemo, ctx, out):
    base = str(pr.get("base") or "")
    if not pr.get("merged"):
        row, change, why = table_c(pr, env, git, ctx)
        if row:
            _put(out, "C", row, pr, git, change)
        elif why:
            out["unknown"].append({**row_of(pr, ctx["slug"]), "table": "C", "reason": why})
        return
    if base != "main" and not stages.is_hotfix(pr):
        return                                         # base develop／feature：三張表都不看
    change, why = stages.change_of(pr, git)
    if not change:
        out["unknown"].append({**row_of(pr, ctx["slug"]), "table": "A" if base == "main" else "B", "reason": why})
        return
    if base == "main":
        got = table_a(pr, change, env, git, dmemo, ctx)
        if got:
            _put(out, got[0], got[1], pr, git, change, table="A")
    if base == "main" or stages.is_hotfix(pr):
        row = table_b(pr, change, env, git, rmemo, ctx)
        if row:
            _put(out, "B", row, pr, git, change)


def _put(out, where, row, pr, git, change, table=None):
    table = table or where
    hit = exclusion(pr, files_of(git, change) if change else None, table)
    if hit:
        out["excluded"].append({**row, "table": table, "rule": hit[0], "rule_text": hit[1]})
    else:
        out[where].append(row)
