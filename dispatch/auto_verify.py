#!/usr/bin/env python3
"""K-2 ②：session 收工時自動跑 `verify.py`，結果寫進控制平面的 job 記錄——不等人下指令。

用法：
  auto_verify.py hook              Stop hook 入口（stdin 是 hook payload）。**永遠 exit 0**
  auto_verify.py run <job-id>      對一支 job 跑一次（hook 在背景叫的就是這個）
  auto_verify.py show [<job-id>]   印記錄（唯讀）
  auto_verify.py refresh <job-id>  記錄是 awaiting_ci／ci_stale 時重判一次（`--verify` 會叫）
  auto_verify.py recheck           所有 awaiting_ci 的記錄各重判一次（不重驗、不 sleep）

## 觸發點為什麼是 Stop hook（不是 watchdog／_run.py／inbox）

- **Stop hook**：事件驅動、每支 session 各自觸發、payload 自帶 session_id；hook 檔在
  `~/.claude/skills/**`（worker deny），worker 改不動也關不掉。不新增任何常駐程序。
- watchdog.sh：launchd 每 600 秒一次，職責是叫回 orchestrator。要它判斷「哪支剛收工」
  得輪詢 `claude agents`／`jobs/*/state.json`——後者已知不可信（capacity.py:35），
  而且延遲最長 10 分鐘，還受 ACTIVE／登入狀態的早退條件牽連。
- `_run.py`／`inbox.py` 的收工路徑：只在有人打 `--inbox`／`--report` 時才跑——那正是
  「等人下指令」，K-2 要消滅的就是它。

## 記錄放哪

`~/.claude/dispatch-verify/<job-id>.json`（控制平面的 job 記錄），另 append 一行到
`log.jsonl`（稽核軌跡，K-10）。**不寫 `jobs/<id>/state.json`**：那是 runtime 擁有的檔，
隨時被覆寫；而且那個目錄 worker 寫得到（契約叫它在沒 worktree 時把 claims 寫在那裡）。

## 狀態值

    pass          verify 全符、驗不動 0
    deferred      不符的全是「推送前必然不符」且 NEXT_ACTION 排了能讓它成立的動作（同 next_action 閘門）
    fail          有不符（含派工時指定卻沒列的）
    no_claims     沒有 CLAIMS.jsonl——沒驗不是通過
    unverifiable  沒有不符，但有驗不動的
    error         verify.py 自己壞了／輸出讀不懂
    running       hook 已觸發、背景還沒寫回（過久未更新由 capacity 視為隔離）
    awaiting_ci   K-2b：唯一不符的是 checks_green，而且**失敗 0、只有待跑**——CI 還沒結果，
                  不是不符。**不隔離、不佔名額**；由 `--verify`／`recheck`／容量閘門逾時時再判。
    ci_stale      K-2b：awaiting_ci 從第一次記下起超過 CI_STALE_SECONDS（預設 6 小時）仍 pending。
                  **隔離、佔名額**（理由見 CI_STALE_SECONDS）。

`fail`／`no_claims`／`unverifiable`／`error`／`ci_stale` ＝ 隔離（quarantine），由 capacity.py 算進額度。
"""
import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
JOBS = os.path.expanduser("~/.claude/jobs")
VERIFY_DIR = os.path.expanduser("~/.claude/dispatch-verify")

PASS, DEFERRED, FAIL, NO_CLAIMS = "pass", "deferred", "fail", "no_claims"
UNVERIFIABLE, ERROR, RUNNING = "unverifiable", "error", "running"
AWAITING_CI, CI_STALE = "awaiting_ci", "ci_stale"
QUARANTINE = frozenset({FAIL, NO_CLAIMS, UNVERIFIABLE, ERROR, CI_STALE})

