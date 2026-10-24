#!/usr/bin/env python3
"""orchestrator 註冊（Leon 2026-10-24：「orchestrator 是一個概念，可以被註冊到 chill-work」）。

一支 orchestrator＝一筆**註冊紀錄**＋實例登記檔裡的一行（**綁定**）：

- 紀錄（`~/.claude/orch-registrations.json`，`ORCH_REGISTRATIONS_FILE` 可覆寫）：
  `{<id8>: {id, kind, instance, name, session_uuid, host_session_id, registered_at, registered_by, retired_at}}`。
- 綁定＝實例登記檔（`instances` 的 `registry`）：一行一個 id，**最後一行＝現任**，面板用 `PANEL_ORCH_REGISTRY`
  綁它（一個 orchestrator 對一個面板）。watchdog、面板、hwmon、askguard、ctxguard、capacity 等約 20 個讀者只讀
  這個檔，所以它的格式不動：`register` 在最後加一行，`unregister` 把那一行改成註解。

kind 決定行為（`KINDS`，只在這裡定義）：

  | kind          | 註冊時怎麼認                                         | 信箱                         | watchdog respawn | 面板終端 |
  |---------------|------------------------------------------------------|------------------------------|------------------|----------|
  | `bg`          | `$CLAUDE_JOB_DIR`（`claude --bg` job）               | `~/.claude/jobs/<id>/inbox`  | 是               | attach   |
  | `interactive` | `$CLAUDE_CODE_SESSION_ID`＋sessions 檔 interactive   | `~/.claude/chill-inbox/<id>/`| 否               | 否       |

**沒有紀錄＝`bg`**：2026-10-24 以前的登記檔照舊運作；`backfill` 把登記檔裡的 id 補成 `bg` 紀錄（冪等）。
`interactive` 的信箱目錄由 `register` 建立——hooks（每次工具呼叫都跑，不能開 python）、hwmon_notify、
`dispatch.sh --tell`、`delivery.write_inbox` 都用「jobs 目錄 → chill-inbox 目錄」探測，與這裡的 kind 規則等價。

用法：
  orchestrators.py register <instance> [--force]   在要當 orchestrator 的 session 裡跑：註冊自己（kind 自動判斷）
  orchestrators.py unregister [<id>]               取消註冊（預設呼叫者自己）：登記檔那一行改成註解，紀錄記 retired_at
  orchestrators.py list                            所有紀錄（含登記檔裡還沒有紀錄的，標成 bg／implicit）
  orchestrators.py show <id>                       一筆紀錄（JSON）
  orchestrators.py can-respawn <id>                exit 0＝可以、1＝不可以、2＝讀不到（給 watchdog）
  orchestrators.py backfill [--dry-run]            登記檔裡沒有紀錄的 id 補成 bg
"""
import argparse
import contextlib
import fcntl
import json
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import instances  # noqa: E402

DEFAULT_KIND = "bg"
KINDS = {
    "bg": {"respawnable": True, "attachable": True, "inbox": "jobs"},
    "interactive": {"respawnable": False, "attachable": False, "inbox": "chill"},
}
APP_LINK_PREFIX = "claude://claude.ai/epitaxy/"
_JID = re.compile(r"^[0-9a-f]{8}$")
_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_HOST = re.compile(r"^local_[0-9a-f-]{36}$")
caller_id = instances.caller_id


class RegistrationError(ValueError):
    """註冊不成立（不是要的 session、綁在別的實例、現任還在…）。訊息直接給人看。"""


def registrations_file():
    return os.path.expanduser(os.environ.get("ORCH_REGISTRATIONS_FILE") or "~/.claude/orch-registrations.json")


def chill_inbox_root():
    """interactive 的信箱根目錄。`~/.claude/jobs/` 歸 Claude Code 管，不在那裡替互動 session 建目錄。"""
    return os.path.expanduser(os.environ.get("CHILL_INBOX_DIR") or "~/.claude/chill-inbox")


def sessions_dir():
    return os.path.expanduser(os.environ.get("ORCH_SESSIONS_DIR") or "~/.claude/sessions")


