#!/usr/bin/env python3
"""converge：比對這台機器的實際狀態與 repo 定義的期望狀態，apply 把差異修回去。

  converge.py check [--instance <實例>] [--json]
  converge.py apply [--instance <實例>] [--dry-run] [--json]     （做法見 converge_apply.py）

每一列 {area, instance, item, status, detail}：
  ok        符合
  drift     不符，而且在這一期範圍內 → exit 1
  deferred  已知、刻意留到下一期（work 實例沒寫 panel_port 時的 8787 面板）→ 列出，不算失敗
drift 列可以帶 fix：{op: link|marketplace|plugin|plist|load|manual, …}，apply 只做這些；manual 是只能由人做的（附提示）。

期望值一律是「裝在 release 上時」該有的樣子（current-<實例>/panel、current/orchestrator），不管這支從哪裡跑。
根目錄 CHILL_HOME；plist 目錄 ORCH_PLIST_DIR；實例 ORCH_INSTANCES_FILE；launchctl 可換（CHILL_LAUNCHCTL）。
不叫 reconcile：dispatch/reconcile.py 是看板。
"""
import argparse
import json
import os
import plistlib
import shlex
import subprocess
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(REPO, "orchestrator"))
import converge_plugins  # noqa: E402
import orch_instance  # noqa: E402
import rel_layout  # noqa: E402

# 使用者層 ~/.claude/settings.json 必須引用、而且檔案必須存在的 hook（live 2026-10-14 實讀；graft 的不歸 chill 管）。
# dispatch/test_hook_refs.py 也用這份清單。
USER_SETTINGS_HOOKS = (
    "{home}/.claude/hooks/block-dangerous-git.sh",
    "{home}/.claude/hooks/block-cd.sh",
    "{home}/.claude/hooks/deliver-inbox.sh",
    "{home}/.claude/skills/dispatch/hooks/notification.py",
    "{home}/.claude/skills/dispatch/hooks/permission_request.py",
    "{home}/.claude/skills/dispatch/hooks/stop.py",
    "{home}/.claude/skills/dispatch/hooks/user_prompt.py",
)
# 私有設定的必填 key（REPORT-cutover-prereqs §3）。沒寫的話對應的規則會擋下或腳本拒跑。
# panel.local_git_dir 不在裡面：沒設＝本機合併豁免登記表是空的（verify_rules._local_merge_repos），
# 這是刻意的狀態（Leon 決策 R2，2026-10-24 再確認：chill-work 一律走 PR），不是漏設。
REQUIRED = {
    "dispatch": ("state.prefix", "repo.slug", "repo.root", "repo.gh_account", "next_action.repo_owners",
                 "next_action.pr_author", "panel.repo", "scope.me_clickup_id"),
    "orchestrator": ("state.prefix", "default_project"),
}
PLACEHOLDERS = ("example-org", "example-repo", "00000000", "example-server")
HWMON_LABEL = "com.leon.hwmon"
BUS_MAINT_LABEL = "com.leon.bus-maintenance"
DEFER_WORK_PANEL = "8787 切換（CUTOVER-PLAN B5）"


def _row(area, item, status, detail="", instance=None, fix=None):
    row = {"area": area, "instance": instance, "item": item, "status": status, "detail": detail}
    if fix and status == "drift":
        row["fix"] = fix
    return row


def _manual(hint):
    return {"op": "manual", "hint": hint}


def _link(path, target):
    return {"op": "link", "path": path, "target": target}


def _plist_fix(path, plist):
    return {"op": "plist", "path": path, "label": plist["Label"], "plist": plist}


def _load_fix(path, label):
    return {"op": "load", "path": path, "label": label}


def _home():
    return os.path.expanduser("~")


def _inside(path, root):
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _in_release(path):
    return _inside(os.path.realpath(path), os.path.realpath(rel_layout.releases_dir()))


def _work_ports_set():
    """orch-instances.json 的 work 有沒有明寫 panel_port（B5 之後才寫；沒寫＝8787 還是舊面板，先 deferred）。"""
    try:
        with open(rel_layout.instances_file(), encoding="utf-8") as handle:
            rows = json.load(handle).get("instances") or []
    except (OSError, ValueError, AttributeError):
        return False
    return any(isinstance(r, dict) and r.get("name") == "work" and r.get("panel_port") for r in rows)


