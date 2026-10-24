#!/usr/bin/env python3
"""orch-instance：建立／列出／檢查 orchestrator 實例。**只寫檔，從不 launchctl load。**

  orch-instance new <name> --root <cwd> --port <n> [--term-port <n>] [--max-workers <n>]
                    [--orch-id <8碼>] [--kind bg|desktop] [--force]
      寫進 ~/.claude/orch-instances.json、建登記檔（已存在就不動）、產生兩份 plist：
        <plist-dir>/com.leon.orch-watchdog.<name>.plist   （watchdog，每 10 分鐘；--kind desktop 不產生）
        <plist-dir>/com.leon.cat-panel.<name>.plist       （面板常駐，開機自動起）
      之後由人跑：launchctl bootstrap gui/$(id -u) <plist>
      --kind desktop：orchestrator 是桌面 app 的互動 session（不是 claude --bg job），由 adopt 登記，沒有 watchdog、不能 spawn。
  orch-instance adopt <name>
      在要當 orchestrator 的桌面 app session 裡跑：把自己（$CLAUDE_CODE_SESSION_ID）寫進 <name> 登記檔最後一行，
      建 ~/.claude/chill-inbox/<id>/ 當信箱（下一個回合結束時由 Stop hook 投遞）。只接受 --kind desktop 的實例。
  orch-instance list            每個實例的埠、登記檔、現任 orchestrator、plist 在不在
  orch-instance status          加上：worker 數（依實例標記）、面板埠有沒有人聽、launchd 有沒有載入
  orch-instance plist <name> [watchdog|panel] [--port N --label L]   印出 plist 內容（不寫檔）；--port 多開一個面板
  orch-instance spawn <name> [--dry-run] [--force] [--prompt-file <f>]
      起這個實例的 orchestrator（全新、乾淨：prompt 只有實例資訊，見 templates/orchestrator-prompt.md），
      id 寫進登記檔最後一行並標記實例。現任還在（agents 查得到、不是 stopped）就不另起。
      **這是唯一會起 session 的子命令**；new 不會。

new 也會在 ~/.cat-cafe-panel/default-pick.json 不存在時寫入吉伊卡娃組合（所有實例共用；已存在不動）。

路徑覆寫（測試一律用暫存）：ORCH_INSTANCES_FILE、ORCH_JOBS_DIR、ORCH_SESSIONS_DIR、CHILL_INBOX_DIR、
ORCH_PLIST_DIR（預設 ~/Library/LaunchAgents）、ORCH_DISPATCH_DIR（instances.py 所在，預設 v1 lib）。
"""
import argparse
import json
import os
import plistlib
import re
import shutil
import socket
import subprocess
import sys
import time

V2_DIR = os.path.dirname(os.path.abspath(__file__))
# 面板是 repo 裡的相鄰目錄。用 realpath：方案 A 下 ~/orchestrator 是指向 <repo>/orchestrator 的 symlink，
# abspath 只會把 ~/orchestrator/.. 正規化成 ~，得到不存在的 ~/panel（askguard 同理用 realpath）。
PANEL_DIR = os.path.expanduser(os.environ.get("ORCH_PANEL_DIR") or os.path.normpath(
    os.path.join(os.path.dirname(os.path.realpath(__file__)), os.pardir, "panel")))
LAUNCH_PATH = "{home}/.local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
PROMPT_TEMPLATE = os.path.join(V2_DIR, "templates", "orchestrator-prompt.md")


def _release_rel():
    """本檔在 ~/.chill-work/releases/<ver>/ 裡 → 回 (chill_home, True)；否則 (chill_home, False)。"""
    chill = os.path.expanduser(os.environ.get("CHILL_HOME") or "~/.chill-work")
    releases = os.path.realpath(os.path.join(chill, "releases"))
    return chill, os.path.realpath(__file__).startswith(releases + os.sep)


def watchdog_script():
    """plist 裡的 watchdog 路徑。release 裡 → ~/.chill-work/current/orchestrator/watchdog.sh（R7：切換版本不必重產 plist）。"""
    chill, inside = _release_rel()
    return os.path.join(chill, "current", "orchestrator", "watchdog.sh") if inside else os.path.join(V2_DIR, "watchdog.sh")


