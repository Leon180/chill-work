#!/usr/bin/env python3
"""orchestrator 實例（instance）：每支 orchestrator 一套登記檔／決策檔／面板埠／worker group。

設定檔 `~/.claude/orch-instances.json`（`ORCH_INSTANCES_FILE` 可覆寫——**測試一律用暫存路徑**）。
**檔案不存在＝只有 `work` 一個實例，所有值等於 2026-10-03 以前寫死的那些**，行為完全不變。

worker 歸屬：派工的 launcher（dispatch.sh／orch.sh）在拿到 8 碼 id 後寫
`~/.claude/jobs/<id>/orch-instance`（一行實例名）。讀的時候：
  標記檔 → 出現在哪個實例的登記檔（orchestrator 自己）→ 都沒有就是 `work`。
沒有標記的舊 worker 一律歸 `work`——那正是它們被派出去時唯一存在的實例。

launcher 怎麼知道自己屬於哪個實例：`ORCH_INSTANCE` 環境變數 → 呼叫者自己的 job id
（`$CLAUDE_JOB_DIR` 的 basename）在哪個實例的登記檔裡 → `work`。
第二條讓 orchestrator 不必記得帶環境變數：它本來就登記在自己實例的登記檔。

用法（給 shell 用）：
  instances.py current                 印出呼叫者所屬實例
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


def defaults_for(name):
    """非 work 實例的預設值：全部以名字分開，與 work 不共用任何一個檔。"""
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
    mw = spec.get("max_workers")
    if mw is not None and (not isinstance(mw, int) or isinstance(mw, bool) or mw < 0):
        raise InstanceConfigError(f"實例 {name} 的 max_workers 必須是 ≥0 的整數或 null：{mw!r}")
    for key in _PATH_KEYS:
        if not isinstance(spec[key], str):
            raise InstanceConfigError(f"實例 {name} 的 {key} 必須是字串")
        spec[key] = os.path.expanduser(spec[key])
    return spec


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
    """呼叫者（launcher）所屬實例。`ORCH_INSTANCE` 寫錯名字就失敗，不默默歸 work。"""
    env = os.environ if env is None else env
    specs = specs if specs is not None else load()
    explicit = (env.get("ORCH_INSTANCE") or "").strip()
    if explicit:
        get(explicit, specs)
        return explicit
    own = os.path.basename((env.get("CLAUDE_JOB_DIR") or "").rstrip("/"))[:8]
    if _JID.match(own):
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
    return path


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


def instance_of_strict(jid, specs=None):
    """標記（且是存在的實例）→ orchestrator 登記 → None。**不退回 work**——給要「不知道就說不知道」的地方用
    （orch-mail 的歸屬：猜錯會把一個實例的報告送進另一個實例的收件匣）。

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
    jid = raw[:8]
    names = {s["name"] for s in specs}
    tagged = read_tag(jid)
    if tagged:
        return tagged if tagged in names else None
    return _orchestrator_instance(jid, specs)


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
