#!/usr/bin/env python3
"""切換後的自我測試（DESIGN-release-deploy §6 第 5 步）。**從被測的那一版 release 裡執行**。

  python3 selftest.py --release <name> --target <實例>|all [--skip T4,T5]

每一項印一行 PASS／FAIL／SKIP，最後一行是總結；有任何 FAIL → exit 1。
  T1 匯入與狀態前綴   dispatch／orchestrator 的 config 匯得進來；state_path 沒有分叉到新前綴。
                      current 指著這一版時，從 CHILL_HOME/current/<comp>（symlink 路徑，引擎實際走的那條）再跑一次
  T2 hooks            release 裡的 hooks/*.test.sh（暫存 HOME）全過；dispatch/hooks/*.py 能編譯
  T3 派工設定         渲染出的 worker-settings 是合法 JSON、deny 含 ~/.chill-work/**、hook 路徑沒有 releases/。
                      current 指著這一版時，從 current/<comp> 再渲染一次且**不設** ORCH_V1_LIB：V1_LIB 要解析到存在的 dispatch
  T4 郵件             每個實例 orch_mail.py list exit 0（唯讀）
  T5 面板             shared/release.json 的 selftest.ports（每個實例一個埠或一串埠）：20 秒內 /api/version 回這一版的 sha
  T6 hwmon            restart 清單有 com.*.hwmon 時，launchctl print 看得到 pid、plist 跑的 hwmon.py 在 releases/ 裡、
                      state.json（hwmon 設定的 state_dir）在一個取樣週期（interval_s＋15 秒）內有更新
  T7 引擎連結         ~/.claude/hooks/*.sh 的 symlink、settings.json 裡 skills/dispatch/hooks/ 的 hook 都解析進 releases/；
                      orch.sh --doctor 沒有「不存在」
  T8 互動 orchestrator  現任 orchestrator 的註冊 kind 是 interactive（桌面 app）時，~/.claude/sessions/ 有它的登記。
                      查不到只印 WARN、不算失敗（互動 session 本來就會結束，換一支再 register 即可）
"""
import argparse
import glob
import json
import os
import plistlib
import shlex
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.realpath(__file__))
REL = os.path.dirname(HERE)                       # 這一版 release 的根
sys.path.insert(0, HERE)
import rel_layout  # noqa: E402

PY = sys.executable
STARTED = time.time()


def _run(argv, cwd=None, env=None, timeout=120, drop=()):
    full = {k: v for k, v in {**os.environ, **(env or {})}.items() if k not in drop}
    try:
        proc = subprocess.run(argv, cwd=cwd, env=full, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 99, f"{type(exc).__name__}: {exc}"
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def _under(path, root):
    real, root = os.path.realpath(path), os.path.realpath(root)
    return real.startswith(root + os.sep)


def current_root(release, chill=None):
    """current 指著這一版 → CHILL_HOME/current（不解析）；否則 None（例如只切 personal 的 canary：引擎還在別版）。"""
    chill = chill or rel_layout.home()
    return os.path.join(chill, "current") if rel_layout.link_target("current", chill) == release else None


def _t1_round(root):
    for comp in ("dispatch", "orchestrator"):
        rc, out = _run([PY, "-c", "import config; print(config._PATH)"], cwd=os.path.join(root, comp),
                       env={"PYTHONDONTWRITEBYTECODE": "1"})
        if rc:
            return False, f"{comp} config 匯不進來：{out[-300:]}"
    rc, out = _run([PY, "-c", "import config; print(config.state_path('board-events.jsonl'))"],
                   cwd=os.path.join(root, "dispatch"), env={"PYTHONDONTWRITEBYTECODE": "1"})
    if rc:
        return False, f"state_path 失敗：{out[-300:]}"
    path = out.splitlines()[-1]
    others = [p for p in glob.glob(os.path.join(os.path.dirname(path), "*-board-events.jsonl")) if p != path]
    if not os.path.exists(path) and others:
        return False, f"狀態前綴分叉：解析到 {path}（不存在），但已有 {others[0]}——shared/dispatch/config.json 少了 state.prefix？"
    return True, path


def t1_imports(rel=REL, current=None):
    ok, path = _t1_round(rel)
    if not ok:
        return False, path
    if not current:
        return True, f"config 正常；狀態檔 {path}（current 不指這一版：沒從 current 跑）"
    ok, via = _t1_round(current)
    if not ok:
        return False, f"從 {current} 跑：{via}"
    return True, f"config 正常（release 與 current 兩條路徑）；狀態檔 {path}"


def t2_hooks():
    bad = []
    for test in sorted(glob.glob(os.path.join(REL, "hooks", "*.test.sh"))):
        rc, out = _run(["bash", test], timeout=180)
        if rc:
            bad.append(f"{os.path.basename(test)}：{out.splitlines()[-1] if out else rc}")
    for py in sorted(glob.glob(os.path.join(REL, "dispatch", "hooks", "*.py"))):
        try:
            with open(py, encoding="utf-8") as handle:
                compile(handle.read(), py, "exec")
        except (OSError, SyntaxError) as exc:
            bad.append(f"{os.path.basename(py)}：{exc}")
    return (not bad), ("；".join(bad) if bad else "hook 測試全過、.py hook 都能編譯")


def _commands(data):
    return [h.get("command", "") for rows in (data.get("hooks") or {}).values() if isinstance(rows, list)
            for row in rows for h in row.get("hooks") or []]


def _t3_render(comp_dir, env, drop=()):
    """→ (ok, 訊息或 (設定檔路徑, V1_LIB))。"""
    code = ("import config; v1 = getattr(config, 'V1_LIB', ''); path = config.render_worker_settings(); "
            "print('V1_LIB=' + v1); print('SETTINGS=' + path)")
    rc, out = _run([PY, "-c", code], cwd=comp_dir, env={"PYTHONDONTWRITEBYTECODE": "1", **env}, drop=drop)
    if rc:
        return False, f"渲染失敗：{out[-300:]}"
    got = dict(l.split("=", 1) for l in out.splitlines() if l.startswith(("V1_LIB=", "SETTINGS=")))
    return True, (got.get("SETTINGS", ""), got.get("V1_LIB", ""))


def _t3_check(comp, path, home):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError) as exc:
        return f"{comp} 的 {path} 讀不了：{exc}"
    if f"Write({home}/.chill-work/**)" not in (data.get("permissions") or {}).get("deny", []):
        return f"{comp} 的 deny 沒有 ~/.chill-work/**"
    pinned = [c for c in _commands(data) if "/releases/" in c]
    if pinned:
        return f"{comp} 的 hook 釘在某一版：{pinned[0][:160]}"
    return ""


