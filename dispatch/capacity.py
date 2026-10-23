"""入場管制——併發度是派發決策，所以歸 orchestrator，不另開 session。

2026-09-01 實測：5 個 worker 同時跑 go build/test，load average 15.46 / 10 核。
根因不是 session 數，是「每個 worker 的 go -p 預設等於 NumCPU」，5 × 10 = 50 路搶 10 核。
兩層防線：worker-settings.json 的 env 壓每個 worker 的並行度（治本），這裡的上限擋總量（治標）。
"""
import json
import os
import subprocess
import time

import config

QUEUE = os.path.expanduser("~/.claude/dispatch-queue")

# 閒置中的 worker 只吃記憶體不吃 CPU，不算在上限內
_BUSY = {"working", "busy"}
_UNSET = object()

# orchestrator 不計入：orchestrator 自己也是一支 background session（v2 由 bg 起），
# 在 `claude agents` 眼裡跟 worker 一模一樣，於是佔掉一個 worker 名額。R-2 本來就說
# 容量只數 worker；2026-09-11 Leon 核可，改讀面板共用的登記檔判別。檔案不存在＝不排除任何人。
_ORCH_REGISTRY = os.path.expanduser("~/.claude/dispatch-orchestrators")


def _orchestrator_ids():
    """orchestrator 不計入：**所有實例**的登記檔（instances.py）。

    2026-10-03 多實例之前只讀 work 的登記檔，私人 orchestrator 149c7ad6 因此被算成
    一支 busy worker、佔掉全機名額。實例設定壞掉時退回只讀 work 的登記檔
    （＝舊行為），錯誤由 snapshot 的 instances_error 帶出去，admit 看到就拒派。"""
    try:
        import instances
        return instances.orchestrator_ids()
    except (ImportError, ValueError):
        pass
    try:
        with open(_ORCH_REGISTRY, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except OSError:
        return set()
    return {s.split("#", 1)[0].strip()[:8] for s in lines if s.split("#", 1)[0].strip()}


def _instances_state(instance):
    """回 (specs, error)。instance=None＝呼叫者沒指定實例（面板等），不做實例計算。"""
    try:
        import instances
        specs = instances.load()
        if instance is not None:
            instances.get(instance, specs)
        return specs, None
    except ImportError as exc:
        return None, f"instances.py 載入失敗：{exc}"
    except (ValueError, KeyError) as exc:      # InstanceConfigError / UnknownInstance
        return None, f"{type(exc).__name__}: {exc}"


def _agent_rows():
    """`claude agents --json --all` 的列。數不到回 None。snapshot 只叫一次，給兩個計數共用。"""
    try:
        raw = subprocess.run(["claude", "agents", "--json", "--all"],
                             capture_output=True, text=True, timeout=30).stdout
        data = json.loads(raw)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return data if isinstance(data, list) else data.get("agents") or data.get("sessions") or []


def _active_workers(rows=_UNSET):
    """數正在跑的 background worker。只信 CLI，不讀 ~/.claude/jobs/*/state.json
    （實測兩者矛盾：CLI 說 blocked、檔案說 working）。"""
    rows = _agent_rows() if rows is _UNSET else rows
    if rows is None:
        return None, []      # 數不到就不要假裝知道
    # 人工標記結案的不算佔用。
    #
    # 2026-09-05 踩到：一支連線中斷後未真正恢復的 session（心跳 19.7 小時、token 增量 0）
    # 在 CLI 仍顯示 working，於是永久佔著一個 slot，把真的工作擋在佇列裡。
    # `--close` 原本只擋畫面沒擋閘門，是半套的修法。
    #
    # ⚠️ 這是把人工判斷疊在機械判斷之上，所以 admit() 的 reason 會明講排除了幾支——
    # 排除必須是看得見的，否則「為什麼還能派」就變成一個沒人解釋得了的行為。
    try:
        with open(os.path.expanduser("~/.claude/dispatch-closed.json")) as handle:
            closed_ids = set(json.load(handle))
    except (OSError, ValueError):
        closed_ids = set()
    busy, excluded = [], []
    for row in rows:
        if row.get("kind") != "background":
            continue
        if str(row.get("state") or "").lower() in _BUSY or str(row.get("status") or "").lower() in _BUSY:
            jid = (row.get("id") or row.get("sessionId") or "")[:8]
            if jid in closed_ids:
                excluded.append(jid)
                continue
            busy.append({"id": jid, "name": row.get("name") or ""})
    return busy, excluded


def _awaiting_human(instance=None, specs=None, agents=_UNSET):
    """等人回答的 session 數 —— 也就是**評審頻寬**的占用量。

    這一項與上面的 CPU 上限是兩個不同的瓶頸，而且實務上是這個先滿：
    2026-09-06 量到 11 支 blocked（停滯 12–103 小時、全部是提問不是權限提示），
    同時 CPU 側只有 2/3 個 worker 在跑。**派更多 worker 不會讓這 11 支被讀完。**

    概念取自 humanlayer/skills 的 `design-control-loop` Phase G（流量控制）:
    「排程執行在開著的 PR 達到上限時 no-op，手動 dispatch 可以繞過」。
    我們的對應物不是 PR 數，是「卡在人身上的 session 數」。

    回 None 代表數不到——與 `_active_workers()` 一樣，數不到就不要假裝知道。
    """
    try:
        import inbox
        rows = inbox.collect() if agents is _UNSET else inbox.collect(agents, risk_reader=lambda _path: None)
        if rows is None:
            return None
        closed_ids = inbox.closed()
        rows = [r for r in rows if r.get("id") not in closed_ids]
        if instance is not None:
            # 隔離稽核 #3（2026-10-15）：personal 等 Leon 回覆不能擋 work 派工——每個實例只數自己的（歸屬照 owner，嚴格）
            import instances
            rows = [r for r in rows if instances.instance_of_strict(str(r.get("id") or "")[:8], specs) == instance]
        return len(rows)
    except (ImportError, OSError, ValueError):
        return None


# K-2 ③：收工時自動 verify 沒過的 session 進隔離，**佔併發額度直到人處理**。
# 「處理」＝ `--close` 人工結案（與 busy 的排除同一本帳），或之後的自動 verify 轉為 pass／deferred。
# 只有「已經收工」的才算：CLI 狀態 done／stopped，或 CLI 已經查無此 id。
# working 的本來就算 busy；blocked（在等人回答）由 awaiting_human 那道閘門算，不重複計。
_FINISHED = {"done", "stopped", "completed", "idle"}
RUNNING_STALE_SECONDS = 30 * 60   # 背景驗證寫了 running 卻 30 分鐘沒寫回＝驗證中斷，也要隔離（沉默即異常）


def _closed_ids():
    try:
        with open(os.path.expanduser("~/.claude/dispatch-closed.json")) as handle:
            return set(json.load(handle))
    except (OSError, ValueError, TypeError):
        return set()


def quarantined(rows=None, now=None):
    """回 [{id, status, detail, at}]。rows=None（CLI 數不到）時不看狀態，全部照記錄算——保守。"""
    import auto_verify
    now = now or time.time()
    closed = _closed_ids()
    state = {str(r.get("id") or r.get("sessionId") or "")[:8]: str(r.get("state") or r.get("status") or "").lower()
             for r in (rows or [])}
    out = []
    for jid, rec in sorted(auto_verify.records().items()):
        if jid not in closed and _ci_wait_expired(rec, now):
            rec = _recheck_ci(auto_verify, jid, rec)
        status = rec.get("status")
        stale = status == auto_verify.RUNNING and now - float(rec.get("at_epoch") or 0) > RUNNING_STALE_SECONDS
        if jid in closed or not (status in auto_verify.QUARANTINE or stale):
            continue
        if rows is not None and jid in state and state[jid] not in _FINISHED:
            continue
        out.append({"id": jid, "status": "running(逾時)" if stale else status,
                    "detail": str(rec.get("detail") or "")[:120], "at": rec.get("at")})
    return out


def _ci_wait_expired(rec, now):
    import auto_verify
    return rec.get("status") == auto_verify.AWAITING_CI and auto_verify.awaiting_is_stale(rec, now)


def _recheck_ci(auto_verify, jid, rec):
    """K-2b：awaiting_ci 等過門檻才在這裡重判**一次**（不重驗、不 sleep），結果寫回記錄：
    CI 綠了→pass 放行；紅了→fail；還在跑→ci_stale（隔離）。之後就不是 awaiting_ci，不會每次都打 gh。
    不直接把逾時的 awaiting_ci 當隔離：CI 早就綠了、只是沒人重判的話，那又是一次誤隔離。
    重判自己炸掉＝照記錄算成 ci_stale（沉默即異常，同 running 逾時）。"""
    try:
        return auto_verify.run(jid, trigger="capacity-recheck", retry=False)
    except Exception as exc:        # 驗證器壞掉必須看得見，但不能讓容量閘門整個失效
        return {**rec, "status": auto_verify.CI_STALE, "detail": f"逾時重判出錯：{type(exc).__name__}: {exc}"}


def awaiting_ci():
    """K-2b：CI 還在跑、不佔名額的 job（只顯示，讓人看得見）。"""
    import auto_verify
    return sorted(jid for jid, rec in auto_verify.records().items()
                  if rec.get("status") == auto_verify.AWAITING_CI and jid not in _closed_ids())


def _instance_view(instance, busy, quar, agents=_UNSET):
    """實例配額要看的那一份：自己實例的 busy ∪ quarantined。instance=None 回空。"""
    if instance is None:
        return {}
    specs, err = _instances_state(instance)
    if err:
        return {"instance": instance, "instances_error": err}
    import instances
    # 嚴格歸屬（owner／證據推論，c014db2）：歸不到的不算進任何實例的配額，以前一律算 work
    mine = lambda jid: instances.instance_of_strict(jid, specs) == instance     # noqa: E731
    own_busy = [w for w in (busy or []) if mine(w["id"])]
    own_quar = [q for q in quar if mine(q["id"])]
    return {
        "instance": instance,
        "instance_quota": instances.quota(instance, specs),
        "instance_busy": own_busy,
        "instance_occupied": None if busy is None else len({w["id"] for w in own_busy} | {q["id"] for q in own_quar}),
        "instance_awaiting_human": _awaiting_human(instance, specs, agents),
        "instance_max_awaiting_human": instances.get(instance, specs).get("max_awaiting_human"),
    }


# 硬體閘門（2026-10-05 Leon 核可）：swap／memory pressure 超標時，即使 load 正常也排隊。
# 2026-10-05 實測 swap 11.2G/12G，而入場只看 load1，派出去之後沒有任何持續監控。
# 判定與門檻都在 hwmon（hwmon.py＋hwmon-config.json），與常駐監控共用同一份設定。
# 預設找 repo 內的 sibling（orchestrator/hwmon.py），找不到才退回安裝位置 ~/orchestrator。
_HWMON_SIBLING = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                               os.pardir, "orchestrator", "hwmon.py"))
_HWMON_PY = os.path.expanduser(os.environ.get("HWMON_PY") or (
    _HWMON_SIBLING if os.path.exists(_HWMON_SIBLING) else "~/orchestrator/hwmon.py"))


