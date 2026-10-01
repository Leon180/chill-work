#!/usr/bin/env python3
"""把字級與深色模式（ADR-0019）的每一道守門**拆掉**，確認對應的測試會變紅。

「全綠」只證明守門在時測試是綠的；沒證明守門不在時測試會紅
（契約：沒測過失敗路徑的偵測器等於沒測過）。這一支特別必要，因為外觀類的測試
最容易寫成「量到了一個數字」而不是「量到了對的東西」——
本輪就真的踩到兩次：對比度第一版只看元素自己的 background（透明時算出 21:1），
xterm 字級第一版量到外層 .xterm（永遠是繼承來的 14px）。

做法同 tests/right_term_mutants.py：複製 repo 到暫存目錄、對單一檔案做字串替換
（一處都替換不到就算 runner 自己壞了）、只跑相關的那一支測試，看**指定的那幾條**是否紅。

用法：
    python3 tests/appearance_mutants.py              # 不含跨 origin 那兩條（約 2 分鐘）
    python3 tests/appearance_mutants.py --cross      # 另加終端跨 origin 的兩條（每條約 70 秒）
    python3 tests/appearance_mutants.py -k 白名單     # 只跑名稱含這段字的
"""
import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# (名稱, 檔案, 舊字串, 新字串, 跑哪一支, 預期變紅的測試名稱片段)
MUTANTS = [
    # ── 深色模式 ────────────────────────────────────────────────
    ("深色漏掉詳情抽屜的背景變數（改回寫死的白）", "panel.html",
     "#detail{box-sizing:border-box;width:min(430px,100%);max-width:100%;border-right:2px solid var(--line);background:var(--surface);",
     "#detail{box-sizing:border-box;width:min(430px,100%);max-width:100%;border-right:2px solid var(--line);background:#fff;",
     "appearance", ["正文對比不足：#detail h2"]),
    ("深色漏掉表格的背景變數", "panel.html",
     ".work-table{width:100%;table-layout:fixed;border-collapse:collapse;background:var(--surface)}",
     ".work-table{width:100%;table-layout:fixed;border-collapse:collapse;background:#fff}",
     "appearance", ["正文對比不足：.work-table td"]),
    ("舞台濾鏡整個拿掉（深色下插畫不降亮度）", "panel.html",
     "  :root[data-color-scheme=\"dark\"] #cafe,\n  :root[data-color-scheme=\"dark\"] #imp-preview{filter:brightness(.85)}",
     "", "appearance", ["舞台要有 brightness 濾鏡"]),
    ("舞台改成去彩度（不是只降亮度）", "panel.html",
     "#imp-preview{filter:brightness(.85)}", "#imp-preview{filter:grayscale(1) brightness(.85)}",
     "appearance", ["舞台只准降亮度"]),
    ("skin 的深色只蓋在 html 上（pocket 留在淺色）", "panel.html",
     ':root[data-color-scheme="dark"] body[data-skin="pocket"]{',
     ':root[data-color-scheme="dark"] html[data-never-matches]{',
     "appearance", ["pocket/dark：底色不夠暗"]),
    ("配色按鈕改回 data-color-scheme（跟 <html> 撞名）", "panel.html",
     [("data-scheme=\"light\"", "data-color-scheme=\"light\""),
      ("data-scheme=\"dark\"", "data-color-scheme=\"dark\""),
      ("data-scheme=\"system\"", "data-color-scheme=\"system\""),
      ("document.querySelectorAll('[data-scheme]')", "document.querySelectorAll('[data-color-scheme]')"),
      ("b.dataset.scheme === PREFS.scheme()", "b.dataset.colorScheme === PREFS.scheme()")],
     None, "appearance", ["按鈕標對了"]),
    ("跟隨系統時不監聽系統換色", "js/prefs.js",
     "      if (mq.addEventListener) mq.addEventListener('change', onChange);\n"
     "      else if (mq.addListener) mq.addListener(onChange);",
     "      void onChange;",
     "appearance", ["系統換淺色 → 跟著換"]),
    ("配色白名單拆掉（什麼字串都收）", "js/prefs.js",
     "    return SCHEMES.indexOf(s) >= 0 ? s : null;", "    return s;",
     "prefs", ["配色白名單"]),

    # ── 字級 ────────────────────────────────────────────────────
    ("倍率白名單改成夾值（不合法就退到預設，而不是拒絕）", "js/prefs.js",
     "    for (var i = 0; i < SCALES.length; i++) if (SCALES[i] === n) return n;\n    return null;",
     "    for (var i = 0; i < SCALES.length; i++) if (SCALES[i] === n) return n;\n    return DEFAULT_SCALE;",
     "prefs", ["白名單：四段之外一律 null"]),
    ("localStorage 不包 try/catch", "js/prefs.js",
     "    try { return global.localStorage.getItem(key); } catch (e) { return null; }",
     "    return global.localStorage.getItem(key);",
     "appearance", ["localStorage 丟例外時面板整個沒起來"]),
    ("viewport 單位不除掉倍率（#app-shell 回到 100dvh）", "panel.html",
     "#app-shell{height:calc(var(--vh) * 100);min-height:0}", "#app-shell{height:100dvh;min-height:0}",
     "appearance", ["不該有縱向捲軸"]),
    ("分隔線不換算 zoom（rect 與 clientX 直接相減）", "js/splitter.js",
     "      apply((opts.layout.getBoundingClientRect().right - e.clientX) / zoom());",
     "      apply(opts.layout.getBoundingClientRect().right - e.clientX);",
     "appearance", ["分隔線要跟著游標 1:1"]),
    ("zoomOf 的 0／NaN 退路拆掉", "js/splitter.js",
     "    return Number.isFinite(z) && z > 0 ? z : 1;", "    return z;",
     "splitter", ["zoomOf"]),
]