def orch_dir_for(name):
    """orchestrator prompt 裡的引擎工具目錄（orch.sh／orch_mail.py／wake_queue.py）。release 裡 → ~/.chill-work/current-<實例>/orchestrator；
    否則本檔所在目錄。以前寫死 ~/orchestrator：引擎切到 release 後那裡只剩工作區，裡面的舊程式碼不該再被呼叫。"""
    chill, inside = _release_rel()
    return os.path.join(chill, f"current-{name}", "orchestrator") if inside else V2_DIR


def panel_dir_for(name):
    """plist 裡的面板目錄。release 裡 → ~/.chill-work/current-<實例>/panel（DESIGN-release-deploy §5 選項 C 的 canary 連結）。
    ORCH_PANEL_DIR 明示時照用。"""
    chill, inside = _release_rel()
    if inside and not os.environ.get("ORCH_PANEL_DIR"):
        return os.path.join(chill, f"current-{name}", "panel")
    return PANEL_DIR

# 吉伊卡娃組合。與面板 panel_default_pick.CHIIKAWA 相同（＝panel.html 的 THEME_PICKS.meadow
# 加上選「淡綠草地小天地」時補的 mixed／三人組）。兩個 repo 各一份，改的話兩邊一起改。
CHIIKAWA_PICK = {
    "actor": "chiikawa-motion-v1",
    "props": "meadow",
    "scene": "meadow",
    "relations": "meadow",
    "actorMode": "mixed",
    "actorPool": ["chiikawa-motion-v1", "hachiware-motion-v1", "usagi-motion-v1"],
}


def default_pick_path():
    """所有實例共用的伺服端預設組合（面板的 PANEL_DEFAULT_PICK_PATH 預設也是這裡）。"""
    return os.path.expanduser(os.environ.get("PANEL_DEFAULT_PICK_PATH") or "~/.cat-cafe-panel/default-pick.json")


def ensure_default_pick():
    """不存在才寫吉伊卡娃；已存在（含 Leon 改過的）一律不動。"""
    path = default_pick_path()
    if os.path.exists(path):
        return "exists"
    text = json.dumps(CHIIKAWA_PICK, ensure_ascii=False, indent=2) + "\n"
    return _write_if_changed(path, text.encode())


def _dispatch_dir():
    explicit = os.environ.get("ORCH_DISPATCH_DIR")
    if explicit:
        return os.path.expanduser(explicit)
    sys.path.insert(0, V2_DIR)
    import config
    return config.V1_LIB


def _instances():
    path = _dispatch_dir()
    if path not in sys.path:
        sys.path.insert(0, path)
    import instances
    return instances


def plist_dir():
    return os.path.expanduser(os.environ.get("ORCH_PLIST_DIR") or "~/Library/LaunchAgents")


def _base_env():
    home = os.path.expanduser("~")
    # USER：claude auth status／agents 要靠它讀鑰匙圈（watchdog plist 2026-09-11 實測）
    return {"PATH": LAUNCH_PATH.format(home=home), "USER": os.environ.get("USER") or os.path.basename(home),
            "HOME": home}


def watchdog_plist(spec, log_dir="/tmp", script=None):
    """與既有 com.leon.orch-watchdog 同形；差別只在 label、ORCH_INSTANCE、ORCH_REGISTRY、log 檔。
    script：明示 watchdog.sh 的路徑（release/converge.py 用它算「裝在 release 上時」的期望值）。"""
    env = {**_base_env(), "ORCH_INSTANCE": spec["name"], "ORCH_REGISTRY": spec["registry"]}
    log = os.path.join(log_dir, f"orch-watchdog.{spec['name']}.log")
    return {
        "Label": spec["watchdog_label"],
        # 不用 bash -lc：login shell 會載入 gvm 覆寫的 cd（RETRACTIONS.md R13）
        "ProgramArguments": ["/bin/bash", script or watchdog_script()],
        "EnvironmentVariables": env,
        "StartInterval": 600,
        "StandardOutPath": log,
        "StandardErrorPath": log,
        "RunAtLoad": True,
    }


