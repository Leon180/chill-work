"""面板的版本資訊與 release 切換（DESIGN-release-deploy §7，R6；Leon 決策 37d70c8b0072）。

- GET  /api/version   這個面板行程跑的是哪一版（release 名稱、sha、kind；從 checkout 跑就給 git sha）
- GET  /api/releases  可用的 release、各連結目前指哪版、最近的切換紀錄
- POST /api/releases/switch
    第一次（沒有 confirm_token）：只跑計畫（等同 --dry-run），回計畫＋一次性 confirm_token（5 分鐘有效）。
    第二次（帶 token）：在背景跑 `chill_release.py switch`（argv 陣列、不經 shell），輸出寫 switch-logs/。
  控制平面的版本**絕不自動切**：只有 Leon 在面板上按兩次（或 CLI）。每分鐘最多一次。
- auto_ui（shared/release.json，預設 false）：true 時，比自己新、kind=ui、沒被標 bad 的 release 會自動切**本實例的面板**。

POST 的 Host／Origin／Sec-Fetch-Site／X-Panel-Token 檢查在 panel.do_POST 開頭（每條 POST 都過），這裡不重做。
"""
import os
import re
import secrets
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.realpath(__file__))
ROOT = os.path.dirname(HERE)                         # release 根目錄或 checkout 根目錄
sys.path.insert(0, os.path.join(ROOT, "release"))
try:
    import rel_layout                                # noqa: E402
    import rel_switch                                # noqa: E402
    IMPORT_ERROR = ""
except ImportError as exc:                           # 舊 checkout 沒有 release/：版本仍可回，切換關閉
    rel_layout = rel_switch = None
    IMPORT_ERROR = f"找不到 release 工具（{ROOT}/release）：{exc}"

TOKEN_TTL_S = 300
MIN_GAP_S = 60
STARTED_AT = time.strftime("%Y-%m-%dT%H:%M:%S%z")
_lock = threading.Lock()
_pending = {}                                        # token → (release, target, expires_at)
_last_switch = {"at": 0.0, "log": "", "release": "", "target": ""}
_sha_cache = {}


def _git_sha():
    if "sha" not in _sha_cache:
        try:
            out = subprocess.run(["git", "-C", ROOT, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10)
            _sha_cache["sha"] = out.stdout.strip() if out.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired):
            _sha_cache["sha"] = ""
    return _sha_cache["sha"]


def _build_json():
    path = os.path.join(ROOT, "BUILD.json")
    try:
        import json
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def version():
    info = _build_json()
    base = {"instance": os.environ.get("PANEL_ORCH_INSTANCE") or "work", "started_at": STARTED_AT}
    if info:
        return {**base, "in_release": True, "release": info.get("name", ""), "sha": info.get("sha", ""),
                "version": info.get("version", ""), "kind": info.get("kind", ""), "built_at": info.get("built_at", "")}
    return {**base, "in_release": False, "release": "", "sha": _git_sha(), "version": "", "kind": "", "built_at": ""}


def releases():
    mine = version()
    if rel_layout is None:
        return {"version": mine, "releases": [], "links": {}, "recent": [], "error": IMPORT_ERROR}
    bad = rel_layout.bad()
    rows = []
    all_rows = rel_layout.all_releases()
    # 「比較新」的基準：面板自己跑在 release 裡 → 自己那版；從 checkout 跑 → 本實例連結（current-<實例>）指的那版
    target = mine["instance"] if mine["instance"] in _targets() else "work"
    linked = rel_layout.link_target(f"current-{target}")
    base_at = mine.get("built_at") if mine["in_release"] else dict(all_rows).get(linked, {}).get("built_at", "")
    for name, info in all_rows:
        rows.append({"name": name, "version": info.get("version", ""), "sha": info.get("sha", ""),
                     "kind": info.get("kind", ""), "built_at": info.get("built_at", ""), "log": info.get("log", [])[:30],
                     "changed": len(info.get("changed") or []), "bad": name in bad,
                     "newer": info.get("built_at", "") > (base_at or "")})
    with _lock:
        last = dict(_last_switch)
    return {"version": mine, "releases": rows, "links": rel_layout.links(), "recent": rel_layout.revisions()[-5:],
            "auto_ui": bool(rel_switch.config().get("auto_ui")), "last_switch": last, "error": ""}


NAME_RE = re.compile(r"^\d+\.\d+\.\d+\+[0-9a-f]{12}$")


