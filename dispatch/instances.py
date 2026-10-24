#!/usr/bin/env python3
"""orchestrator 實例（instance）：每支 orchestrator 一套登記檔／決策檔／面板埠／worker group。

設定檔 `~/.claude/orch-instances.json`（`ORCH_INSTANCES_FILE` 可覆寫——**測試一律用暫存路徑**）。
**檔案不存在＝只有 `work` 一個實例，所有值等於 2026-10-03 以前寫死的那些**，行為完全不變。

worker 歸屬：派工的 launcher（dispatch.sh／orch.sh）在拿到 8 碼 id 後寫
`~/.claude/jobs/<id>/orch-instance`（一行實例名）。讀的時候：
  標記檔 → 出現在哪個實例的登記檔（orchestrator 自己）→ 都沒有就是 `work`。
沒有標記的舊 worker 一律歸 `work`——那正是它們被派出去時唯一存在的實例。

launcher 怎麼知道自己屬於哪個實例：`ORCH_INSTANCE` 環境變數 → 呼叫者自己的 session id
（`caller_id()`：`$CLAUDE_JOB_DIR` 的 basename；桌面 app 的互動 session 沒有它，用 `$CLAUDE_CODE_SESSION_ID`）
在哪個實例的登記檔裡 → `work`。
第二條讓 orchestrator 不必記得帶環境變數：它本來就登記在自己實例的登記檔。

orchestrator 是**註冊**到某個實例的 session（`orchestrators.py`）：註冊紀錄記 kind（`bg`＝`claude --bg` job、
`interactive`＝桌面 app 的 session），實例登記檔記綁定（最後一行＝現任）。這個檔只管實例與歸屬。

用法（給 shell 用）：
  instances.py current                 印出呼叫者所屬實例
  instances.py own <id>                派工後：寫 orch-owner.json＋標記（歸屬＝派它的 session 的實例；子 session 繼承）
  instances.py tag <id> [<instance>]   寫標記（預設 current）
  instances.py of <id>                 印出某 job 的實例
  instances.py list                    JSON 列出全部實例（已展開預設值）
"""
import json
import os
import re
import sys

TAG_FILE = "orch-instance"
DEFAULT_NAME = "work"

_NAME = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
_JID = re.compile(r"^[0-9a-f]{8}$")
_ANSI = re.compile(r"\x1b\[[0-9;]*m")

# 2026-10-03 以前散在各處的寫死值。改這裡＝改 `work` 的行為，必須維持與現況一致。
WORK_DEFAULTS = {
    "name": DEFAULT_NAME,
    "registry": "~/.claude/dispatch-orchestrators",
    "decisions_path": "~/.claude/panel-decisions.json",
    # 指標倉（orch-mail）一個實例一個目錄（2026-10-14：共用一個倉時 personal 的報告跑進 work 的收件匣）。
    # work 沿用原路徑，舊的讀者不必改；其他實例加上名字，與 decisions_path 同一個形狀。
    "mail_dir": "~/.claude/orch-mail",
    # 事件匯流（第 0／1a 期）同理：一個實例一個 DB，追蹤到的 ClickUp 留言、task 事件不跨實例。
    "bus_path": "~/.claude/event-bus.sqlite3",
    "panel_port": 8787,
    "term_port": 8788,
    "user_dir": "~/.cat-cafe-panel",
    # 角色素材（匯入的吉伊卡娃等）。所有實例預設共用 work 這份，不各複製一份。
    "worlds_dir": "~/.cat-cafe-panel/worlds",
    "root_cwd": "~/orchestrator",
    "max_workers": None,                      # None = 只受全機上限管
    "max_awaiting_human": None,               # None = 用 config capacity.max_awaiting_human（但只數本實例的）
    "watchdog_label": "com.leon.orch-watchdog",   # 沿用既有 label，避免同一支被兩個 watchdog 叫
    "panel_label": "com.leon.cat-panel.work",
}
_REQUIRED = ("name", "registry", "decisions_path", "panel_port", "term_port", "user_dir", "root_cwd")
_PATH_KEYS = ("registry", "decisions_path", "mail_dir", "bus_path", "user_dir", "worlds_dir", "root_cwd")
# 歸不到任何實例的信（寄件者不是 session、session 沒標記也不在任何登記檔）放這裡，等 Leon 看——**不猜**。
UNASSIGNED_MAIL_DIR = "~/.claude/orch-mail-unassigned"


