"""任務進度的判定層（純函式，不打網路）：單號 ↔ PR、每支 PR 的環境階段、整張單的彙總、階段變化 → 事件。

## 階段（每支 PR 的「變更」是否已在各環境）

| 階段 | 判定 |
|---|---|
| develop | 變更在 `develop` tip（progress_git.contains：祖先 → 否則 merge-tree 內容比對） |
| dev     | develop 已含之後，視窗內**成功**的 `Deploy to dev K8s` job（依 job 名稱）裡最早一個含這段變更的；時間＝job 完成時間 |
| main    | 同 develop，對 `main` tip |
| release | 含這個 commit（祖先）的最早 `v*` tag，照 PR 的 base 分線：base `hotfix/*` 看 hotfix 線 tag，其餘看 main 線 tag |
| test／stg | 該環境最近一次**成功**的 cd.yml 部署（image_tag → `v<版本>` tag commit；見 progress_deploys）是否含這段變更（同 prod） |
| prod    | prod 實際跑的版本對應的 commit 是否含這段變更（內容比對，所以 main 線的 PR 由 hotfix 帶上去也算） |

每個階段 state ∈ done／pending／unknown（附 reason，**不是** false）／na（不適用，附 reason）。

## 整張單

只算非 closed（open 或 merged）的 PR。
- develop／dev／main：同單有非 hotfix 的 PR 時，hotfix PR 不算（它是回補線，內容由 main 線那支帶）。
- release：每支照自己的線；全部有 tag 才 done。
- test／stg／prod：「main 線或 hotfix 線任一條包含即算」——main 線 PR 本身沒判到 done 時，同單有 hotfix PR 已在該環境就算它到了。
- 全部 done → done；部分 done → partial（k/n）；都沒到但有 unknown → unknown；否則 pending；沒有可算的 PR → na。
"""
import re

STAGES = ("develop", "dev", "main", "release", "test", "stg", "prod")
ENV_STAGES = ("test", "stg", "prod")          # 「某環境跑的版本含不含」——同一套判定
TICKET_RE = re.compile(r"^[0-9a-z]{6,12}$")
DONE, PENDING, UNKNOWN, NA, PARTIAL = "done", "pending", "unknown", "na", "partial"


# ── 單號 ↔ PR ───────────────────────────────────────────
def ticket_pattern(ticket):
    """標題或 head 分支含 `CU-<id>` 或 `<id>`（不分大小寫），**前後不能緊鄰英數**——
    `86zz00015` 不會配到 `86zz000150` 或 `x86zz00015`。"""
    return re.compile(rf"(?<![0-9a-z])(?:cu-)?{re.escape(ticket.lower())}(?![0-9a-z])", re.I)


def match_prs(ticket, prs):
    if not TICKET_RE.match(str(ticket or "")):
        return []
    pat = ticket_pattern(ticket)
    return sorted((p for p in prs if pat.search(p.get("title") or "") or pat.search(p.get("head") or "")),
                  key=lambda p: p["number"])


def tickets_in(text):
    """PR 標題／分支裡的單號（給釘選的 PR 反查用）。只認 `CU-` 前綴，避免把普通英數字當單號。"""
    return sorted({m.lower() for m in re.findall(r"(?<![0-9A-Za-z])CU-([0-9A-Za-z]{6,12})(?![0-9A-Za-z])", text or "", re.I)})


def pr_state(pr):
    if pr.get("merged"):
        return "merged"
    return "open" if pr.get("state") == "open" else "closed"


def is_hotfix(pr):
    return str(pr.get("base") or "").startswith("hotfix/")


# ── 每支 PR ─────────────────────────────────────────────
def _st(state, at="", detail="", reason=""):
    return {"state": state, "at": at, "detail": detail, "reason": reason}