def panel_plist(spec, python=None, port=None, label=None, panel_dir=None):
    """面板常駐。KeepAlive 只在非正常結束時重起：正常 exit（例如人為停掉）不會被拉回來。
    PANEL_HEADLESS=1：開機時不要自己開瀏覽器。

    port／label：同一實例多開一個面板（例如 work 在 8787 之外的 8799）。這時 term port＝port+1，
    log 與追蹤目錄都另外分開，兩個面板不搶同一份 log 和追蹤鎖。
    panel_dir：明示面板目錄（release/converge.py 用它算期望值）；沒給照 panel_dir_for()。
    刻意不設 DISPATCH_DIR：面板用 realpath 找相鄰的 dispatch，把行程釘在啟動那一版（DESIGN-release-deploy R4）。"""
    python = python or shutil.which("python3") or "/usr/bin/python3"
    panel_port = port or spec["panel_port"]
    term_port = port + 1 if port else spec["term_port"]
    env = {**_base_env(),
           "PANEL_ORCH_INSTANCE": spec["name"],
           "PANEL_PORT": str(panel_port),
           "PANEL_TERM_PORT": str(term_port),
           "PANEL_ORCH_REGISTRY": spec["registry"],
           "PANEL_DECISIONS_PATH": spec["decisions_path"],
           "PANEL_USER_DIR": spec["user_dir"],
           # 角色素材與預設組合：所有實例共用一份（開起來就是吉伊卡娃，不必各自設定）
           "PANEL_WORLDS_DIR": spec["worlds_dir"],
           "PANEL_DEFAULT_PICK_PATH": default_pick_path(),
           "PANEL_HEADLESS": "1",
           # 隔離稽核 #2（2026-10-15）：以前沒產生這兩個，8790 要手動補，否則 personal 的信寫進 work 的倉
           "CHILL_INSTANCE": spec["name"],
           "ORCH_MAIL_DIR": spec["mail_dir"],
           "EVENT_BUS_DB": spec["bus_path"]}
    log = os.path.join(spec["user_dir"], f"panel-{port}.log" if port else "panel.log")
    if port:
        env["PANEL_TRACKING_DIR"] = os.path.join(spec["user_dir"], f"tracking-{port}")
    panel_dir = panel_dir or panel_dir_for(spec["name"])
    return {
        "Label": label or spec["panel_label"],
        "ProgramArguments": [python, os.path.join(panel_dir, "panel.py")],
        "WorkingDirectory": panel_dir,
        "EnvironmentVariables": env,
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ThrottleInterval": 30,
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }


def plist_paths(spec, directory=None):
    directory = directory or plist_dir()
    return {"watchdog": os.path.join(directory, spec["watchdog_label"] + ".plist"),
            "panel": os.path.join(directory, spec["panel_label"] + ".plist")}


def _write_if_changed(path, data):
    """回 'created'／'updated'／'unchanged'。同內容不重寫（可重複執行）。"""
    try:
        with open(path, "rb") as handle:
            if handle.read() == data:
                return "unchanged"
        state = "updated"
    except FileNotFoundError:
        state = "created"
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, "wb") as handle:
        handle.write(data)
    os.replace(tmp, path)
    return state


