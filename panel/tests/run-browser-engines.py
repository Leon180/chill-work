#!/usr/bin/env python3
"""把**這一份 checkout** 的六支瀏覽器測試，在 Chromium 與 WebKit 各跑一輪。

跑法：
    python3 tests/run-browser-engines.py                 # 兩個引擎都跑
    python3 tests/run-browser-engines.py --engine webkit # 只跑 WebKit
    python3 tests/run-browser-engines.py -k tracking     # 只跑檔名含 tracking 的

為什麼要 WebKit：之後如果把面板包成 Tauri，殼裡是系統的 WebKit，不是 Chrome。
APP-ASSESSMENT.md §4 已經證明這批測試在 WebKit 26.6 下會過，這支把它變成常態回歸，
而**Chromium 那一輪原封不動**——tests/run-browser-on-this-checkout.py 一個字都沒改。

做法跟 run-browser-on-this-checkout.py 一樣是「純機械改寫」：原檔一個字都不動，
複製到暫存目錄後只換五樣東西（引擎、Chrome 執行檔、origin、ROOT、截圖目錄），
每一樣改完都驗過（見 rewrite()），改不到就整支拒絕執行，不會靜悄悄地測到別的東西。

WebKit 從哪來：Playwright 自己的 WebKit（約 80 MB），裝在 PLAYWRIGHT_BROWSERS_PATH
指到的專屬目錄，不碰 ~/Library/Caches/ms-playwright。沒裝的話這支會告訴你怎麼裝。
⚠️ Playwright 的 WebKit 不等於系統 Safari 的 WebKit
（https://playwright.dev/docs/browsers ），它比較新；真的 Tauri 殼要另外 smoke。
"""
import argparse
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# playwright 的 node 套件。**不放 /tmp**：2026-09-14 發現 /private/tmp 那份被系統例行清理剪掉
# package.json／index.js，require 直接失敗。預設放在 BROWSERS_PATH 旁邊的穩定位置，
# 版本要跟 BROWSERS_PATH 裡的 webkit-<revision> 對得上（見 ORCH-ENTRY.md §7）。
PLAYWRIGHT_HOME = os.path.join(os.path.expanduser("~"), ".cache", "cat-cafe-panel", "node")
PLAYWRIGHT = os.environ.get("PANEL_PLAYWRIGHT") or os.path.join(PLAYWRIGHT_HOME, "node_modules", "playwright")
BROWSERS_PATH = os.environ.get(
    "PLAYWRIGHT_BROWSERS_PATH",
    os.path.join(os.path.expanduser("~"), ".cache", "cat-cafe-panel", "playwright"))
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

