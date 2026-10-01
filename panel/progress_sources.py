"""任務進度的來源層：ClickUp（REST）、GitHub（`gh api`）、prod 版本（`kubectl get`）。**全部只讀**。

- ClickUp：沿用 tracking_sources.ClickUpREST（只打 GET；這裡再加一道 `assert_clickup_get`）。
- GitHub：沿用 tracking_sources.GitHubGh（`assert_read_only`：只准 `gh api -i [-H 條件標頭] <路徑>`）。
- kubectl：只准 `kubectl get pods -n <ns> -o json`（`assert_kubectl_read_only`）。
  prod 權限邊界（memory kubectl_prod_permission_boundary）本來就只有 get／list／watch，這道是保險。

外部資料一律逐欄轉型、截斷。
"""
import json
import re
import subprocess
import urllib.parse

import tracking_sources as src
import tracking_tree

PULLS_PAGE_CAP_FIRST = 10          # 第一次建索引最多翻 10 頁（1,000 支 PR，約 3 個月）
PULLS_PAGE_CAP = 5                 # 之後每輪最多翻到水位
RUNS_PER_PAGE = 20
JOBS_NEW_PER_ROUND = 12            # 每輪最多查幾個新 run 的 jobs（完成的 run 的 jobs 不會變，查過就快取）
CLICKUP_PAGES_CAP = 5
CLOSED_TYPES = ("closed", "done")
DEPLOY_NAME = "Deploy to {env} K8s"
VERSION_RE = re.compile(r"^v?([0-9]+\.[0-9]+\.[0-9]+)$")


class ProgressError(src.SourceError):
    pass


# ── ClickUp ─────────────────────────────────────────────
def assert_clickup_get(path):
    """ClickUpREST 只會發 GET；這裡擋掉「路徑裡夾控制字元或換行」這類走私。"""
    if not path.startswith("/") or any(c in path for c in "\r\n \t"):
        raise ProgressError(f"不合法的 ClickUp 路徑：{path[:80]!r}")


def slim_task(t):
    t = src._dict(t)
    status = src._dict(t.get("status"))
    tid = src._s(t.get("id"), 20)
    return {"id": tid, "name": src._s(t.get("name"), 200), "status": src._s(status.get("status"), 60),
            "status_type": src._s(status.get("type"), 20), "url": f"https://app.clickup.com/t/{tid}",
            "assignees": sorted(src._s(src._dict(a).get("username"), 60) for a in src._list(t.get("assignees"))),
            "updated_ms": src._int(t.get("date_updated"))}


def fetch_assigned(cu, team, user, since_ms):
    """指派給 user、未關閉、date_updated > since 的單，翻頁翻完（上限 CLICKUP_PAGES_CAP 頁）。
    回 (tasks, truncated)。**`include_closed=false` 實測仍會回 status type `done` 的單**，在這裡濾掉。"""
    tasks, truncated = [], False
    for page in range(CLICKUP_PAGES_CAP):
        q = urllib.parse.urlencode([("assignees[]", str(user)), ("include_closed", "false"), ("subtasks", "true"),
                                    ("date_updated_gt", str(int(since_ms))), ("order_by", "updated"), ("page", str(page))])
        path = f"/team/{int(team)}/task?{q}"
        assert_clickup_get(path)
        data = src._dict(cu.get(path))
        tasks += [slim_task(t) for t in src._list(data.get("tasks"))]
        if data.get("last_page") is not False:
            break
    else:
        truncated = True
    return [t for t in tasks if t["id"] and t["status_type"] not in CLOSED_TYPES], truncated


def fetch_task(cu, tid):
    path = f"/task/{tid}"
    assert_clickup_get(path)
    return slim_task(cu.get(path))


# ── GitHub：PR 索引 ──────────────────────────────────────
def slim_pr(p):
    p = src._dict(p)
    base, head = src._dict(p.get("base")), src._dict(p.get("head"))
    return {"number": src._int(p.get("number")), "title": src._s(p.get("title"), 300),
            "state": "open" if p.get("state") == "open" else "closed", "merged": bool(p.get("merged_at")),
            "merged_at": src._s(p.get("merged_at"), 30), "draft": bool(p.get("draft")),
            "base": src._s(base.get("ref"), 200), "head": src._s(head.get("ref"), 200),
            "head_sha": src._s(head.get("sha"), 40), "merge_commit_sha": src._s(p.get("merge_commit_sha"), 40) if p.get("merged_at") else "",
            "created_at": src._s(p.get("created_at"), 30), "updated_at": src._s(p.get("updated_at"), 30),
            "labels": sorted(src._s(src._dict(x).get("name"), 60) for x in src._list(p.get("labels")))[:20]}