def _hw_gate():
    """回 {admit, reason, metrics}。hwmon 載不到＝拒派：安裝壞了要看得見，不能悄悄變成沒有這道閘門。"""
    try:
        import importlib.util
        spec = importlib.util.spec_from_file_location("hwmon", _HWMON_PY)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        ok, why, metrics = module.admission()
    except Exception as exc:        # 任何載入／設定錯誤都轉成看得見的拒派原因
        return {"admit": False, "reason": f"硬體閘門載入失敗（{_HWMON_PY}），拒派：{type(exc).__name__}: {exc}",
                "metrics": None}
    return {"admit": ok, "reason": why, "metrics": metrics}


def snapshot(instance=None, agents=_UNSET):
    cores = os.cpu_count() or 1
    load1 = os.getloadavg()[0]
    rows = _agent_rows() if agents is _UNSET else agents
    busy, excluded = _active_workers(rows)
    # orchestrator 不計入（見 _orchestrator_ids）；剔除的要看得見，所以另開一欄
    orch = _orchestrator_ids()
    excluded_orch = [w["id"] for w in (busy or []) if w["id"] in orch]
    if busy is not None:
        busy = [w for w in busy if w["id"] not in orch]
    quar = [q for q in quarantined(rows) if q["id"] not in orch]
    occupied = None if busy is None else len({w["id"] for w in busy} | {q["id"] for q in quar})
    return {
        "awaiting_human": _awaiting_human(agents=rows),
        "load1": round(load1, 2),
        "cores": cores,
        "load_ratio": round(load1 / cores, 2),
        "busy_workers": busy,                       # None = 數不到
        "busy_count": None if busy is None else len(busy),
        "excluded_closed": excluded,          # 人工標記結案而不計入的，必須看得見
        "excluded_orchestrator": excluded_orch,  # orchestrator 不計入，同樣必須看得見
        "quarantined": quar,                  # K-2：驗不過、佔額度直到人處理
        "awaiting_ci": awaiting_ci(),         # K-2b：CI 還在跑，不佔額度（逾時才轉 ci_stale 隔離）
        "occupied_count": occupied,           # busy ∪ quarantined，入場管制看這個
        "budget": budget_ok()[1],
        "hw": _hw_gate(),                     # 硬體閘門：swap／memory pressure
        **_instance_view(instance, busy, quar, rows),  # 多實例：自己實例的佔用與配額
    }