# needs_panel：測試自己不會起面板，要我們起一份再把 origin 指過去。
TESTS = (
    {"name": "mixed-actors-browser.cjs", "needs_panel": True},
    {"name": "actor-spacing-browser.cjs", "needs_panel": True},
    {"name": "tracking-browser.cjs", "needs_panel": True},
    {"name": "progress-browser.cjs", "needs_panel": True},     # 任務進度（2026-09-15）
    {"name": "change-flow-browser.cjs", "needs_panel": True},  # 變更流向（2026-09-22）
    {"name": "meadow-browser.cjs", "needs_panel": True},
    {"name": "panel-controls-browser.cjs", "needs_panel": False},
    {"name": "panel-confirm-browser.cjs", "needs_panel": False},
    {"name": "panel-xss-browser.cjs", "needs_panel": False},
    # 右欄常駐終端：自己起 tests/term_test.py --serve（假 claude），iframe／焦點／WebKit 是重點
    {"name": "right-term-browser.cjs", "needs_panel": False},
    # shell 分頁＋任務↔分頁雙向跳轉＋權限 chip 條件式自動連線（2026-09-15）：同樣自己起 term_test.py --serve
    {"name": "shell-jump-browser.cjs", "needs_panel": False},
    # 「跟牠說話」pending 顯示與「看起來停了→叫醒並送出」：自己起面板（PANEL_TERMINAL=0），API 全攔
    {"name": "tell-pending-browser.cjs", "needs_panel": False},
    # 結案盤點：自己起面板（PANEL_TERMINAL=0），/api/close-sweep*、/api/state 全攔，不碰真的結案帳本
    {"name": "close-sweep-browser.cjs", "needs_panel": False},
    # 每支 session 的資源與 token 用量（2026-09-17）：自己起面板（PANEL_TERMINAL=0），
    # /api/state 與 /api/resources 全攔——不依賴任何真的 session，也不讀真的 transcript
    {"name": "resource-ui-browser.cjs", "needs_panel": False},
    # 右欄第一格仍自動連上 orchestrator（2026-09-16 移除那塊專屬 UI 之後的回歸）：
    # 自己起面板（終端預設開），/api/orch/primary 刻意不攔——要測的就是真的接線
    {"name": "orch-primary-browser.cjs", "needs_panel": False},
    # Slack 訊息檢視的 XSS（2026-09-16）：自己起面板（PANEL_SLACK=1、PANEL_TERMINAL=0、
    # 所有路徑指到暫存目錄），/api/slack/* 全攔。**不需要真 token、不打真的 Slack。**
    {"name": "panel-slack-xss-browser.cjs", "needs_panel": False},
    # 字級四段切換與深色模式（ADR-0019，2026-09-16）：自己起面板（PANEL_TERMINAL=0），
    # /api/state 攔掉。WebKit 這一輪特別有意義——CSS zoom 與 dvh 的互動是兩引擎各自實作的。
    {"name": "fontsize-darkmode-browser.cjs", "needs_panel": False},
    # 決策收件匣（ADR-0021，2026-09-22）：自己起面板（PANEL_TERMINAL=0、決策檔／jobs／登記檔都在暫存目錄、
    # PATH 前放假的 claude）。/api/decisions 與兩條 POST **不攔**——送出後驗暫存 inbox 真的多了檔。
    {"name": "decisions-browser.cjs", "needs_panel": False},
    # 未結案清單（A-2，2026-10-14）：自己起面板、/api/state 與 /api/open-items 用假資料（含 XSS 與 javascript: 連結）
    {"name": "open-items-browser.cjs", "needs_panel": False},
    # 新版切換（DESIGN-release-deploy §7，2026-10-15）：自己起面板；CHILL_HOME、拋棄式 repo（真的 chill_release.py
    # build 兩版）、launchctl 與自我測試替身全在暫存目錄。不攔 API——送出後驗暫存的 current 連結真的換了。
    {"name": "release-browser.cjs", "needs_panel": False},
    # 桌面寵物頁（2026-10-14）：殼會收到的 rects／open 訊息、長按拖曳、位置記憶；WebKit 才是殼真正用的引擎
    {"name": "pets-browser.cjs", "needs_panel": False},
    # 報告檢視＋段落評論（2026-10-14）：真的後端、暫存指標倉與 jobs；選取→錨點→送出→作者 inbox 收到一行指標
    {"name": "mail-browser.cjs", "needs_panel": False},
    # 面板重啟後舊分頁送出：403 bad token → 自動換 token 重送（2026-10-14 Leon 遇到）。自己起面板、中途重啟。
    {"name": "token-refresh-browser.cjs", "needs_panel": False},
)
# 測試裡寫死的截圖目錄 → 暫存子目錄（不要把 /private/tmp 或 docs/shots 弄髒）
SHOT_DIRS = {
    "/private/tmp/workroom-mixed-qa": "mixed-shots",
    "/private/tmp/workroom-spacing-qa": "spacing-shots",
    "/private/tmp/workroom-tracking-qa": "tracking-shots",
    "/private/tmp/workroom-progress-qa": "progress-shots",
    "/private/tmp/workroom-meadow-qa": "meadow-shots",
}


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def rewrite(source, name, engine, tmp, port):
    """純機械改寫。每一項都自己驗過改到了，改不到就 sys.exit。"""
    out = source

    # 舊寫法的 playwright 路徑（/private/tmp，2026-09-14 被系統清理剪掉）一律導到 PLAYWRIGHT。
    # 分支上的測試已經改成讀 PANEL_PLAYWRIGHT／穩定位置，但 main 那邊之後新增的測試
    # （meadow-browser、panel-xss-browser）還是舊寫法——合併後不在這裡接住，那幾輪會直接
    # `Cannot find module`，而且是文字合併看不出來的衝突。
    legacy = "require('/private/tmp/workroom-design-qa/node_modules/playwright')"
    out = out.replace(legacy, "require(" + json.dumps(PLAYWRIGHT) + ")")
    if "/private/tmp/workroom-design-qa/node_modules/playwright" in out:
        sys.exit(f"{name}：還有沒換掉的 /private/tmp playwright 路徑（寫法不是 require('…')），拒絕執行")

    if engine == "webkit":
        before = out
        out = out.replace("const {chromium} = require(", "const {webkit: chromium} = require(")
        if out == before:
            sys.exit(f"{name}：找不到 `const {{chromium}} = require(` —— 換不了引擎，拒絕執行")
        # WebKit 沒有 Chrome 的執行檔可指；把那個參數整個拿掉（空白數量不固定，用 regex）
        out, n = re.subn(r"executablePath\s*:\s*'[^']*',\s*", "", out)
        if n == 0:
            sys.exit(f"{name}：找不到 executablePath —— 這樣會叫 WebKit 去跑 Chrome，拒絕執行")
        if CHROME in out or "executablePath" in out:
            sys.exit(f"{name}：還有殘留的 Chrome 執行檔路徑，拒絕執行")
        if "{webkit: chromium}" not in out:
            sys.exit(f"{name}：改寫後沒看到 webkit，拒絕執行")

    # ROOT：複製檔在暫存目錄，path.dirname(__dirname) 會指到暫存的上一層
    out = out.replace("const ROOT = path.dirname(__dirname);",
                      "const ROOT = " + json.dumps(ROOT) + ";")
    # 截圖：docs/shots 與寫死的 /private/tmp/workroom-*-qa 一律改到暫存目錄
    out = out.replace("path.join(ROOT, 'docs', 'shots')",
                      json.dumps(os.path.join(tmp, "controls-shots")))
    for old, sub in SHOT_DIRS.items():
        out = out.replace(old, os.path.join(tmp, sub))
    # origin：寫死 8797 的那幾支指到我們起的面板
    out = out.replace("127.0.0.1:8797", f"127.0.0.1:{port}")

    # 只認「真的會連過去」的那個形式：說明文字裡提到 8797 不算（tracking-browser.cjs 的檔頭就有）
    if "127.0.0.1:8797" in out:
        sys.exit(f"{name}：還有沒換掉的 127.0.0.1:8797，拒絕執行（會打到主 checkout 的面板）")
    # 同上：說明文字提到 docs/shots 不算，會真的寫進去的是那個 path.join 運算式
    if "ROOT, 'docs'" in out or 'ROOT, "docs"' in out:
        sys.exit(f"{name}：還會寫到 docs/shots，拒絕執行（測試不該弄髒版控）")
    return out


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