def update_pull_index(gh, slug, index):
    """index：{"prs": {number: slim}, "watermark": iso, "etag": 第一頁 ETag}。回 (新 index, 翻了幾頁)。
    依 updated 遞減翻頁，翻到「整頁都比水位舊」就停；第一頁 304＝什麼都沒變。"""
    prs = dict(index.get("prs") or {})
    mark, first = index.get("watermark") or "", not index.get("prs")
    cap = PULLS_PAGE_CAP_FIRST if first else PULLS_PAGE_CAP
    newest, etag, pages = mark, index.get("etag"), 0
    for page in range(1, cap + 1):
        path = f"repos/{slug}/pulls?state=all&sort=updated&direction=desc&per_page=100&page={page}"
        status, data, tag, _ = gh.get(path, etag if page == 1 and prs else None)
        pages += 1
        if status == 304:
            break
        if page == 1:
            etag = tag
        rows = [slim_pr(p) for p in src._list(data)]
        for r in rows:
            if r["number"] > 0:
                prs[str(r["number"])] = r
                newest = max(newest, r["updated_at"])
        if len(rows) < 100 or (mark and all(r["updated_at"] < mark for r in rows)):
            break
    return {"prs": prs, "watermark": newest, "etag": etag}, pages


def fetch_pr(gh, slug, number):
    status, data, _, _ = gh.get(f"repos/{slug}/pulls/{int(number)}")
    return slim_pr(data) if status == 200 else None


def fetch_ci(gh, slug, sha, cached):
    """cached：{"verdict", "failed", "etag"}。完成的結論（success／failure）不再打；其餘帶 ETag。"""
    cached = cached or {}
    if cached.get("verdict") in ("success", "failure") and cached.get("final"):
        return cached, False
    path = f"repos/{slug}/commits/{sha}/check-runs?per_page=100"
    status, data, tag, _ = gh.get(path, cached.get("etag"))
    if status == 304:
        return cached, True
    verdict, failed = tracking_tree.ci_verdict(src._dict(data).get("check_runs"))
    runs = src._list(src._dict(data).get("check_runs"))
    final = verdict in ("success", "failure") and all(src._dict(r).get("status") == "completed" for r in runs)
    return {"verdict": verdict, "failed": failed[:10], "etag": tag, "final": final}, True


# ── GitHub：部署（依 job 名稱，不依 run 標題）──────────────────
def job_matches(name, env):
    """`deploy / 部署K8s / Deploy to dev K8s` 這種巢狀名稱：最後一段必須剛好是 `Deploy to <env> K8s`。"""
    want = DEPLOY_NAME.format(env=env)
    return str(name or "").split(" / ")[-1].strip() == want


def update_deploys(gh, slug, workflow, env, state, branch=None):
    """回新 state：{"etag", "runs": {run_id: {"sha", "branch", "done", "job": {"at", "ok"} 或 None}}}。
    完成的 run 的 jobs 查過就不再查；每輪最多查 JOBS_NEW_PER_ROUND 個。"""
    state = dict(state or {})
    runs = dict(state.get("runs") or {})
    q = f"per_page={RUNS_PER_PAGE}" + (f"&branch={branch}&event=push" if branch else "")
    status, data, tag, _ = gh.get(f"repos/{slug}/actions/workflows/{workflow}/runs?{q}", state.get("etag") if runs else None)
    if status == 200:
        state["etag"] = tag
        for r in src._list(src._dict(data).get("workflow_runs")):
            r = src._dict(r)
            rid = str(src._int(r.get("id")))
            prev = runs.get(rid) or {}
            runs[rid] = {**prev, "sha": src._s(r.get("head_sha"), 40), "branch": src._s(r.get("head_branch"), 100),
                         "done": r.get("status") == "completed", "created_at": src._s(r.get("created_at"), 30)}
    looked = 0
    for rid, r in sorted(runs.items(), key=lambda kv: kv[1].get("created_at", ""), reverse=True):
        if "job" in r or looked >= JOBS_NEW_PER_ROUND:
            continue
        looked += 1
        st, jobs, _, _ = gh.get(f"repos/{slug}/actions/runs/{rid}/jobs?per_page=100")
        hit = [src._dict(j) for j in src._list(src._dict(jobs).get("jobs")) if job_matches(src._dict(j).get("name"), env)]
        job = ({"at": src._s(hit[0].get("completed_at"), 30), "ok": hit[0].get("conclusion") == "success",
                "done": hit[0].get("status") == "completed"} if hit else None)
        if r.get("done") or (job and job["done"]):
            runs[rid] = {**r, "job": job}             # 完成才快取；跑到一半的下一輪再看
    keep = sorted(runs.items(), key=lambda kv: kv[1].get("created_at", ""), reverse=True)[:RUNS_PER_PAGE * 2]
    return {**state, "runs": dict(keep)}


