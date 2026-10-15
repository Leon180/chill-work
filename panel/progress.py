#!/usr/bin/env python3
"""任務進度（以 ClickUp 單為中心）：這張單發 PR 了沒、合到哪些環境了。第一階段只做 example-repo。

Leon 2026-09-15：「就工程師角度，我會關心的是這個任務進行到哪裡？是不是發 PR 了？目前合到哪些環境了？」

- 跟任務動態（tracking.py）**同一個開關、同一把單一寫者鎖**：追蹤關閉或這個面板唯讀時，零對外呼叫。
- 產出只有 `<追蹤目錄>/progress.json`、`progress-git-cache.json`、面板的 mirror，與 `GET /api/tasks/progress`。
- 階段變化轉成事件，進任務動態既有的事件庫（同一套已讀、去重、保留策略）；第一次看到一張單只建基準線。

分工：來源 progress_sources.py／git progress_git.py／判定與事件 progress_stages.py。取捨與呼叫量見 TRACKING.md「任務進度」。
"""
import json
import os
import re
import subprocess
import threading
import time

import progress_deploys as pdeploy
import progress_flow as pflow
import progress_git as pgit
import progress_sources as ps
import progress_stages as stages
import tracking_sources as src

ROUND_EVERY_S = 300              # 一輪：git fetch（mirror）、kubectl、GitHub 索引與部署
CLICKUP_EVERY_S = 600            # ClickUp 清單一頁 ~2.4 MB，10 分鐘一次
SINGLE_TTL_S = 1800              # 綁定／釘選反查到、但不在清單裡的單，單張 GET 的快取
SINGLE_CAP = 20
TICKET_CAP = 60
WINDOW_DAYS = 45
CI_CAP = 30                      # 每輪最多查幾個 sha 的 check-runs
FLOW_BUDGET_S = 90               # 變更流向每輪最多算這麼久；沒算到的標「下一輪接著算」（包含判定有快取，會越來越快）
PULLS_SCHEMA = 2                 # PR 索引的欄位版本：2＝多了 labels（舊索引丟掉重建一次，第一次 10 頁）
# 沒有範例值當預設：2026-10-14 前這裡是 scrub 過的範例 org／id，live 的 tracking config 沒覆寫，
# 試跑面板就拿範例 slug 去打 GitHub、產出指錯 repo 的 PR 連結。現在必填欄位沒設＝這一輪不跑，面板上說缺哪個。
DEFAULTS = {"slug": "", "clickup_team": "", "clickup_user": "", "namespace": "backend", "pod_prefix": ""}
REQUIRED = ("slug", "clickup_team", "clickup_user")   # pod_prefix 沒設只少 prod 版本那一格（kubectl 來源標錯誤）
_PATH_RE = re.compile(r"(?:/Users|/home|/private|/var|/tmp|/opt)/[^\s:：，,）)]*")


def scrub(text, extra=()):
    """回應不含本機路徑：mirror 與任何絕對路徑都換掉。"""
    out = str(text or "")
    for p in extra:
        if p:
            out = out.replace(p, "<mirror>")
    return _PATH_RE.sub("<本機路徑>", out)[:400]


def _iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts)) if ts else ""


