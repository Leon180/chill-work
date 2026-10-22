"""cd.yml（workflow_dispatch）各環境最近一次部署的是哪一版。**全部只讀**（沿用 GitHubGh 的 `assert_read_only`）。

cd.yml 是手動觸發：run 的 head_sha／head_branch 是「從哪個分支按的」，**不是**部署的版本
（🟢 2026-09-15 實測 prod 從 main 觸發、部署 2.46.4）。部署的版本只在兩個地方：

1. **環境**：deploy job 的名稱最後一段 `Deploy to <env> K8s`（例 `deploy_by_tag / 部署K8s / Deploy to test K8s`）。
2. **版本**：`validate_inputs` job 的 log 會把 step 的 env 印出來——`IMAGE_TAG_INPUT: 3.0.0`、`RUN_ID_INPUT: `。
   🟢 2026-09-22 實測 run 35685149612：validate_inputs log 第 61–62 行就是這兩行，log 約 4 KB。
   run API 與 jobs API 都沒有 inputs，這是唯一讀得到 image_tag 的地方（不用下載 artifact、不用 kubectl 打別的 cluster）。

`image_tag` 與 `ci_workflow_run_id` 恰好一個有值（cd.yml 自己也這樣驗）；兩個都空或都有 → 讀不出，不猜。
`ci_workflow_run_id` 的部署：版本＝那個 CI run 的 head_sha（ci.yml 由 push 觸發，image 從那個 commit 建）。

每個 run 查過（完成）就快取：jobs 1 次＋log 1 次（＋CI run 1 次）。各環境「最近一次成功」另外記在 `latest`，
run 掉出列表視窗也不會忘記——test／stg 可能幾週才部署一次。
"""
import re

import tracking_sources as src

WORKFLOW = "cd.yml"
RUNS_PER_PAGE = 50
NEW_RUNS_PER_ROUND = 10            # 每個 run 要 2–3 次呼叫；第一次建快取分幾輪補完
ENVS = ("dev", "test", "stg", "prod")
DEPLOY_JOB_RE = re.compile(r"^Deploy to ([a-z]{2,10}) K8s$")
INPUT_RE = re.compile(r"^\S+\s+(IMAGE_TAG_INPUT|RUN_ID_INPUT):[ \t]*(\S*)[ \t]*$", re.M)
VERSION_RE = re.compile(r"^v?([0-9]+\.[0-9]+\.[0-9]+)$")


def deploy_job(jobs):
    """jobs（API 原樣）→ (env, {"at", "ok"}) 或 (None, None)。名稱最後一段必須剛好是 `Deploy to <env> K8s`、env 在 ENVS。
    同一個 run 出現兩個不同環境 → 讀不出（None）。"""
    hits = []
    for j in src._list(jobs):
        j = src._dict(j)
        m = DEPLOY_JOB_RE.match(str(j.get("name") or "").split(" / ")[-1].strip())
        if m and m.group(1) in ENVS:
            hits.append((m.group(1), {"at": src._s(j.get("completed_at"), 30), "ok": j.get("conclusion") == "success",
                                      "done": j.get("status") == "completed"}))
    if len({e for e, _ in hits}) != 1:
        return None, None
    return hits[0]


def job_id(jobs, name):
    for j in src._list(jobs):
        j = src._dict(j)
        if str(j.get("name") or "") == name:
            return src._int(j.get("id"))
    return 0


def parse_inputs(text):
    """validate_inputs 的 log → {"image_tag": "3.0.0"} 或 {"ci_run": "123"} 或 {"why": 讀不出的原因}。"""
    found = {}
    for key, value in INPUT_RE.findall(str(text or "")):
        found.setdefault(key, value)
    if "IMAGE_TAG_INPUT" not in found or "RUN_ID_INPUT" not in found:
        return {"why": "validate_inputs 的 log 裡沒有 IMAGE_TAG_INPUT／RUN_ID_INPUT（log 過期或格式變了）"}
    tag, run = found["IMAGE_TAG_INPUT"], found["RUN_ID_INPUT"]
    if bool(tag) == bool(run):
        return {"why": "image_tag 與 ci_workflow_run_id 不是恰好一個有值"}
    if tag:
        m = VERSION_RE.match(tag)
        return {"image_tag": m.group(1)} if m else {"why": f"image_tag 不是版本號：{tag[:40]}"}
    return {"ci_run": run} if re.match(r"^[0-9]{1,20}$", run) else {"why": "ci_workflow_run_id 不是數字"}


def inspect_run(gh, slug, rid):
    """一個完成的 cd.yml run → {"env", "at", "ok", "image_tag"|"ci_run"|"sha"|"why"}。"""
    st, jobs, _, _ = gh.get(f"repos/{slug}/actions/runs/{int(rid)}/jobs?per_page=100")
    jobs = src._dict(jobs).get("jobs")
    env, job = deploy_job(jobs)
    if not env:
        return {"env": "", "why": "沒有（或不只一個環境的）Deploy to <env> K8s job"}
    out = {"env": env, "at": job["at"], "ok": job["ok"]}
    vid = job_id(jobs, "validate_inputs")
    if not vid:
        return {**out, "why": "沒有 validate_inputs job"}
    try:
        _, text = gh.get_text(f"repos/{slug}/actions/jobs/{vid}/logs")
    except src.SourceError as exc:
        if exc.kind == src.TRANSIENT:
            raise                                    # 暫時性的不快取，下一輪再查
        return {**out, "why": f"讀不到 validate_inputs 的 log（{str(exc)[:120]}）"}   # 例：log 過了保留期
    out.update(parse_inputs(text))
    if out.get("ci_run"):
        st, run, _, _ = gh.get(f"repos/{slug}/actions/runs/{int(out['ci_run'])}")
        sha = src._s(src._dict(run).get("head_sha"), 40) if st == 200 else ""
        out.update({"sha": sha} if re.match(r"^[0-9a-f]{40}$", sha) else {"why": f"讀不到 CI run {out['ci_run']} 的 head_sha"})
    return out