def successful_deploys(state):
    """成功的部署 job，依完成時間遞增：[{run, sha, branch, at}]。"""
    rows = [{"run": rid, "sha": r["sha"], "branch": r.get("branch", ""), "at": r["job"]["at"]}
            for rid, r in (state.get("runs") or {}).items() if r.get("job") and r["job"].get("ok")]
    return sorted(rows, key=lambda d: d["at"])


# ── prod 版本 ──────────────────────────────────────────
def assert_kubectl_read_only(cmd):
    if len(cmd) != 7 or cmd[:3] != ["kubectl", "get", "pods"] or cmd[3] != "-n" or cmd[5:] != ["-o", "json"] \
            or not re.match(r"^[a-z0-9-]{1,63}$", cmd[4]):
        raise ProgressError(f"kubectl 只准 `get pods -n <ns> -o json`：{' '.join(cmd[:4])}")


def prod_version_from_pods(data, prefix):
    """pods JSON → (版本, 說明)。所有 `<prefix>*` pod 的 image tag 必須一致，否則回 ("", 原因)。"""
    tags = set()
    for item in src._list(src._dict(data).get("items")):
        item = src._dict(item)
        name = src._s(src._dict(item.get("metadata")).get("name"), 120)
        if not name.startswith(prefix):
            continue
        for c in src._list(src._dict(item.get("spec")).get("containers")):
            image = src._s(src._dict(c).get("image"), 300)
            m = re.search(r":([^:/@]+)$", image)
            if m and VERSION_RE.match(m.group(1)):
                tags.add(VERSION_RE.match(m.group(1)).group(1))
    if not tags:
        return "", f"kubectl 讀得到，但沒有 {prefix}* 的 pod 帶版本號 image"
    if len(tags) > 1:
        return "", "prod 的 pod 版本不一致（" + "、".join(sorted(tags)) + "），可能部署中"
    return tags.pop(), f"kubectl：{prefix}* 的 image tag"


def read_prod_version(runner, namespace, prefix, timeout=30):
    cmd = ["kubectl", "get", "pods", "-n", namespace, "-o", "json"]
    assert_kubectl_read_only(cmd)
    try:
        proc = (runner or subprocess.run)(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return "", f"kubectl 執行失敗：{type(exc).__name__}"
    if proc.returncode != 0:
        last = ((proc.stderr or "").strip().splitlines() or ["（無訊息）"])[-1][:200]
        return "", f"kubectl rc={proc.returncode}：{last}"
    try:
        data = json.loads(proc.stdout or "")
    except ValueError:
        return "", "kubectl 回了不是 JSON 的東西"
    return prod_version_from_pods(data, prefix)


def prod_from_deploys(state):
    """kubectl 讀不到時的退路：最近一次成功的 `Deploy to prod K8s`。
    🟢 2026-09-15 實測：cd.yml 是 workflow_dispatch，從 main 觸發、帶 image_tag 參數時 run 的 head_sha 是 main 的 commit，
    **不是**部署的版本——所以只有 run 從 `v*` tag 觸發時才採用，否則回 ("", 原因)。"""
    rows = successful_deploys(state)
    if not rows:
        return "", "視窗內沒有成功的 Deploy to prod K8s"
    last = rows[-1]
    m = VERSION_RE.match(last["branch"])
    if not m:
        return "", f"最近一次 prod 部署（run {last['run']}）從 {last['branch'] or '?'} 觸發，API 看不出部署的是哪一版"
    return m.group(1), f"最近一次成功的 Deploy to prod K8s（run {last['run']}，{last['at']}）"
