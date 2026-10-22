#!/usr/bin/env python3
"""hwmon：本機硬體常駐監控（不花 token）。設計見 HWMON-DESIGN.md。

用法：
  hwmon.py run     常駐迴圈（launchd KeepAlive 跑這個）
  hwmon.py once    取樣一次、印 JSON；不通知、不動 caffeinate、不寫 state
  hwmon.py gate    入場判定，印 JSON；rc 0 放行、1 拒絕（dispatch patch 用同一個函式）

設定：HWMON_CONFIG → 預設本檔旁的 hwmon-config.json。
"""
import json
import os
import signal
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import hwmon_attrib as attrib  # noqa: E402
import hwmon_digest as digest  # noqa: E402
import hwmon_notify as notify  # noqa: E402
import hwmon_parse as parse    # noqa: E402
import hwmon_rules as rules    # noqa: E402

GAP_FACTOR = 3        # 兩次取樣間隔 > 3×interval ＝ daemon 自己被暫停過（睡眠的備援訊號）


# ── 設定與外部指令 ──────────────────────────────────────────────
def config_path():
    return os.path.expanduser(os.environ.get("HWMON_CONFIG") or os.path.join(HERE, "hwmon-config.json"))


def local_config_path():
    """本機覆寫（repo 的 hwmon-config.json 只放預設值；DESIGN-release-deploy §3）。release 是唯讀的，覆寫放 shared。
    順序：HWMON_CONFIG_LOCAL → ~/.chill-work/shared/orchestrator/hwmon-config.local.json → 程式旁邊的 hwmon-config.local.json。"""
    chill = os.path.expanduser(os.environ.get("CHILL_HOME") or "~/.chill-work")
    for cand in (os.environ.get("HWMON_CONFIG_LOCAL"),
                 os.path.join(chill, "shared", "orchestrator", "hwmon-config.local.json"),
                 os.path.join(HERE, "hwmon-config.local.json")):
        if cand and os.path.exists(os.path.expanduser(cand)):
            return os.path.expanduser(cand)
    return None


def _merge(base, over):
    out = dict(base)
    for key, value in over.items():
        out[key] = _merge(out[key], value) if isinstance(value, dict) and isinstance(out.get(key), dict) else value
    return out


def load_config(path=None):
    """設定讀不到或不是物件就失敗——門檻不能靜默退回某個猜的值。有本機覆寫就深層合併上去。"""
    explicit = path is not None or bool(os.environ.get("HWMON_CONFIG"))   # 明示的設定檔（測試）不套本機覆寫
    path = path or config_path()
    with open(path, encoding="utf-8") as handle:
        cfg = json.load(handle)
    local = None if explicit else local_config_path()
    if local:
        with open(local, encoding="utf-8") as handle:
            over = json.load(handle)
        if not isinstance(over, dict):
            raise ValueError(f"{local} 必須是物件")
        cfg = _merge(cfg, over)
    if not isinstance(cfg, dict) or not isinstance(cfg.get("thresholds"), dict):
        raise ValueError(f"{path} 需要物件且含 thresholds")
    return cfg


def run_cmd(args, timeout=20):
    """→ stdout 字串；失敗回 None（呼叫端記成讀不到）。"""
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


# ── 取樣 ──────────────────────────────────────────────────────
def gate_metrics(runner=run_cmd):
    """入場閘門只需要的兩項（便宜：一次 sysctl 各一）。"""
    return {"swap": parse.swap(runner(["sysctl", "-n", "vm.swapusage"]) or ""),
            "pressure": parse.pressure_level(runner(["sysctl", "-n", "kern.memorystatus_vm_pressure_level"]) or "")}