# K-2b：CI pending 多久算「卡住」。6 小時遠超這幾個 repo 的正常 CI（分鐘級），到這裡還沒結果
# 通常是 runner 卡住、required check 沒被觸發、或 PR 被改成 draft 後 CI 不跑——都要人動手
# （`gh run rerun` 在 worker 契約裡是「寫問句」的那一類，機器不能自己做）。
# 逾時後**佔名額**：跟 running 逾時同一個理由——沉默即異常；不佔名額的話它會永遠掛在
# awaiting_ci、沒有任何東西逼人去看。要放行用 `--close <id>`，或 CI 有結果後 `--verify <id>`。
CI_STALE_SECONDS_DEFAULT = 6 * 3600


def ci_stale_seconds():
    try:
        return max(0.0, float(os.environ.get("K2_CI_STALE_SECONDS", CI_STALE_SECONDS_DEFAULT)))
    except ValueError:
        return float(CI_STALE_SECONDS_DEFAULT)

# 依賴遠端狀態的述詞：不符時隔一段時間**重驗一次**再判（Leon：低成本的判定跑不只一次）。
# 本地述詞（file_exists／clean_worktree／grep_absent／本地 blob_equal）是決定性的，重跑不會變。
REMOTE_KINDS = frozenset({"pr_state", "checks_green", "commit_on_remote", "no_unpushed", "blob_equal"})


def _retry_delay():
    try:
        return max(0.0, float(os.environ.get("K2_VERIFY_RETRY_DELAY", "20")))
    except ValueError:
        return 20.0


# ── 記錄 ──────────────────────────────────────────────────────
def record_path(jid):
    return os.path.join(VERIFY_DIR, f"{jid}.json")


def read_record(jid):
    try:
        with open(record_path(jid)) as handle:
            rec = json.load(handle)
        return rec if isinstance(rec, dict) else None
    except (OSError, ValueError):
        return None


def records():
    """全部記錄 {jid: rec}。讀不到的檔跳過（壞檔不該讓容量閘門整個失效）。"""
    try:
        names = os.listdir(VERIFY_DIR)
    except OSError:
        return {}
    out = {}
    for name in names:
        if name.endswith(".json") and len(name) == 13:
            rec = read_record(name[:-5])
            if rec is not None:
                out[name[:-5]] = rec
    return out


# 跟這支同一個 release（或 checkout）裡的 eval/events.py；事件檔位置由它讀 dispatch 設定 paths.eval_events。
EVENTS_PY = os.path.join(os.path.dirname(os.path.realpath(__file__)), os.pardir, "eval", "events.py")


def _attempt_of(jid):
    """這支 session 的 attempt id（PLAN-P1 PR-1；attempts.of_job）。讀不到就空字串，不影響 verify。"""
    try:
        sys.path.insert(0, HERE)
        import attempts
        return attempts.of_job(jid)
    except Exception:  # noqa: BLE001
        return ""


def _emit_event(jid, phase, verdict=None, attempt=""):
    """ADR 0022 步驟②：把 verify 生命週期丟進 dispatch 事件流。
    **非致命**——事件流壞掉絕不能影響 verify 記錄本身。"""
    args = [sys.executable, EVENTS_PY, jid, phase, "--actor", "orchestrator"]
    if verdict:
        args += ["--verdict", verdict]
    if attempt:
        args += ["--detail", json.dumps({"attempt": attempt})]
    try:
        subprocess.run(args, timeout=10, capture_output=True, check=False)
    except Exception:
        pass