def update(gh, slug, state):
    """state：{"etag", "runs": {rid: {"created_at", "done", "info"?}}, "latest": {env: info+run}, "failed_after": {env: info+run}}。
    回新 state（不改傳入的）。"""
    state = dict(state or {})
    runs = dict(state.get("runs") or {})
    status, data, tag, _ = gh.get(f"repos/{slug}/actions/workflows/{WORKFLOW}/runs?per_page={RUNS_PER_PAGE}",
                                  state.get("etag") if runs else None)
    if status == 200:
        state["etag"] = tag
        for r in src._list(src._dict(data).get("workflow_runs")):
            r = src._dict(r)
            rid = str(src._int(r.get("id")))
            runs[rid] = {**(runs.get(rid) or {}), "created_at": src._s(r.get("created_at"), 30),
                         "done": r.get("status") == "completed"}
    latest, failed = dict(state.get("latest") or {}), dict(state.get("failed_after") or {})
    looked = 0
    for rid, r in sorted(runs.items(), key=lambda kv: kv[1].get("created_at", ""), reverse=True):
        if "info" in r or not r.get("done") or looked >= NEW_RUNS_PER_ROUND:
            continue
        looked += 1
        info = inspect_run(gh, slug, rid)
        runs[rid] = {**r, "info": info}
        latest, failed = _remember(latest, failed, {**info, "run": rid})
    keep = sorted(runs.items(), key=lambda kv: kv[1].get("created_at", ""), reverse=True)[:RUNS_PER_PAGE * 2]
    pending = sum(1 for _, r in keep if r.get("done") and "info" not in r)
    return {**state, "runs": dict(keep), "latest": latest, "failed_after": failed, "uninspected": pending}


def _remember(latest, failed, info):
    env = info.get("env")
    if not env or not info.get("at"):
        return latest, failed
    if info.get("ok"):
        if info["at"] > (latest.get(env) or {}).get("at", ""):
            latest = {**latest, env: info}
            if (failed.get(env) or {}).get("at", "") < info["at"]:
                failed = {k: v for k, v in failed.items() if k != env}
    elif info["at"] > max((latest.get(env) or {}).get("at", ""), (failed.get(env) or {}).get("at", "")):
        failed = {**failed, env: info}
    return latest, failed


def unresolved_failures(state, slug, later_ok=None):
    """{env: {run, at, url}}：最近一次部署失敗、而且之後還沒有成功部署的環境。

    `_remember` 已經保證 failed_after[env] 只留「比最近一次成功還新」的失敗；這裡只是把它攤給畫面
    （2026-10-14：Pipelines #235 的 dev 部署 403 失敗，面板完全沒呈現）。

    later_ok＝{env: 別的來源最近一次成功的時間}。2026-10-15：dev 在 cd.yml 失敗（15:32）之後由 ci.yml（develop）
    成功部署（23:40），但這裡只看 cd.yml，「部署 dev 失敗」一直掛在未結案清單上。任一來源有更晚的成功就算解除。"""
    out = {}
    for env, fail in ((state or {}).get("failed_after") or {}).items():
        ok_at = max(((state.get("latest") or {}).get(env) or {}).get("at", ""), str((later_ok or {}).get(env) or ""))
        if fail.get("at", "") > ok_at and fail.get("run"):
            out[env] = {"run": fail["run"], "at": fail["at"], "url": f"https://github.com/{slug}/actions/runs/{fail['run']}"}
    return out


def env_target(state, env, tag_sha):
    """state（update 的結果）＋ tag_sha(tag)→sha 的函式 → 給 progress_stages.env_stage 的
    {"sha", "version", "from", "at"} 或 {"error"}。"""
    state = state or {}
    info = (state.get("latest") or {}).get(env)
    if not info:
        more = f"（還有 {state['uninspected']} 個 run 沒查完）" if state.get("uninspected") else ""
        return {"error": f"視窗內沒有讀得出版本的成功 Deploy to {env} K8s{more}"}
    base = f"run {info['run']}（{info['at']}）"
    fail = (state.get("failed_after") or {}).get(env)
    warn = f"；之後 run {fail['run']} 部署失敗" if fail and fail.get("at", "") > info["at"] else ""
    if info.get("why"):
        return {"error": f"最近一次成功的 {env} 部署 {base} 讀不出版本：{info['why']}"}
    if info.get("image_tag"):
        sha = tag_sha(f"v{info['image_tag']}")
        if not sha:
            return {"error": f"{env} 跑 {info['image_tag']}，但 mirror 裡找不到 tag v{info['image_tag']}", "version": info["image_tag"]}
        return {"sha": sha, "version": info["image_tag"], "from": f"cd.yml image_tag，{base}{warn}", "at": info["at"]}
    return {"sha": info["sha"], "version": f"CI run {info['ci_run']}（{info['sha'][:7]}）",
            "from": f"cd.yml ci_workflow_run_id，{base}{warn}", "at": info["at"]}