# background worker 由 runtime 起在 nice 5、orchestrator（interactive）在 nice 0，
# 排程上 orchestrator 本來就優先。但實測有少數 bg 行程漏在 nice 0，protect() 補齊。
_WORKER_PROC_MARKERS = ("bg-spare", "bg-pty-host")
_WORKER_NICE = 5


def budget_ok():
    """核心預算：worker 用掉的核心數不得吃掉保留給 orchestrator 的那幾核。

    這是「orchestrator 永遠有資源」的算術保證——nice 只在 CPU 競爭時調整優先序，
    不會阻止 worker 把核心數佔滿。兩者要一起用。
    """
    cores = os.cpu_count() or 1
    reserved = config.get("capacity.reserved_cores_for_orchestrator", 2)
    per_worker = config.get("capacity.worker_gomaxprocs", 2)
    max_active = config.get("capacity.max_active_workers", 3)
    used = max_active * per_worker
    available = cores - reserved
    return used <= available, (f"{max_active} worker × GOMAXPROCS {per_worker} = {used} 核，"
                               f"可用 {cores}−{reserved}={available} 核")


def protect():
    """把漏在 nice 0 的 background worker 行程補到 nice 5。

    回 (調整筆數, 錯誤)。正值 renice 免 root（已實測）。orchestrator 自己不在
    _WORKER_PROC_MARKERS 內，不會被降級。
    """
    try:
        out = subprocess.run(["ps", "-Ao", "nice=,pid=,args="],
                             capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        return 0, str(exc)
    changed = 0
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) < 3:
            continue
        nice_s, pid_s, args = parts
        if not any(marker in args for marker in _WORKER_PROC_MARKERS):
            continue
        try:
            if int(nice_s) >= _WORKER_NICE:
                continue
        except ValueError:
            continue
        rc = subprocess.run(["renice", str(_WORKER_NICE), "-p", pid_s],
                            capture_output=True)
        if rc.returncode == 0:
            changed += 1
    return changed, None