def _read_config(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return {"instances": []}


def upsert_instance(entry, force=False):
    """把實例寫進設定檔。同名且內容不同 → 要 --force。回 (狀態, 設定檔路徑)。"""
    inst = _instances()
    path = inst.config_path()
    data = _read_config(path)
    items = list(data.get("instances") or [])
    existing = next((x for x in items if x.get("name") == entry["name"]), None)
    if existing == entry:
        return "unchanged", path
    if existing is not None and not force:
        raise SystemExit(f"實例 {entry['name']} 已存在且內容不同；確定要覆蓋就加 --force\n"
                         f"  現有：{json.dumps(existing, ensure_ascii=False)}")
    items = [x for x in items if x.get("name") != entry["name"]] + [entry]
    candidate = {**data, "instances": items}
    _validate_candidate(inst, candidate)
    text = json.dumps(candidate, ensure_ascii=False, indent=2) + "\n"
    return _write_if_changed(path, text.encode()), path


def _validate_candidate(inst, candidate):
    """寫之前先用 instances.load 驗一次——寫出去才發現壞掉，派工就全停了。"""
    probe = inst.config_path() + f".probe{os.getpid()}"
    with open(probe, "w", encoding="utf-8") as handle:
        json.dump(candidate, handle)
    try:
        inst.load(probe)
    except inst.InstanceConfigError as exc:
        raise SystemExit(f"設定不合法，未寫入：{exc}")
    finally:
        os.remove(probe)


def ensure_registry(spec, orch_id=None):
    path = spec["registry"]
    if os.path.exists(path):
        if orch_id and orch_id not in _instances().registry_ids(path):
            return f"exists（未含 {orch_id}，不自動改；要換班請手動加一行）"
        return "exists"
    header = (f"# orchestrator 實例「{spec['name']}」的登記檔。一行一個短 id，最後一行＝現任。\n"
              f"# 不要把這裡的 id 寫進其他實例的登記檔（watchdog／面板以最後一行判定現任）。\n")
    body = header + (f"{orch_id}  # {spec['name']} orchestrator\n" if orch_id else "")
    _write_if_changed(path, body.encode())
    return "created"


def cmd_new(args):
    inst = _instances()
    if args.name == inst.DEFAULT_NAME:
        raise SystemExit("work 是內建實例（預設值＝現況），不用 new；它的 watchdog 沿用既有的 com.leon.orch-watchdog")
    if args.orch_id and not inst._JID.match(args.orch_id):
        raise SystemExit(f"--orch-id 必須是 8 碼 hex：{args.orch_id!r}")
    entry = {"name": args.name, "root_cwd": args.root, "panel_port": args.port,
             "term_port": args.term_port or args.port + 1}
    if args.max_workers is not None:
        entry["max_workers"] = args.max_workers
    desktop = args.kind == "desktop"
    if desktop:
        entry["orchestrator_kind"] = "desktop"
    state, cfg = upsert_instance(entry, force=args.force)
    spec = inst.get(args.name)
    print(f"設定檔 {cfg}：{state}")
    print(f"登記檔 {spec['registry']}：{ensure_registry(spec, args.orch_id)}")
    print(f"預設角色 {default_pick_path()}：{ensure_default_pick()}")
    os.makedirs(spec["user_dir"], exist_ok=True)
    paths = plist_paths(spec)
    kinds = ("panel",) if desktop else ("panel", "watchdog")       # 互動 session 不能 respawn：desktop 沒有 watchdog
    builders = {"watchdog": watchdog_plist, "panel": panel_plist}
    for kind in reversed(kinds):
        print(f"plist  {paths[kind]}：{_write_if_changed(paths[kind], plistlib.dumps(builders[kind](spec)))}")
    print("\n未載入任何東西、也沒有起 orchestrator。要啟用：")
    if desktop:
        print(f"  在要當 orchestrator 的桌面 app session 裡跑：python3 {os.path.join(V2_DIR, 'orch_instance.py')} adopt {args.name}")
    else:
        print(f"  python3 {os.path.join(V2_DIR, 'orch_instance.py')} spawn {args.name}")
    for kind in kinds:
        print(f"  launchctl bootstrap gui/$(id -u) {paths[kind]}")
    return 0


def _current_orch(spec):
    ids = []
    try:
        with open(spec["registry"], encoding="utf-8") as handle:
            ids = [s.split("#", 1)[0].strip()[:8] for s in handle if s.split("#", 1)[0].strip()]
    except OSError:
        pass
    return ids[-1] if ids else None


def cmd_list(_args):
    for spec in _instances().load():
        paths = plist_paths(spec)
        have = ",".join(k for k, p in paths.items() if os.path.exists(p)) or "-"
        quota = "-" if spec.get("max_workers") is None else spec["max_workers"]
        print(f"{spec['name']:<10} panel {spec['panel_port']}/{spec['term_port']}  quota {quota}  "
              f"orch {_current_orch(spec) or '-'}  plist {have}  registry {spec['registry']}")
    return 0


def _port_open(port):
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def _launchd_loaded(label):
    try:
        rc = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{label}"],
                            capture_output=True, timeout=10).returncode
    except (OSError, subprocess.SubprocessError):
        return None
    return rc == 0


