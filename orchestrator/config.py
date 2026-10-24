#!/usr/bin/env python3
"""orchestrator v2 的設定讀取層。

與 v1（~/.claude/skills/dispatch/config.py）的介面**刻意完全相容**——
`get()` / `REPO` / `APPEND_POINTS` / `WATCHED_ROOTS` / `render_worker_settings()`
簽章與語意都一樣。理由：v2 借用 v1 的 inbox.py / capacity.py / verify.py 等模組
（唯讀，永不修改），那些模組寫的是 `import config`，靠 sys.path 順序解析到這一份。
介面一旦不相容，借用就會在 runtime 才爆，而且爆在別人的檔案裡。

v2 的差別只有一個，但它是整個 v2 的理由：

    v1: config.json 有單數 "repo"，config.REPO 是 import 時算好的 module-level 常數
    v2: config.json 有複數 "projects"，"repo.*" 是 projects[default_project] 的**別名**

別名怎麼運作：`get("repo.root")` 會先照原路找 `config["repo"]["root"]`，找不到
就轉去 `config["projects"][default_project]["root"]`。所以 v1 的模組完全不必改
也拿得到值，而新程式碼可以直接用 projects。

⚠️ `REPO` 這個 module-level 常數在 v2 仍然存在，**但它只是預設專案的捷徑**。
新程式碼一律走 `project(name)`；沿用 `config.REPO` 的地方（v1 的 record.py /
evidence.py / sync.py / reconcile.py）行為與 v1 一致，不多不少。
branch_rules.py 是唯一被 v2 改寫掉這個依賴的模組——因為那裡的單例是真 bug。
"""
import json
import os
import re

COMPONENT = "orchestrator"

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
            raise RuntimeError(f"讀不到 orchestrator v2 config：{_PATH}（{error}）") from error
    return _cache


def _walk(node, parts):
    for part in parts:
        if not isinstance(node, dict) or part not in node:
            return None, False
        node = node[part]
    return node, True


def get(path, default=None):
    """以 'repo.root' 這種點號路徑取值。取不到回 default，不臆測。

    v2 額外規則：`repo.X` 在本體查不到時，改查 `projects[default_project].X`。
    這條就是「repo.* 保留為 projects[default] 的別名」（研究 §⑤階段 1）。
    """
    parts = path.split(".")
    value, found = _walk(load(), parts)
    if found:
        return value
    if parts[0] == "repo":
        name = default_project()
        alias, found = _walk(load(), ["projects", name] + parts[1:])
        if found:
            return alias
    return default


