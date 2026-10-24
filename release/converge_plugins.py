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


class Unreadable(Exception):
    pass


def _read(path):
    """沒有檔案＝{}；讀不了或不是 JSON 物件＝Unreadable（check 列成 manual，不讓整個 check 掛掉）。"""
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise Unreadable(f"讀不了 {path}：{exc}") from exc
    if not isinstance(data, dict):
        raise Unreadable(f"{path} 不是 JSON 物件")
    return data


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
    try:
        settings, known = _read(settings_path()), _read(known_path())
        installed = _read(installed_path())
    except Unreadable as exc:
        return [row("user-settings", "chill-guards marketplace", "drift", str(exc),
                    fix={"op": "manual", "hint": f"{exc}：先修好這個 JSON 檔"})]
    paths = _market_where(settings, known)
    if not any(paths):
        return [row("user-settings", "chill-guards marketplace", "drift", "沒有登記 chill-work marketplace",
                    fix={"op": "manual", "hint": f"bash {want_mods()}/install.sh 之後再跑 apply（改 settings 要先問 Leon）"})]
    if not os.path.isfile(os.path.join(want_mods(), ".claude-plugin", "marketplace.json")):
        return [row("user-settings", "chill-guards marketplace", "drift", f"{want_mods()} 沒有 marketplace.json",
                    fix={"op": "manual", "hint": "current 指向的 release 沒帶 mods/：先 switch 到有 mods 的版本"})]
    if not paths[0] or not (paths[1] or paths[2]):   # settings 與 known_marketplaces 只有一邊登記：apply 補不了另一邊
        return [row("user-settings", "chill-guards marketplace", "drift",
                    "只有 " + ("settings.json" if paths[0] else "known_marketplaces.json") + " 登記了 chill-work",
                    fix={"op": "manual", "hint": f"claude plugin marketplace add {want_mods()}（改 settings 要先問 Leon）"})]
    wrong = sorted({p for p in paths if p and os.path.normpath(p) != want_mods()})
    rows = [row("user-settings", "chill-guards marketplace", "drift" if wrong else "ok",
                f"還指著 {'、'.join(wrong)}，應為 {want_mods()}" if wrong else want_mods(),
                fix={"op": "marketplace", "path": want_mods()})]
    rows.append(_plugin_row(row, settings, installed))
    return rows


def _user_entry(installed):
    entries = (installed.get("plugins") or {}).get(PLUGIN_ID) or []
    entries = [e for e in entries if isinstance(e, dict)]
    return next((e for e in entries if e.get("scope") == "user"), entries[0] if entries else None)


def _plugin_row(row, settings, installed):
    entry = _user_entry(installed)
    have, want = (entry or {}).get("version") or "", _release_version()
    enabled = (settings.get("enabledPlugins") or {}).get(PLUGIN_ID) is True
    problems = [] if have and have == want else [f"cache 是 {have or '（沒裝）'}，release 是 {want or '?'}"]
    if not enabled:
        problems.append("沒有啟用")
    if entry is None:
        fix = {"op": "plugin_install", "plugin": PLUGIN_ID}     # install 也會啟用（10/24 實測）
    elif not enabled:
        fix = {"op": "plugin_enable", "plugin": PLUGIN_ID}
    else:
        fix = {"op": "plugin", "plugin": PLUGIN_ID}
    return row("user-settings", "chill-guards plugin", "drift" if problems else "ok", "；".join(problems) or have, fix=fix)


def _claude(*args):
    claude = os.environ.get("CHILL_CLAUDE") or "claude"
    done = subprocess.run([claude, *args], capture_output=True, text=True, timeout=180, stdin=subprocess.DEVNULL)
    if done.returncode != 0:
        raise RuntimeError(f"claude {' '.join(args)} 失敗：{(done.stderr or done.stdout).strip()[:300]}")


def _write_json(path, data):
    """寫到 symlink 的目標（dotfiles 的 settings.json 常是連結，不能把連結換成一般檔），保留原本的權限位元。"""
    target = os.path.realpath(path)
    mode = os.stat(target).st_mode & 0o7777 if os.path.exists(target) else 0o600
    tmp = f"{target}.tmp.{os.getpid()}"
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.chmod(tmp, mode)
        os.replace(tmp, target)
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)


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


def fix_plugin_state(fix, backup):
    """plugin_install／plugin_enable：先重讀 marketplace，再交給 CLI（它會寫 settings.json 的 enabledPlugins）。"""
    backup.file(settings_path())
    backup.file(installed_path())
    _claude("plugin", "marketplace", "update", MARKET)
    if fix["op"] == "plugin_install":
        _claude("plugin", "install", fix["plugin"], "--scope", "user")
    else:
        _claude("plugin", "enable", fix["plugin"])


def fix_plugin(fix, backup):
    """先重讀 marketplace 再 update：上一次 apply 若在 marketplace update 那步失敗，這裡順便重試。"""
    backup.file(installed_path())
    _claude("plugin", "marketplace", "update", MARKET)
    _claude("plugin", "update", fix["plugin"])