def write_record(jid, rec):
    """原子寫入（tmp＋rename），再 append 稽核行。兩支 session 同時收工不會互相蓋檔。"""
    os.makedirs(VERIFY_DIR, exist_ok=True)
    rec = {**rec, "job": jid, "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "at_epoch": time.time()}
    attempt = rec.get("attempt") or _attempt_of(jid)
    if attempt:
        rec["attempt"] = attempt
    tmp = record_path(jid) + f".tmp{os.getpid()}"
    with open(tmp, "w") as handle:
        json.dump(rec, handle, ensure_ascii=False, indent=2)
    os.replace(tmp, record_path(jid))
    line = {k: rec.get(k) for k in ("job", "at", "status", "detail", "trigger")}
    if attempt:
        line["attempt"] = attempt
    with open(os.path.join(VERIFY_DIR, "log.jsonl"), "a") as handle:
        handle.write(json.dumps(line, ensure_ascii=False) + "\n")
    # ADR 0022 步驟②：只有 pass/fail 是終局判定才進事件流（awaiting_ci/ci_stale/
    # deferred/no_claims 不是「驗過且過/不過」，不記）。worker 收工即產出 claims，故
    # pass/fail 同時補一筆 claim，讓 false_done_rate（claim 後 verify=fail）算得出來。
    if rec.get("status") in (PASS, FAIL):
        _emit_event(jid, "claim", attempt=attempt)
        _emit_event(jid, "verify", verdict=rec["status"], attempt=attempt)
    return rec


# ── 判定 ──────────────────────────────────────────────────────
def verify_once(jid):
    """跑 `verify.py <jid> --json`（子行程，與 next_action 同樣隔離）。回 (rc, doc 或 None, 錯誤)。"""
    try:
        proc = subprocess.run([sys.executable, os.path.join(HERE, "verify.py"), jid, "--json"],
                              cwd=HERE, capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, None, f"<執行失敗: {exc}>"
    try:
        doc = json.loads(proc.stdout)
    except ValueError:
        doc = None
    return proc.returncode, doc, (proc.stderr or "")[-300:]


def _next_actions(jid):
    """(worktree, actions)。沒有合法的 NEXT_ACTION.json 就沒有「排定的動作」→ 什麼都不能延後。"""
    import next_action
    worktree, _ = next_action.load_job(jid)
    if not worktree:
        return None, []
    doc, _ = next_action.load_next_action(worktree)
    if doc is None or next_action.validate_schema(doc):
        return worktree, []
    return worktree, doc["actions"]


def classify(jid, rc, doc, err=""):
    """回 (status, detail, deferred, awaiting)。延後規則與 next_action 閘門**同一份**程式碼。

    K-2b：「CI 還在跑」由 next_action._judge_verify_doc 的 awaiting 分出來（只看執行端算的 ci 計數）。
    有別的不符時照舊 fail——awaiting 不會把真的不符蓋掉。
    """
    if rc == 2:
        return NO_CLAIMS, "沒有 CLAIMS.jsonl——沒驗不是通過", [], []
    if doc is None or rc not in (0, 1) or not isinstance(doc.get("results"), list):
        return ERROR, f"verify.py 輸出讀不懂（rc={rc}）：{err[-160:]}", [], []
    import next_action
    worktree, actions = _next_actions(jid)
    deferred, awaiting = [], []
    rule = next_action._judge_verify_doc(doc, worktree or "", actions, deferred, awaiting)
    if rule["ok"] is True:
        status = AWAITING_CI if awaiting else DEFERRED if deferred else PASS
        return status, rule["evidence"], deferred, awaiting
    return (FAIL if rule["ok"] is False else UNVERIFIABLE), rule["evidence"], deferred, awaiting


def _needs_retry(doc):
    rows = (doc or {}).get("results") or []
    return any(r.get("ok") is not True and r.get("kind") in REMOTE_KINDS for r in rows)


def _awaiting_since(jid, awaiting, now):
    """第一次記下「CI 還在跑」的時間。前一筆也在等**同一組 PR** 才沿用——
    worker 被叫醒、推了別的 PR，計時從頭算；同一組 PR 一直 pending，計時不因重判而歸零。"""
    prev = read_record(jid) or {}
    prs = sorted(str(a.get("pr")) for a in awaiting)
    if prev.get("status") in (AWAITING_CI, CI_STALE) and prev.get("awaiting_prs") == prs:
        try:
            return float(prev.get("awaiting_since")), prs
        except (TypeError, ValueError):
            pass
    return now, prs


def _task_event(jid, doc, awaiting):
    """第 1a 期（DESIGN-worker-task-model §14）：把這次驗證寫成 task.verified（三值條件）。
    intent 沒有 task id（DISPATCH_TASKS 關著派的）→ 回 None、零寫入。匯流壞了 task.py 會 spool；這裡再壞也不擋收工。
    回值（dedup_key＋hash）存進本記錄，`task.py check` 用它比對匯流裡的事件有沒有被改。"""
    if doc is None:
        return None
    try:
        import task
        return task.verified(jid, doc, [str(a.get("pr")) for a in awaiting or [] if isinstance(a, dict)],
                             writer="auto_verify.hook")
    except Exception as exc:  # noqa: BLE001 — shadow 期：舊記錄仍是權威，task 事件寫不進去只記下原因
        return {"error": f"{type(exc).__name__}: {exc}"[:300]}


def run(jid, trigger="manual", sleep=time.sleep, retry=True):
    """跑一次（必要時重驗一次）並寫記錄。回記錄。retry=False：不重驗、不 sleep（容量閘門裡用）。"""
    rc, doc, err = verify_once(jid)
    status, detail, deferred, awaiting = classify(jid, rc, doc, err)
    runs = [{"rc": rc, "status": status, "counts": (doc or {}).get("counts")}]
    if retry and status not in (PASS, NO_CLAIMS) and _needs_retry(doc):
        sleep(_retry_delay())
        rc, doc, err = verify_once(jid)
        status, detail, deferred, awaiting = classify(jid, rc, doc, err)
        runs.append({"rc": rc, "status": status, "counts": (doc or {}).get("counts")})
    extra = {}
    if status == AWAITING_CI:
        now = time.time()
        since, prs = _awaiting_since(jid, awaiting, now)
        extra = {"awaiting": awaiting, "awaiting_prs": prs, "awaiting_since": since}
        if now - since > ci_stale_seconds():
            status = CI_STALE
            detail = (f"CI 從 {time.strftime('%m-%d %H:%M', time.localtime(since))} 起超過 "
                      f"{ci_stale_seconds() / 3600:g} 小時仍 pending（PR {', '.join(prs)}）——要人看："
                      f"runner 卡住／required check 沒觸發／draft 不跑 CI？｜{detail}")
    failing = [{k: r.get(k) for k in ("index", "kind", "ok", "detail")}
               for r in (doc or {}).get("results") or [] if r.get("ok") is not True]
    task_event = _task_event(jid, doc, extra.get("awaiting") or awaiting)
    if task_event:
        extra = {**extra, "task_event": task_event}
    rec = write_record(jid, {"status": status, "detail": detail, "trigger": trigger,
                             "quarantined": status in QUARANTINE, "runs": runs,
                             "failing": failing[:20], "missing": (doc or {}).get("missing") or [],
                             "deferred": deferred, "source": (doc or {}).get("source"), **extra})
    _record_cost(jid, status)
    return rec


def _record_cost(jid, status):
    """PLAN-P1 PR-4：verify 跑完順便把這個 attempt 的成本寫進匯流（attempt_cost.record）。
    這裡是 Stop hook 背景那支行程（hook() 已經 Popen 出來），不拖慢收工；實測 52 MB transcript 0.1 秒。**fail-open**。"""
    try:
        sys.path.insert(0, HERE)
        import attempt_cost
        attempt_cost.record(jid, status)
    except Exception as exc:  # noqa: BLE001 — 成本紀錄壞掉不能影響 verify
        print(f"attempt_cost 沒寫成（{jid}）：{type(exc).__name__}: {exc}", file=sys.stderr)


def awaiting_is_stale(rec, now=None):
    """awaiting_ci 的記錄是不是已經等超過門檻（還沒有人重判過）。"""
    try:
        since = float(rec.get("awaiting_since"))
    except (TypeError, ValueError):
        return True          # 讀不到起點＝無從證明沒逾時，保守當逾時（接著會重判，不是直接隔離）
    return (now or time.time()) - since > ci_stale_seconds()


def refresh(jid):
    """`--verify <id>` 之後叫：記錄在等 CI（awaiting_ci／ci_stale）就重判一次，回一行說明；否則 None。

    只碰這兩個狀態：fail 等其他狀態的釋放規則是 K-2 定的（`--close` 或重新收工），這裡不擴大。
    """
    rec = read_record(jid) or {}
    if rec.get("status") not in (AWAITING_CI, CI_STALE):
        return None
    new = run(jid, trigger="verify-cmd", retry=False)
    return f"收工記錄 {jid}：{rec.get('status')} → {new['status']}（{str(new.get('detail'))[:120]}）"


def recheck(now=None):
    """所有 awaiting_ci 的記錄各重判一次。回 {jid: 新狀態}。"""
    return {jid: run(jid, trigger="recheck", retry=False)["status"]
            for jid, rec in sorted(records().items()) if rec.get("status") == AWAITING_CI}


# ── Stop hook ─────────────────────────────────────────────────
def resolve_job(session_id):
    """jobs 目錄用 session id 前 8 碼當 key（同 deliver-inbox.sh 的實測）。兩種都試。"""
    sid = str(session_id or "")
    for cand in (sid, sid[:8]):
        if len(cand) >= 8 and "/" not in cand and os.path.isdir(os.path.join(JOBS, cand)):
            return cand
    return None


def _inbox_pending(jid):
    """deliver-inbox.sh 這一輪會 exit 2 讓 session 繼續——那就還沒收工，不驗。"""
    box = os.path.join(JOBS, jid, "inbox")
    try:
        return any(n.endswith((".md", ".txt")) for n in os.listdir(box))
    except OSError:
        return False


def hook(payload, spawn=None):
    """回 (jid 或 None, 說明)。**不擋 session 收工**：任何錯誤都只寫記錄，不回 exit 2。"""
    jid = resolve_job(payload.get("session_id"))
    if jid is None:
        return None, "不是 background job（jobs/ 下查無此 id），不驗"
    if _inbox_pending(jid):
        return jid, "inbox 有未讀，session 會被 deliver-inbox 續跑——這一輪不算收工"
    write_record(jid, {"status": RUNNING, "detail": "Stop hook 已觸發，背景驗證中", "trigger": "stop-hook",
                       "quarantined": False})
    if os.environ.get("K2_AUTO_VERIFY_SYNC") == "1":
        run(jid, trigger="stop-hook")
        return jid, "已同步驗完"
    # 背景跑：verify 可能打 gh（每條最多重試＋60 秒逾時），不該讓 Stop hook 卡住收工。
    # start_new_session：session 行程群組被收掉時它不跟著死。它跑完就結束，不是常駐程序。
    (spawn or subprocess.Popen)([sys.executable, os.path.abspath(__file__), "run", jid, "--trigger=stop-hook"],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, start_new_session=True)
    return jid, "已在背景啟動驗證"


def main(argv):
    sys.path.insert(0, HERE)
    if argv[:1] == ["hook"]:
        try:
            payload = json.loads(sys.stdin.read() or "{}")
            hook(payload if isinstance(payload, dict) else {})
        except Exception as exc:        # hook 自己壞掉也不能擋收工；留下看得見的痕跡
            print(f"auto_verify hook 出錯：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 0
    if argv[:1] == ["run"] and len(argv) >= 2:
        trigger = next((a.split("=", 1)[1] for a in argv if a.startswith("--trigger=")), "manual")
        rec = run(argv[1], trigger=trigger)
        print(json.dumps({k: rec[k] for k in ("job", "status", "detail")}, ensure_ascii=False))
        return 0 if rec["status"] in (PASS, DEFERRED, AWAITING_CI) else 1   # awaiting_ci 不是不符（K-2b）
    if argv[:1] == ["refresh"] and len(argv) >= 2:
        print(refresh(argv[1]) or f"收工記錄 {argv[1]} 不是 awaiting_ci／ci_stale，不重判")
        return 0
    if argv[:1] == ["recheck"]:
        print(json.dumps(recheck(), ensure_ascii=False))
        return 0
    if argv[:1] == ["show"]:
        data = {argv[1]: read_record(argv[1])} if len(argv) > 1 else records()
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    print("用法: auto_verify.py hook | run <job-id> | refresh <job-id> | recheck | show [<job-id>]", file=sys.stderr)
    return 64


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
