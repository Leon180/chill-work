#!/usr/bin/env python3
"""切換後的自我測試（DESIGN-release-deploy §6 第 5 步）。**從被測的那一版 release 裡執行**。

  python3 selftest.py --release <name> --target personal|work|all [--skip T4,T5]

每一項印一行 PASS／FAIL／SKIP，最後一行是總結；有任何 FAIL → exit 1。
  T1 匯入與狀態前綴   dispatch／orchestrator 的 config 匯得進來；state_path 沒有分叉到新前綴
  T2 hooks            release 裡的 hooks/*.test.sh（暫存 HOME）全過；dispatch/hooks/*.py 能編譯
  T3 派工設定         渲染出的 worker-settings 是合法 JSON、deny 含 ~/.chill-work/**、hook 路徑沒有 releases/
  T4 郵件             每個實例 orch_mail.py list exit 0（唯讀）
  T5 面板             shared/release.json 的 selftest.ports：20 秒內 /api/version 回這一版的 sha
  T6 hwmon            restart 清單有 com.*.hwmon 時，launchctl print 看得到 pid
"""
import argparse
import glob
import json
import os
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.realpath(__file__))
REL = os.path.dirname(HERE)                       # 這一版 release 的根
sys.path.insert(0, HERE)
import rel_layout  # noqa: E402

PY = sys.executable


def _run(argv, cwd=None, env=None, timeout=120):
    try:
        proc = subprocess.run(argv, cwd=cwd, env={**os.environ, **(env or {})}, capture_output=True, text=True,
                              timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 99, f"{type(exc).__name__}: {exc}"
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def t1_imports():
    for comp in ("dispatch", "orchestrator"):
        rc, out = _run([PY, "-c", "import config; print(config._PATH)"], cwd=os.path.join(REL, comp),
                       env={"PYTHONDONTWRITEBYTECODE": "1"})
        if rc:
            return False, f"{comp} config 匯不進來：{out[-300:]}"
    rc, out = _run([PY, "-c", "import config; print(config.state_path('board-events.jsonl'))"],
                   cwd=os.path.join(REL, "dispatch"), env={"PYTHONDONTWRITEBYTECODE": "1"})
    if rc:
        return False, f"state_path 失敗：{out[-300:]}"
    path = out.splitlines()[-1]
    others = [p for p in glob.glob(os.path.join(os.path.dirname(path), "*-board-events.jsonl")) if p != path]
    if not os.path.exists(path) and others:
        return False, f"狀態前綴分叉：解析到 {path}（不存在），但已有 {others[0]}——shared/dispatch/config.json 少了 state.prefix？"
    return True, f"config 正常；狀態檔 {path}"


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


def t3_settings():
    home = os.path.expanduser("~")
    for comp in ("dispatch", "orchestrator"):
        rc, out = _run([PY, "-c", "import config; print(config.render_worker_settings())"], cwd=os.path.join(REL, comp),
                       env={"PYTHONDONTWRITEBYTECODE": "1", "ORCH_V1_LIB": os.path.join(REL, "dispatch")})
        if rc:
            return False, f"{comp} 渲染失敗：{out[-300:]}"
        path = out.splitlines()[-1]
        try:
            with open(path, encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError) as exc:
            return False, f"{comp} 的 {path} 讀不了：{exc}"
        if f"Write({home}/.chill-work/**)" not in (data.get("permissions") or {}).get("deny", []):
            return False, f"{comp} 的 deny 沒有 ~/.chill-work/**"
        pinned = [c for c in _commands(data) if "/releases/" in c]
        if pinned:
            return False, f"{comp} 的 hook 釘在某一版：{pinned[0][:160]}"
    return True, "兩份 worker-settings 合法、deny 含 ~/.chill-work、hook 沒釘版"


def t4_mail():
    try:
        with open(os.path.expanduser("~/.claude/orch-instances.json"), encoding="utf-8") as handle:
            names = ["work"] + [i["name"] for i in json.load(handle).get("instances", []) if i.get("name") != "work"]
    except (OSError, ValueError, KeyError, TypeError):
        names = ["work"]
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


def t6_hwmon(labels):
    labels = [l for l in labels if l.endswith(".hwmon")]
    if not labels:
        return None, "這個 target 不重啟 hwmon"
    launchctl = os.environ.get("CHILL_LAUNCHCTL") or "launchctl"
    for label in labels:
        rc, out = _run([launchctl, "print", f"gui/{os.getuid()}/{label}"], timeout=30)
        if rc or "pid =" not in out:
            return False, f"{label} 沒有在跑：{out[-200:]}"
    return True, "hwmon 在跑"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--release", required=True)
    ap.add_argument("--target", required=True, choices=sorted(rel_layout.TARGET_LINKS))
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
    want = ("personal", "work") if args.target == "all" else (args.target,)
    ports = [int(p) for t, p in (st.get("ports") or {}).items() if t in want]
    labels = [l for t in want for l in (cfg.get("restart") or {}).get(t, [])]
    sha = rel_layout.build_info(args.release).get("sha", "")
    checks = [("T1", t1_imports), ("T2", t2_hooks), ("T3", t3_settings), ("T4", t4_mail),
              ("T5", lambda: t5_panel(ports, sha)), ("T6", lambda: t6_hwmon(labels))]
    failed = []
    for tag, fn in checks:
        if tag in skip:
            print(f"SKIP {tag}（設定略過）")
            continue
        ok, msg = fn()
        print(f"{'SKIP' if ok is None else 'PASS' if ok else 'FAIL'} {tag} {msg}")
        if ok is False:
            failed.append(tag)
    print(f"自我測試 {args.release} → {args.target}：" + (f"失敗 {','.join(failed)}" if failed else "全部通過"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