# ── 讀 ────────────────────────────────────────────────────
def load(path=None):
    """{id: 紀錄}。檔案不存在＝沒有任何紀錄（全部當 bg）；壞掉就 raise，不當成「沒有」。"""
    path = path or registrations_file()
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise RegistrationError(f"讀不到註冊檔 {path}：{exc}") from exc
    if not isinstance(data, dict):
        raise RegistrationError(f"註冊檔 {path} 必須是物件")
    return {k: v for k, v in data.items() if _JID.match(str(k)) and isinstance(v, dict)
            and v.get("kind") in KINDS}


def record(jid, regs=None):
    jid = str(jid or "")[:8]
    return (regs if regs is not None else load()).get(jid)


def kind_of(jid, regs=None):
    rec = record(jid, regs)
    return rec["kind"] if rec else DEFAULT_KIND


def can_respawn(jid, regs=None):
    return KINDS[kind_of(jid, regs)]["respawnable"]


def attachable(jid, regs=None):
    return KINDS[kind_of(jid, regs)]["attachable"]


def app_link(rec):
    host = str((rec or {}).get("host_session_id") or "")
    return APP_LINK_PREFIX + host if _HOST.match(host) else ""


def inbox_dir(jid, regs=None, jobs=None):
    """這支的信箱：interactive → chill-inbox/<id>/；bg（含沒有紀錄的）→ jobs/<id>/inbox，jobs/<id> 不在就 None。"""
    jid = str(jid or "")[:8]
    if not _JID.match(jid):
        return None
    if KINDS[kind_of(jid, regs)]["inbox"] == "chill":
        return os.path.join(chill_inbox_root(), jid)
    job = os.path.join(jobs or instances.jobs_dir(), jid)
    return os.path.join(job, "inbox") if os.path.isdir(job) else None