def sample(runner=run_cmd, own_caffeinate=None, now=None, loadavg=os.getloadavg, cores=None):
    now = time.time() if now is None else now
    try:
        load1, load5, load15 = loadavg()
    except OSError:
        load1 = load5 = load15 = None
    rows = parse.assertions(runner(["pmset", "-g", "assertions"]) or "", own_caffeinate)
    return {
        "at": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now)),
        "epoch": round(now, 3),
        "cores": cores or os.cpu_count() or 1,
        "load1": None if load1 is None else round(load1, 2),
        "load5": None if load5 is None else round(load5, 2),
        "load15": None if load15 is None else round(load15, 2),
        **gate_metrics(runner),
        "free_pct": parse.free_pct(runner(["memory_pressure", "-Q"]) or ""),
        "therm": parse.therm(runner(["pmset", "-g", "therm"]) or ""),
        **parse.caffeinate_summary(rows),
        "sleeptime": parse.timeval(runner(["sysctl", "-n", "kern.sleeptime"]) or ""),
        "waketime": parse.timeval(runner(["sysctl", "-n", "kern.waketime"]) or ""),
    }


def detect_sleep(prev_state, smp, interval_s):
    """回 (說明 or None, 睡眠開始的 epoch or None)。第一次執行（沒有前值）只記基準不通知。"""
    prev_wake, prev_sleep = prev_state.get("waketime"), prev_state.get("sleeptime")
    prev_epoch = prev_state.get("last_epoch")
    if prev_epoch is None:
        return None, None
    reasons = []
    if smp.get("waketime") and prev_wake and smp["waketime"] != prev_wake:
        reasons.append(f"kern.waketime 變為 {time.strftime('%H:%M:%S', time.localtime(smp['waketime']))}")
    if smp.get("sleeptime") and prev_sleep and smp["sleeptime"] != prev_sleep:
        reasons.append(f"kern.sleeptime 變為 {time.strftime('%H:%M:%S', time.localtime(smp['sleeptime']))}")
    gap = smp["epoch"] - prev_epoch
    if gap > GAP_FACTOR * interval_s:
        reasons.append(f"取樣缺口 {int(gap)} 秒（間隔 {interval_s}）")
    if not reasons:
        return None, None
    start = smp.get("sleeptime") if smp.get("sleeptime") != prev_sleep else None
    return "；".join(reasons), start or prev_epoch


# ── 記錄、輪替、state ─────────────────────────────────────────
def rotate(path, max_bytes, keep):
    """path 超過 max_bytes 就 path→.1→.2…，最多保留 keep 份。"""
    try:
        if os.path.getsize(path) <= max_bytes:
            return False
    except OSError:
        return False
    for index in range(keep - 1, 0, -1):
        src = f"{path}.{index}"
        if os.path.exists(src):
            os.replace(src, f"{path}.{index + 1}")
    os.replace(path, f"{path}.1")
    oldest = f"{path}.{keep + 1}"
    if os.path.exists(oldest):
        os.remove(oldest)
    return True


def append_jsonl(path, row, cfg):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    rotate(path, int(cfg.get("log_max_bytes", 5_000_000)), int(cfg.get("log_keep", 5)))
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def state_dir(cfg):
    return os.path.expanduser(cfg.get("state_dir", "~/orchestrator/state/hwmon"))