# 設定沒寫時的預設值，唯一出處。config.example.json 必須與它相同、與 dispatch/config.py 共用的 key 也必須相同
# （dispatch/test_example_matches_defaults.py）。Leon 2026-10-24：以 live 為準。
# control 階梯：steer 開（冷卻 60 分鐘）；constrain／stop 沒實作，誠實標成關。
DEFAULTS = {
    "capacity.max_active_workers": 4,
    "capacity.max_awaiting_human": 8,
    "capacity.load_ratio_ceiling": 1.2,
    "capacity.reserved_cores_for_orchestrator": 2,
    "capacity.worker_gomaxprocs": 2,
    "deploy.approval_envs": ("stg", "prod"),
    "control.steer.enabled": True,
    "control.steer.cooldown_minutes": 60,
    "control.constrain.enabled": False,
    "control.stop.enabled": False,
    "worker.permission_mode": "auto",
    # 與 dispatch/config.py 同名同值（test_example_matches_defaults 擋分岔）。
    "paths.eval_events": "~/lab/orch-tools/state/dispatch_events.jsonl",
    "paths.bus_backups": "~/lab/backups",
    "paths.archive_dirs": ("~/lab",),         # 借用的 v1 inbox.py（broken_promises）在 v2 底下讀這一份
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



def state_path(name):
    """~/.claude 底下的狀態檔路徑：`<prefix>-<name>`。規則與 dispatch/config.py 的同名函式一字不差。

    借用的 v1 模組（record／board／pool／questions／reconcile）在 v2 底下 `import config`
    拿到的是這一份；少了它 `orch.sh --doctor` 就紅（test_doctor.py）。兩邊讀同一個
    `CHILL_STATE_PREFIX` → `state.prefix` → "chill"，所以指到同一批狀態檔。
    """
    prefix = os.environ.get("CHILL_STATE_PREFIX") or get("state.prefix", "chill")
    if not isinstance(prefix, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", prefix):
        raise RuntimeError(f"state.prefix 不合法（只收英數與 ._-）：{prefix!r}")
    return os.path.join(os.path.expanduser("~"), ".claude", f"{prefix}-{name}")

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


# --------------------------------------------------------------------------
# projects 登記表
# --------------------------------------------------------------------------

def default_project():
    return load().get("default_project") or ""


def projects():
    """回 {name: dict}。root 一律展開成絕對路徑，呼叫端不必再 expanduser。"""
    out = {}
    for name, spec in (load().get("projects") or {}).items():
        spec = dict(spec)
        spec["name"] = name
        spec["root"] = os.path.expanduser(spec.get("root") or "")
        out[name] = spec
    return out


class UnknownProject(KeyError):
    """查無此專案。**刻意不 fallback 到預設專案**——靜默用錯專案的規則正是
    v1 `branch_rules.py` 單例造成的那個 bug，這裡不要重演一次。"""

    def __str__(self):
        # KeyError 的預設 __str__ 是 repr()，會把換行變成字面的 \n，
        # 讓一段特地寫成多行的錯誤訊息在終端機變成一坨。
        return self.args[0] if self.args else ""


def project(name=None):
    """取一個專案的登記資料。name 可以是登記名、絕對路徑、或 None（預設專案）。"""
    table = projects()
    if name is None:
        name = default_project()
    if name in table:
        return table[name]
    # 允許用路徑找：dispatch --repo <path> 那條路傳進來的是路徑不是名字
    wanted = os.path.realpath(os.path.expanduser(str(name)))
    for spec in table.values():
        if os.path.realpath(spec["root"]) == wanted:
            return spec
    raise UnknownProject(
        f"登記表沒有這個專案：{name}\n"
        f"  已登記：{', '.join(sorted(table))}\n"
        f"  用 `orch.sh --projects --scan` 看有沒有漏登記的。"
    )


def project_for_path(path):
    """路徑（含 worktree 底下的路徑）→ 專案。找不到回 None，不猜。"""
    real = os.path.realpath(os.path.expanduser(path))
    best = None
    for spec in projects().values():
        root = os.path.realpath(spec["root"])
        if real == root or real.startswith(root + os.sep):
            # 取最長前綴：~/example/auth/example-auth 不能被 ~/example 之類的短前綴搶走
            if best is None or len(root) > len(os.path.realpath(best["root"])):
                best = spec
    return best


# --------------------------------------------------------------------------
# v1 相容常數
# --------------------------------------------------------------------------

REPO = os.path.expanduser(get("repo.root", ""))
APPEND_POINTS = frozenset(get("append_points.files", []))
WATCHED_ROOTS = tuple(get("hooks.watched_roots", []))

# 相鄰目錄用 realpath 推：經由 symlink 執行（例 ~/orchestrator → release/orchestrator）時，
# abspath 會算成 symlink 旁邊不存在的 ~/dispatch，orch.sh 就拒絕派工。
V1_LIB = os.path.expanduser(os.environ.get("ORCH_V1_LIB") or get("v1.lib_dir", "")) or \
    os.path.normpath(os.path.join(os.path.dirname(os.path.realpath(__file__)), os.pardir, "dispatch"))


def shared_path(key, default=""):
    """共用狀態檔的絕對路徑（intent / closed / queue / active_marker）。"""
    return os.path.expanduser(get(f"shared_state.{key}", default))


def render_worker_settings():
    """把樣板的 {home} 換成實際家目錄，產出可直接餵給 --settings 的檔案。

    輸出落在 **v2 自己的目錄**（`os.path.dirname(__file__)`），不會碰到 v1 的那一份。
    """
    here = _HERE
    private = private_dir()
    template_path = os.path.join(here, "worker-settings.template.json")
    output_path = os.path.join(private, "worker-settings.json")      # release 裡唯讀：寫到 shared/<component>/
    with open(template_path) as handle:
        rendered = handle.read().replace("{home}", os.path.expanduser("~"))
    # 私有疊加層：本目錄的 worker-settings.local.json（只能加 allow）；實作在 v1 lib 的 settings_overlay.py
    overlay_py = os.path.join(V1_LIB, "settings_overlay.py")
    if os.path.exists(os.path.join(private, "worker-settings.local.json")):
        import importlib.util
        spec = importlib.util.spec_from_file_location("settings_overlay", overlay_py)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)      # 載不到就讓例外浮上來：有疊加檔卻套不上不能悄悄略過
        rendered = module.apply(rendered, private, os.path.expanduser("~"))
    os.makedirs(private, exist_ok=True)
    with open(output_path, "w") as handle:
        handle.write(rendered)
    return output_path


if __name__ == "__main__":
    print(f"version         {load().get('_version')}")
    print(f"default project {default_project()}")
    print(f"repo.root       {REPO}   ← 別名解析結果，應等於預設專案的 root")
    print(f"repo.slug       {get('repo.slug')}")
    print(f"repo.wiki       {get('repo.wiki')}")
    print(f"v1 lib          {V1_LIB}")
    print(f"append points   {len(APPEND_POINTS)} 個")
    print(f"watched roots   {WATCHED_ROOTS}")
    print(f"projects        {len(projects())} 個：{', '.join(sorted(projects()))}")