class InstanceConfigError(ValueError):
    """設定檔讀得到但內容不對。**不 fallback**：靜默用錯實例比當場失敗更糟。"""


class UnknownInstance(KeyError):
    pass


def config_path():
    return os.path.expanduser(os.environ.get("ORCH_INSTANCES_FILE") or "~/.claude/orch-instances.json")


def jobs_dir():
    return os.path.expanduser(os.environ.get("ORCH_JOBS_DIR") or "~/.claude/jobs")


def caller_id(env=None):
    """呼叫者自己的 session id（8 碼）：`$CLAUDE_JOB_DIR` 的 basename（bg job）→ `$CLAUDE_CODE_SESSION_ID`
    （桌面 app 的互動 session 沒有 jobs 目錄）→ ""。"""
    env = os.environ if env is None else env
    own = os.path.basename((env.get("CLAUDE_JOB_DIR") or "").rstrip("/"))[:8]
    if _JID.match(own):
        return own
    own = str(env.get("CLAUDE_CODE_SESSION_ID") or "").strip()[:8]
    return own if _JID.match(own) else ""


ROOT_MARKER = "instance.json"


def chill_home():
    return os.path.expanduser(os.environ.get("CHILL_HOME") or "~/.chill-work")


def instance_root(name):
    """實例根目錄（DESIGN-instance-root §1；Leon 決策 790601746197）：~/.chill-work/instances/<name>/。"""
    return os.path.join(chill_home(), "instances", name)


def root_defaults(name):
    """實例根目錄底下的標準位置。data/ 要搬、state/ 不搬、config/ 是實例設定。"""
    root = instance_root(name)
    return {"root": root, "root_cwd": root,
            "registry": os.path.join(root, "data", "registry"),
            "decisions_path": os.path.join(root, "data", "decisions.json"),
            "mail_dir": os.path.join(root, "data", "orch-mail"),
            "bus_path": os.path.join(root, "data", "event-bus.sqlite3"),
            "memory_dir": os.path.join(root, "data", "memory"),
            "state_dir": os.path.join(root, "state"),
            "config_dir": os.path.join(root, "config")}


def has_root(name):
    """實例根目錄已建立（有 instance.json）＝預設路徑改用根目錄底下的；否則沿用舊的散落位置。"""
    return os.path.exists(os.path.join(instance_root(name), ROOT_MARKER))


def defaults_for(name):
    """預設值。實例根目錄已建立 → 用根目錄底下的標準位置；否則舊的散落位置（work 沿用 2026-10-03 以前的路徑，
    其他實例以名字分開）。設定檔裡明示的值永遠優先。"""
    base = _legacy_defaults(name)
    base.update(root=None, memory_dir=None, state_dir=None, config_dir=None)
    if has_root(name):
        base.update(root_defaults(name))
    return base


def _legacy_defaults(name):
    if name == DEFAULT_NAME:
        return dict(WORK_DEFAULTS)
    return {
        "name": name,
        "registry": f"~/.claude/dispatch-orchestrators-{name}",
        "decisions_path": f"~/.claude/panel-decisions-{name}.json",
        "mail_dir": f"~/.claude/orch-mail-{name}",
        "bus_path": f"~/.claude/event-bus-{name}.sqlite3",
        "user_dir": f"~/.cat-cafe-panel-{name}",
        "worlds_dir": WORK_DEFAULTS["worlds_dir"],
        "max_workers": None,
        "max_awaiting_human": None,
        "watchdog_label": f"com.leon.orch-watchdog.{name}",
        "panel_label": f"com.leon.cat-panel.{name}",
    }


