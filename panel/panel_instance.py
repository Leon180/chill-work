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
    explicit = (os.environ.get(ENV) or "").strip()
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


def filter_decisions(rows):
    """決策檔本來就一個實例一份；有掛 session 的再確認那支屬於本實例。沒掛 session 的保留。"""
    tagged = [r for r in rows if r.get("session")]
    if not tagged:
        return list(rows), ""
    kept, err = filter_rows(tagged, key="session")
    keep_ids = {id(r) for r in kept}
    return [r for r in rows if not r.get("session") or id(r) in keep_ids], err


def all_orchestrator_ids():
    """所有實例的 orchestrator。只拿來**拒絕**動作（stop／rm…），多認一個的方向是安全的。"""
    try:
        return _module().orchestrator_ids()
    except (ImportError, ValueError):
        return set()


def describe():
    current = name()
    return {"name": current, "filtering": current is not None}