def expected_plists():
    """[{instance, kind, path, plist, defer}]：每個實例的面板（含 extra_panels）與 watchdog。"""
    chill = rel_layout.home()
    work_ports = _work_ports_set()
    out = []
    for name in rel_layout.instance_names():
        spec = orch_instance._instances().get(name)
        panel_dir = os.path.join(chill, f"current-{name}", "panel")
        panels = [(None, None)] + [(p["port"], p["label"]) for p in spec.get("extra_panels") or []]
        for port, label in panels:
            plist = orch_instance.panel_plist(spec, port=port, label=label, panel_dir=panel_dir)
            defer = DEFER_WORK_PANEL if name == "work" and port is None and not work_ports else None
            out.append({"instance": name, "kind": "panel", "plist": plist, "defer": defer})
        script = os.path.join(chill, "current", "orchestrator", "watchdog.sh")
        out.append({"instance": name, "kind": "watchdog", "plist": orch_instance.watchdog_plist(spec, script=script),
                    "defer": None})
    out.append({"instance": None, "kind": "bus-maintenance", "plist": bus_maintenance_plist(), "defer": None})
    for want in out:
        want["path"] = os.path.join(orch_instance.plist_dir(), want["plist"]["Label"] + ".plist")
    return out


def bus_maintenance_plist():
    """事件匯流的例行維護（spool 重放、每日備份、shadow 比對），全機一支、每小時跑，逐一處理每個實例的匯流。
    DESIGN-stage-dag §2.4 第 3 項：10/14 起一直沒裝；PLAN-P1 PR-6 收進 converge，`apply` 會自動裝上。"""
    script = os.path.join(rel_layout.home(), "current", "orchestrator", "bus-maintenance.sh")
    log = os.path.join(_home(), ".claude", "logs", "bus-maintenance.launchd.log")
    return {"Label": BUS_MAINT_LABEL, "ProgramArguments": ["/bin/bash", script],
            "EnvironmentVariables": orch_instance._base_env(), "StartInterval": 3600, "RunAtLoad": True,
            "StandardOutPath": log, "StandardErrorPath": log}


def _plist_diff(want, got):
    """回不同之處的描述。直譯器路徑（ProgramArguments[0]）不比：各機器的 python3 位置不同。"""
    diffs = []
    for key in sorted(set(want) | set(got)):
        a, b = want.get(key), got.get(key)
        if key == "ProgramArguments":
            a, b = (a or [])[1:], (b or [])[1:]
        if key == "EnvironmentVariables":
            a, b = a or {}, b or {}
            changed = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
            diffs += [f"env {k}: 應為 {a.get(k)!r}，實際 {b.get(k)!r}" for k in changed]
        elif a != b:
            diffs.append(f"{key}: 應為 {a!r}，實際 {b!r}")
    return diffs