def _worker_counts(inst, specs):
    """依實例標記數 background session（排除 orchestrator）。數不到回 None。"""
    try:
        raw = subprocess.run(["claude", "agents", "--json", "--all"],
                             capture_output=True, text=True, timeout=30).stdout
        rows = json.loads(raw)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    rows = rows if isinstance(rows, list) else rows.get("agents") or []
    orch = inst.orchestrator_ids(specs)
    counts = {}
    for row in rows:
        jid = str(row.get("id") or "")[:8]
        if row.get("kind") != "background" or jid in orch:
            continue
        name = inst.instance_of(jid, specs)
        state = str(row.get("state") or "").lower()
        bucket = counts.setdefault(name, {"total": 0, "working": 0})
        bucket["total"] += 1
        bucket["working"] += state in ("working", "busy")
    return counts


def cmd_status(_args):
    inst = _instances()
    specs = inst.load()
    counts = _worker_counts(inst, specs)
    known = {s["name"] for s in specs}
    for spec in specs:
        c = (counts or {}).get(spec["name"], {"total": 0, "working": 0})
        workers = "數不到" if counts is None else f"{c['working']} working / {c['total']} 支"
        print(f"{spec['name']:<10} orch {_current_orch(spec) or '-'}  workers {workers}  "
              f"panel :{spec['panel_port']} {'聽著' if _port_open(spec['panel_port']) else '沒人聽'}  "
              f"launchd watchdog={_launchd_loaded(spec['watchdog_label'])} panel={_launchd_loaded(spec['panel_label'])}")
    for orphan in sorted(set(counts or {}) - known):
        print(f"⚠️ 標記指向不存在的實例「{orphan}」：{counts[orphan]['total']} 支（任何面板都看不到它們）")
    return 0


def _agent_state(jid):
    """`claude agents` 裡這支的 state；查無回 None，數不到丟 RuntimeError（不要假裝知道）。"""
    try:
        raw = subprocess.run([_claude_bin(), "agents", "--json", "--all"],
                             capture_output=True, text=True, timeout=30).stdout
        rows = json.loads(raw)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"claude agents 讀不到：{exc}") from exc
    rows = rows if isinstance(rows, list) else rows.get("agents") or []
    for row in rows:
        if str(row.get("id") or "")[:8] == jid:
            return str(row.get("state") or "?").lower()
    return None


def _claude_bin():
    return os.environ.get("CLAUDE_BIN") or "claude"


def render_prompt(spec, template=None):
    with open(template or PROMPT_TEMPLATE, encoding="utf-8") as handle:
        text = handle.read()
    for key in ("name", "root_cwd", "panel_port", "registry", "decisions_path"):
        text = text.replace("{" + key + "}", str(spec[key]))
    return text.replace("{orch_dir}", orch_dir_for(spec["name"]))


def orchestrator_settings(spec):
    """實例根目錄建立後：orchestrator 的 --settings 檔（DESIGN-instance-root §3.1）。
    autoMemoryDirectory 指到 <root>/data/memory——memory 跟著實例走，不跟 cwd 編碼的 ~/.claude/projects/… 走。
    沒有實例根目錄（舊的散落位置）→ None，照舊不帶 --settings。回 (路徑或 None)。"""
    if not spec.get("memory_dir") or not spec.get("config_dir"):
        return None
    os.makedirs(spec["config_dir"], exist_ok=True)
    os.makedirs(spec["memory_dir"], exist_ok=True)
    path = os.path.join(spec["config_dir"], "orchestrator-settings.json")
    _write_if_changed(path, (json.dumps({"autoMemoryDirectory": spec["memory_dir"]}, ensure_ascii=False, indent=2)
                             + "\n").encode())
    return path


def launch_argv(spec, prompt):
    label = f"orch-{spec['name']}"
    settings = orchestrator_settings(spec)
    return [_claude_bin(), "--bg", "--remote-control", label, "-n", label,
            *(["--settings", settings] if settings else []), prompt]


def _launch_orchestrator(spec, prompt):
    """起一支 bg session 當這個實例的 orchestrator，回 8 碼 id。CHILL_INSTANCE 帶進它的環境：它跑的每個工具都知道自己是誰。"""
    out = subprocess.run(launch_argv(spec, prompt), cwd=spec["root_cwd"], capture_output=True, text=True, timeout=120,
                         env={**os.environ, "CHILL_INSTANCE": spec["name"]})
    text = re.sub(r"\x1b\[[0-9;]*m", "", (out.stdout or "") + (out.stderr or ""))
    found = re.search(r"backgrounded\W+([0-9a-f]{8})", text)
    if not found:
        raise SystemExit(f"沒有拿到 session id（rc={out.returncode}）：\n{text[-800:]}")
    return found.group(1)


