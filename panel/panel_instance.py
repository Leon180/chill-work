"""這個面板屬於哪個 orchestrator 實例，只顯示那個實例的 worker。

實例的定義與 worker 歸屬在 dispatch 的 `instances.py`（`~/.claude/orch-instances.json`
＋`~/.claude/jobs/<id>/orch-instance` 標記）。面板只讀，不寫。

哪個實例：
- `PANEL_ORCH_INSTANCE` 有設 → 那個；
- 沒設但實例設定檔存在 → `work`（公司面板不用改啟動方式就會只看 work 的貓）；
- 兩者都沒有 → None＝**不過濾**，與 2026-10-03 以前逐字相同。

讀不到 `instances.py` 或設定壞掉時**不藏貓**（全部照畫），但錯誤要放進 /api/state
的 `instance.error`——寧可多畫一隻並說明，也不要悄悄少畫。
"""
import os

ENV = "PANEL_ORCH_INSTANCE"


def _module():
    """dispatch 的 instances.py。panel.py 已把 DISPATCH 放進 sys.path。"""
    import instances
    return instances


def name():
    explicit = (os.environ.get(ENV) or os.environ.get("CHILL_INSTANCE") or "").strip()
    if explicit:
        return explicit
    try:
        mod = _module()
    except ImportError:
        return None
    return mod.DEFAULT_NAME if os.path.exists(mod.config_path()) else None


def _specs(mod, current):
    specs = mod.load()
    mod.get(current, specs)        # 面板設了不存在的實例名＝設定錯，不要默默當 work
    return specs


def filter_rows(rows, key="id"):
    """回 (新的列, 錯誤字串)。不過濾時回原清單的複本。"""
    current = name()
    if current is None:
        return list(rows), ""
    try:
        mod = _module()
        specs = _specs(mod, current)
        return mod.filter_rows(rows, current, key=key, specs=specs), ""
    except ImportError as exc:
        return list(rows), f"讀不到 dispatch 的 instances.py（{exc}）——沒有過濾，畫的是全部實例"
    except (ValueError, KeyError) as exc:
        return list(rows), f"實例設定有誤（{type(exc).__name__}: {exc}）——沒有過濾，畫的是全部實例"


def split_rows(rows, key="id"):
    """嚴格歸屬（instances.instance_of_strict；2026-10-15 Leon：「兩個實例還是沒隔離」）。回 (本實例的列, 歸不到的列, 錯誤)。

    舊的 filter_rows 把沒標記的 session 一律算 work（「沒標記的舊 worker 算 work」）——personal 早期派的 worker
    （例 bb018a65「投資：階段1 falsifier 追蹤」）因此出現在 work 的面板。這裡：本實例的留下、別的實例的拿掉、
    **歸不到的另外放**（不混進主清單，也不藏起來）。讀不到 instances.py／設定壞 → 全部留在主清單並回錯誤（同 filter_rows）。"""
    current = name()
    if current is None:
        return list(rows), [], ""
    try:
        mod = _module()
        specs = _specs(mod, current)
        strict = getattr(mod, "instance_of_strict")
    except ImportError as exc:
        return list(rows), [], f"讀不到 dispatch 的 instances.py（{exc}）——沒有過濾，畫的是全部實例"
    except (ValueError, KeyError, AttributeError) as exc:
        return list(rows), [], f"實例設定有誤（{type(exc).__name__}: {exc}）——沒有過濾，畫的是全部實例"
    cache, mine, unknown = {}, [], []
    for row in rows:
        jid = str(row.get(key) or "")[:8]
        if jid not in cache:
            cache[jid] = strict(jid, specs)
        owner = cache[jid]
        if owner == current:
            mine.append(row)
        elif owner is None:
            unknown.append(row)
    return mine, unknown, ""


def split_groups(rows, hidden, missing):
    """/api/state 的三群一起分實例。回 (rows, hidden, missing, unattributed, 錯誤)。

    2026-10-15 orch-personal：8790 的「N 支交件超過 48h 未結案」列出 work 的舊 session——hidden 與 missing
    也要照 split_rows 分。missing 是已結案又被 `claude rm` 的 id 字串：只留本實例的（歸不到的已結案，不是待辦）。
    unattributed 合併主清單與 hidden 裡歸不到的，A-1 只畫一列。"""
    rows, unknown, error = split_rows(rows)
    hidden, hidden_unknown, _ = split_rows(hidden or [])
    kept_missing, _, _ = split_rows([{"id": m} for m in missing or []])
    unattributed = ([{"id": r.get("id", ""), "name": r.get("name", ""), "group": r.get("group", "")} for r in unknown]
                    + [{**h, "group": "hidden"} for h in hidden_unknown])
    return rows, hidden, [m["id"] for m in kept_missing], unattributed, error


def filter_decisions(rows):
    """決策檔本來就一個實例一份；有掛 session 的再確認那支屬於本實例。沒掛 session 的保留。"""
    tagged = [r for r in rows if r.get("session")]
    if not tagged:
        return list(rows), ""
    mine, unknown, err = split_rows(tagged, key="session")
    # 決策檔本身就是一個實例一份：session 歸不到的仍留著（檔案是證據）；**明確屬於別的實例**的才拿掉（搬檔用 panel_decisions_move.py）
    keep_ids = {id(r) for r in mine + unknown}
    return [r for r in rows if not r.get("session") or id(r) in keep_ids], err


def all_orchestrator_ids():
    """所有實例的 orchestrator。只拿來**拒絕**動作（stop／rm…），多認一個的方向是安全的。"""
    try:
        return _module().orchestrator_ids()
    except (ImportError, ValueError):
        return set()


def describe():
    """/api/state 的 instance。permission：auto 權限模式的提醒（見 panel_automode.py）。"""
    import panel_automode
    current = name()
    return {"name": current, "filtering": current is not None, "permission": panel_automode.status()}
