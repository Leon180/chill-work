#!/usr/bin/env python3
"""突變測試：把這一輪新加的每一處跳脫逐一拿掉，XSS 測試必須變紅。

跑法：python3 tests/mutations-xss.py [--engine chromium|webkit|both]

為什麼要有這支：一支「全過」的測試，可能是因為它什麼都沒在測。
唯一能證明它有射程的方法，是故意把防線弄壞，看它會不會叫。
**每一條都列出來，包含沒抓到的**——沒抓到就是測試的漏洞，寫在報告裡比藏起來有價值。

做法跟 tests/mutations-confirm.py 一樣：在暫存的 checkout 副本上改，
原始工作區一個字都不動，一次只壞一個。

⚠️ 這裡有兩類突變，混在一起看會誤判：
  - 「拿掉跳脫」→ 測試的 (a) 沒有 script 執行 那一半該叫
  - 「把字元砍掉而不是跳脫」→ (a) 會過，該叫的是 (b) 文字原樣顯示 那一半
第二類是這支測試最容易退化的方向（消毒掉就不會被 XSS，但畫面就不是原文了），
所以刻意放了一條。
"""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# (名稱, 檔案, 要被取代的原文, 取代成什麼, 期望哪一支測試變紅)
MUTATIONS = [
    # ── 這一輪新加的跳脫，逐一拿掉 ──────────────────────────────
    ("貓名字底色 coat.b 不跳脫（style 屬性逃逸）", "panel.html",
     """style="background:'+esc(look.coat.b)+'">""",
     """style="background:'+look.coat.b+'">""",
     "panel-xss-browser.cjs"),
    ("擺設 z-index 不跳脫（style 屬性逃逸）", "panel.html",
     "    + esc(p.z||0) + '\">' + propArtHTML(p)",
     "    + (p.z||0) + '\">' + propArtHTML(p)",
     "panel-xss-browser.cjs"),
    ("擺設圖 width/height 不跳脫", "panel.html",
     "\" width=\"'+esc(prop.art.w||54)",
     "\" width=\"'+(prop.art.w||54)",
     "panel-xss-browser.cjs"),
    ("項圈 fill=coat.e 不跳脫（SVG 屬性逃逸）", "js/appearance.js",
     "fill=\"' + esc(coat.e) + '\"",
     "fill=\"' + coat.e + '\"",
     "panel-xss-browser.cjs"),
    ("項圈 SVG 的 width/height 不跳脫", "js/appearance.js",
     "      + ' width=\"' + esc(size.w) + '\" height=\"' + esc(size.h) + '\">'",
     "      + ' width=\"' + size.w + '\" height=\"' + size.h + '\">'",
     "panel-xss-browser.cjs"),
    ("圖檔角色 <img> 的 width/height 不跳脫", "js/appearance.js",
     "src=\"' + esc(src) + '\" width=\"' + esc(size.w)\n      + '\" height=\"' + esc(size.h) + '\"",
     "src=\"' + esc(src) + '\" width=\"' + size.w\n      + '\" height=\"' + size.h + '\"",
     "panel-xss-browser.cjs"),
    # 只挑**原值直接進屬性**的那個（cx）。同一段裡 `cx - w / 2`、`cy - h / 2`、`h / 2`
    # 這幾個位置先做了算術：字串 payload 進去會變成 NaN，**結構上就逃不出來**，
    # 拿掉跳脫也不會紅。那不是測試的漏洞，是那幾個位置本來就不可利用，
    # 所以刻意不放進突變清單（放了只會得到一條假的「沒抓到」）。
    ("項圈的 cx 不跳脫（原值直接進屬性）", "js/appearance.js",
     "+ '<circle cx=\"' + esc(cx) + '\"",
     "+ '<circle cx=\"' + cx + '\"",
     "panel-xss-browser.cjs"),

    # ── 共用的跳脫工具本身 ────────────────────────────────────
    ("共用跳脫整個失效（esc 變成原樣回傳）", "js/escape.js",
     "    return String(t == null ? '' : t).replace(/[&<>\"']/g, function (c) { return MAP[c]; });",
     "    return String(t == null ? '' : t);",
     "panel-xss-browser.cjs"),
    ("esc 漏掉 `\"`（屬性值關不住）", "js/escape.js",
     "  var MAP = {'&': '&amp;', '<': '&lt;', '>': '&gt;', '\"': '&quot;', \"'\": '&#39;'};",
     "  var MAP = {'&': '&amp;', '<': '&lt;', '>': '&gt;'};",
     "panel-xss-browser.cjs"),
    # 第二類：不是逃逸，是把字元砍掉。(a) 會過，(b) 必須叫。
    ("esc 改成「砍掉危險字元」而不是跳脫（畫面不再是原文）", "js/escape.js",
     "    return String(t == null ? '' : t).replace(/[&<>\"']/g, function (c) { return MAP[c]; });",
     "    return String(t == null ? '' : t).replace(/[&<>\"']/g, '');",
     "panel-xss-browser.cjs"),

    # ── 既有的防線：這支測試也該守得住 ─────────────────────────
    ("追蹤連結的白名單放寬（javascript: 進得來）", "js/tracking.js",
     "const safeUrl = u => /^https:\\/\\/(app\\.clickup\\.com|github\\.com)\\//.test(String(u || '')) ? String(u) : '';",
     "const safeUrl = u => String(u || '');",
     "panel-xss-browser.cjs"),
    ("動態標題不跳脫", "js/tracking.js",
     "<span class=\"trk-head\">' + esc(e.head) + '</span>",
     "<span class=\"trk-head\">' + e.head + '</span>",
     "panel-xss-browser.cjs"),
    # ── 2026-09-15 GitHub 追蹤擴充（釘選／通知清單）─────────────────
    ("釘選／通知清單的標題不跳脫", "js/tracking.js",
     "(t.title ? '<br><span class=\"trk-meta\">' + esc(t.title) + '</span>' : '')",
     "(t.title ? '<br><span class=\"trk-meta\">' + t.title + '</span>' : '')",
     "tracking-browser.cjs"),
    ("通知 reason 不跳脫", "js/tracking.js",
     "' <span class=\"trk-meta\">' + esc(t.reason_label) + '</span>'",
     "' <span class=\"trk-meta\">' + t.reason_label + '</span>'",
     "tracking-browser.cjs"),
    ("釘選／通知列的名稱不跳脫", "js/tracking.js",
     "data-external>' + esc(t.label) + '</a>' : esc(t.label);\n    const own",
     "data-external>' + t.label + '</a>' : t.label;\n    const own",
     "tracking-browser.cjs"),
    ("釘選／通知列的連結不經白名單", "js/tracking.js",
     "    const u = safeUrl(t.url);\n    const name",
     "    const u = String(t.url || '');\n    const name",
     "tracking-browser.cjs"),
    ("md() 的連結不限 http(s)（javascript: 連結組得出來）", "panel.html",
     ".replace(/\\[([^\\]]+)\\]\\((https?:[^)]+)\\)/g,",
     ".replace(/\\[([^\\]]+)\\]\\(([^)]+)\\)/g,",
     "panel-xss-browser.cjs"),
    ("md() 先組 HTML 再跳脫（順序反過來）", "panel.html",
     "  const inline = t => esc(t)",
     "  const inline = t => String(t)",
     "panel-xss-browser.cjs"),
    ("便條改用 innerHTML", "js/notes.js",
     "      var body = document.createElement('pre'); body.textContent = NOTES[id].text;",
     "      var body = document.createElement('pre'); body.innerHTML = NOTES[id].text;",
     "panel-xss-browser.cjs"),
    ("工作清單的 session 名稱不跳脫", "panel.html",
     "data-work-id=\"'+esc(k.id)+'\">'+esc(k.name||k.id)",
     "data-work-id=\"'+esc(k.id)+'\">'+(k.name||k.id)",
     "panel-xss-browser.cjs"),
]


