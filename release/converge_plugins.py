"""converge 的 chill-guards 檢查與修法：marketplace 指向 release、plugin cache 跟 release 同版、而且有啟用。

marketplace 一律指邏輯路徑 ~/.chill-work/current/mods：升版只換 current，不用再改 marketplace。
不能指 realpath（releases/<名>/mods）——prune 刪掉那一版時 mod 會靜默消失；mods/install.sh 用 pwd -P，所以不重用它。
claude CLI 可換（CHILL_CLAUDE），plugins 目錄跟著 HOME。
"""
import json
import os
import subprocess

import rel_layout

MARKET = "chill-work"
PLUGIN = "chill-guards"
PLUGIN_ID = f"{PLUGIN}@{MARKET}"


def _home():
    return os.path.expanduser("~")


def settings_path():
    return os.path.join(_home(), ".claude", "settings.json")


def known_path():
    return os.path.join(_home(), ".claude", "plugins", "known_marketplaces.json")


def installed_path():
    return os.path.join(_home(), ".claude", "plugins", "installed_plugins.json")


def want_mods():
    return os.path.join(rel_layout.home(), "current", "mods")


def _read(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return {}


def _release_version():
    try:
        with open(os.path.join(want_mods(), PLUGIN, ".claude-plugin", "plugin.json"), encoding="utf-8") as handle:
            return json.load(handle).get("version") or ""
    except (OSError, ValueError):
        return ""


def _market_where(settings, known):
    """settings 與 known_marketplaces 各自記的路徑（兩邊都要對）。"""
    source = ((settings.get("extraKnownMarketplaces") or {}).get(MARKET) or {}).get("source") or {}
    entry = known.get(MARKET) or {}
    return source.get("path") or "", (entry.get("source") or {}).get("path") or "", entry.get("installLocation") or ""


def check(row):
    """row 是 converge._row；回 [marketplace 列, plugin 列]。沒裝過 marketplace 的機器只回一列 manual。"""
    settings, known = _read(settings_path()), _read(known_path())
    paths = _market_where(settings, known)
    if not any(paths):
        return [row("user-settings", "chill-guards marketplace", "drift", "沒有登記 chill-work marketplace",
                    fix={"op": "manual", "hint": f"bash {want_mods()}/install.sh 之後再跑 apply（改 settings 要先問 Leon）"})]
    if not os.path.isfile(os.path.join(want_mods(), ".claude-plugin", "marketplace.json")):
        return [row("user-settings", "chill-guards marketplace", "drift", f"{want_mods()} 沒有 marketplace.json",
                    fix={"op": "manual", "hint": "current 指向的 release 沒帶 mods/：先 switch 到有 mods 的版本"})]
    wrong = sorted({p for p in paths if os.path.normpath(p) != want_mods()})
    rows = [row("user-settings", "chill-guards marketplace", "drift" if wrong else "ok",
                f"還指著 {'、'.join(wrong)}，應為 {want_mods()}" if wrong else want_mods(),
                fix={"op": "marketplace", "path": want_mods()})]
    rows.append(_plugin_row(row, settings))
    return rows


def _plugin_row(row, settings):
    entries = (_read(installed_path()).get("plugins") or {}).get(PLUGIN_ID) or []
    have = entries[0].get("version") if entries and isinstance(entries[0], dict) else ""
    want = _release_version()
    problems = [] if have and have == want else [f"cache 是 {have or '（沒裝）'}，release 是 {want or '?'}"]
    enabled = (settings.get("enabledPlugins") or {}).get(PLUGIN_ID) is True
    if not enabled:
        problems.append("沒有啟用")
    fix = {"op": "plugin", "plugin": PLUGIN_ID} if enabled else \
        {"op": "manual", "hint": f"claude plugin enable {PLUGIN_ID}（改 settings 要先問 Leon）"}
    return row("user-settings", "chill-guards plugin", "drift" if problems else "ok", "；".join(problems) or have, fix=fix)


def _claude(*args):
    claude = os.environ.get("CHILL_CLAUDE") or "claude"
    done = subprocess.run([claude, *args], capture_output=True, text=True, timeout=180, stdin=subprocess.DEVNULL)
    if done.returncode != 0:
        raise RuntimeError(f"claude {' '.join(args)} 失敗：{(done.stderr or done.stdout).strip()[:300]}")


def _write_json(path, data):
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(tmp, path)


def fix_marketplace(fix, backup):
    """兩份紀錄的路徑都改成 fix["path"]（其餘欄位原樣），再請 CLI 重讀 marketplace。
    不用 marketplace remove/add：remove 會連帶解除安裝 plugin，askguard 會有空窗。"""
    path = fix["path"]
    settings, known = _read(settings_path()), _read(known_path())
    backup.file(settings_path())
    backup.file(known_path())
    markets = settings.get("extraKnownMarketplaces") or {}
    if MARKET in markets:
        source = {**(markets[MARKET].get("source") or {}), "source": "directory", "path": path}
        settings = {**settings, "extraKnownMarketplaces": {**markets, MARKET: {**markets[MARKET], "source": source}}}
        _write_json(settings_path(), settings)
    if MARKET in known:
        entry = known[MARKET]
        source = {**(entry.get("source") or {}), "source": "directory", "path": path}
        _write_json(known_path(), {**known, MARKET: {**entry, "source": source, "installLocation": path}})
    _claude("plugin", "marketplace", "update", MARKET)


def fix_plugin(fix, backup):
    backup.file(installed_path())
    _claude("plugin", "update", fix["plugin"])