def _contains_stage(git, change, target, what):
    ok, how = git.contains(change["base"], change["tip"], target)
    if ok is True:
        return _st(DONE, detail="祖先" if how == "ancestor" else "內容已含（非祖先）")
    if ok is False:
        return _st(PENDING)
    why = {"conflict": f"合併模擬有衝突，判定不出是否已在 {what}", "missing": f"mirror 裡找不到需要的 commit（{what}）"}
    return _st(UNKNOWN, reason=why.get(how, how))


def change_of(pr, git):
    """回 ({"base", "tip"}, "") 或 (None, 原因)。merged：merge commit 對它的第一個 parent；open：head 對 base 分支的 merge-base。"""
    state = pr_state(pr)
    if state == "closed":
        return None, "PR 沒合併就關了"
    if state == "merged":
        tip = pr.get("merge_commit_sha") or ""
        if not git.has(tip):
            return None, "mirror 裡沒有 merge commit"
        base = git.first_parent(tip)
        return ({"base": base, "tip": tip}, "") if base else (None, "merge commit 沒有 parent")
    tip = pr.get("head_sha") or ""
    if not git.has(tip):
        return None, "mirror 裡沒有 PR 的 head（分支可能已刪）"
    ref = f"refs/heads/{pr.get('base')}"
    base_tip = git.tip(ref) if pr.get("base") else ""
    base = git.merge_base(base_tip, tip) if base_tip else ""
    if not base:
        return None, f"找不到與 {pr.get('base')} 的 merge-base"
    if base == tip:
        # 空的變更放進任何 target 都「已含」——會把開著的 PR 誤報成已上 prod
        return None, f"PR 的 head 已經在 {pr.get('base')} 裡，沒有可比對的差異"
    return {"base": base, "tip": tip}, ""


def pr_stages(pr, env, git):
    """env：develop／main（tip sha）、main_line_tags（set）、dev_deploys（[{sha, at, run}] 依完成時間遞增）、
    dev_error、test／stg／prod（{sha, version, from} 或 {error}；沒有這個鍵＝讀不到）。"""
    change, why = change_of(pr, git)
    if not change:
        state = NA if pr_state(pr) == "closed" else UNKNOWN
        return {s: _st(state, reason=why) for s in STAGES}
    out = {}
    for stage in ("develop", "main"):
        out[stage] = _contains_stage(git, change, env[stage], stage) if env.get(stage) else \
            _st(UNKNOWN, reason=f"mirror 沒有 {stage} 分支")
    if stage_state(out["main"]) == DONE and pr.get("base") == "main" and pr.get("merged_at"):
        out["main"]["at"] = pr["merged_at"]
    if stage_state(out["develop"]) == DONE and pr.get("base") == "develop" and pr.get("merged_at"):
        out["develop"]["at"] = pr["merged_at"]
    out["dev"] = dev_stage(change, out["develop"], env, git)
    out["release"] = release_stage(pr, change, env, git)
    for name in ENV_STAGES:
        out[name] = env_stage(change, env, git, name)
    return out


def stage_state(st):
    return (st or {}).get("state")


def dev_stage(change, develop, env, git):
    if stage_state(develop) != DONE:
        return _st(stage_state(develop) if stage_state(develop) == UNKNOWN else PENDING,
                   reason="develop 還沒有這段變更" if stage_state(develop) != UNKNOWN else develop["reason"])
    deploys = env.get("dev_deploys")
    if deploys is None:
        return _st(UNKNOWN, reason=env.get("dev_error") or "讀不到 dev 部署紀錄")
    if not deploys:
        return _st(PENDING, reason="視窗內沒有成功的 Deploy to dev K8s")
    first = _earliest(deploys, lambda d: git.contains(change["base"], change["tip"], d["sha"]))
    if first is None:
        return _st(PENDING, reason="develop 已含，但之後還沒有成功的 dev 部署")
    if first == "unknown":
        return _st(UNKNOWN, reason="判定不出 dev 部署的 commit 是否含這段變更")
    d = deploys[first]
    return _st(DONE, at=d["at"], detail=f"run {d['run']}（{d['sha'][:7]}）" + ("；視窗內最早的一次" if first == 0 else ""))