def _loaded(label):
    launchctl = os.environ.get("CHILL_LAUNCHCTL") or "launchctl"
    try:
        return subprocess.run([launchctl, "print", f"gui/{os.getuid()}/{label}"],
                              capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def check_plists():
    rows = []
    for want in expected_plists():
        label, inst, defer = want["plist"]["Label"], want["instance"], want["defer"]
        bad = "deferred" if defer else "drift"           # deferred 的列不帶 fix：apply 不能替人做那次切換
        try:
            with open(want["path"], "rb") as handle:
                got = plistlib.load(handle)
        except FileNotFoundError:
            rows.append(_row("plist", label, bad, f"沒有 {want['path']}" + (f"（{defer}）" if defer else ""), inst,
                             _plist_fix(want["path"], want["plist"])))
            continue
        except (OSError, plistlib.InvalidFileException) as exc:
            rows.append(_row("plist", label, bad, f"讀不了：{exc}", inst, _plist_fix(want["path"], want["plist"])))
            continue
        diffs = _plist_diff(want["plist"], got)
        status = "ok" if not diffs else bad
        detail = "；".join(diffs[:6]) + (f"（{defer}）" if diffs and defer else "")
        rows.append(_row("plist", label, status, detail, inst, _plist_fix(want["path"], _keep_interpreter(want["plist"], got))))
        loaded = _loaded(label)
        rows.append(_row("launchd", label, "ok" if loaded else "deferred" if defer and diffs else "drift",
                         "" if loaded else "沒有載入", inst, _load_fix(want["path"], label)))
    return rows


def _keep_interpreter(want, got):
    """改寫 plist 時沿用這台機器原本的 python3（ProgramArguments[0] 本來就不比）。"""
    old, new = got.get("ProgramArguments") or [], want.get("ProgramArguments") or []
    return {**want, "ProgramArguments": [old[0], *new[1:]]} if old and new else want


def _load_plist(path):
    with open(path, "rb") as handle:
        return plistlib.load(handle)


def check_hwmon():
    """hwmon 的 plist 不由 orch_instance 產生（install-hwmon.sh 的範本），只看它跑的 hwmon.py 是不是 release 裡那份。
    state 與 log 留在 ~/orchestrator/state/hwmon（workspace），不比。"""
    path = os.path.join(orch_instance.plist_dir(), HWMON_LABEL + ".plist")
    install = _manual("用 orchestrator/install-hwmon.sh 重裝（plist 不是 orch_instance 產生的）")
    try:
        got = _load_plist(path)
    except FileNotFoundError:
        return [_row("plist", HWMON_LABEL, "drift", f"沒有 {path}", fix=install)]
    except (OSError, plistlib.InvalidFileException) as exc:
        return [_row("plist", HWMON_LABEL, "drift", f"讀不了：{exc}", fix=install)]
    args = got.get("ProgramArguments") or []
    script = args[1] if len(args) > 1 else ""
    ok = bool(script) and _in_release(script) and os.path.isfile(script)
    want = os.path.join(rel_layout.home(), "current", "orchestrator", "hwmon.py")
    fix = _plist_fix(path, {**got, "ProgramArguments": [args[0], want, *args[2:]]}) \
        if len(args) > 1 and os.path.isfile(want) else install
    rows = [_row("plist", HWMON_LABEL, "ok" if ok else "drift",
                 "" if ok else f"ProgramArguments 跑的是 {script or '（空）'}，不在 {rel_layout.releases_dir()} 裡", fix=fix)]
    loaded = _loaded(HWMON_LABEL)
    rows.append(_row("launchd", HWMON_LABEL, "ok" if loaded else "drift", "" if loaded else "沒有載入",
                     fix=_load_fix(path, HWMON_LABEL)))
    return rows


def _good_target(link):
    """連結真的指進 releases/ 裡存在的那一版才算好（只比 basename 會把同名的外部路徑當成好的）。"""
    target = rel_layout.link_target(link)
    path = os.path.join(rel_layout.home(), link)
    real = os.path.realpath(path)
    ok = target and os.path.isdir(real) and real == os.path.realpath(os.path.join(rel_layout.releases_dir(), target))
    return target if ok else ""


def _link_fix(link):
    """壞掉的 current* → 指向 current（不行就任一個好的連結）的 release：P0 的目標本來就是全部同一版。"""
    for other in ("current", *rel_layout.link_names()):
        target = _good_target(other)
        if target:
            return _link(os.path.join(rel_layout.home(), link), os.path.join("releases", target))
    return _manual("沒有任何一個 current* 連結是好的：用 chill_release.py switch --target all")


def check_links():
    rows = []
    for name, links in rel_layout.target_links().items():
        if name == "all":
            continue
        for link in links:
            target = rel_layout.link_target(link)
            ok = bool(_good_target(link))
            rows.append(_row("release-link", link, "ok" if ok else "drift",
                             target if ok else (f"指向不存在的 {target}" if target else "沒有連結"), name,
                             None if ok else _link_fix(link)))
    return rows


def _walk(node, key):
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def check_private_config():
    rows = []
    for component, required in REQUIRED.items():
        path = os.path.join(rel_layout.home(), "shared", component, "config.json")
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError) as exc:
            rows.append(_row("private-config", component, "drift", f"讀不了 {path}：{exc}"))
            continue
        problems = [f"缺 {k}" for k in required if _walk(data, k) in (None, "", [], {})]
        text = json.dumps(data, ensure_ascii=False)
        problems += [f"還有範例值 {p}" for p in PLACEHOLDERS if p in text]
        if component == "orchestrator" and _walk(data, "v1.lib_dir"):
            problems.append("設了 v1.lib_dir：release 裡的 orchestrator 會改用 live 的 dispatch")
        rows.append(_row("private-config", component, "drift" if problems else "ok", "；".join(problems),
                         fix=_manual(f"私有值只能手填 {path}：每個 key 要從 live 哪裡抄見 REPORT-cutover-prereqs.md §3")))
    return rows