def cmd_spawn(args):
    """起這個實例的 orchestrator：全新、乾淨（prompt 只有實例資訊，不帶任何其他實例的脈絡）。
    現任還在（agents 查得到且不是 stopped）就不另起，除非 --force。"""
    inst = _instances()
    spec = inst.get(args.name)
    if spec.get("orchestrator_kind") == "desktop":
        raise SystemExit(f"{args.name} 的 orchestrator 是桌面 app 的互動 session，不能 spawn；"
                         f"在那個 session 裡跑：orch_instance.py adopt {args.name}")
    current = _current_orch(spec)
    state = _agent_state(current) if current else None
    if current and state not in (None, "stopped") and not args.force:
        print(f"現任 {current} 還在（state={state}），不另起；要換掉就加 --force")
        return 0
    prompt = render_prompt(spec, args.prompt_file)
    if args.dry_run:
        print(f"[dry-run] 會在 {spec['root_cwd']} 起 orch-{spec['name']}，prompt {len(prompt)} 字：\n{prompt}")
        return 0
    os.makedirs(spec["root_cwd"], exist_ok=True)
    jid = _launch_orchestrator(spec, prompt)
    line = f"{jid}  # {spec['name']} orchestrator（orch-instance spawn {time.strftime('%F %T')}）\n"
    try:
        with open(spec["registry"], "rb") as handle:
            ends_clean = handle.read().endswith(b"\n") or handle.tell() == 0
    except FileNotFoundError:
        ends_clean = True
    with open(spec["registry"], "a", encoding="utf-8") as handle:
        handle.write(("" if ends_clean else "\n") + line)
    inst.tag(jid, spec["name"], [spec])
    print(f"已起 {jid}，寫進 {spec['registry']} 最後一行，並標記為 {spec['name']}")
    return 0


def _sessions_dir():
    return os.path.expanduser(os.environ.get("ORCH_SESSIONS_DIR") or "~/.claude/sessions")