def t3_settings(rel=REL, current=None):
    home = os.path.expanduser("~")
    rounds = [(rel, {"ORCH_V1_LIB": os.path.join(rel, "dispatch")}, ())]
    if current:
        rounds.append((current, {}, ("ORCH_V1_LIB",)))     # 引擎實際的樣子：沒人替它設 ORCH_V1_LIB
    for root, env, drop in rounds:
        for comp in ("dispatch", "orchestrator"):
            ok, got = _t3_render(os.path.join(root, comp), env, drop)
            if not ok:
                return False, f"{comp}（{root}）{got}"
            path, v1 = got
            problem = _t3_check(comp, path, home)
            if problem:
                return False, f"{problem}（{root}）"
            if drop and comp == "orchestrator" and not (os.path.isdir(v1) and
                                                        os.path.basename(os.path.realpath(v1)) == "dispatch"):
                return False, f"從 {root} 跑、沒設 ORCH_V1_LIB：V1_LIB={v1 or '（空）'} 不是存在的 dispatch 目錄"
    where = "release 與 current 兩條路徑" if current else "release（current 不指這一版：沒從 current 跑）"
    return True, f"兩份 worker-settings 合法、deny 含 ~/.chill-work、hook 沒釘版（{where}）"


def t4_mail():
    try:
        names = rel_layout.instance_names()
    except ValueError as exc:
        return False, str(exc)
    for name in names:
        rc, out = _run([PY, os.path.join(REL, "orchestrator", "orch_mail.py"), "list"],
                       env={"ORCH_INSTANCE": name, "PYTHONDONTWRITEBYTECODE": "1"}, timeout=60)
        if rc:
            return False, f"{name} 的 orch_mail list 失敗：{out[-300:]}"
    return True, f"orch_mail list 正常（{', '.join(names)}）"


def t5_panel(ports, sha, wait_s=20):
    if not ports:
        return None, "沒設 selftest.ports：不檢查面板"
    deadline = time.time() + wait_s
    last = ""
    while True:
        bad = []
        for port in ports:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/version", timeout=3) as resp:
                    got = json.load(resp).get("sha", "")
                if got != sha:
                    bad.append(f"{port} 回 {got[:12] or '（空）'}")
            except (OSError, ValueError) as exc:
                bad.append(f"{port}：{type(exc).__name__}")
        if not bad:
            return True, f"面板 {ports} 都在跑這一版"
        last = "；".join(bad)
        if time.time() >= deadline:
            return False, f"{wait_s} 秒內面板沒有跑到這一版：{last}"
        time.sleep(1)


def plist_dir():
    return os.path.expanduser(os.environ.get("ORCH_PLIST_DIR") or "~/Library/LaunchAgents")