def _instance_gate(snap):
    """多實例：全機上限之外，再看自己實例的配額。回 None＝放行，否則回拒絕原因。

    配額是**疊加**在全機上限上的，不是取代：CPU 核心是全機共用的，各實例各算一份
    上限會讓 budget_ok 的算術保證失效（兩個實例各 4 支 × GOMAXPROCS 2 = 16 核 > 10 核）。"""
    if "instance" not in snap:
        return None
    if snap.get("instances_error"):
        return f"實例設定讀不懂，拒派：{snap['instances_error']}"
    quota = snap.get("instance_quota")
    used = snap.get("instance_occupied")
    if quota is None or used is None or used < quota:
        return None
    names = "、".join(w["name"] or w["id"] for w in snap.get("instance_busy") or [])
    return (f"本實例 {snap['instance']} 已佔 {used} 支（配額 {quota}）：{names or '（隔離中的）'}"
            f"　※配額疊加在全機上限之上；其他實例的 worker 不算在這裡")


def admit(snap=None, instance=None, agents=_UNSET):
    """回 (可不可以派, 原因, snapshot)。

    **只擋 worker 派發，不擋 orchestrator。** orchestrator 是決策者，
    它被自己的閘門擋住就沒有人能決定要不要放行了。

    instance=None 與 2026-10-03 以前完全相同；給了實例名才多一道實例配額。
    """
    snap = snap or snapshot(instance, agents)
    gate = _instance_gate(snap)
    if gate:
        return False, gate, snap
    max_active = config.get("capacity.max_active_workers", 3)
    load_ceiling = config.get("capacity.load_ratio_ceiling", 1.2)

    ok, detail = budget_ok()
    if not ok:
        return False, f"設定本身超賣，先修 config：{detail}", snap

    if snap["busy_count"] is None:
        return False, "數不到 active worker（claude agents 沒回）——寧可不派也不要盲派", snap
    quar = snap.get("quarantined") or []
    occupied = snap.get("occupied_count", snap["busy_count"])
    if occupied is not None and occupied >= max_active and quar and snap["busy_count"] < max_active:
        names = "、".join(f"{q['id']}（{q['status']}）" for q in quar)
        return False, (f"{snap['busy_count']} 支在跑＋{len(quar)} 支驗不過而隔離 = {occupied}（上限 {max_active}）：{names}"
                       f"　※隔離的處理完（`--close <id>` 或重派後自動 verify 通過）才釋放；"
                       f"看原因：auto_verify.py show <id>"), snap
    if snap["busy_count"] >= max_active:
        names = "、".join(w["name"] or w["id"] for w in snap["busy_workers"])
        # 2026-09-08：orchestrator 從這行的**缺席**推論一支 session 已完成，然後對 Leon
        # 講了一個沒查過的狀態。這份清單回答的是「誰佔著 slot」，上限就 N 支、順序不定
        # —— 缺席只代表「不在前 N 支忙碌中」。把它講明，比指望自己記得可靠。
        return False, (f"整台電腦：已有 {snap['busy_count']} 個 worker 在跑（全機上限 {max_active}，含所有實例）：{names}"
                       f"　※此列僅為佔用 slot 者，缺席不代表已完成；判斷單一 session 請用 --report <id>"), snap
    if snap["load_ratio"] >= load_ceiling:
        return False, (f"load {snap['load1']} / {snap['cores']} 核 = {snap['load_ratio']}×"
                       f"，超過上限 {load_ceiling}×"), snap
    # 硬體閘門在 load 之後：load 正常但 swap／pressure 超標也要排隊。snap 沒有 hw 欄（呼叫者自帶舊 snapshot）＝不判。
    hw = snap.get("hw")
    if hw and not hw.get("admit"):
        return False, hw.get("reason") or "硬體閘門拒派（沒有原因）", snap
    # 評審頻寬。**預設 0 = 只顯示不擋** —— 上限值是 Leon 的取捨不是我的，
    # 而且現況（11 支）遠高於任何合理值，直接啟用等於當場凍結所有派工。
    # 先讓數字每次派工都出現在眼前，要不要變成硬閘門由他決定。
    awaiting = snap.get("awaiting_human")
    max_awaiting = config.get("capacity.max_awaiting_human", 0)
    if "instance" in snap and "instance_awaiting_human" in snap:      # 有實例：只數自己的，上限可以各實例自訂
        awaiting = snap["instance_awaiting_human"]
        if snap.get("instance_max_awaiting_human") is not None:
            max_awaiting = snap["instance_max_awaiting_human"]
    if max_awaiting and awaiting is not None and awaiting >= max_awaiting:
        scope = f"實例 {snap['instance']}：" if "instance_awaiting_human" in snap else "整台電腦："
        return False, (f"{scope}已有 {awaiting} 支卡在等人回答（上限 {max_awaiting}）——"
                       f"瓶頸是評審頻寬不是 CPU，再派只會讓這個數字變大。"
                       f"先清 `dispatch --inbox`，或用 `--force` 明示繞過"), snap

    tail = (f"（另排除 {len(snap['excluded_closed'])} 支人工結案："
            f"{'、'.join(snap['excluded_closed'])}）") if snap.get("excluded_closed") else ""
    if snap.get("excluded_orchestrator"):   # orchestrator 不計入
        tail += f"（orchestrator 不計入：{'、'.join(snap['excluded_orchestrator'])}）"
    wait = "" if awaiting is None else f"、**{awaiting} 支在等人回答**"
    if quar:
        tail += f"（另 {len(quar)} 支驗不過佔額度：{'、'.join(q['id'] for q in quar)}）"
    if snap.get("instance") and snap.get("instance_occupied") is not None:
        quota = snap.get("instance_quota")
        tail += f"（實例 {snap['instance']}：{snap['instance_occupied']}/{'不設限' if quota is None else quota}）"
    if hw and hw.get("reason"):         # 放行但有指標讀不到：寫出來，不沉默
        tail += f"（{hw['reason']}）"
    return True, (f"load {snap['load_ratio']}×、{snap['busy_count']}/{max_active} 個 worker 在跑"
                  f"{wait}{tail}"), snap


