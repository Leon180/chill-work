"""切換、自我測試、自動回退、清理（DESIGN-release-deploy §6）。

shared/release.json（可選）：
  {"restart": {"personal": ["com.leon.cat-panel.personal"], "work": ["com.leon.cat-panel.work", "com.leon.hwmon"]},
   "selftest": {"ports": {"personal": 8790, "work": 8787}, "skip": []},
  key 是實例名（orch-instances.json），不限 personal／work。
   "auto_ui": false, "keep": 5}
沒有這個檔：不重啟任何程序（並且說出來），自我測試不檢查面板。

外部指令可以換掉（測試／演練用）：CHILL_LAUNCHCTL（預設 launchctl）、CHILL_SELFTEST（預設 <release>/release/selftest.py）。
"""
import json
import os
import shutil
import stat
import subprocess
import sys

import rel_build
import rel_layout

SELFTEST_TIMEOUT_S = 180


def config(root=None):
    try:
        with open(os.path.join(root or rel_layout.home(), "shared", "release.json"), encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def plan(name, target, root=None, force_retry=False):
    """回 {release, target, kind, log, changes:[{link, from, to}], problems:[...]}；不動任何東西。"""
    targets = rel_layout.target_links()
    if target not in targets:
        raise ValueError(f"target 要是 {sorted(targets)} 之一")
    problems = []
    if not os.path.isdir(rel_layout.release_path(name, root)):
        problems.append(f"沒有這個 release：{name}")
    else:
        problems += rel_build.verify(name, root)
    if name in rel_layout.bad(root) and not force_retry:
        problems.append(f"{name} 先前自我測試失敗（{rel_layout.bad(root)[name]['why'][:120]}）；確定要再試加 --force-retry")
    changes = [{"link": link, "from": rel_layout.link_target(link, root), "to": name}
               for link in targets[target]]
    info = rel_layout.build_info(name, root) if os.path.isdir(rel_layout.release_path(name, root)) else {}
    return {"release": name, "target": target, "kind": info.get("kind", ""), "log": info.get("log", []),
            "changes": [c for c in changes if c["from"] != c["to"]], "problems": problems}


def _labels(target, root=None):
    restart = config(root).get("restart") or {}
    want = rel_layout.instance_names() if target == "all" else (target,)
    return [label for t in want for label in restart.get(t, [])]


def restart(target, root=None):
    """kickstart -k 該 target 的常駐程序。回 [(label, rc, 輸出)]。"""
    launchctl = os.environ.get("CHILL_LAUNCHCTL") or "launchctl"
    out = []
    for label in _labels(target, root):
        proc = subprocess.run([launchctl, "kickstart", "-k", f"gui/{os.getuid()}/{label}"],
                              capture_output=True, text=True, timeout=60)
        out.append((label, proc.returncode, (proc.stdout + proc.stderr).strip()[:300]))
    return out


def selftest(name, target, root=None):
    """回 (ok, 報告文字)。跑的是**新 release 裡的** selftest.py（它知道自己那一版要驗什麼）。"""
    script = os.environ.get("CHILL_SELFTEST") or os.path.join(rel_layout.release_path(name, root), "release", "selftest.py")
    env = {**os.environ, "CHILL_HOME": root or rel_layout.home()}
    try:
        proc = subprocess.run([sys.executable, script, "--release", name, "--target", target],
                              capture_output=True, text=True, timeout=SELFTEST_TIMEOUT_S, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"自我測試跑不起來：{type(exc).__name__}: {exc}"
    return proc.returncode == 0, (proc.stdout + proc.stderr).strip()[-4000:]


def _apply_links(changes, key, root):
    for c in changes:
        if c[key]:
            rel_layout.swap(c["link"], c[key], root)


def switch(name, target, root=None, force_retry=False, dry_run=False):
    """回結果 dict。ok=False 時已自動回退（或卡住：stuck=True＋manual 指令）。"""
    root = root or rel_layout.home()
    p = plan(name, target, root, force_retry)
    if p["problems"] or dry_run:
        return {**p, "ok": not p["problems"], "dry_run": dry_run}
    _apply_links(p["changes"], "to", root)
    rel_layout.log_revision({"action": "switch", "release": name, "target": target,
                         "prev": {c["link"]: c["from"] for c in p["changes"]}}, root)
    restarted = restart(target, root)
    ok, report = selftest(name, target, root)
    if ok:
        rel_layout.log_revision({"action": "selftest-pass", "release": name, "target": target}, root)
        return {**p, "ok": True, "restarted": restarted, "selftest": report}
    return _auto_rollback(p, root, report, restarted)


def _auto_rollback(p, root, report, restarted):
    rel_layout.mark_bad(p["release"], report.splitlines()[-1] if report else "自我測試失敗", root)
    back = [c for c in p["changes"] if c["from"]]
    _apply_links(back, "from", root)
    again = restart(p["target"], root)
    prev = back[0]["from"] if back else ""
    ok2, report2 = selftest(prev, p["target"], root) if prev else (False, "沒有上一版可以回退")
    rel_layout.log_revision({"action": "auto-rollback", "release": p["release"], "target": p["target"], "to": prev,
                         "selftest_after_rollback": "pass" if ok2 else "fail"}, root)
    result = {**p, "ok": False, "restarted": restarted + again, "selftest": report, "rolled_back_to": prev,
              "rollback_selftest": report2}
    if not ok2:
        result["stuck"] = True
        result["manual"] = [f"ln -sfn releases/{c['from'] or '<上一版>'} {os.path.join(root, c['link'])}" for c in p["changes"]] + \
            ["# 或回到切換前的舊 checkout：見 live-patches/release-1/INSTALL.md 的「回退到 release 之前」"]
    return result


def rollback(target, root=None):
    """切回最近一次 switch 之前的版本（只回該 target 的連結）。"""
    root = root or rel_layout.home()
    targets = rel_layout.target_links()
    if target not in targets:
        raise ValueError(f"target 要是 {sorted(targets)} 之一")
    last = next((r for r in reversed(rel_layout.revisions(root))
                 if r.get("action") == "switch" and r.get("target") in (target, "all")), None)
    if not last:
        return {"ok": False, "problems": ["revisions.log 裡沒有這個 target 的切換紀錄"]}
    prev = {link: last["prev"].get(link) for link in targets[target] if last["prev"].get(link)}
    if not prev:
        return {"ok": False, "problems": ["上一次切換之前沒有版本（第一次切換）：用 legacy 回退步驟"]}
    for link, name in prev.items():
        rel_layout.swap(link, name, root)
    restarted = restart(target, root)
    name = next(iter(prev.values()))
    ok, report = selftest(name, target, root)
    rel_layout.log_revision({"action": "rollback", "target": target, "to": prev, "selftest": "pass" if ok else "fail"}, root)
    return {"ok": ok, "to": prev, "restarted": restarted, "selftest": report}


def prune(keep=None, root=None, apply=False):
    """回要刪的 release 名稱。current*、上一次切換前的版本、最新 keep 份一律保留。"""
    root = root or rel_layout.home()
    keep = int(keep or config(root).get("keep") or 5)
    rows = rel_layout.all_releases(root)
    protected = {t for t in rel_layout.links(root).values() if t}
    for r in reversed(rel_layout.revisions(root)):
        if r.get("action") == "switch":
            protected |= {v for v in (r.get("prev") or {}).values() if v}
            break
    protected |= {n for n, _ in rows[-keep:]}
    doomed = [n for n, _ in rows if n not in protected]
    if apply:
        for name in doomed:
            path = rel_layout.release_path(name, root)
            for dirpath, _dirs, _files in os.walk(path):
                os.chmod(dirpath, os.stat(dirpath).st_mode | stat.S_IWUSR)
            shutil.rmtree(path)
            rel_layout.log_revision({"action": "prune", "release": name}, root)
    return doomed