def hwmon_state_file(rel=REL):
    """照 release 裡 hwmon 自己的邏輯算 state.json（repo 預設＋shared 的本機覆寫；預設 ~/orchestrator/state/hwmon）。"""
    code = "import hwmon; print(hwmon.state_dir(hwmon.load_config()))"
    rc, out = _run([PY, "-c", code], cwd=os.path.join(rel, "orchestrator"), env={"PYTHONDONTWRITEBYTECODE": "1"})
    if rc:
        raise ValueError(f"讀不到 hwmon 設定：{out[-300:]}")
    return os.path.join(out.splitlines()[-1], "state.json")


def hwmon_wait_s(rel=REL, margin=15):
    """等多久才算 hwmon 沒在寫：一個取樣週期（hwmon 設定的 interval_s）加餘裕。
    固定等 30 秒時，selftest 剛好在一次寫入後開始就一定等不到下一次（interval 60 秒），是假失敗（2026-10-24 B3 實測）。"""
    code = "import hwmon; print(hwmon.load_config().get('interval_s', 60))"
    rc, out = _run([PY, "-c", code], cwd=os.path.join(rel, "orchestrator"), env={"PYTHONDONTWRITEBYTECODE": "1"})
    try:
        return int(float(out.splitlines()[-1])) + margin if rc == 0 else 60 + margin
    except (ValueError, IndexError):
        return 60 + margin


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return None


def _hwmon_fresh(state, wait_s, started):
    """state.json 在 wait_s 內有更新。hwmon 一起來就先取樣一次、之後每 interval_s（60 秒）一次：
    重啟後那一次可能早於這裡開始看，所以「本次自我測試開始後寫過」也算。"""
    before = _mtime(state)
    deadline = time.time() + wait_s
    while True:
        now = _mtime(state)
        if now is not None and ((before is not None and now > before) or now >= started):
            return True
        if time.time() >= deadline:
            return False
        time.sleep(1)


def t6_hwmon(labels, rel=REL, chill=None, plists=None, state=None, wait_s=None, started=None):
    labels = [l for l in labels if l.endswith(".hwmon")]
    if not labels:
        return None, "這個 target 不重啟 hwmon"
    releases = rel_layout.releases_dir(chill)
    launchctl = os.environ.get("CHILL_LAUNCHCTL") or "launchctl"
    for label in labels:
        rc, out = _run([launchctl, "print", f"gui/{os.getuid()}/{label}"], timeout=30)
        if rc or "pid =" not in out:
            return False, f"{label} 沒有在跑：{out[-200:]}"
        path = os.path.join(plists or plist_dir(), label + ".plist")
        try:
            with open(path, "rb") as handle:
                args = plistlib.load(handle).get("ProgramArguments") or []
        except (OSError, plistlib.InvalidFileException) as exc:
            return False, f"{label} 的 plist 讀不了：{exc}"
        script = args[1] if len(args) > 1 else ""
        if not (script and _under(script, releases)):
            return False, f"{label} 跑的是 {script or '（空）'}，不在 {releases} 裡"
    try:
        state = state or hwmon_state_file(rel)
    except ValueError as exc:
        return False, str(exc)
    wait_s = hwmon_wait_s(rel) if wait_s is None else wait_s
    if not _hwmon_fresh(state, wait_s, STARTED if started is None else started):
        return False, f"{wait_s} 秒內 {state} 沒有更新（最後 {time.ctime(_mtime(state)) if _mtime(state) else '不存在'}）"
    return True, f"hwmon 在跑、跑的是 release 裡的 hwmon.py、{os.path.basename(state)} 有更新"


def _dispatch_hook_paths(command, home):
    try:
        parts = shlex.split(command)
    except ValueError:
        parts = command.split()
    paths = (p.replace("${HOME}", home).replace("$HOME", home) for p in parts)
    paths = (home + p[1:] if p.startswith("~/") else p for p in paths)
    return [p for p in paths if "skills/dispatch/hooks/" in p]