def _current_instance():
    """派工呼叫者的實例；instances.py 不在或設定壞掉就回 None（＝不分實例，舊行為）。"""
    try:
        import instances
        return instances.owner_for_caller()["instance"]
    except (ImportError, ValueError, KeyError, OSError):
        return None


def enqueue(slug, name, prompt, cwd=None, priority=0, reason="", add_dirs=None, intent=None,
            instance=None, prompt_file=None):
    """priority 越小越先跑，預設 0。用它插隊，不要去改 queued_at——
    偽造時間戳會讓「什麼時候排進來的」這個事實跟著壞掉。

    add_dirs 是這筆派工的 capability boundary（--add-dir）。它必須跟著佇列走：
    派發當下滿載而排隊的 worker，如果 drain 時掉了 add_dirs，就會少掉寫入權限而
    卡在權限提示——而 blocked 不算進 busy_count，從容量看它像是不存在。

    repo：只有呼叫端明示 cwd 時才寫。cwd 欄位沒給時會被補成預設 repo，於是「排隊時
    帶了 --repo」與「沒帶」在舊佇列項裡長得一樣（2026-10-14 drain 開到預設 repo 的根因）。
    drain 以 repo 欄位為準，沒有這欄＝修正前排進來的，拒派並列出。"""
    os.makedirs(QUEUE, exist_ok=True)
    path = os.path.join(QUEUE, f"{slug}.json")
    with open(path, "w") as handle:
        json.dump({"slug": slug, "name": name, "prompt": prompt,
                   "cwd": cwd or config.get("repo.root", ""),
                   "repo": cwd or None,
                   "prompt_file": prompt_file,
                   "add_dirs": list(add_dirs or []),
                   # K-2：派工意向（含 expect）跟著佇列走，drain 時照樣記進 intent 帳
                   "intent": dict(intent or {}),
                   "queued_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                   "priority": priority,
                   "priority_reason": reason,
                   # 多實例：drain 只放自己實例的。舊佇列項沒有這欄＝work。
                   "instance": instance or _current_instance() or "work"},
                  handle, ensure_ascii=False, indent=2)
    return path