def read_state(cfg):
    try:
        with open(os.path.join(state_dir(cfg), "state.json"), encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_state(cfg, data):
    path = os.path.join(state_dir(cfg), "state.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def pmset_increment(runner, cursor):
    """只在偵測到睡眠／喚醒時呼叫（log 實測 7.7MB）。回 (事件, 新游標)。讀不到 ⇒ ([], 原游標)。"""
    text = runner(["pmset", "-g", "log"], timeout=60)
    if text is None:
        return [], cursor
    events = parse.pmset_log_events(text, after=cursor or "")
    return events, (events[-1]["at"] if events else cursor)


def _pmset_stamp(epoch):
    """與 `pmset -g log` 同格式的本地時間字串，給第一次讀 log 時當游標起點。"""
    return time.strftime("%Y-%m-%d %H:%M:%S %z", time.localtime(epoch))


# ── 防睡眠：只管自己開的那一支 caffeinate ────────────────────────
def count_busy_workers(runner, orchestrators):
    """→ 忙碌 worker 數；`claude agents` 失敗 ⇒ None（呼叫端維持現狀，不抓也不放）。"""
    raw = runner(["claude", "agents", "--json", "--all"], timeout=60)
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    rows = data if isinstance(data, list) else (data.get("agents") or data.get("sessions") or [])
    return len(parse.busy_workers(rows, orchestrators))


def is_my_caffeinate(pid, runner=run_cmd, me=None):
    """pid 的命令列必須正是 `caffeinate -i -w <本行程>`；對不上（pid 重用）⇒ False。"""
    if not pid:
        return False
    args = (runner(["ps", "-o", "args=", "-p", str(pid)]) or "").split()
    me = os.getpid() if me is None else me
    return args[:1] in (["caffeinate"], ["/usr/bin/caffeinate"]) and args[1:] == ["-i", "-w", str(me)]


def hold_caffeinate(spawn=subprocess.Popen, me=None):
    """開 `caffeinate -i -w <hwmon pid>`：hwmon 一死它就跟著結束。回 pid 或 None。"""
    me = os.getpid() if me is None else me
    try:
        proc = spawn(["caffeinate", "-i", "-w", str(me)],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        return None
    return proc.pid


def release_caffeinate(pid, runner=run_cmd, kill=os.kill, me=None):
    """只殺驗過命令列的自己那支。回 (成功?, 說明)。"""
    if not is_my_caffeinate(pid, runner, me):
        return False, f"pid {pid} 不是 hwmon 的 caffeinate（可能已結束或 pid 重用），只清紀錄"
    try:
        kill(int(pid), signal.SIGTERM)
    except OSError as exc:
        return False, f"kill {pid} 失敗：{exc}"
    return True, f"已放掉 caffeinate {pid}"


def manage_caffeinate(state, busy, runner=run_cmd, spawn=subprocess.Popen, kill=os.kill, me=None):
    """回 (新 state 的 caffeinate 欄, 事件說明 or None)。busy=None ⇒ 不動。"""
    pid = state.get("caffeinate_pid")
    held = bool(pid) and is_my_caffeinate(pid, runner, me)
    if busy is None:
        return {"caffeinate_pid": pid if held else None}, None
    if busy > 0 and not held:
        new_pid = hold_caffeinate(spawn, me)
        note = f"{busy} 支 worker 在跑，開 caffeinate {new_pid}" if new_pid else "caffeinate 開不起來"
        return {"caffeinate_pid": new_pid}, note
    if busy == 0 and held:
        _ok, note = release_caffeinate(pid, runner, kill, me)
        return {"caffeinate_pid": None}, note
    return {"caffeinate_pid": pid if held else None}, None


# ── 一次 tick ────────────────────────────────────────────────
def _attribution(cfg, runner=None):
    """可歸因類別（load）用的行程歸因：ps＋~/.claude/sessions。讀不到回 None（＝未歸屬，送所有實例）。"""
    sessions_dir = os.path.expanduser((cfg.get("notify") or {}).get("sessions_dir", "~/.claude/sessions"))
    try:
        return attrib.snapshot(runner or run_cmd, sessions_dir)
    except Exception:  # noqa: BLE001 — 歸因失敗不能讓警示送不出去
        return None


def _notify(cfg, categories, smp, extra, sleep_start, attribution=_attribution):
    """依實例投遞（Leon 決策 da7ca40679b7）：機器層送全部；load 依行程樹歸因到 session 的實例；歸不到送全部並標「未歸屬」。"""
    specs, cfg_error = notify.instance_specs(cfg.get("notify") or {})
    jobs = os.path.expanduser((cfg.get("notify") or {}).get("jobs_dir", "~/.claude/jobs"))
    rows = []
    if "sleep_wake" in categories:
        since = (sleep_start or smp["epoch"]) - float(cfg.get("interrupt_lookback_s", 300))
        rows = notify.interrupted(jobs, since, cfg.get("interrupt_patterns") or ["went to sleep"],
                                  notify.all_orchestrators(specs))
    need = any(c in attrib.ATTRIBUTABLE for c in categories)
    found = attribution(cfg) if need else None
    opts = (cfg.get("notify") or {}).get("attribution") or {}
    plan = attrib.route(categories, found, notify.resolver(specs), [s["name"] for s in specs],
                        share_min=float(opts.get("share_min", 0.5)), min_cpu=float(opts.get("min_cpu", 10.0)))
    targets = notify.recipients(specs)
    sent = []
    for names, cats, why in plan:
        body = notify.render(cats, smp, rows if "sleep_wake" in cats else (), cfg_error, extra)
        body += f"\n\n投遞：{why}\n"
        sent += notify.deliver(jobs, [t for t in targets if t[0] in names], body, "-".join(cats))
    return sent, rows


def _stuck_after_sleep(cfg, smp, sleep_start):
    """sleep_wake 時有沒有 worker 仍停在睡眠錯誤（有 → 不進摘要、立即送）。"""
    specs, _err = notify.instance_specs(cfg.get("notify") or {})
    jobs = os.path.expanduser((cfg.get("notify") or {}).get("jobs_dir", "~/.claude/jobs"))
    since = (sleep_start or smp["epoch"]) - float(cfg.get("interrupt_lookback_s", 300))
    rows = notify.interrupted(jobs, since, cfg.get("interrupt_patterns") or ["went to sleep"],
                              notify.all_orchestrators(specs))
    return any(not row["recovered"] for row in rows)


def _notify_digest(cfg, ready, smp):
    specs, _err = notify.instance_specs(cfg.get("notify") or {})
    jobs = os.path.expanduser((cfg.get("notify") or {}).get("jobs_dir", "~/.claude/jobs"))
    body = digest.render(ready, notify.summary(smp),
                         "門檻與摘要設定：hwmon-config.json 的 `digest`；記錄：state/hwmon/events.jsonl。")
    return notify.deliver(jobs, notify.recipients(specs), body, "digest-" + "-".join(sorted(ready)))


def _alerts(cfg, state, smp, breach, now, sleep_start, deliver, stuck, deliver_digest):
    """去抖動 → 分立即／摘要 → 送。回 (last_sent, digest state)。"""
    sdir = state_dir(cfg)
    due, last_sent = rules.debounce(breach, state.get("last_sent") or {}, now, float(cfg.get("debounce_s", 1800)))
    opts = digest.settings(cfg)
    urgent = ("sleep_wake",) if opts and "sleep_wake" in due and stuck(cfg, smp, sleep_start) else ()
    send, dstate = digest.split(due, breach, now, smp["at"], state.get("digest") or {}, opts, urgent)
    if send:
        sent, rows = deliver(cfg, send, smp, breach, sleep_start)
        append_jsonl(os.path.join(sdir, "events.jsonl"),
                     {"type": "notify", "at": smp["at"], "categories": send, "sent": sent,
                      "interrupted": [r["id"] for r in rows]}, cfg)
    buffered = sorted(set(due) - set(send))
    if buffered:
        append_jsonl(os.path.join(sdir, "events.jsonl"),
                     {"type": "digest_buffer", "at": smp["at"], "categories": buffered}, cfg)
    ready, dstate = digest.flush(dstate, now, opts)
    if ready:
        sent = deliver_digest(cfg, ready, smp)
        append_jsonl(os.path.join(sdir, "events.jsonl"),
                     {"type": "notify_digest", "at": smp["at"],
                      "counts": {cat: p["count"] for cat, p in ready.items()}, "sent": sent}, cfg)
    return last_sent, dstate


def tick(cfg, state, runner=run_cmd, now=None, workers=None, caffeinate=None, deliver=_notify,
         stuck=_stuck_after_sleep, deliver_digest=_notify_digest):
    """取一次樣、寫記錄、判門檻、通知。回新 state（不改傳入的）。

    workers：() → 忙碌 worker 數或 None；caffeinate：(state, busy) → (欄位, 說明)。都可注入給測試。"""
    now = time.time() if now is None else now
    interval = int(cfg.get("interval_s", 60))
    smp = sample(runner, state.get("caffeinate_pid"), now)
    sdir = state_dir(cfg)
    append_jsonl(os.path.join(sdir, "samples.jsonl"), smp, cfg)

    sleep_note, sleep_start = detect_sleep(state, smp, interval)
    cursor = state.get("pmset_cursor") or ""
    if sleep_note:
        start = sleep_start or now
        events, cursor = pmset_increment(runner, cursor or _pmset_stamp(start - interval))
        for event in events:
            append_jsonl(os.path.join(sdir, "events.jsonl"), {"type": "pmset", **event}, cfg)
        if events:
            sleep_note += "；pmset：" + "、".join(f"{e['at'][11:19]} {e['kind']}" for e in events[-6:])

    streak = rules.load_streak(int(state.get("load_streak") or 0), smp, cfg)
    breach = rules.breaches(smp, streak, cfg, sleep_note)
    last_sent, dstate = _alerts(cfg, state, smp, breach, now, sleep_start, deliver, stuck, deliver_digest)

    cafe_fields = {"caffeinate_pid": state.get("caffeinate_pid")}
    last_check = float(state.get("worker_check_epoch") or 0)
    cafe_cfg = cfg.get("caffeinate") or {}
    check_due = now - last_check >= float(cafe_cfg.get("worker_check_every_s", 60))
    if cafe_cfg.get("enabled", True) and check_due and workers and caffeinate:
        cafe_fields, note = caffeinate(state, workers())
        last_check = now
        if note:
            append_jsonl(os.path.join(sdir, "events.jsonl"), {"type": "caffeinate", "at": smp["at"], "note": note}, cfg)

    return {**state, **cafe_fields, "last_epoch": smp["epoch"], "waketime": smp.get("waketime"),
            "sleeptime": smp.get("sleeptime"), "pmset_cursor": cursor, "load_streak": streak,
            "last_sent": last_sent, "digest": dstate, "worker_check_epoch": last_check}


# ── 入口 ────────────────────────────────────────────────────
def admission(cfg=None, runner=run_cmd):
    """dispatch capacity patch 呼叫這個。回 (放行?, 原因, metrics)。"""
    cfg = cfg or load_config()
    metrics = gate_metrics(runner)
    ok, why = rules.admission_gate(metrics, cfg)
    return ok, why, metrics


def run_forever(cfg):
    state = read_state(cfg)

    def busy_now():
        # 每次重讀登記檔：交班後新 orchestrator 不能被當成 worker（否則 caffeinate 永遠不放）
        specs, _err = notify.instance_specs(cfg.get("notify") or {})
        return count_busy_workers(run_cmd, notify.all_orchestrators(specs))

    def stop(_signum, _frame):
        pid = read_state(cfg).get("caffeinate_pid")
        if pid:
            release_caffeinate(pid)
        sys.exit(0)

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    interval = int(cfg.get("interval_s", 60))
    last_error = None
    while True:
        started = time.time()
        try:
            state = tick(cfg, state, workers=busy_now, caffeinate=manage_caffeinate)
            write_state(cfg, state)
            last_error = None
        except Exception as exc:   # 常駐行程不能因一次取樣失敗就死；錯誤原文要留下
            message = f"{type(exc).__name__}: {exc}"
            # stderr 由 launchd 收、不輪替：同一個錯誤只印第一次，每次都記進會輪替的 events.jsonl
            if message != last_error:
                print(f"hwmon tick 失敗：{message}", file=sys.stderr, flush=True)
            last_error = message
            try:
                append_jsonl(os.path.join(state_dir(cfg), "events.jsonl"),
                             {"type": "error", "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "error": message}, cfg)
            except OSError as log_exc:
                print(f"hwmon 連錯誤都寫不進 events.jsonl：{log_exc}", file=sys.stderr, flush=True)
        time.sleep(max(1.0, interval - (time.time() - started)))


def main(argv):
    cmd = argv[1] if len(argv) > 1 else ""
    try:
        cfg = load_config()
    except (OSError, ValueError) as exc:
        print(f"hwmon: 設定讀不到：{exc}", file=sys.stderr)
        return 2
    if cmd == "run":
        run_forever(cfg)
        return 0
    if cmd == "once":
        print(json.dumps(sample(), ensure_ascii=False, indent=1))
        return 0
    if cmd == "gate":
        ok, why, metrics = admission(cfg)
        print(json.dumps({"admit": ok, "reason": why, **metrics}, ensure_ascii=False))
        return 0 if ok else 1
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