def t7_engine(rel=REL, home=None, chill=None):
    home = home or os.path.expanduser("~")
    releases = rel_layout.releases_dir(chill)
    bad = []
    hooks = sorted(glob.glob(os.path.join(home, ".claude", "hooks", "*.sh")))
    links = [h for h in hooks if os.path.islink(h)]                   # 實體檔（例如別的專案的 guard）不歸 chill 管
    bad += [f"hooks/{os.path.basename(h)} → {os.path.realpath(h)}" for h in links
            if not (os.path.exists(h) and _under(h, releases))]
    try:
        with open(os.path.join(home, ".claude", "settings.json"), encoding="utf-8") as handle:
            settings = json.load(handle)
    except (OSError, ValueError) as exc:
        return False, f"讀不了 ~/.claude/settings.json：{exc}"
    refs = [p for c in _commands(settings) for p in _dispatch_hook_paths(c, home)]
    bad += [f"settings {p} → {os.path.realpath(p)}" for p in refs if not (os.path.exists(p) and _under(p, releases))]
    rc, out = _run(["bash", os.path.join(rel, "orchestrator", "orch.sh"), "--doctor"], timeout=60)
    if rc or "不存在" in out:
        line = next((l for l in out.splitlines() if "不存在" in l), out[-200:])
        bad.append(f"orch.sh --doctor（rc={rc}）：{line.strip()}")
    if bad:
        return False, "沒解析進 releases/：" + "；".join(bad[:6]) + (f"（還有 {len(bad) - 6} 處）" if len(bad) > 6 else "")
    return True, f"{len(links)} 個 hook symlink、{len(refs)} 個 settings hook 都在 releases/ 裡；orch.sh --doctor 正常"


def _engine_mods():
    path = os.path.join(REL, "dispatch")
    if path not in sys.path:
        sys.path.insert(0, path)
    import instances
    import orchestrators
    return instances, orchestrators


def t8_interactive(want, mods=None, sessions_dir=None):
    """不能 respawn 的現任 orchestrator（kind=interactive，桌面 app 的 session）還有 session 嗎？
    回 (True|None|"warn", 訊息)；從不回 False——互動 session 本來就會結束，換一支再 register 即可。"""
    try:
        inst, orch = mods or _engine_mods()
        specs, regs = inst.load(), orch.load()
    except (ImportError, ValueError, OSError) as exc:
        return "warn", f"讀不到實例設定或註冊檔：{exc}"
    rows = [(s["name"], inst.current_orchestrator(s["name"], specs)) for s in specs if s["name"] in want]
    rows = [(name, cur) for name, cur in rows if cur and orch.kind_of(cur, regs) == "interactive"]
    if not rows:
        return None, "沒有 interactive 的現任 orchestrator"
    sdir = sessions_dir or orch.sessions_dir()
    live = set()
    for path in glob.glob(os.path.join(sdir, "*.json")):
        try:
            with open(path, encoding="utf-8") as handle:
                rec = json.load(handle)
        except (OSError, ValueError):
            continue
        if isinstance(rec, dict) and rec.get("kind") == "interactive":
            live.add(str(rec.get("sessionId") or "")[:8])
    missing = [f"{name}（{cur}）" for name, cur in rows if cur not in live]
    if missing:
        return "warn", ("找不到互動 session：" + "、".join(missing)
                        + "；在新的桌面 session 裡跑 orchestrators.py register <實例>")
    return True, "、".join(f"{name}={cur}" for name, cur in rows) + " 的互動 session 在"


def selftest_ports(selftest_cfg, want):
    """selftest.ports[實例] 可以是一個埠或一串埠（work 有 8787 和 8799）。"""
    out = []
    for name, value in (selftest_cfg.get("ports") or {}).items():
        if name in want:
            out += [int(p) for p in (value if isinstance(value, list) else [value])]
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--release", required=True)
    ap.add_argument("--target", required=True, help="實例名或 all")
    ap.add_argument("--skip", default="")
    args = ap.parse_args(argv)
    cfg = {}
    try:
        with open(os.path.join(rel_layout.home(), "shared", "release.json"), encoding="utf-8") as handle:
            cfg = json.load(handle)
    except (OSError, ValueError):
        pass
    st = cfg.get("selftest") or {}
    skip = set(filter(None, args.skip.split(","))) | set(st.get("skip") or [])
    want = rel_layout.instance_names() if args.target == "all" else (args.target,)
    ports = selftest_ports(st, want)
    labels = [l for t in want for l in (cfg.get("restart") or {}).get(t, [])]
    sha = rel_layout.build_info(args.release).get("sha", "")
    current = current_root(args.release)
    checks = [("T1", lambda: t1_imports(current=current)), ("T2", t2_hooks), ("T3", lambda: t3_settings(current=current)),
              ("T4", t4_mail), ("T5", lambda: t5_panel(ports, sha)), ("T6", lambda: t6_hwmon(labels)), ("T7", t7_engine),
              ("T8", lambda: t8_interactive(want))]
    failed = []
    for tag, fn in checks:
        if tag in skip:
            print(f"SKIP {tag}（設定略過）")
            continue
        ok, msg = fn()
        print(f"{'SKIP' if ok is None else 'WARN' if ok == 'warn' else 'PASS' if ok else 'FAIL'} {tag} {msg}")
        if ok is False:
            failed.append(tag)
    print(f"自我測試 {args.release} → {args.target}：" + (f"失敗 {','.join(failed)}" if failed else "全部通過"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
