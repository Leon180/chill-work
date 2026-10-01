#!/usr/bin/env python3
"""把 Codex 的兩支瀏覽器測試打到**這一份 checkout** 的面板上跑，原檔一個字都不動。

跑法：python3 tests/run-browser-on-this-checkout.py

為什麼需要：`mixed-actors-browser.cjs`／`actor-spacing-browser.cjs` 把 origin 寫死成
`http://127.0.0.1:8797`——那是主 checkout 常駐的面板。在 worktree 裡直接跑，
測到的是 main 的程式碼，不是你改的這一份，而且照樣會「通過」。

做法：用系統給的空 port 起這份 checkout 的 panel.py（便條與 orch.sh 指到暫存路徑），
**確認回應的真的是它**（子行程活著、/api/notes 回報的便條路徑是我們給的），
再把兩支測試複製到暫存目錄、只換 origin 與截圖目錄後依序跑。

⚠️ 2026-09-11 踩過：寫死 port 時，別的 worker 的面板在中途佔了同一個 port，
我們的伺服器 bind 失敗、測試卻打到別人的面板上，而且兩支都 PASS。
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TESTS = ("mixed-actors-browser.cjs", "actor-spacing-browser.cjs")
SHOT_DIRS = {"/private/tmp/workroom-mixed-qa": "mixed-shots",
             "/private/tmp/workroom-spacing-qa": "spacing-shots"}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_for_own_server(srv, base, notes_path):
    for _ in range(60):
        if srv.poll() is not None:
            sys.exit(f"面板起不來（rc={srv.returncode}），多半是 port 被佔：\n{srv.stderr.read()}")
        try:
            with urllib.request.urlopen(base + "/api/notes", timeout=2) as r:
                if json.loads(r.read()).get("path") == notes_path:
                    return
        except OSError:
            pass
        time.sleep(0.25)
    sys.exit("15 秒內沒等到「我們自己的」面板")


def run_copy(name, tmp, port):
    with open(os.path.join(ROOT, "tests", name), encoding="utf-8") as fh:
        src = fh.read()
    copy = src.replace("127.0.0.1:8797", f"127.0.0.1:{port}")
    for old, sub in SHOT_DIRS.items():
        copy = copy.replace(old, os.path.join(tmp, sub))
    if "8797" in copy:
        sys.exit(f"{name}：還有沒換掉的 8797，拒絕執行（會打到主 checkout 的面板）")
    path = os.path.join(tmp, name)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(copy)
    r = subprocess.run(["node", path], capture_output=True, text=True, timeout=600)
    out = (r.stdout + r.stderr).strip()
    print(f"{name}: rc={r.returncode}")
    for line in out.splitlines()[-3:]:
        print("   ", line)
    return r.returncode


def main():
    tmp = tempfile.mkdtemp(prefix="panel-browser-on-checkout-")
    port, notes = free_port(), os.path.join(tmp, "notes.json")
    env = dict(os.environ, PANEL_PORT=str(port), PANEL_HEADLESS="1",
               PANEL_NOTES_PATH=notes, PANEL_ORCH_SH=os.path.join(tmp, "no-orch.sh"),
               # 任務追蹤指到暫存目錄：不然會讀到 Leon 真的 ~/.cat-cafe-panel/tracking（已開啟）
               PANEL_TRACKING_DIR=os.path.join(tmp, "tracking"))
    srv = subprocess.Popen([sys.executable, os.path.join(ROOT, "panel.py")], env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    try:
        wait_for_own_server(srv, f"http://127.0.0.1:{port}", notes)
        print(f"面板：{ROOT} @ 127.0.0.1:{port}（pid {srv.pid}）")
        return max(run_copy(name, tmp, port) for name in TESTS)
    finally:
        srv.terminate()
        srv.wait(timeout=10)
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