def check_engine(engine):
    """跑之前先確認引擎真的在，不然會得到一個看不懂的 node 例外。"""
    if engine == "chromium":
        if not os.path.exists(CHROME):
            sys.exit(f"找不到 Chrome：{CHROME}")
        return
    if not os.path.isdir(BROWSERS_PATH) or not any(
            d.startswith("webkit-") for d in os.listdir(BROWSERS_PATH)):
        sys.exit(f"{BROWSERS_PATH} 裡沒有 webkit。裝一次（約 80 MB）：\n"
                 f"  PLAYWRIGHT_BROWSERS_PATH={BROWSERS_PATH} \\\n"
                 f"    env -C {PLAYWRIGHT_HOME} npx --no-install playwright install webkit")


def run_one(test, engine, tmp, port, env_base):
    with open(os.path.join(ROOT, "tests", test["name"]), encoding="utf-8") as fh:
        source = fh.read()
    body = rewrite(source, test["name"], engine, tmp, port)
    path = os.path.join(tmp, f"{engine}-{test['name']}")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(body)

    env = dict(env_base)
    if test["needs_panel"]:
        env["PANEL_ORIGIN"] = f"http://127.0.0.1:{port}"      # tracking-browser.cjs 讀這個
        env["QA_OUT"] = os.path.join(tmp, "tracking-shots")
    started = time.time()
    r = subprocess.run(["node", path], capture_output=True, text=True, timeout=900, env=env)
    out = (r.stdout + r.stderr).strip()
    mark = "✅" if r.returncode == 0 else "❌"
    print(f"  {mark} {engine:8} {test['name']:28} rc={r.returncode}  {time.time() - started:.1f}s")
    lines = out.splitlines()
    tail = lines[-(3 if r.returncode == 0 else 25):]
    # 失敗時先把每一條 FAIL 印出來：只印尾段的話，早段的 FAIL 會被截掉，只剩「58/60 passed」看不出是哪兩條
    # （2026-09-14 第二輪實際踩到）。
    if r.returncode != 0:
        for line in lines[:-len(tail)] if len(lines) > len(tail) else []:
            if line.startswith("FAIL") or "例外" in line:
                print("       ", line[:1500])
    for line in tail:
        print("       ", line)
    return r.returncode


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", choices=("chromium", "webkit", "both"), default="both")
    ap.add_argument("-k", dest="filter", default="", help="只跑檔名含這段字的測試")
    args = ap.parse_args()
    engines = ("chromium", "webkit") if args.engine == "both" else (args.engine,)
    tests = [t for t in TESTS if args.filter in t["name"]]
    if not tests:
        sys.exit(f"-k {args.filter!r} 一支都沒選到")
    for engine in engines:
        check_engine(engine)

    tmp = tempfile.mkdtemp(prefix="panel-browser-engines-")
    port, notes = free_port(), os.path.join(tmp, "notes.json")
    env_base = dict(os.environ,
                    PLAYWRIGHT_BROWSERS_PATH=BROWSERS_PATH,
                    # 自己起面板的那兩支也要隔離：別讀到 Leon 真的便條與追蹤資料
                    PANEL_NOTES_PATH=notes,
                    PANEL_TRACKING_DIR=os.path.join(tmp, "tracking"),
                    # 2026-10-14：面板讀決策時會把 .md 連結放進指標倉、標報告狀態（寫入）。共用的這份面板
                    # 沒隔離時，真的寫進了 ~/.claude/orch-mail。指標倉與決策檔一律放暫存。
                    ORCH_MAIL_DIR=os.path.join(tmp, "orch-mail"),
                    EVENT_BUS_DB=os.path.join(tmp, "event-bus.sqlite3"),
                    PANEL_DECISIONS_PATH=os.path.join(tmp, "decisions.json"))
    srv_env = dict(env_base, PANEL_PORT=str(port), PANEL_HEADLESS="1",
                   PANEL_ORCH_SH=os.path.join(tmp, "no-orch.sh"))
    srv = subprocess.Popen([sys.executable, os.path.join(ROOT, "panel.py")], env=srv_env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    worst = 0
    try:
        wait_for_own_server(srv, f"http://127.0.0.1:{port}", notes)
        print(f"面板：{ROOT} @ 127.0.0.1:{port}（pid {srv.pid}）")
        print(f"WebKit 來源：{BROWSERS_PATH}")
        for engine in engines:
            print(f"── {engine} ──")
            for test in tests:
                worst = max(worst, run_one(test, engine, tmp, port, env_base))
    finally:
        srv.terminate()
        srv.wait(timeout=10)
        shutil.rmtree(tmp, ignore_errors=True)
    print("全部綠" if worst == 0 else f"有測試沒過（rc={worst}）")
    return worst


if __name__ == "__main__":
    sys.exit(main())