def _targets():
    """可切換的 target：orch-instances.json 的實例名＋all。設定壞掉就回空（切換關閉），不猜。"""
    if rel_layout is None:
        return ()
    try:
        return tuple(sorted(rel_layout.target_links()))
    except ValueError:
        return ()


def _spawn(name, target):
    logs = os.path.join(rel_layout.home(), "switch-logs")
    os.makedirs(logs, exist_ok=True)
    log = os.path.join(logs, f"{time.strftime('%Y%m%dT%H%M%S')}-{target}.log")
    tool = os.path.join(ROOT, "release", "chill_release.py")
    with open(log, "w", encoding="utf-8") as handle:
        subprocess.Popen([sys.executable, tool, "switch", name, "--target", target], stdout=handle,
                         stderr=subprocess.STDOUT, start_new_session=True, close_fds=True)
    return log


def request_switch(body, now=None):
    """回 (http 狀態碼, payload)。"""
    now = now if now is not None else time.time()
    if rel_layout is None:
        return 503, {"ok": False, "message": IMPORT_ERROR}
    body = body if isinstance(body, dict) else {}
    name, target, token = body.get("release", ""), body.get("target", ""), body.get("confirm_token", "")
    targets = _targets()
    if not isinstance(name, str) or not NAME_RE.match(name) or target not in targets:
        return 400, {"ok": False, "message": f"release 要是 <semver>+<sha12>、target 要是 {targets} 之一"}
    with _lock:
        for t in [t for t, v in _pending.items() if v[2] < now]:
            _pending.pop(t)
        if not token:
            plan = rel_switch.plan(name, target)
            if plan["problems"]:
                return 409, {"ok": False, "plan": plan, "message": "不能切：" + "；".join(plan["problems"][:3])}
            new = secrets.token_urlsafe(16)
            _pending[new] = (name, target, now + TOKEN_TTL_S)
            return 200, {"ok": True, "plan": plan, "confirm_token": new, "expires_in": TOKEN_TTL_S,
                         "message": "這是計畫（還沒切）。確認後再按一次。"}
        held = _pending.pop(token, None) if isinstance(token, str) else None
        if not held or held[:2] != (name, target):
            return 409, {"ok": False, "message": "確認碼無效或過期（只能用一次、5 分鐘內）：請重新產生計畫"}
        if now - _last_switch["at"] < MIN_GAP_S:
            return 429, {"ok": False, "message": f"{MIN_GAP_S} 秒內切過了，稍等"}
        log = _spawn(name, target)
        _last_switch.update(at=now, log=log, release=name, target=target)
    return 202, {"ok": True, "log": log.replace(os.path.expanduser("~"), "~", 1),
                 "message": "切換已在背景開始；完成後自我測試的結果會出現在「最近的切換」。面板可能重啟幾秒。"}


def auto_ui_candidate():
    """auto_ui 開著時，回該自動切給本實例面板的 release 名稱；否則 None。純判斷，不切。"""
    if rel_layout is None or not rel_switch.config().get("auto_ui"):
        return None
    mine = version()
    if not mine["in_release"]:
        return None
    target = mine["instance"] if mine["instance"] in _targets() else None
    if target is None:
        return None
    bad = rel_layout.bad()
    newer = [(n, i) for n, i in rel_layout.all_releases() if i.get("built_at", "") > mine["built_at"] and n not in bad]
    if not newer:
        return None
    name, info = newer[-1]
    # 中間任何一版是 control 就不自動（跳版也不能偷渡控制平面的變更）
    if any(i.get("kind") != "ui" for _n, i in newer):
        return None
    return name if info.get("kind") == "ui" else None


def auto_ui_tick(now=None):
    """背景每 5 分鐘一次（panel.main 起的執行緒）。auto_ui 關著＝什麼都不做。回這次開始切的 release 或 None。"""
    name = auto_ui_candidate()
    if not name:
        return None
    now = now if now is not None else time.time()
    with _lock:
        if now - _last_switch["at"] < MIN_GAP_S:
            return None
        target = version()["instance"]
        log = _spawn(name, target)
        _last_switch.update(at=now, log=log, release=name, target=target)
    return name


def start_auto_ui(interval_s=300):
    def loop():
        while True:
            time.sleep(interval_s)
            try:
                auto_ui_tick()
            except Exception as exc:  # noqa: BLE001 背景執行緒不能靜默死掉；印出來（面板 log）
                print(f"[release] auto_ui 檢查失敗：{type(exc).__name__}: {exc}", file=sys.stderr)
    threading.Thread(target=loop, name="release-auto-ui", daemon=True).start()
