#!/usr/bin/env python3
"""讀 config.json。所有公司識別字集中在那裡，程式碼本身不寫死。

推 GitHub 前 config.json 要換成範本、真值留本機——這是把 identifiers
抽出來的目的。
"""
import json
import os
import re

COMPONENT = "dispatch"

# ── release 佈局（DESIGN-release-deploy §2–§4 R1）──────────────────────────
# 程式碼在 ~/.chill-work/releases/<ver>/ 裡是唯讀的；私有設定與產生物不能放在程式碼旁邊。
# 從 release 執行 → ~/.chill-work/shared/<component>/（config.json、worker-settings.local.json、渲染出的 worker-settings.json）；
# 從 git checkout 執行 → 跟以前一樣在程式碼旁邊。CHILL_HOME 可改根目錄（測試用）。
_HERE = os.path.dirname(os.path.abspath(__file__))


def chill_home():
    return os.path.expanduser(os.environ.get("CHILL_HOME") or "~/.chill-work")


def in_release(here=None):
    releases = os.path.realpath(os.path.join(chill_home(), "releases"))
    return os.path.realpath(here or _HERE).startswith(releases + os.sep)


def private_dir(here=None, component=COMPONENT):
    here = here or _HERE
    return os.path.join(chill_home(), "shared", component) if in_release(here) else here


_PATH = os.path.join(private_dir(), "config.json")
_cache = None


def load():
    global _cache
    if _cache is None:
        try:
            with open(_PATH) as handle:
                _cache = json.load(handle)
        except (OSError, ValueError) as error:
            raise RuntimeError(f"讀不到 dispatch config：{_PATH}（{error}）") from error
    return _cache


def get(path, default=None):
    """以 'repo.root' 這種點號路徑取值。取不到回 default，不臆測。"""
    node = load()
    for part in path.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


# 設定沒寫時的預設值，唯一出處。config.example.json 必須與它相同（test_example_matches_defaults.py），
# 與 orchestrator/config.py 共用的 key 也必須相同。數值是 live 實測調過的（Leon 2026-10-24：以 live 為準）：
# max_active_workers 4 來自 ~/lab/experiments/2026-09-05-worker-capacity；load 上限 1.2、stg／prod 要核准沿用 live。
DEFAULTS = {
    "capacity.max_active_workers": 4,
    "capacity.max_awaiting_human": 8,
    "capacity.load_ratio_ceiling": 1.2,
    "capacity.reserved_cores_for_orchestrator": 2,
    "capacity.worker_gomaxprocs": 2,
    "deploy.approval_envs": ("stg", "prod"),
    "worker.permission_mode": "auto",
    # 資料的位置（DESIGN-stage-dag §5.2）：預設值＝10/24 live 實際在用的地方，所以舊的事件與備份接得上；搬家只改設定。
    "paths.eval_events": "~/lab/orch-tools/state/dispatch_events.jsonl",
    "paths.bus_backups": "~/lab/backups",
    "paths.archive_dirs": ("~/lab",),
    # 按角色的 model（DESIGN-stage-dag §5.5 第 8 項）：空字串＝不帶 --model，沿用使用者層的 model。
    # 實例可以在 orch-instances.json 的 "models" 覆寫（instances.model）。ai_functions 給 §3.5 的 AI 函式用（P3 起）。
    "models.orchestrator": "",
    "models.worker": "",
    "models.ai_functions": "",
}


def setting(path):
    """有登記預設值的設定：config 有寫用 config，沒寫用 DEFAULTS。沒登記的 key 直接 KeyError（用 get）。"""
    return get(path, DEFAULTS[path])


def path(key):
    """路徑類設定（DEFAULTS 的 paths.*）：展開 ~；清單回 tuple。"""
    value = setting(key)
    if isinstance(value, (list, tuple)):
        return tuple(os.path.expanduser(v) for v in value)
    return os.path.expanduser(value)


# worker 的 --permission-mode（DESIGN-stage-dag §5.1 第 6 項：做成開關、預設 auto，Leon 2026-10-24）。
# dispatch 與 orchestrator 兩份 config 同一個 key、同一組環境變數。auto 下 worker-settings 的 deny 規則照樣生效。
PERMISSION_MODES = ("acceptEdits", "auto")


def permission_mode():
    """順序：env CHILL_PERMISSION_MODE → 舊的 DISPATCH_PERMISSION_MODE → config worker.permission_mode → DEFAULTS。
    只接受 PERMISSION_MODES；其他值丟 ValueError，呼叫端（dispatch.sh／orch.sh）拒派。"""
    mode = os.environ.get("CHILL_PERMISSION_MODE") or os.environ.get("DISPATCH_PERMISSION_MODE") \
        or setting("worker.permission_mode")
    if mode not in PERMISSION_MODES:
        raise ValueError(f"permission_mode 只能是 {' 或 '.join(PERMISSION_MODES)}：{mode!r}")
    return mode


def state_path(name):
    """~/.claude 底下的狀態檔路徑：`<prefix>-<name>`。

    prefix 來自 `CHILL_STATE_PREFIX` 環境變數 → config 的 `state.prefix` → 預設 "chill"。
    抽取時把各檔名的前綴改成了範例值；集中成一個設定，cutover 時把 prefix 設成
    既有安裝用的那個，就沿用舊的事件／成本／佇列檔，不會從零開始。
    """
    prefix = os.environ.get("CHILL_STATE_PREFIX") or get("state.prefix", "chill")
    if not isinstance(prefix, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", prefix):
        raise RuntimeError(f"state.prefix 不合法（只收英數與 ._-）：{prefix!r}")
    return os.path.join(os.path.expanduser("~"), ".claude", f"{prefix}-{name}")


REPO = os.path.expanduser(get("repo.root", ""))
APPEND_POINTS = frozenset(get("append_points.files", []))
WATCHED_ROOTS = tuple(get("hooks.watched_roots", []))


def _overlay(lib_dir):
    """依檔案位置載入 settings_overlay（不靠 sys.path：呼叫端的 cwd 不一定在這裡）。"""
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "settings_overlay", os.path.join(lib_dir, "settings_overlay.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def render_worker_settings():
    """把樣板的 {home} 換成實際家目錄，產出可直接餵給 --settings 的檔案。

    worker-settings.json 本身 gitignore——它含絕對路徑，是本機產物不是原始碼。
    """
    here = _HERE
    private = private_dir()
    template_path = os.path.join(here, "worker-settings.template.json")
    output_path = os.path.join(private, "worker-settings.json")      # release 裡唯讀：寫到 shared/<component>/
    with open(template_path) as handle:
        rendered = handle.read().replace("{home}", os.path.expanduser("~"))
    # 私有疊加層（worker-settings.local.json，只能加 allow）；見 settings_overlay.py。
    # 有疊加檔才載入：載不到就讓例外浮上來，有疊加檔卻套不上不能悄悄略過。
    if os.path.exists(os.path.join(private, "worker-settings.local.json")):
        rendered = _overlay(here).apply(rendered, private, os.path.expanduser("~"))
    os.makedirs(private, exist_ok=True)
    with open(output_path, "w") as handle:
        handle.write(rendered)
    return output_path


if __name__ == "__main__":
    print(f"repo           {REPO}")
    print(f"wiki           {get('repo.wiki')}")
    print(f"clickup ws     {get('clickup.workspace_id')}")
    print(f"append points  {len(APPEND_POINTS)} 個")
    print(f"watched roots  {WATCHED_ROOTS}")
    print(f"迴歸案例       {list((get('regression') or {}).keys())}")