def _earliest(items, test):
    """items 依時間遞增、「含不含」單調（一旦進了就一直在）。二分找最早含的索引；最新的都不含回 None。"""
    last, _ = test(items[-1])
    if last is None:
        return "unknown"
    if last is False:
        return None
    lo, hi = 0, len(items) - 1
    while lo < hi:
        mid = (lo + hi) // 2
        ok, _ = test(items[mid])
        if ok is True:
            hi = mid
        else:
            lo = mid + 1
    return lo


def release_stage(pr, change, env, git):
    if pr_state(pr) != "merged":
        return _st(PENDING, reason="還沒合併")
    base = str(pr.get("base") or "")
    if base != "main" and not is_hotfix(pr):
        return _st(NA, reason=f"base 是 {base}，不走 release（看同單 main 線的 PR）")
    main_line = env.get("main_line_tags")
    if main_line is None:
        return _st(UNKNOWN, reason="讀不到 main 線的 tag")
    tags = [t for t, _ in git.tags_containing(change["tip"]) if (t in main_line) != is_hotfix(pr)]
    tags = sorted(tags, key=lambda t: _vkey(t))
    if not tags:
        return _st(PENDING, reason="還沒有含這個 commit 的 release tag")
    return _st(DONE, detail=tags[0] + ("（hotfix 線）" if is_hotfix(pr) else "（main 線）"))


def _vkey(tag):
    m = re.match(r"^v([0-9]+)\.([0-9]+)\.([0-9]+)$", tag)
    return tuple(int(x) for x in m.groups()) if m else (9999, 0, 0)


def env_stage(change, env, git, name):
    """name ∈ ENV_STAGES：該環境跑的版本的 commit 是否含這段變更。讀不到版本 → unknown＋原因（不是 pending）。"""
    target = env.get(name) or {}
    if not target.get("sha"):
        return _st(UNKNOWN, reason=target.get("error") or f"讀不到 {name} 版本")
    st = _contains_stage(git, change, target["sha"], f"{name} {target.get('version')}")
    st["detail"] = f"{name} 跑 {target.get('version')}" + (f"；{st['detail']}" if st["detail"] else "")
    return st


def prod_stage(change, env, git):
    return env_stage(change, env, git, "prod")


# ── 整張單 ──────────────────────────────────────────────
def ticket_stages(prs):
    """prs：[{..., "stages": {...}}]。回 {stage: {state, done, total, reason}}。"""
    live = [p for p in prs if pr_state(p) != "closed"]
    mainline = [p for p in live if not is_hotfix(p)]
    out = {}
    for stage in STAGES:
        pool = mainline if stage in ("develop", "dev", "main") and mainline else live
        rows = [(p, (p.get("stages") or {}).get(stage) or {}) for p in pool]
        rows = [(p, st) for p, st in rows if st.get("state") != NA]
        if stage in ENV_STAGES:
            hot_done = any(is_hotfix(p) and st.get("state") == DONE for p, st in rows)
            rows = [(p, {**st, "state": DONE, "detail": f"由同單的 hotfix PR 帶上 {stage}"}
                     if hot_done and not is_hotfix(p) and st.get("state") != DONE else st) for p, st in rows]
        out[stage] = _aggregate(rows)
    return out


def _aggregate(rows):
    if not rows:
        return {"state": NA, "done": 0, "total": 0, "reason": "沒有要算這個階段的 PR"}
    done = [p for p, st in rows if st.get("state") == DONE]
    unknown = [(p, st) for p, st in rows if st.get("state") == UNKNOWN]
    total = len(rows)
    if len(done) == total:
        state = DONE
    elif done:
        state = PARTIAL
    elif unknown:
        state = UNKNOWN
    else:
        state = PENDING
    reason = "；".join(f"#{p['number']}：{st.get('reason')}" for p, st in unknown if st.get("reason"))[:300]
    return {"state": state, "done": len(done), "total": total, "reason": reason}


# ── 階段變化 → 事件 ─────────────────────────────────────
STAGE_TEXT = {"develop": "進 develop", "main": "合進 main", "release": "進 {detail}"}