def origin_url(repo_root):
    """主 repo 的 origin 網址（`remote get-url`，唯讀）。mirror 用它 fetch——SSH 別名照原樣沿用。"""
    if not repo_root:
        return ""
    try:
        return subprocess.run(["git", "-C", repo_root, "remote", "get-url", "origin"],
                              capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def settings(config):
    raw = config.get("progress") if isinstance(config.get("progress"), dict) else {}
    out = dict(DEFAULTS)
    for k, pattern in (("slug", r"^[A-Za-z0-9_.-]{1,64}/[A-Za-z0-9_.-]{1,100}$"), ("clickup_team", r"^[0-9]{1,15}$"),
                       ("clickup_user", r"^[0-9]{1,15}$"), ("namespace", r"^[a-z0-9-]{1,63}$"),
                       ("pod_prefix", r"^[a-z0-9-]{1,63}$")):
        if isinstance(raw.get(k), str) and re.match(pattern, raw[k]):
            out[k] = raw[k]
    for k, default, lo, hi in (("flow_days", pflow.DEFAULT_DAYS, 1, 90), ("flow_lag_hours", pflow.DEFAULT_LAG_HOURS, 1, 720)):
        v = raw.get(k)
        out[k] = v if isinstance(v, int) and not isinstance(v, bool) and lo <= v <= hi else default
    return out


def missing(cfg):
    """settings() 結果裡還沒設的必填欄位（空清單＝可以跑）。"""
    return [k for k in REQUIRED if not cfg.get(k)]


class Progress:
    def __init__(self, tracker, repo_root="", git=None, kubectl=None, clock=None):
        self.t = tracker
        self.now = clock or tracker.now
        self.cfg = settings(tracker.config)
        name = self.cfg["slug"].split("/")[1] if self.cfg["slug"] else "unconfigured"
        self.git = git or pgit.GitMirror(os.path.join(pgit.default_mirror_dir(), f"{name}.git"), repo_root,
                                         origin_url(repo_root), clock=self.now)
        self.kubectl = kubectl
        self._round = threading.Lock()
        self.path = os.path.join(tracker.dir, "progress.json")
        self.cache_path = os.path.join(tracker.dir, "progress-git-cache.json")
        self.state = self._load(self.path)
        self.git.cache = self._load(self.cache_path).get("contains") or {}
        self.git.fetched_at = float(self.state.get("fetched_at") or 0)
        self.next_at = 0.0
        tracker.progress = self          # 動態 ↔ 任務關聯要用這裡的單名與 PR 分支（tracking.Tracker._task_context）

    @staticmethod
    def _load(path):
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self):
        from tracking import _write_json
        _write_json(self.path, {**self.state, "fetched_at": self.git.fetched_at})
        _write_json(self.cache_path, {"contains": self.git.cache})

    # ── 一輪 ────────────────────────────────────────────
    def run_round(self):
        if not self.t.config.get("enabled") or not self.t.lock.claim():
            return 0
        gap = missing(self.cfg)
        if gap:
            fields = "、".join(f"progress.{k}" for k in gap)
            self.state = {**self.state, "last_round": {"at": self.now(), "error": f"追蹤設定（config.json）沒設 {fields}——不跑"}}
            self.next_at = self.now() + ROUND_EVERY_S
            return 0
        if not self._round.acquire(blocking=False):
            return 0
        started, sources = self.now(), {}
        try:
            gh = self.t.c["github"]()
            env = self._env(sources, gh)
            index = self._pulls(sources, gh)
            tickets, more, notes = self._select(sources, index)
            rows, fresh = self._compute(tickets, index, env, gh, sources)
            self._flow(index, env, sources)
            self.state = {**self.state, "rows": rows, "more": more, "notes": notes, "sources": sources,
                          "env_view": self._env_view(env), "last_round": {"at": self.now(), "s": round(self.now() - started, 1)}}
            self._save()
            if self.t._link_tasks():
                with self.t._lock:
                    self.t._save_events()
            return fresh
        except OSError as exc:
            self.state = {**self.state, "last_round": {"at": self.now(), "error": f"寫不進追蹤目錄：{type(exc).__name__}"}}
            return 0
        finally:
            self.next_at = self.now() + ROUND_EVERY_S
            self._round.release()

    def _source(self, sources, name, fn):
        """跑一個來源；失敗記原文（去掉本機路徑）不擋其他來源。回 fn 的結果或 None。"""
        prev = sources.get(name) or (self.state.get("sources") or {}).get(name) or {}
        if prev.get("error") and name in sources:
            return None                               # 同一輪同一來源已經失敗過：不再疊呼叫
        try:
            result = fn()
        except (pgit.GitError, src.SourceError) as exc:
            sources[name] = {**prev, "error": scrub(exc, (self.git.dir,)), "error_at": _iso(self.now())}
            return None
        sources[name] = {**prev, "error": "", "last_ok_at": _iso(self.now())}
        return result

    def _env(self, sources, gh):
        env = {}
        fetched = self._source(sources, "git", lambda: (self.git.ensure(), self.git.fetch_if_due()))
        if fetched is not None:
            sources["git"]["fetched"] = bool(fetched[1])
            for stage in ("develop", "main"):
                env[stage] = self._source(sources, "git", lambda s=stage: self.git.tip(f"refs/heads/{s}")) or ""
            tip = env.get("main")
            cached = self.state.get("main_line") or {}
            if tip and cached.get("tip") != tip:
                tags = self._source(sources, "git", lambda: sorted(self.git.tags_merged_into("refs/heads/main")))
                cached = {"tip": tip, "tags": tags} if tags is not None else cached
                self.state = {**self.state, "main_line": cached}
            env["main_line_tags"] = set(cached.get("tags") or []) if cached.get("tip") == tip else None
        dev = self._source(sources, "github_deploys", lambda: ps.update_deploys(
            gh, self.cfg["slug"], "ci.yml", "dev", self.state.get("dev_deploys"), branch="develop"))
        if dev is not None:
            self.state = {**self.state, "dev_deploys": dev}
            env["dev_deploys"] = [d for d in ps.successful_deploys(dev) if self.git.has(d["sha"])]
        else:
            env["dev_error"] = (sources.get("github_deploys") or {}).get("error")
        cd = self._source(sources, "github_cd", lambda: pdeploy.update(gh, self.cfg["slug"], self.state.get("cd_deploys")))
        if cd is not None:
            self.state = {**self.state, "cd_deploys": cd}
        cd_error = (sources.get("github_cd") or {}).get("error")
        tag_sha = self.git.tag_sha if fetched is not None else (lambda _t: "")
        for name in ("test", "stg"):
            env[name] = pdeploy.env_target(self.state.get("cd_deploys"), name, tag_sha) if not cd_error or \
                self.state.get("cd_deploys") else {"error": f"讀不到 cd.yml 部署紀錄：{cd_error}"}
        env["prod"] = self._prod(sources, fetched is not None, tag_sha)
        dev_ok = [d.get("at", "") for d in ps.successful_deploys(self.state.get("dev_deploys") or {})]   # ci.yml（develop）的 dev 部署
        env["deploy_failed"] = pdeploy.unresolved_failures(self.state.get("cd_deploys"), self.cfg["slug"],
                                                           later_ok={"dev": max(dev_ok, default="")})
        return env

    def _prod(self, sources, git_ok, tag_sha):
        """kubectl 讀得到就用它（實際跑的 pod）；讀不到才退到 cd.yml 最近一次成功的 Deploy to prod K8s 的 image_tag。"""
        version, how = self._kubectl_version(sources)
        if not version:
            fallback = pdeploy.env_target(self.state.get("cd_deploys"), "prod", tag_sha)
            if fallback.get("sha"):
                return fallback
            return {"error": f"{how}；退路也不行：{fallback.get('error')}"}
        sha = self.git.tag_sha(f"v{version}") if git_ok else ""
        if not sha:
            return {"error": f"prod 跑 {version}，但 mirror 裡找不到 tag v{version}", "version": version}
        return {"sha": sha, "version": version, "from": how}

    def _kubectl_version(self, sources):
        cached = self.state.get("prod_version") or {}
        if cached.get("version") and self.now() - float(cached.get("at") or 0) < ROUND_EVERY_S:
            return cached["version"], cached.get("how", "")
        if not self.cfg["pod_prefix"]:
            sources["kubectl"] = {"error": "追蹤設定沒設 progress.pod_prefix——不讀 prod 版本", "last_ok_at": ""}
            return "", "progress.pod_prefix 未設定"
        version, how = ps.read_prod_version(self.kubectl, self.cfg["namespace"], self.cfg["pod_prefix"])
        sources["kubectl"] = {"error": "" if version else scrub(how), "last_ok_at": _iso(self.now()) if version else
                              ((self.state.get("sources") or {}).get("kubectl") or {}).get("last_ok_at", "")}
        if version:
            self.state = {**self.state, "prod_version": {"version": version, "how": how, "at": self.now()}}
        return version, how

    def _pulls(self, sources, gh):
        before = self.state.get("pulls") or {}
        if before.get("schema") != PULLS_SCHEMA:
            before = {}
        result = self._source(sources, "github", lambda: ps.update_pull_index(gh, self.cfg["slug"], before))
        if result is not None:
            self.state = {**self.state, "pulls": {**result[0], "schema": PULLS_SCHEMA}}
            sources["github"]["pages"] = result[1]
        return (self.state.get("pulls") or {}).get("prs") or {}

    # ── 哪些單 ──────────────────────────────────────────
    def _select(self, sources, index):
        cu = self.t._clients()[0]
        assigned = self._assigned(sources, cu)
        picked = {t["id"]: {"task": t, "origins": ["assigned"], "cats": []} for t in assigned}
        for tid, target in (self.t.bindings.get("targets") or {}).items():
            if target.get("source") == "clickup" and stages.TICKET_RE.match(str(target.get("ref") or "")):
                row = picked.setdefault(target["ref"], {"task": None, "origins": [], "cats": []})
                row["origins"] = row["origins"] + (["session"] if "session" not in row["origins"] else [])
                row["cats"] = sorted(set(row["cats"]) | set(target.get("cats") or []))
        pins, _ = self.t.pins.load()
        for p in pins:
            pr = index.get(str(p["number"])) if p["repo"].lower() == self.cfg["slug"].lower() else None
            for tid in stages.tickets_in(f"{(pr or {}).get('title', '')} {(pr or {}).get('head', '')}"):
                row = picked.setdefault(tid, {"task": None, "origins": [], "cats": []})
                row["origins"] = row["origins"] + (["pinned"] if "pinned" not in row["origins"] else [])
        self._fill_single(sources, cu, picked)
        ranked = sorted(picked.items(), key=lambda kv: -int((kv[1]["task"] or {}).get("updated_ms") or 0))
        notes = [] if cu else ["未設定 ClickUp token：只列得出綁定與釘選反查到的單號，名稱與狀態讀不到"]
        if (self.state.get("assigned") or {}).get("truncated"):
            notes.append(f"ClickUp 清單超過 {ps.CLICKUP_PAGES_CAP} 頁，更舊的沒有列")
        return ranked[:TICKET_CAP], max(0, len(ranked) - TICKET_CAP), notes

    def _assigned(self, sources, cu):
        cached = self.state.get("assigned") or {}
        if cu is None or self.now() - float(cached.get("at") or 0) < CLICKUP_EVERY_S:
            return cached.get("tasks") or []
        since = (self.now() - WINDOW_DAYS * 86400) * 1000
        got = self._source(sources, "clickup", lambda: ps.fetch_assigned(cu, self.cfg["clickup_team"],
                                                                          self.cfg["clickup_user"], since))
        if got is None:
            return cached.get("tasks") or []
        self.state = {**self.state, "assigned": {"tasks": got[0], "truncated": got[1], "at": self.now()}}
        sources["clickup"]["calls"] = len(cu.meter)
        return got[0]

    def _fill_single(self, sources, cu, picked):
        single, n = dict(self.state.get("single") or {}), 0
        for tid, row in sorted(picked.items()):
            if row["task"]:
                continue
            hit = single.get(tid) or {}
            if cu and n < SINGLE_CAP and self.now() - float(hit.get("at") or 0) >= SINGLE_TTL_S:
                n += 1
                task = self._source(sources, "clickup_single", lambda i=tid: ps.fetch_task(cu, i))
                hit = {"task": task, "at": self.now()} if task else hit
                single[tid] = hit
            row["task"] = hit.get("task")
        self.state = {**self.state, "single": {k: v for k, v in single.items() if k in picked}}

    # ── 每張單 ──────────────────────────────────────────
    def _compute(self, tickets, index, env, gh, sources):
        prs_all, rows, fresh = list(index.values()), [], 0
        memory, ci_state, ci_calls = dict(self.state.get("tickets") or {}), dict(self.state.get("ci") or {}), [0]
        for tid, pick in tickets:
            prs = []
            for pr in stages.match_prs(tid, prs_all):
                ci = self._ci(sources, gh, pr, ci_state, ci_calls)
                try:
                    st = stages.pr_stages(pr, env, self.git)
                except pgit.GitError as exc:
                    st = {s: {"state": stages.UNKNOWN, "reason": scrub(exc, (self.git.dir,))} for s in stages.STAGES}
                prs.append({**pr, "ci": ci, "stages": st, "url": f"https://github.com/{self.cfg['slug']}/pull/{pr['number']}"})
            task = pick["task"] or {"id": tid, "name": "", "status": "", "url": f"https://app.clickup.com/t/{tid}", "assignees": []}
            row = {"id": tid, "name": task.get("name", ""), "status": task.get("status", ""), "url": task["url"],
                   "assignees": task.get("assignees", []), "updated_ms": task.get("updated_ms", 0),
                   "origins": pick["origins"], "cats": pick["cats"], "prs": prs, "stages": stages.ticket_stages(prs)}
            memory[tid] = self._events(tid, row, memory.get(tid), env)
            fresh += memory[tid].pop("_fresh", 0)
            rows.append(row)
        self.state = {**self.state, "tickets": {k: v for k, v in memory.items() if k in {r["id"] for r in rows}},
                      "ci": dict(sorted(ci_state.items(), key=lambda kv: kv[1].get("at", 0))[-500:])}
        return rows, fresh

    def _ci(self, sources, gh, pr, ci_state, calls):
        sha = pr.get("head_sha") or ""
        if not re.match(r"^[0-9a-f]{40}$", sha):
            return {"verdict": "none", "failed": []}
        cached = ci_state.get(sha)
        if calls[0] < CI_CAP and (pr.get("state") == "open" or not cached):
            got = self._source(sources, "github_ci", lambda: ps.fetch_ci(gh, self.cfg["slug"], sha, cached))
            if got is not None:
                calls[0] += int(got[1])
                cached = {**got[0], "at": self.now()}
                ci_state[sha] = cached
        cached = cached or {}
        return {"verdict": cached.get("verdict", "unknown"), "failed": cached.get("failed", []), "sha": sha}

    def _events(self, tid, row, old, env):
        """階段變化 → 任務動態的事件。old 為 None（第一次看到這張單）只建基準線。"""
        new = {"baseline_iso": (old or {}).get("baseline_iso") or _iso(self.now()), "prs": {}}
        for pr in row["prs"]:
            was = ((old or {}).get("prs") or {}).get(str(pr["number"])) or {}
            kept = {s: (v if v.get("state") != stages.UNKNOWN else (was.get("stages") or {}).get(s, v))
                    for s, v in pr["stages"].items()}             # 讀不到不算變化：沿用上一次知道的
            new["prs"][str(pr["number"])] = {
                "state": stages.pr_state(pr), "base": pr["base"], "title": pr["title"][:120], "created_at": pr["created_at"],
                "stages": {s: {"state": v.get("state"), "detail": v.get("detail", "")} for s, v in kept.items()},
                "ci": stages.decisive_ci(was.get("ci"), pr["ci"]["verdict"]), "ci_sha": pr["ci"].get("sha", "")}
        found = stages.diff_events(tid, old, new, versions={n: (env.get(n) or {}).get("version", "") for n in stages.ENV_STAGES})
        evs = [{"key": f"cu:{tid}:progress:{tail}", "kind": "progress", "head": head, "text": text, "author": "",
                "path": "progress", "label": f"CU-{tid}", "url": row["url"], "title": row["name"][:120], "source": "clickup",
                "link": self._link(row, tail), "backfill": False, "self": False} for tail, head, text in found]
        if evs:
            with self.t._lock:
                new["_fresh"] = self.t._emit(evs, row["cats"], ["progress"])
                self.t._save_events()
        return new

    def _link(self, row, tail):
        m = re.match(r"^pr([0-9]+):", tail)
        return f"https://github.com/{self.cfg['slug']}/pull/{m.group(1)}" if m else row["url"]

    # ── 變更流向（以 PR 為主體的漏網清單；progress_flow）────────────
    def _flow(self, index, env, sources):
        memo = self.state.get("flow_memo") or {}
        memo = {"develop": dict(memo.get("develop") or {}), "release": dict(memo.get("release") or {})}
        started = time.time()
        try:
            flow = pflow.compute(list(index.values()), env, self.git, memo, int(self.now()), self.cfg["slug"],
                                 self.cfg["flow_days"], self.cfg["flow_lag_hours"], deadline=started + FLOW_BUDGET_S)
        except pgit.GitError as exc:
            sources["flow"] = {"error": scrub(exc, (self.git.dir,)), "error_at": _iso(self.now())}
            return
        sources["flow"] = {"error": "", "last_ok_at": _iso(self.now()), "s": round(time.time() - started, 1)}
        live = {p.get("merge_commit_sha") for p in index.values() if p.get("merge_commit_sha")}
        memo = {k: {sha: v for sha, v in m.items() if sha in live} for k, m in memo.items()}
        self.state = {**self.state, "flow": {**flow, "at": _iso(self.now())}, "flow_memo": memo}

    def task_context(self, ctx):
        """把任務進度知道的單號、單名、PR 分支併進關聯用的 ctx（原地補，ctx 是呼叫端剛建的）。"""
        tasks = list((self.state.get("assigned") or {}).get("tasks") or [])
        tasks += [v.get("task") for v in (self.state.get("single") or {}).values() if v.get("task")]
        tasks += [{"id": r["id"], "name": r.get("name")} for r in self.state.get("rows") or []]
        for t in tasks:
            if t.get("id"):
                ctx["known"].add(t["id"])
                if t.get("name"):
                    ctx["names"].setdefault(t["id"], t["name"])
        for num, pr in ((self.state.get("pulls") or {}).get("prs") or {}).items():
            ctx["heads"].setdefault(f"gh:{self.cfg['slug']}#{num}".lower(), pr.get("head") or "")

    @staticmethod
    def _env_view(env):
        prod = env.get("prod") or {}
        deploys = env.get("dev_deploys") or []
        envs = {n: {"version": (env.get(n) or {}).get("version", ""), "from": (env.get(n) or {}).get("from", ""),
                    "error": (env.get(n) or {}).get("error", "")} for n in ("test", "stg")}
        return {"envs": envs, "develop": (env.get("develop") or "")[:10], "main": (env.get("main") or "")[:10],
                "prod_version": prod.get("version", ""), "prod_from": prod.get("from", ""), "prod_error": prod.get("error", ""),
                "dev_last": ({"sha": deploys[-1]["sha"][:10], "at": deploys[-1]["at"]} if deploys else None),
                "dev_error": env.get("dev_error") or "",
                "deploy_failed": env.get("deploy_failed") or {}}

    # ── 給面板看 ────────────────────────────────────────
    def snapshot(self):
        if not self.t.lock.claim():
            return {"enabled": False, "passive": True, "error": self.t.lock.message(), "tickets": []}
        s = self.state
        lr = s.get("last_round") or {}
        tickets = [{**r, "prs": [{k: v for k, v in p.items() if k not in ("head_sha", "merge_commit_sha")}
                                 | {"sha": (p.get("merge_commit_sha") or p.get("head_sha") or "")[:10]} for p in r["prs"]]}
                   for r in s.get("rows") or []]
        return {"enabled": bool(self.t.config.get("enabled")), "passive": False, "slug": self.cfg["slug"],
                "last_round_at": _iso(lr.get("at")), "last_round_s": lr.get("s"), "error": lr.get("error", ""),
                "env": s.get("env_view") or {}, "tickets": tickets, "more": int(s.get("more") or 0), "flow": s.get("flow"),
                "notes": s.get("notes") or [], "sources": s.get("sources") or {},
                "cadence": {"round_s": ROUND_EVERY_S, "clickup_s": CLICKUP_EVERY_S, "ticket_cap": TICKET_CAP}}

    def loop(self, sleeper=time.sleep):
        while True:
            if self.t.config.get("enabled") and self.now() >= self.next_at:
                try:
                    self.run_round()
                except Exception as exc:              # noqa: BLE001 背景執行緒不能靜默死掉
                    self.state = {**self.state, "last_round": {"at": self.now(), "error": scrub(f"{type(exc).__name__}: {exc}")}}
                    self.next_at = self.now() + ROUND_EVERY_S
            sleeper(30)


_progress = None


def start(tracker, repo_root=""):
    global _progress
    _progress = Progress(tracker, repo_root)
    threading.Thread(target=_progress.loop, daemon=True, name="progress").start()
    return _progress


def snapshot():
    if not _progress:
        return {"enabled": False, "error": "任務進度模組沒有啟動", "tickets": []}
    return _progress.snapshot()