def prioritize(slug, priority=-1, reason=""):
    """把已在佇列中的項目插隊。回 True/False。"""
    path = os.path.join(QUEUE, f"{slug}.json")
    if not os.path.exists(path):
        return False
    with open(path) as handle:
        item = json.load(handle)
    item["priority"] = priority
    item["priority_reason"] = reason
    with open(path, "w") as handle:
        json.dump(item, handle, ensure_ascii=False, indent=2)
    return True


def queued(instance=None):
    """instance=None 回全部（舊行為）；給實例名只回該實例的，沒有 instance 欄的舊項算 work。"""
    if not os.path.isdir(QUEUE):
        return []
    if instance is not None:
        return [item for item in queued() if (item.get("instance") or "work") == instance]
    out = []
    for fname in os.listdir(QUEUE):
        if not fname.endswith(".json"):
            continue
        try:
            with open(os.path.join(QUEUE, fname)) as handle:
                out.append(json.load(handle))
        except (OSError, ValueError):
            continue
    # priority 優先（越小越前），同 priority 再先進先出。
    # 用檔名排序會讓後進的插隊——slug 是任務名不是時間。
    return sorted(out, key=lambda item: (item.get("priority", 0), item.get("queued_at", "")))


def dequeue(slug):
    path = os.path.join(QUEUE, f"{slug}.json")
    if os.path.exists(path):
        os.remove(path)


if __name__ == "__main__":
    import sys
    if "--protect" in sys.argv:
        n, err = protect()
        print(json.dumps({"reniced": n, "error": err}, ensure_ascii=False))
        sys.exit(0)
    # 多實例：CLI 入口（dispatch.sh 的 _admit）以呼叫者的實例計配額。
    # `--all` 回到不分實例的舊判定（只看全機上限）。沒有實例設定檔＝輸出與舊版逐字相同。
    try:
        import instances
        legacy = "--all" in sys.argv or not os.path.exists(instances.config_path())
        # 呼叫者的歸屬（owner）：manager／worker 再派工時算在父親的實例，不是預設的 work
        who = None if legacy else instances.owner_for_caller()["instance"]
    except ImportError:
        who = None
    except (ValueError, KeyError) as exc:
        print(json.dumps({"admit": False, "reason": f"實例設定讀不懂，拒派：{exc}"}, ensure_ascii=False))
        sys.exit(1)
    ok, why, snap = admit(instance=who)
    print(json.dumps({"admit": ok, "reason": why, **snap}, ensure_ascii=False, indent=2))
    sys.exit(0 if ok else 1)