def run(work, engine, test):
    r = subprocess.run([sys.executable, os.path.join(work, "tests", "run-browser-engines.py"),
                        "--engine", engine, "-k", test.replace(".cjs", "")],
                       capture_output=True, text=True, timeout=1200, cwd=work)
    return r.returncode, (r.stdout + r.stderr)


def first_assert(text):
    for line in text.splitlines():
        if "沒過" in line or "AssertionError" in line or "  - " in line:
            return line.strip()[:160]
    return "（沒有看到 AssertionError）"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", choices=("chromium", "webkit", "both"), default="chromium")
    args = ap.parse_args()

    parent = tempfile.mkdtemp(prefix="panel-xss-mutations-")
    work = os.path.join(parent, "checkout")
    caught, missed = [], []
    try:
        shutil.copytree(ROOT, work, ignore=shutil.ignore_patterns(
            ".git", ".claude", "__pycache__", "docs", "*.png"))

        # 對照組：沒有突變時必須全綠，不然下面每一條「紅」都不算證據
        for test in sorted({m[4] for m in MUTATIONS}):
            rc, out = run(work, args.engine, test)
            if rc != 0:
                sys.exit(f"對照組就不綠了（{test}），先修測試再跑突變：\n{out[-3000:]}")
            print(f"對照組 ✅ {test}")

        for i, (name, rel, old, new, test) in enumerate(MUTATIONS, 1):
            path = os.path.join(work, rel)
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            if src.count(old) != 1:
                sys.exit(f"#{i} {name}：在 {rel} 找到 {src.count(old)} 處原文（要剛好 1 處），"
                         f"突變沒套上去就不算測過")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(src.replace(old, new))
            rc, out = run(work, args.engine, test)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(src)                                  # 還原，一次只壞一個
            mark = "🔴 抓到" if rc != 0 else "🟢 沒抓到"
            print(f"#{i:2} {mark}  {name}  [{test}]")
            if rc != 0:
                print(f"      {first_assert(out)}")
                caught.append(name)
            else:
                missed.append(name)
    finally:
        shutil.rmtree(parent, ignore_errors=True)

    print(f"\n引擎 {args.engine}：{len(caught)}/{len(MUTATIONS)} 條被抓到")
    for name in missed:
        print(f"  沒抓到：{name}")
    return 0 if not missed else 1


if __name__ == "__main__":
    sys.exit(main())
