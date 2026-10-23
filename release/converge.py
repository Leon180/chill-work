#!/usr/bin/env python3
"""converge：比對這台機器的實際狀態與 repo 定義的期望狀態。P0 只回報、不修（--apply 下一期）。

  converge.py check [--instance <實例>] [--json]

每一列 {area, instance, item, status, detail}：
  ok        符合
  drift     不符，而且在這一期範圍內 → exit 1
  deferred  已知、刻意留到下一期（引擎切換 B3、8787 切換 B5、marketplace）→ 列出，不算失敗

期望值一律是「裝在 release 上時」該有的樣子（current-<實例>/panel、current/orchestrator），不管這支從哪裡跑。
根目錄 CHILL_HOME；plist 目錄 ORCH_PLIST_DIR；實例 ORCH_INSTANCES_FILE；launchctl 可換（CHILL_LAUNCHCTL）。
不叫 reconcile：dispatch/reconcile.py 是看板。
"""
import argparse
import json
import os
import plistlib
import subprocess
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(REPO, "orchestrator"))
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
REQUIRED = {
    "dispatch": ("state.prefix", "repo.slug", "repo.root", "repo.gh_account", "next_action.repo_owners",
                 "next_action.pr_author", "panel.repo", "panel.local_git_dir", "scope.me_clickup_id"),
    "orchestrator": ("state.prefix", "default_project"),
}
PLACEHOLDERS = ("example-org", "example-repo", "00000000", "example-server")
DEFER_ENGINE = "引擎切換（CUTOVER-PLAN B3）"
DEFER_WORK_PANEL = "8787 切換（CUTOVER-PLAN B5）"


def _row(area, item, status, detail="", instance=None):
    return {"area": area, "instance": instance, "item": item, "status": status, "detail": detail}


def _home():
    return os.path.expanduser("~")


def expected_plists():
    """[{instance, kind, path, plist, defer}]：每個實例的面板（含 extra_panels）與 watchdog。"""
    chill = rel_layout.home()
    out = []
    for name in rel_layout.instance_names():
        spec = orch_instance._instances().get(name)
        panel_dir = os.path.join(chill, f"current-{name}", "panel")
        panels = [(None, None)] + [(p["port"], p["label"]) for p in spec.get("extra_panels") or []]
        for port, label in panels:
            plist = orch_instance.panel_plist(spec, port=port, label=label, panel_dir=panel_dir)
            defer = DEFER_WORK_PANEL if name == "work" and port is None else None
            out.append({"instance": name, "kind": "panel", "plist": plist, "defer": defer})
        script = os.path.join(chill, "current", "orchestrator", "watchdog.sh")
        out.append({"instance": name, "kind": "watchdog", "plist": orch_instance.watchdog_plist(spec, script=script),
                    "defer": DEFER_ENGINE})
    for want in out:
        want["path"] = os.path.join(orch_instance.plist_dir(), want["plist"]["Label"] + ".plist")
    return out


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
        label, inst = want["plist"]["Label"], want["instance"]
        try:
            with open(want["path"], "rb") as handle:
                got = plistlib.load(handle)
        except FileNotFoundError:
            rows.append(_row("plist", label, "drift", f"沒有 {want['path']}", inst))
            continue
        except (OSError, plistlib.InvalidFileException) as exc:
            rows.append(_row("plist", label, "drift", f"讀不了：{exc}", inst))
            continue
        diffs = _plist_diff(want["plist"], got)
        status = "ok" if not diffs else "deferred" if want["defer"] else "drift"
        detail = "；".join(diffs[:6]) + (f"（{want['defer']}）" if diffs and want["defer"] else "")
        rows.append(_row("plist", label, status, detail, inst))
        loaded = _loaded(label)
        rows.append(_row("launchd", label, "ok" if loaded else "drift", "" if loaded else "沒有載入", inst))
    return rows


def check_links():
    rows = []
    for name, links in rel_layout.target_links().items():
        if name == "all":
            continue
        for link in links:
            target = rel_layout.link_target(link)
            ok = bool(target) and os.path.isdir(os.path.join(rel_layout.releases_dir(), target))
            rows.append(_row("release-link", link, "ok" if ok else "drift",
                             target if ok else (f"指向不存在的 {target}" if target else "沒有連結"), name))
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
        rows.append(_row("private-config", component, "drift" if problems else "ok", "；".join(problems)))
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
        problems = ([] if any(hook in c for c in commands) else ["settings 沒有引用"]) + \
                   ([] if os.path.exists(hook) else ["檔案不存在"])
        rows.append(_row("user-settings", hook.replace(_home(), "~"), "drift" if problems else "ok", "；".join(problems)))
    source = (((settings.get("extraKnownMarketplaces") or {}).get("chill-work") or {}).get("source") or {})
    where = source.get("path") or ""
    if where:
        in_release = os.path.realpath(where).startswith(os.path.realpath(rel_layout.home()) + os.sep)
        rows.append(_row("user-settings", "chill-guards marketplace", "ok" if in_release else "deferred",
                         "" if in_release else f"還指著 {where}（marketplace 改指 release 留到下一期）"))
    return rows


def check_engine_paths():
    """~/.claude/skills/dispatch、~/orchestrator 還是 live 的實體目錄＝引擎還沒切到 release（B3）。"""
    rows = []
    for path in (os.path.join(_home(), ".claude", "skills", "dispatch"), os.path.join(_home(), "orchestrator")):
        if not os.path.lexists(path):
            continue
        in_release = os.path.realpath(path).startswith(os.path.realpath(rel_layout.home()) + os.sep)
        rows.append(_row("engine", path.replace(_home(), "~"), "ok" if in_release else "deferred",
                         "" if in_release else f"還是 live 的實體目錄（{DEFER_ENGINE}）"))
    return rows


def check(instance=None):
    rows = check_links() + check_plists() + check_private_config() + check_user_settings() + check_engine_paths()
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
    args = ap.parse_args(argv)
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