def _validate_one(raw):
    if not isinstance(raw, dict):
        raise InstanceConfigError(f"實例必須是物件：{raw!r}")
    name = raw.get("name")
    if not isinstance(name, str) or not _NAME.match(name):
        raise InstanceConfigError(f"實例名不合法（小寫英數與 -，字母開頭，≤32）：{name!r}")
    spec = {**defaults_for(name), **raw}
    missing = [k for k in _REQUIRED if spec.get(k) in (None, "")]
    if missing:
        raise InstanceConfigError(f"實例 {name} 缺欄位：{', '.join(missing)}")
    for key in ("panel_port", "term_port"):
        port = spec[key]
        if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535:
            raise InstanceConfigError(f"實例 {name} 的 {key} 不合法：{port!r}")
    _validate_models(name, spec.get("models"))
    for key in ("max_workers", "max_awaiting_human"):
        mw = spec.get(key)
        if mw is not None and (not isinstance(mw, int) or isinstance(mw, bool) or mw < 0):
            raise InstanceConfigError(f"實例 {name} 的 {key} 必須是 ≥0 的整數或 null：{mw!r}")
    for key in _PATH_KEYS:
        if not isinstance(spec[key], str):
            raise InstanceConfigError(f"實例 {name} 的 {key} 必須是字串")
        spec[key] = os.path.expanduser(spec[key])
    for key in ("root", "memory_dir", "state_dir", "config_dir"):          # 只有實例根目錄建立後才有
        if spec.get(key) is not None:
            if not isinstance(spec[key], str):
                raise InstanceConfigError(f"實例 {name} 的 {key} 必須是字串或 null")
            spec[key] = os.path.expanduser(spec[key])
    return spec


ROLES = ("orchestrator", "worker", "ai_functions")
_MODEL = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\[\]-]{0,79}$")


def _validate_models(name, models):
    """實例的 models 覆寫：{角色: model 名}，角色只能是 ROLES；model 名照 CLI 接受的字元（例 sonnet、claude-opus-5-5[1m]）。"""
    if models is None:
        return
    if not isinstance(models, dict):
        raise InstanceConfigError(f"實例 {name} 的 models 必須是物件")
    for role, value in models.items():
        if role not in ROLES:
            raise InstanceConfigError(f"實例 {name} 的 models 有不認得的角色：{role!r}（只有 {', '.join(ROLES)}）")
        if value not in ("", None) and (not isinstance(value, str) or not _MODEL.match(value)):
            raise InstanceConfigError(f"實例 {name} 的 models.{role} 不合法：{value!r}")


def model(role, instance=None, specs=None):
    """這個角色要帶的 --model；"" ＝不帶（沿用使用者層 model）。順序：實例的 models 覆寫 → config models.<角色>。"""
    if role not in ROLES:
        raise ValueError(f"沒有這個角色：{role!r}")
    if instance:
        override = (get(instance, specs).get("models") or {}).get(role)
        if override:
            return override
    import config
    value = config.setting(f"models.{role}") or ""
    if value and not _MODEL.match(value):
        raise ValueError(f"config models.{role} 不合法：{value!r}")
    return value


def _check_unique(specs):
    for key in ("name", "registry", "decisions_path", "mail_dir", "bus_path", "user_dir"):
        seen = [s[key] for s in specs]
        dup = {v for v in seen if seen.count(v) > 1}
        if dup:
            raise InstanceConfigError(f"{key} 重複：{', '.join(sorted(map(str, dup)))}")
    ports = [p for s in specs for p in (s["panel_port"], s["term_port"])]
    dup = {p for p in ports if ports.count(p) > 1}
    if dup:
        raise InstanceConfigError(f"埠重複：{', '.join(map(str, sorted(dup)))}")