# 跨 origin 那兩條要起 tests/term_test.py --serve 的完整 fixture，比較慢，預設不跑。
CROSS_MUTANTS = [
    ("終端的倍率白名單拆掉", "js/term.js",
     "    if (FONT_SCALES.indexOf(d.scale) < 0) return;", "    if (false) return;",
     "right_term", ["RA 非白名單的倍率"]),
    ("終端收訊息不驗來源", "js/term.js",
     "    if (!origin || e.origin !== origin || e.source !== window.parent) return;",
     "    if (false) return;",
     "right_term", ["RA 來源不符的訊息被忽略"]),
    ("終端的配色白名單拆掉", "js/term.js",
     "    if (SCHEMES.indexOf(d.scheme) < 0) return;          // 白名單，其餘整個訊息丟掉",
     "    if (false) return;",
     "right_term", ["RA 非白名單的倍率／配色"]),
]

ANSI = re.compile(r"\x1b\[[0-9;]*m")


def copy_tree(dst):
    for f in glob.glob(os.path.join(ROOT, "*.py")) + glob.glob(os.path.join(ROOT, "*.html")):
        os.makedirs(dst, exist_ok=True)
        shutil.copy2(f, os.path.join(dst, os.path.basename(f)))
    for d in ("js", "vendor", "tests", "worlds", "restore"):
        src = os.path.join(ROOT, d)
        if os.path.isdir(src):
            shutil.copytree(src, os.path.join(dst, d))


def run(dst, runner, port):
    env = dict(os.environ, TERM_TEST_PORT=str(port), PANEL_TEST_PORT=str(port + 1))
    if runner in ("prefs", "splitter"):
        cjs = "tests/prefs.cjs" if runner == "prefs" else "tests/splitter.cjs"
        r = subprocess.run(["node", "--test", cjs], cwd=dst, env=env,
                           capture_output=True, text=True, timeout=120)
        out = ANSI.sub("", r.stdout + r.stderr)
        return [l.strip()[2:] for l in out.splitlines() if l.strip().startswith("✖ ")], out
    cjs = ("tests/fontsize-darkmode-browser.cjs" if runner == "appearance"
           else "tests/right-term-browser.cjs")
    r = subprocess.run(["node", cjs], cwd=dst, env=env,
                       capture_output=True, text=True, timeout=900)
    out = ANSI.sub("", r.stdout + r.stderr)
    if runner == "right_term":
        return [l[5:] for l in out.splitlines() if l.startswith("FAIL ")], out
    # fontsize-darkmode 用 node:assert，紅的長相是 AssertionError 那一行
    if r.returncode == 0:
        return [], out
    reds = [l.strip() for l in out.splitlines() if "AssertionError" in l or l.strip().startswith("+ actual")]
    return (reds or ["EXIT-NONZERO（沒解析到 AssertionError）"]), out


def main():
    mutants = MUTANTS + (CROSS_MUTANTS if "--cross" in sys.argv else [])
    if "-k" in sys.argv:
        key = sys.argv[sys.argv.index("-k") + 1]
        mutants = [m for m in mutants if key in m[0]]
    if not mutants:
        sys.exit("沒有符合的突變")

    base = tempfile.mkdtemp(prefix="appearance-mutants-")
    ctrl = os.path.join(base, "control")
    copy_tree(ctrl)
    for runner in sorted({m[4] for m in mutants}):
        reds, out = run(ctrl, runner, 8920)
        if reds:
            print(f"CONTROL-RED {runner}: {reds}\n{out[-1800:]}")
            sys.exit(2)
    print("CONTROL-OK 對照組（未突變）每一支都全綠")

    failures = 0
    for i, (name, rel, old, new, runner, must_fail) in enumerate(mutants):
        dst = os.path.join(base, f"m{i}")
        copy_tree(dst)
        path = os.path.join(dst, rel)
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        edits = old if isinstance(old, list) else [(old, new)]
        missing = [o for o, _ in edits if src.count(o) < 1]
        if missing:
            print(f"RUNNER-BROKEN {name}: 替換目標在 {rel} 出現 0 次：{missing[0][:70]!r}")
            failures += 1
            continue
        for o, n in edits:
            src = src.replace(o, n)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(src)
        reds, out = run(dst, runner, 8924 + i * 4)
        hit = [m for m in must_fail if any(m in r for r in reds)]
        ok = len(hit) == len(must_fail)
        failures += not ok
        print(("KILLED   " if ok else "SURVIVED ") + f"{name}：預期變紅 {must_fail} → 實際 {hit}")
        if not ok:
            print("   其餘紅的：", reds[:4])
    n = len(mutants)
    print(f"\n{n - failures}/{n} 個突變被測試抓到   (work dir: {base})")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