def _hook_commands(settings):
    for groups in (settings.get("hooks") or {}).values():
        for group in groups or []:
            for hook in group.get("hooks") or []:
                yield hook.get("command") or ""


def check_user_settings():
    path = os.path.join(_home(), ".claude", "settings.json")
    try:
        with open(path, encoding="utf-8") as handle:
            settings = json.load(handle)
    except (OSError, ValueError) as exc:
        return [_row("user-settings", path, "drift", f"讀不了：{exc}")]
    commands = list(_hook_commands(settings))
    rows = []
    for ref in USER_SETTINGS_HOOKS:
        hook = ref.format(home=_home())
        referenced, exists = any(hook in c for c in commands), os.path.exists(hook)
        problems = ([] if referenced else ["settings 沒有引用"]) + ([] if exists else ["檔案不存在"])
        fix = _user_hook_fix(hook) if referenced and not exists else \
            _manual(f"在 {path} 的 hooks 加上 {hook}（改 settings 要先問 Leon）")
        rows.append(_row("user-settings", hook.replace(_home(), "~"), "drift" if problems else "ok", "；".join(problems),
                         fix=fix))
    return rows


def _user_hook_fix(hook):
    """~/.claude/hooks/<名> 在 live 是 symlink 到 ~/.claude/skills/dispatch/hooks/<名>（B3 後解析進 release）。"""
    user_hooks = os.path.join(_home(), ".claude", "hooks")
    source = os.path.join(_home(), ".claude", "skills", "dispatch", "hooks", os.path.basename(hook))
    if os.path.dirname(hook) == user_hooks and os.path.isfile(source):
        return _link(hook, source)
    return _manual(f"{hook} 不存在，release 裡也找不到同名的 hook")


def _path_tokens(text):
    """指令字串裡的絕對路徑（~ 與 $HOME 展開）。"""
    try:
        parts = shlex.split(text)
    except ValueError:
        parts = text.split()
    home = _home()
    tokens = (os.path.expanduser(p.replace("${HOME}", home).replace("$HOME", home)) for p in parts)
    return [t for t in tokens if os.path.isabs(t)]


def _engine_sources():
    """[(出處, 路徑)]：LaunchAgents 的 ProgramArguments、使用者 settings 的 hook 指令、~/.claude/hooks 的 symlink 目標。"""
    out = []
    plists = orch_instance.plist_dir()
    for name in sorted(os.listdir(plists)) if os.path.isdir(plists) else []:
        if not name.endswith(".plist"):
            continue
        try:
            args = _load_plist(os.path.join(plists, name)).get("ProgramArguments") or []
        except (OSError, plistlib.InvalidFileException, ValueError):
            continue
        out += [(name, t) for arg in args if isinstance(arg, str) for t in _path_tokens(arg)]
    try:
        with open(os.path.join(_home(), ".claude", "settings.json"), encoding="utf-8") as handle:
            settings = json.load(handle)
    except (OSError, ValueError):
        settings = {}
    out += [("settings.json", t) for c in _hook_commands(settings) for t in _path_tokens(c)]
    hooks = os.path.join(_home(), ".claude", "hooks")
    for name in sorted(os.listdir(hooks)) if os.path.isdir(hooks) else []:
        link = os.path.join(hooks, name)
        if os.path.islink(link):
            out.append((f"hooks/{name}", os.path.join(hooks, os.readlink(link))))
    return out