def _read_session(path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def interactive_self(env=None):
    """呼叫者是桌面 app 的互動 session 嗎？是 → 回它在 ~/.claude/sessions/ 的登記（dict）；不是 → SystemExit 說明原因。
    先找 $CLAUDE_PID 那一份，找不到再掃整個目錄比對 sessionId。"""
    env = os.environ if env is None else env
    full = str(env.get("CLAUDE_CODE_SESSION_ID") or "").strip()
    if not re.match(r"^[0-9a-f]{8}-", full):
        raise SystemExit("adopt 要在桌面 app 的 session 裡跑（沒有 $CLAUDE_CODE_SESSION_ID）")
    if env.get("CLAUDE_JOB_DIR"):
        raise SystemExit("這是 claude --bg job（有 $CLAUDE_JOB_DIR），不是互動 session；bg orchestrator 用 spawn")
    sdir = _sessions_dir()
    pid = str(env.get("CLAUDE_PID") or "").strip()
    candidates = [os.path.join(sdir, f"{pid}.json")] if pid.isdigit() else []
    try:
        candidates += sorted(os.path.join(sdir, f) for f in os.listdir(sdir) if f.endswith(".json"))
    except OSError:
        pass
    rec = next((r for r in map(_read_session, candidates) if r and r.get("sessionId") == full), None)
    if rec is None:
        raise SystemExit(f"{_sessions_dir()} 找不到 session {full} 的登記檔")
    if rec.get("kind") != "interactive":
        raise SystemExit(f"session {full[:8]} 的 kind 是 {rec.get('kind')!r}，不是 interactive")
    return rec


def _append_registry(spec, line):
    """原子地把一行加在登記檔最後（讀全文 → 加一行 → tmp＋os.replace）。登記檔不存在就先建標頭。"""
    ensure_registry(spec)
    with open(spec["registry"], encoding="utf-8") as handle:
        text = handle.read()
    text = text if not text or text.endswith("\n") else text + "\n"
    return _write_if_changed(spec["registry"], (text + line).encode())


def cmd_adopt(args):
    """把呼叫者（桌面 app 的互動 session）登記成 desktop 實例的現任 orchestrator。可重複執行。"""
    inst = _instances()
    specs = inst.load()
    spec = inst.get(args.name, specs)
    if spec.get("orchestrator_kind") != "desktop":
        raise SystemExit(f"{args.name} 不是 desktop 實例（orchestrator_kind={spec.get('orchestrator_kind')!r}）；"
                         "只有 new --kind desktop 建的實例能 adopt，避免搶走 bg orchestrator 的面板")
    rec = interactive_self()
    jid = rec["sessionId"][:8]
    if os.path.isdir(os.path.join(inst.jobs_dir(), jid)):
        raise SystemExit(f"{jid} 有 jobs 目錄（bg job），不是桌面 app 的互動 session")
    elsewhere = [s["name"] for s in specs if s["name"] != spec["name"] and jid in inst.registry_ids(s["registry"])]
    if elsewhere:
        raise SystemExit(f"{jid} 已登記在 {'、'.join(elsewhere)} 的登記檔；一支 session 只能是一個實例的 orchestrator")
    box = os.path.join(inst.chill_inbox_root(), jid)
    os.makedirs(box, exist_ok=True)
    if _current_orch(spec) == jid:
        print(f"{jid} 已經是 {spec['name']} 的現任 orchestrator（{spec['registry']} 最後一行）")
    else:
        label = re.sub(r"[\r\n#]+", " ", str(rec.get("name") or "")).strip()[:80]
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        _append_registry(spec, f"{jid}  # desktop orchestrator（adopt {stamp}，{label or '-'}）\n")
        print(f"已登記 {jid}：寫進 {spec['registry']} 最後一行")
    print(f"信箱   {box}（下一個回合結束時由 Stop hook 投遞）")
    print(f"面板   http://localhost:{spec['panel_port']}/")
    host = str(rec.get("hostSessionId") or "")
    if host:
        print(f"app    claude://claude.ai/epitaxy/{host}")
    return 0


def cmd_plist(args):
    spec = _instances().get(args.name)
    if args.kind == "watchdog" and (args.port or args.label):
        raise ValueError("--port／--label 只用在 panel")
    data = watchdog_plist(spec) if args.kind == "watchdog" else panel_plist(spec, port=args.port, label=args.label)
    sys.stdout.write(plistlib.dumps(data).decode())
    return 0


def _parser():
    parser = argparse.ArgumentParser(prog="orch-instance", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="cmd", required=True)
    new = sub.add_parser("new")
    new.add_argument("name")
    new.add_argument("--root", required=True)
    new.add_argument("--port", type=int, required=True)
    new.add_argument("--term-port", type=int)
    new.add_argument("--max-workers", type=int)
    new.add_argument("--orch-id")
    new.add_argument("--kind", choices=("bg", "desktop"), default="bg",
                     help="desktop：orchestrator 是桌面 app 的互動 session（adopt 登記；沒有 watchdog）")
    new.add_argument("--force", action="store_true")
    adopt = sub.add_parser("adopt")
    adopt.add_argument("name")
    sub.add_parser("list")
    sub.add_parser("status")
    spawn = sub.add_parser("spawn")
    spawn.add_argument("name")
    spawn.add_argument("--prompt-file")
    spawn.add_argument("--force", action="store_true")
    spawn.add_argument("--dry-run", action="store_true")
    pl = sub.add_parser("plist")
    pl.add_argument("name")
    pl.add_argument("kind", nargs="?", default="panel", choices=("watchdog", "panel"))
    pl.add_argument("--port", type=int, help="同一實例多開一個面板的 port（term port＝port+1）")
    pl.add_argument("--label", help="多開面板的 launchd label")
    return parser


def main(argv=None):
    args = _parser().parse_args(argv)
    handler = {"new": cmd_new, "list": cmd_list, "status": cmd_status, "plist": cmd_plist,
               "spawn": cmd_spawn, "adopt": cmd_adopt}[args.cmd]
    try:
        return handler(args)
    except (ValueError, KeyError, RuntimeError) as exc:
        print(f"orch-instance: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
