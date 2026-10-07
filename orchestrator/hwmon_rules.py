"""門檻判定、去抖動、入場閘門——純函式，輸入是取樣 dict 與設定，輸出是新的 dict。

不改傳入的 state：每個函式回新物件（呼叫端負責存檔）。
"""


def _swap_threshold(cfg):
    """swap 門檻。設定裡明寫 null＝停用（_th 會把 null 換回預設值，所以這裡不能用 _th）。"""
    th = cfg.get("thresholds") or {}
    return th["swap_pct"] if "swap_pct" in th else 85


def _th(cfg, key, default):
    value = (cfg.get("thresholds") or {}).get(key, default)
    return default if value is None and default is not None else value


def load_streak(prev_streak, sample, cfg):
    """load1 > load_ratio × cores 的連續取樣數。讀不到 load ⇒ 歸零（不能把缺值當成「仍然很高」）。"""
    load1, cores = sample.get("load1"), sample.get("cores") or 0
    if load1 is None or cores <= 0:
        return 0
    return prev_streak + 1 if load1 > _th(cfg, "load_ratio", 1.5) * cores else 0


def breaches(sample, streak, cfg, sleep_event=None):
    """回 {類別: 人看的說明}。sleep_event 由呼叫端偵測（sysctl 變化／牆鐘缺口）。"""
    out = {}
    swap = sample.get("swap")
    swap_pct = _swap_threshold(cfg)
    # swap_pct = null 代表停用：macOS 用掉的 swap 不會主動回收，靜態百分比會長時間誤報（2026-10-05 Leon：改成看記憶體）。
    if swap_pct is not None and swap and swap["pct"] > swap_pct:
        out["swap"] = f"swap {swap['used_mb']:.0f}M / {swap['total_mb']:.0f}M = {swap['pct']}%（門檻 {swap_pct}%）"
    need = _th(cfg, "load_consecutive", 5)
    if streak >= need:
        ratio = _th(cfg, "load_ratio", 1.5)
        out["load"] = (f"load1 {sample['load1']} > {ratio}×{sample['cores']} 核，"
                       f"已連續 {streak} 次取樣（門檻 {need} 次）")
    pressure = sample.get("pressure")
    block = _th(cfg, "pressure_level_block", 4)
    if pressure and pressure["level"] >= block:
        out["pressure"] = f"memory pressure = {pressure['name']}（level {pressure['level']}）"
    limit = _th(cfg, "thermal_speed_limit_below", None)
    speed = (sample.get("therm") or {}).get("speed_limit")
    if limit is not None and speed is not None and speed < limit:
        out["thermal"] = f"CPU_Speed_Limit {speed}（門檻 < {limit}）"
    if sleep_event:
        out["sleep_wake"] = sleep_event
    return out


def debounce(breach, last_sent, now, window_s):
    """回 (要送的類別清單, 新的 last_sent)。同類別 window_s 內只送一次。"""
    due = sorted(k for k in breach if last_sent.get(k) is None or now - float(last_sent[k]) >= window_s)
    return due, {**last_sent, **{k: now for k in due}}


def admission_gate(metrics, cfg):
    """入場閘門（dispatch capacity patch 呼叫）。回 (放行?, 原因)。

    metrics：{"swap": parse.swap 結果或 None, "pressure": parse.pressure_level 結果或 None}。
    單一指標讀不到不擋，但寫進原因——新加的閘門不該因一個 sysctl 失敗就凍結全部派工。"""
    swap, pressure = metrics.get("swap"), metrics.get("pressure")
    swap_pct = _swap_threshold(cfg)
    block = _th(cfg, "pressure_level_block", 4)
    blocked, notes = [], []
    if swap_pct is None:
        pass  # swap 已停用，只看 memory pressure
    elif swap is None:
        notes.append("swap 讀不到")
    elif swap["pct"] > swap_pct:
        blocked.append(f"swap {swap['pct']}% > {swap_pct}%（{swap['used_mb']:.0f}M/{swap['total_mb']:.0f}M）")
    if pressure is None:
        notes.append("memory pressure 讀不到")
    elif pressure["level"] >= block:
        blocked.append(f"memory pressure {pressure['name']}（level {pressure['level']} ≥ {block}）")
    if blocked:
        return False, ("硬體閘門：" + "、".join(blocked) + "——即使 load 正常也先排隊"
                       "（門檻在 hwmon-config.json，與 hwmon 共用）")
    return True, ("硬體閘門未讀到：" + "、".join(notes)) if notes else ""
