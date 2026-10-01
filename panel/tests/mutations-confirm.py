#!/usr/bin/env python3
"""突變測試：把新加的每一道防線逐一拿掉，對應的測試必須變紅。

跑法：python3 tests/mutations-confirm.py [--engine chromium|webkit|both]

為什麼要有這支：一支「全過」的測試，可能是因為它什麼都沒在測。
唯一能證明它有射程的方法，是故意把防線弄壞，看它會不會叫。
**每一條都列出來，包含沒抓到的**——沒抓到就是測試的漏洞，寫在報告裡比藏起來有價值。

做法：在暫存的 checkout 副本上改（用 git worktree 那份的檔案複製過去），
原始工作區一個字都不動。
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
    ("取消時仍送出（關閉一律當成確認）", "js/confirm.js",
     "dialog.addEventListener('close', function () { settle(false); });",
     "dialog.addEventListener('close', function () { settle(true); });",
     "panel-confirm-browser.cjs"),
    ("點「取消」也送出", "js/confirm.js",
     "cancelBtn.addEventListener('click', function () { settle(false); });",
     "cancelBtn.addEventListener('click', function () { settle(true); });",
     "panel-confirm-browser.cjs"),
    ("焦點沒鎖（不接管 Tab）", "js/confirm.js",
     "    if (e.key === 'Tab') {",
     "    if (false) {",
     "panel-confirm-browser.cjs"),
    ("關閉後焦點不還給觸發的按鈕", "js/confirm.js",
     "      try { back.focus(); } catch (e) {",
     "      try { void 0; } catch (e) {",
     "panel-confirm-browser.cjs"),
    ("Enter 不確認", "js/confirm.js",
     "    if (e.key === 'Enter' && e.target !== cancelBtn) {",
     "    if (false && e.target !== cancelBtn) {",
     "panel-confirm-browser.cjs"),
    ("危險動作的確認鈕不標 danger", "js/confirm.js",
     "    goBtn.className = 'pc-go' + (opts.danger ? ' danger' : '');",
     "    goBtn.className = 'pc-go';",
     "panel-confirm-browser.cjs"),
    ("停止用 CUR.id 而不是按下當下的 id", "panel.html",
     "    endAction('/api/stop', k.id);",
     "    endAction('/api/stop', CUR && CUR.id);",
     "panel-confirm-browser.cjs"),
    ("全部復原不比對 plan_hash", "js/restore.js",
     "    if (!PLAN || PLAN.plan_hash !== hash) {",
     "    if (false) {",
     "panel-confirm-browser.cjs"),
    ("外部連結的委派直接 open（繞過唯一出口）", "js/external.js",
     "    api.open(a.getAttribute('href'));",
     "    open(a.getAttribute('href'));",
     "panel-confirm-browser.cjs"),
    ("動態列的連結沒標 data-external（回到原生 _blank）", "js/tracking.js",
     'rel="noopener noreferrer" data-external>在 ',
     'rel="noopener noreferrer">在 ',
     "panel-confirm-browser.cjs"),
    ("openExternal 不擋非 http(s)", "js/external.js",
     "    return /^https?:\\/\\//i.test(s) ? s : '';",
     "    return s;",
     "panel-confirm-browser.cjs"),
    ("放寬追蹤連結的白名單", "js/tracking.js",
     "const safeUrl = u => /^https:\\/\\/(app\\.clickup\\.com|github\\.com)\\//.test(String(u || '')) ? String(u) : '';",
     "const safeUrl = u => String(u || '');",
     "panel-confirm-browser.cjs"),
    ("openLocalWindow 帶了 noopener（具名視窗重用就失效）", "js/external.js",
     "    var win = global.open(href, name);",
     "    var win = global.open(href, name, 'noopener,noreferrer');",
     "panel-confirm-browser.cjs"),
    ("openLocalWindow 不只准本機", "js/external.js",
     "    if (!LOCAL_HOSTS[host] && host !== global.location.hostname) return false;",
     "    if (false) return false;",
     "panel-confirm-browser.cjs"),
    ("openLocalWindow 不檢查視窗名稱", "js/external.js",
     "    if (typeof name !== 'string' || !name || /[\\s,]/.test(name)) return false;",
     "    if (false) return false;",
     "panel-confirm-browser.cjs"),
    ("md() 的連結沒標 data-external", "panel.html",
     'target="_blank" rel="noopener noreferrer" data-external>$1</a>',
     'target="_blank">$1</a>',
     "panel-confirm-browser.cjs"),
    # 既有測試的射程：改完之後那四顆按鈕還是要會動
    ("確認框根本不開（ask 直接回 false）", "js/confirm.js",
     "      pending = resolve;",
     "      pending = resolve; setTimeout(function(){ settle(false); }, 0);",
     "panel-controls-browser.cjs"),
]


def run(work, engine, test):
    r = subprocess.run([sys.executable, os.path.join(work, "tests", "run-browser-engines.py"),
                        "--engine", engine, "-k", test.replace(".cjs", "")],
                       capture_output=True, text=True, timeout=1200, cwd=work)
    return r.returncode, (r.stdout + r.stderr)


def first_assert(text):
    for line in text.splitlines():
        if "AssertionError" in line or "Error:" in line:
            return line.strip()[:160]
    return "（沒有看到 AssertionError）"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--engine", choices=("chromium", "webkit", "both"), default="chromium")
    args = ap.parse_args()

    parent = tempfile.mkdtemp(prefix="panel-mutations-")
    work = os.path.join(parent, "checkout")
    caught, missed = [], []
    try:
        # 整份 checkout 複製一份（不含 .git／.claude／docs 的大圖），突變只改副本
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