def diff_events(ticket, old, new, prod_version="", versions=None):
    """old／new：{"prs": {number: {"state", "base", "created_at", "stages": {stage: {state, at, detail}}, "ci": verdict}}}。
    old 為 None＝第一次看到這張單：只建基準線，不出事件。versions：{test/stg/prod: 版本}（prod_version 是舊介面）。
    回 [(key 尾段, head, text)]。"""
    if old is None:
        return []
    versions = {**(versions or {}), **({"prod": prod_version} if prod_version else {})}
    evs, dev_batch, env_batch = [], {}, {name: [] for name in ENV_STAGES}
    for num, pr in sorted(new["prs"].items(), key=lambda kv: int(kv[0])):
        before = old["prs"].get(num)
        if before is None:
            if pr.get("created_at", "") >= old.get("baseline_iso", ""):
                evs.append((f"pr{num}:opened", f"PR 開了 #{num}", pr.get("title", "")))
            continue
        evs += _pr_events(num, before, pr, dev_batch, env_batch)
    for run, nums in sorted(dev_batch.items()):
        evs.append((f"dev:{run}", "dev 部署完成", "含 " + "、".join(f"#{n}" for n in nums)))
    for name in ENV_STAGES:
        if env_batch[name]:
            ver = _key_safe(versions.get(name))
            evs.append((f"{name}:{ver or 'new'}", f"{ver or '新版本'} 上 {name}", "含 " + "、".join(f"#{n}" for n in env_batch[name])))
    return evs


def _key_safe(version):
    """事件鍵只能用 tracking_actions.KEY_RE 認得的字元：`CI run 123（abc1234）` 取成 `run123-abc1234`，其餘不合就空。"""
    v = str(version or "")
    m = re.match(r"^CI run ([0-9]{1,20})（([0-9a-f]{7})）$", v)
    return f"run{m.group(1)}-{m.group(2)}" if m else (v if re.match(r"^[0-9A-Za-z._-]{1,60}$", v) else "")


def _pr_events(num, before, pr, dev_batch, env_batch):
    evs = []
    if before.get("state") == "open" and pr.get("state") == "merged":
        evs.append((f"pr{num}:merged", f"#{num} 合進 {pr.get('base')}", ""))
    old_st, new_st = before.get("stages") or {}, pr.get("stages") or {}
    for stage in STAGES:
        if stage_state(new_st.get(stage)) != DONE or stage_state(old_st.get(stage)) == DONE:
            continue
        if stage not in old_st:
            continue                                   # 後來才加的階段（test／stg）：上一輪沒有＝基準線，不當成變化
        if stage in ("main", "develop") and pr.get("base") == stage and before.get("state") == "open":
            continue                                   # 已經出過「合進 <base>」
        if stage == "dev":
            # 鍵只能用 tracking_actions.KEY_RE 認得的字元（標已讀要送回來）：只取 run 編號
            run = re.search(r"run ([0-9]{1,20})", str(new_st[stage].get("detail", "")))
            dev_batch.setdefault(f"run{run.group(1)}" if run else "run", []).append(num)
        elif stage in ENV_STAGES:
            env_batch[stage].append(num)
        else:
            text = STAGE_TEXT[stage].format(detail=new_st[stage].get("detail", ""))
            evs.append((f"pr{num}:{stage}", f"#{num} {text}", ""))
    was, now = before.get("ci"), pr.get("ci")
    if was in ("failure", "success") and now in ("failure", "success") and was != now:
        head = "CI 由失敗轉通過" if now == "success" else "CI 由通過轉失敗"
        evs.append((f"pr{num}:ci:{pr.get('ci_sha', '')[:12]}:{now}", f"#{num} {head}", ""))
    return evs


def decisive_ci(previous, verdict):
    """CI 事件只看「結論」：pending／none 不改記住的結論（避免 失敗→跑中→失敗 被當成變化）。"""
    return verdict if verdict in ("failure", "success") else previous