def load(path=None):
    """回實例清單（已套預設、展開路徑）。`work` 一定在第一個。"""
    path = path or config_path()
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return [_validate_one({"name": DEFAULT_NAME})]
    except (OSError, ValueError) as exc:
        raise InstanceConfigError(f"讀不到實例設定 {path}：{exc}") from exc
    raw_list = data.get("instances") if isinstance(data, dict) else None
    if not isinstance(raw_list, list):
        raise InstanceConfigError(f"{path} 需要 {{\"instances\": [...]}}")
    specs = [_validate_one(item) for item in raw_list]
    if DEFAULT_NAME not in {s["name"] for s in specs}:
        specs.insert(0, _validate_one({"name": DEFAULT_NAME}))
    specs.sort(key=lambda s: s["name"] != DEFAULT_NAME)
    _check_unique(specs)
    return specs


def get(name, specs=None):
    for spec in specs if specs is not None else load():
        if spec["name"] == name:
            return spec
    raise UnknownInstance(name)


def registry_ids(path):
    """登記檔：一行一個短 id，`#` 起是註解。讀不到＝空集合（與 capacity 舊行為一致）。"""
    try:
        with open(os.path.expanduser(path), encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except OSError:
        return set()
    return {s.split("#", 1)[0].strip()[:8] for s in lines if s.split("#", 1)[0].strip()}


def registry_order(path):
    """登記檔的 id，照檔案順序（最後一支＝現任）。"""
    try:
        with open(os.path.expanduser(path), encoding="utf-8") as handle:
            ids = [s.split("#", 1)[0].strip()[:8] for s in handle.read().splitlines() if s.split("#", 1)[0].strip()]
    except OSError:
        return []
    return [i for i in ids if _JID.match(i)]


def orchestrator_ids(specs=None):
    """所有實例的 orchestrator。容量計算要全部排除，不只自己那支。"""
    out = set()
    for spec in specs if specs is not None else load():
        out |= registry_ids(spec["registry"])
    return out


def _orchestrator_instance(jid, specs):
    for spec in specs:
        if jid in registry_ids(spec["registry"]):
            return spec["name"]
    return None


def current(env=None, specs=None):
    """呼叫者（launcher）所屬實例：CHILL_INSTANCE／ORCH_INSTANCE（寫錯名字就失敗，不默默歸 work）
    → cwd 在某個實例根目錄底下 → 呼叫者自己的 session（caller_id）在哪個實例的登記檔 → work。"""
    env = os.environ if env is None else env
    specs = specs if specs is not None else load()
    explicit = (env.get("CHILL_INSTANCE") or env.get("ORCH_INSTANCE") or "").strip()
    if explicit:
        get(explicit, specs)
        return explicit
    try:
        cwd = os.path.realpath(os.getcwd() if env is os.environ else (env.get("PWD") or "/"))
    except OSError:                                      # cwd 已被刪
        cwd = "/"
    for spec in specs:                                   # orchestrator 的 cwd＝實例根（DESIGN-instance-root §1）
        root = spec.get("root")
        if root and (cwd == os.path.realpath(root) or cwd.startswith(os.path.realpath(root) + os.sep)):
            return spec["name"]
    own = caller_id(env)
    if own:
        found = _orchestrator_instance(own, specs)
        if found:
            return found
    return DEFAULT_NAME


def _tag_path(jid):
    return os.path.join(jobs_dir(), jid, TAG_FILE)


def tag(jid, name, specs=None):
    """寫 `jobs/<id>/orch-instance`。id 與實例名都驗過才寫；原子替換。

    id 先剝 ANSI：`backgrounded · ESC[36m64dfe5b1ESC[39m` 用 awk 取欄位會連色碼一起拿到。"""
    jid = _ANSI.sub("", str(jid or "")).strip()[:8]
    if not _JID.match(jid):
        raise ValueError(f"不是 8 碼 job id：{jid!r}")
    get(name, specs)
    path = _tag_path(jid)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(name + "\n")
    os.replace(tmp, path)
    owner = read_owner(jid)
    if owner and owner["instance"] != name:        # 明示改派（Leon 手動 tag）：歸屬檔跟著改，否則它會蓋過標記
        write_owner(jid, {**owner, "instance": name}, specs)
    return path


OWNER_FILE = "orch-owner.json"


def current_orchestrator(name, specs=None):
    """實例的現任 orchestrator＝登記檔最後一個有效行（watchdog／面板同一個定義）。沒有回 ""。"""
    ids = registry_order(get(name, specs)["registry"])
    return ids[-1] if ids else ""


def read_owner(jid):
    """jobs/<id>/orch-owner.json → {instance, orchestrator, parent}；沒有或壞掉回 None。"""
    data = _read_json(os.path.join(jobs_dir(), str(jid)[:8], OWNER_FILE), None)
    if not isinstance(data, dict) or not _NAME.match(str(data.get("instance") or "")):
        return None
    return {"instance": data["instance"], "orchestrator": str(data.get("orchestrator") or "")[:8],
            "parent": str(data.get("parent") or "")[:8]}


def owner_for_caller(env=None, specs=None):
    """派工當下的歸屬（Leon 2026-10-15：「屬於 work 的 orchestrator assign 出去的 worker 應該只出現在那個對應的 panel」）。
    parent＝呼叫者自己的 session（`caller_id()`）。順序：
      parent 有 owner → 繼承它的 instance／orchestrator（manager／worker 再派出去的子 session 跟著父親）；
      parent 是某實例登記的 orchestrator → 那個實例、orchestrator＝parent；
      其他 → current()（ORCH_INSTANCE 或 work）與該實例現任 orchestrator。"""
    env = os.environ if env is None else env
    specs = specs if specs is not None else load()
    parent = caller_id(env)
    if parent:
        inherited = read_owner(parent)
        if inherited and inherited["instance"] in {s["name"] for s in specs}:
            return {**inherited, "parent": parent}
        inst = _orchestrator_instance(parent, specs)
        if inst:
            return {"instance": inst, "orchestrator": parent, "parent": parent}
    inst = current(env, specs)
    return {"instance": inst, "orchestrator": current_orchestrator(inst, specs), "parent": parent}


def write_owner(jid, owner, specs=None):
    jid = _ANSI.sub("", str(jid or "")).strip()[:8]
    if not _JID.match(jid):
        raise ValueError(f"不是 8 碼 job id：{jid!r}")
    get(owner["instance"], specs)
    path = os.path.join(jobs_dir(), jid, OWNER_FILE)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump({"instance": owner["instance"], "orchestrator": owner.get("orchestrator", ""),
                   "parent": owner.get("parent", "")}, handle, ensure_ascii=False)
    os.replace(tmp, path)
    return path


def own(jid, specs=None, env=None):
    """派工後（拿到 id）：寫 orch-owner.json 與 orch-instance 標記。回 owner。"""
    specs = specs if specs is not None else load()
    owner = owner_for_caller(env, specs)
    write_owner(jid, owner, specs)
    tag(jid, owner["instance"], specs)
    return owner


def read_tag(jid):
    try:
        with open(_tag_path(str(jid)[:8]), encoding="utf-8") as handle:
            value = handle.read().strip()
    except OSError:
        return None
    return value if _NAME.match(value) else None


def instance_of(jid, specs=None):
    """標記 → orchestrator 登記 → work。標記寫了不存在的實例名照實回傳（status 會列成孤兒）。"""
    jid = str(jid or "")[:8]
    tagged = read_tag(jid)
    if tagged:
        return tagged
    specs = specs if specs is not None else load()
    return _orchestrator_instance(jid, specs) or DEFAULT_NAME


_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")


def _read_json(path, default):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def sessions_of_name(name):
    """非 session id 的寄件者／收件者名字 → 可能的 session id（前 8 碼）集合。

    2026-10-15：rv8046 是 worker 的派工 slug（session c2a9c7f6），不是 session id，搬信時被放進待歸屬。
    依序收：dispatch 意向書的 slug、session 登記（~/.claude/sessions/*.json）裡**完全相同**的 name（例 orch-work）。"""
    name = str(name or "").strip()
    if not _SLUG.match(name):
        return set()
    intents = _read_json(os.path.expanduser(os.environ.get("ORCH_INTENT_FILE") or "~/.claude/dispatch-intent.json"), {})
    out = {str(k)[:8] for k, v in (intents.items() if isinstance(intents, dict) else [])
           if isinstance(v, dict) and v.get("slug") == name and _JID.match(str(k)[:8])}
    sdir = os.path.expanduser(os.environ.get("ORCH_SESSIONS_DIR") or "~/.claude/sessions")
    try:
        files = [f for f in os.listdir(sdir) if f.endswith(".json")]
    except OSError:
        files = []
    for f in files:
        rec = _read_json(os.path.join(sdir, f), {})
        sid = str(rec.get("sessionId") or "")[:8] if isinstance(rec, dict) else ""
        if isinstance(rec, dict) and rec.get("name") == name and _JID.match(sid):
            out.add(sid)
    return out


def _queued_instance(name):
    """還在佇列裡的 slug（還沒有 session）：佇列項記著它屬於哪個實例。"""
    qdir = os.path.expanduser(os.environ.get("ORCH_QUEUE_DIR") or "~/.claude/dispatch-queue")
    item = _read_json(os.path.join(qdir, f"{name}.json"), {}) if _SLUG.match(str(name or "")) else {}
    value = item.get("instance") if isinstance(item, dict) else None
    return value if isinstance(value, str) and _NAME.match(value) else None


_cache = {}


def _cached_json(path, default):
    """依 mtime 快取（面板每輪對幾百支 session 判歸屬，意向書 ~100 KB 不能每支讀一次）。"""
    try:
        mtime = os.stat(path).st_mtime
    except OSError:
        return default
    hit = _cache.get(path)
    if hit and hit[0] == mtime:
        return hit[1]
    value = _read_json(path, default)
    _cache[path] = (mtime, value)
    return value


def _intents():
    book = _cached_json(os.path.expanduser(os.environ.get("ORCH_INTENT_FILE") or "~/.claude/dispatch-intent.json"), {})
    return {str(k)[:8]: v for k, v in book.items() if isinstance(v, dict)} if isinstance(book, dict) else {}


def attribute(jid, specs=None, _depth=0):
    """session（8 碼）→ (實例或 None, 依據)。照順序、每一步都是資料、**不猜**（2026-10-15 orch-work 規格）：
      0 owner          jobs/<id>/orch-owner.json（2026-10-15 起派工時寫：instance／orchestrator／parent）
      1 tag            jobs/<id>/orch-instance（且是存在的實例）
      2 intent         派工意向書的 instance 欄（2026-10-15 起 record_intent 寫入）；或佇列項的 instance
      3 registry       出現在某個實例的 orchestrator 登記檔
      4 dispatched_by  意向書的 dispatched_by_session（派它的 orchestrator）→ 那支的實例（1–3）
        launched_by    某實例登記的 orchestrator 的 transcript 有 `backgrounded · <id>`（lineage.py）
      5 slug           同一個派工 slug 的其他 session 都歸同一個實例（不一致＝不知道）
    **刻意不用「開始時間早於 personal 實例出現」推成 work**：10-05 之前有一支沒登記的 personal orchestrator
    （週末私人專案；bb018a65、e7f2bd41 是它派的），那條規則會把它們錯歸 work——正是 Leon 回報的問題。
    都沒有 → (None, "")＝未歸屬。"""
    jid = str(jid or "")[:8]
    specs = specs if specs is not None else load()
    names = {s["name"] for s in specs}
    owner = read_owner(jid)
    if owner:
        return (owner["instance"], "owner") if owner["instance"] in names else (None, "")
    tagged = read_tag(jid)
    if tagged:
        return (tagged, "tag") if tagged in names else (None, "")
    intent = _intents().get(jid) or {}
    declared = (intent.get("owner") or {}).get("instance") if isinstance(intent.get("owner"), dict) else None
    declared = declared or intent.get("instance") or _queued_instance(intent.get("slug", ""))
    if declared in names:
        return declared, "intent"
    found = _orchestrator_instance(jid, specs)
    if found:
        return found, "registry"
    parent = str(intent.get("dispatched_by_session") or "")[:8]
    if _JID.match(parent) and parent != jid and _depth < 6:   # 子 session 繼承父親的歸屬（父親也照這套推）
        found = attribute(parent, specs, _depth + 1)[0]
        if found in names:
            return found, "dispatched_by"
    import lineage
    launched = lineage.children({s["name"]: registry_order(s["registry"]) for s in specs}).get(jid)
    if launched and launched[0] in names:
        return launched[0], "launched_by"
    slug = intent.get("slug")
    if slug and _SLUG.match(str(slug)):
        peers = {read_tag(s) or _orchestrator_instance(s, specs) for s in sessions_of_name(slug) if s != jid}
        peers.discard(None)
        if len(peers) == 1 and next(iter(peers)) in names:
            return peers.pop(), "slug"
    return None, ""


def instance_of_strict(jid, specs=None):
    """attribute() 的實例部分；**不退回 work**——給要「不知道就說不知道」的地方用
    （orch-mail 的歸屬：猜錯會把一個實例的報告送進另一個實例的收件匣；面板的未歸屬群組）。

    不是 session id 的名字（派工 slug、session 名稱）：經 sessions_of_name 換成 session 再判；佇列中的 slug 看佇列項；
    **對應到的 session 分屬不同實例＝不知道**（同一個 slug 被重複用過，9／412，2026-10-15 實查）。"""
    raw = _ANSI.sub("", str(jid or "")).strip()
    specs = specs if specs is not None else load()
    if not _JID.match(raw[:8]) or (len(raw) > 8 and raw[8] not in "-"):
        names = {s["name"] for s in specs}
        found = {instance_of_strict(sid, specs) for sid in sessions_of_name(raw)}
        queued = _queued_instance(raw)
        if queued in names:
            found.add(queued)
        found.discard(None)
        return found.pop() if len(found) == 1 else None
    return attribute(raw[:8], specs)[0]


def mail_dir(name, specs=None):
    """實例的指標倉目錄；name=None → 待歸屬目錄。"""
    if name is None:
        return os.path.expanduser(os.environ.get("ORCH_MAIL_UNASSIGNED_DIR") or UNASSIGNED_MAIL_DIR)
    return get(name, specs)["mail_dir"]


def filter_rows(rows, name, key="id", specs=None):
    """只留屬於 `name` 的列。回新清單，不改原本的。"""
    specs = specs if specs is not None else load()
    cache = {}

    def owner(row):
        jid = str(row.get(key) or "")[:8]
        if jid not in cache:
            cache[jid] = instance_of(jid, specs)
        return cache[jid]

    return [row for row in rows if owner(row) == name]


def quota(name, specs=None):
    return get(name, specs).get("max_workers")


def _main(argv):
    cmd = argv[1] if len(argv) > 1 else "current"
    if cmd == "current":
        print(current())
    elif cmd == "own" and len(argv) == 3:
        print(json.dumps(own(argv[2]), ensure_ascii=False))
    elif cmd == "tag" and len(argv) >= 3:
        print(tag(argv[2], argv[3] if len(argv) > 3 else current()))
    elif cmd == "of" and len(argv) == 3:
        print(instance_of(argv[2]))
    elif cmd == "list":
        print(json.dumps(load(), ensure_ascii=False, indent=2))
    else:
        print(__doc__, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    try:
        sys.exit(_main(sys.argv))
    except (InstanceConfigError, UnknownInstance, ValueError, OSError) as exc:
        print(f"instances: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(1)