def _has_skills_dispatch(path):
    parts = path.split(os.sep)
    return any(a == "skills" and b == "dispatch" for a, b in zip(parts, parts[1:]))


def _engine_ref(path):
    """這個路徑是不是引用了「不在 release 裡」的引擎程式碼：~/orchestrator 底下，或非 release 的 skills/dispatch。"""
    orch = os.path.join(_home(), "orchestrator")
    real = os.path.realpath(path)
    if _inside(os.path.normpath(path), orch) or _inside(real, os.path.realpath(orch)):
        return "~/orchestrator"
    if (_has_skills_dispatch(path) or _has_skills_dispatch(real)) and not _in_release(path):
        return "非 release 的 skills/dispatch"
    return None


def check_engine_paths():
    """B3 之後：~/.claude/skills/dispatch 指進 ~/.chill-work；~/orchestrator 只是 workspace（orch-work 的 cwd、hwmon 的 state），
    不能再有任何常駐程序、hook 跑它底下的程式碼。"""
    rows = []
    dispatch = os.path.join(_home(), ".claude", "skills", "dispatch")
    want = os.path.join(rel_layout.home(), "current", "dispatch")
    if os.path.lexists(dispatch) and not os.path.islink(dispatch):
        fix = _manual(f"{dispatch} 是實體目錄：改名搬到 {rel_layout.home()}/legacy/ 再跑 apply（不刪）")
    elif not os.path.isdir(want):
        fix = _manual(f"{want} 不存在（current 壞了或那一版沒有 dispatch/）：先修 current，不換成斷掉的連結")
    else:
        fix = _link(dispatch, want)
    if not os.path.lexists(dispatch):
        rows.append(_row("engine", "~/.claude/skills/dispatch", "drift", "不存在", fix=fix))
    else:
        inside = _inside(os.path.realpath(dispatch), os.path.realpath(rel_layout.home()))
        rows.append(_row("engine", "~/.claude/skills/dispatch", "ok" if inside else "drift",
                         "" if inside else f"解析到 {os.path.realpath(dispatch)}，應指向 {want}", fix=fix))
    refs = [f"{where} → {path.replace(_home(), '~')}（{kind}）"
            for where, path in _engine_sources() for kind in [_engine_ref(path)] if kind]
    rows.append(_row("engine", "~/orchestrator", "drift" if refs else "ok",
                     "；".join(refs[:6]) + (f"（還有 {len(refs) - 6} 處）" if len(refs) > 6 else "") if refs
                     else "workspace（沒有程式碼引用它）",
                     fix=_manual("把這些引用改指 ~/.chill-work/current/…（plist 用 orch_instance.py plist 重產）")))
    return rows


def check(instance=None):
    rows = check_links() + check_plists() + check_hwmon() + check_private_config() + check_user_settings() + \
        converge_plugins.check(_row) + check_engine_paths()
    if instance:
        rows = [r for r in rows if r["instance"] in (instance, None)]
    return rows


def _print(rows):
    for status in ("drift", "deferred", "ok"):
        group = [r for r in rows if r["status"] == status]
        if not group:
            continue
        print(f"── {status}（{len(group)}）")
        for r in group:
            where = f"[{r['instance']}] " if r["instance"] else ""
            print(f"  {r['area']:<15} {where}{r['item']}" + (f"：{r['detail']}" if r["detail"] else ""))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("--instance")
    c.add_argument("--json", action="store_true")
    a = sub.add_parser("apply", help="只做 drift 列的 fix；先備份到 ~/.chill-work/backups/<ts>/")
    a.add_argument("--instance")
    a.add_argument("--dry-run", action="store_true")
    a.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.cmd == "apply":
        import converge_apply
        return converge_apply.main(args)
    try:
        rows = check(args.instance)
    except (ValueError, KeyError) as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
    else:
        _print(rows)
    return 1 if any(r["status"] == "drift" for r in rows) else 0


if __name__ == "__main__":
    sys.exit(main())