# ── 呼叫者是哪一種 session ─────────────────────────────────
def _read_json(path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _session_file(full, env):
    """`~/.claude/sessions/<pid>.json` 裡 sessionId＝full 的那一筆：先找 $CLAUDE_PID，再掃整個目錄。"""
    sdir = sessions_dir()
    pid = str(env.get("CLAUDE_PID") or "").strip()
    names = [f"{pid}.json"] if pid.isdigit() else []
    try:
        names += sorted(n for n in os.listdir(sdir) if n.endswith(".json"))
    except OSError:
        pass
    for name in names:
        rec = _read_json(os.path.join(sdir, name))
        if rec and rec.get("sessionId") == full:
            return rec
    return None


def detect(env=None):
    """呼叫者 → {id, kind, session_uuid, name, host_session_id}。認不出來就 RegistrationError。"""
    env = os.environ if env is None else env
    job = os.path.basename((env.get("CLAUDE_JOB_DIR") or "").rstrip("/"))[:8]
    if _JID.match(job):
        state = _read_json(os.path.join(instances.jobs_dir(), job, "state.json")) or {}
        uuid = str(state.get("sessionId") or "")
        return {"id": job, "kind": "bg", "session_uuid": uuid if _UUID.match(uuid) else "",
                "name": "", "host_session_id": ""}
    full = str(env.get("CLAUDE_CODE_SESSION_ID") or "").strip()
    if not _UUID.match(full):
        raise RegistrationError("認不出呼叫者：沒有 $CLAUDE_JOB_DIR（bg job）也沒有 $CLAUDE_CODE_SESSION_ID（桌面 app）")
    rec = _session_file(full, env)
    if rec is None:
        raise RegistrationError(f"{sessions_dir()} 找不到 session {full} 的登記檔")
    if rec.get("kind") != "interactive":
        raise RegistrationError(f"session {full[:8]} 的 kind 是 {rec.get('kind')!r}：沒有 $CLAUDE_JOB_DIR 的只能是 interactive")
    host = str(rec.get("hostSessionId") or env.get("CLAUDE_CODE_HOST_SESSION_ID") or "")
    return {"id": full[:8], "kind": "interactive", "session_uuid": full,
            "name": re.sub(r"[\r\n#]+", " ", str(rec.get("name") or "")).strip()[:80],
            "host_session_id": host if _HOST.match(host) else ""}


def _alive(jid, regs):
    """現任還在嗎（register 要不要擋）。保守：bg 看 jobs 目錄；interactive 看 sessions 登記的 pid。"""
    rec = record(jid, regs)
    if kind_of(jid, regs) == "bg":
        return os.path.isdir(os.path.join(instances.jobs_dir(), jid))
    uuid = (rec or {}).get("session_uuid") or ""
    sdir = sessions_dir()
    try:
        names = [n for n in os.listdir(sdir) if n.endswith(".json")]
    except OSError:
        return False
    for name in names:
        data = _read_json(os.path.join(sdir, name))
        if data and data.get("sessionId") == uuid and isinstance(data.get("pid"), int):
            try:
                os.kill(data["pid"], 0)
                return True
            except PermissionError:
                return True
            except OSError:
                return False
    return False


# ── 寫 ────────────────────────────────────────────────────
@contextlib.contextmanager
def _locked():
    path = registrations_file()
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path + ".lock", "a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _write_atomic(path, text):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    tmp = f"{path}.tmp{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(text)
    os.replace(tmp, path)


def _save(regs):
    _write_atomic(registrations_file(), json.dumps(regs, ensure_ascii=False, indent=2, sort_keys=True) + "\n")


def _read_text(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except FileNotFoundError:
        return ""


def _bind(spec, line):
    """登記檔最後加一行（原子：讀全文 → 加一行 → tmp＋replace）。檔案不存在就先寫標頭。"""
    path = spec["registry"]
    text = _read_text(path) or (f"# orchestrator 實例「{spec['name']}」的登記檔。一行一個短 id，最後一行＝現任。\n"
                                f"# 由 orchestrators.py register／unregister 維護；紀錄在 {registrations_file()}。\n")
    text = text if text.endswith("\n") else text + "\n"
    _write_atomic(path, text + line)


def _unbind(spec, jid, stamp):
    """登記檔裡 token＝jid 的行改成註解。回改了幾行。"""
    path = spec["registry"]
    lines = _read_text(path).splitlines()
    out, hit = [], 0
    for line in lines:
        token = line.split("#", 1)[0].strip()
        if token[:8] == jid:
            out.append(f"# {line.strip()}  # retired {stamp}")
            hit += 1
        else:
            out.append(line)
    if hit:
        _write_atomic(path, "\n".join(out) + "\n")
    return hit


def _stamp(now=None):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))


def register(instance, env=None, force=False, who=None, now=None, specs=None):
    """把呼叫者（或 `who`：spawn 傳進來的 {id, kind…}）註冊成 `instance` 的現任 orchestrator。
    回 (狀態, 紀錄)：狀態＝"registered"｜"unchanged"。拒絕時 RegistrationError。"""
    specs = specs if specs is not None else instances.load()
    spec = instances.get(instance, specs)
    who = dict(who) if who else detect(env)
    jid = who["id"]
    with _locked():
        regs = load()
        elsewhere = [s["name"] for s in specs if s["name"] != instance and jid in instances.registry_ids(s["registry"])]
        if elsewhere:
            raise RegistrationError(f"{jid} 已綁在 {'、'.join(elsewhere)}；一支 session 只能是一個實例的 orchestrator")
        current = instances.current_orchestrator(instance, specs)
        if current and current != jid and not force and _alive(current, regs):
            raise RegistrationError(f"{instance} 的現任 orchestrator {current} 還在；要交接給 {jid} 就加 --force")
        old = regs.get(jid) or {}
        rec = {"id": jid, "kind": who["kind"], "instance": instance,
               "name": who.get("name") or old.get("name") or "",
               "session_uuid": who.get("session_uuid") or old.get("session_uuid") or "",
               "host_session_id": who.get("host_session_id") or old.get("host_session_id") or "",
               "registered_at": old.get("registered_at") if current == jid and old else _stamp(now),
               "registered_by": who.get("registered_by") or "register", "retired_at": None}
        if KINDS[rec["kind"]]["inbox"] == "chill":
            os.makedirs(os.path.join(chill_inbox_root(), jid), exist_ok=True)
        if current == jid and old == rec:
            return "unchanged", rec
        _save({**regs, jid: rec})
        if current != jid:
            _bind(spec, f"{jid}  # {rec['kind']} orchestrator（register {rec['registered_at']}，{rec['name'] or '-'}）\n")
        return "registered", rec


def unregister(jid=None, env=None, now=None, specs=None):
    """取消註冊：登記檔裡那一行改成註解（現任因此退回前一行）、紀錄記 retired_at。不刪任何檔。回實例名。"""
    jid = str(jid or caller_id(env) or "")[:8]
    if not _JID.match(jid):
        raise RegistrationError("要給 8 碼 id（或在要取消的 session 裡跑）")
    specs = specs if specs is not None else instances.load()
    stamp = _stamp(now)
    with _locked():
        regs = load()
        hits = [s["name"] for s in specs if _unbind(s, jid, stamp)]
        if not hits and jid not in regs:
            raise RegistrationError(f"{jid} 沒有註冊、也不在任何實例的登記檔")
        if jid in regs:
            _save({**regs, jid: {**regs[jid], "retired_at": stamp}})
    return (hits or [regs[jid].get("instance")])[0]


def backfill(dry_run=False, now=None, specs=None):
    """登記檔裡還沒有紀錄的 id → bg 紀錄（2026-10-24 以前的 orchestrator 全是 bg job）。登記檔不動。回新增的紀錄。"""
    specs = specs if specs is not None else instances.load()
    with _locked():
        regs = load()
        added = {}
        for spec in specs:
            for jid in instances.registry_order(spec["registry"]):
                if jid in regs or jid in added:
                    continue
                added[jid] = {"id": jid, "kind": "bg", "instance": spec["name"], "name": "", "session_uuid": "",
                              "host_session_id": "", "registered_at": _stamp(now), "registered_by": "backfill",
                              "retired_at": None}
        if added and not dry_run:
            _save({**regs, **added})
    return list(added.values())


# ── CLI ───────────────────────────────────────────────────
def _rows(specs):
    regs = load()
    out = []
    for spec in specs:
        order = instances.registry_order(spec["registry"])
        for jid in order:
            rec = regs.get(jid) or {"id": jid, "kind": DEFAULT_KIND, "implicit": True}
            out.append({**rec, "instance": spec["name"], "current": jid == order[-1]})
    bound = {r["id"] for r in out}
    out += [{**r, "current": False} for jid, r in sorted(regs.items()) if jid not in bound]
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="orchestrators", description=__doc__.split("\n")[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    reg = sub.add_parser("register")
    reg.add_argument("instance")
    reg.add_argument("--force", action="store_true", help="現任還在也交接")
    unreg = sub.add_parser("unregister")
    unreg.add_argument("id", nargs="?")
    sub.add_parser("list")
    show = sub.add_parser("show")
    show.add_argument("id")
    cr = sub.add_parser("can-respawn")
    cr.add_argument("id")
    bf = sub.add_parser("backfill")
    bf.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    try:
        return _run(args)
    except (RegistrationError, instances.InstanceConfigError, instances.UnknownInstance) as exc:
        print(f"orchestrators: {exc}", file=sys.stderr)
        return 2


def _run(args):
    if args.cmd == "can-respawn":
        return 0 if can_respawn(args.id) else 1
    if args.cmd == "register":
        state, rec = register(args.instance, force=args.force)
        spec = instances.get(args.instance)
        print(f"{state}：{rec['id']}（{rec['kind']}）→ {args.instance}，登記檔 {spec['registry']}")
        box = inbox_dir(rec["id"])
        print(f"信箱   {box or '（bg job 的 jobs 目錄還沒建）'}")
        print(f"面板   http://localhost:{spec['panel_port']}/")
        if app_link(rec):
            print(f"app    {app_link(rec)}")
        return 0
    if args.cmd == "unregister":
        print(f"已取消註冊，{unregister(args.id)} 的現任退回登記檔前一行")
        return 0
    if args.cmd == "show":
        rec = record(args.id)
        print(json.dumps(rec or {"id": args.id[:8], "kind": DEFAULT_KIND, "implicit": True}, ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "backfill":
        added = backfill(dry_run=args.dry_run)
        for rec in added:
            print(f"{'[dry-run] ' if args.dry_run else ''}bg  {rec['id']}  → {rec['instance']}")
        print(f"{'會' if args.dry_run else '已'}補 {len(added)} 筆；登記檔不動")
        return 0
    for row in _rows(instances.load()):
        flag = "*" if row.get("current") else " "
        extra = "（沒有紀錄，當 bg）" if row.get("implicit") else (f"retired {row['retired_at']}" if row.get("retired_at") else "")
        print(f"{flag} {row['id']}  {row['kind']:<11} {row['instance']:<10} {row.get('name') or ''} {extra}".rstrip())
    return 0


if __name__ == "__main__":
    sys.exit(main())
