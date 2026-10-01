#!/usr/bin/env python3
"""把「每支 session 的資源」這塊 UI 的每一道判斷**拆掉**，確認對應的測試會變紅。

做法同 tests/tell_pending_mutants.py：複製 repo 到暫存目錄、對單一檔案做字串替換
（替換目標不是剛好一次就算 runner 自己壞了），只跑 tests/resource-ui-browser.cjs，
看**指定的那幾條**是否紅。先跑一次未突變的對照組——對照組有紅，下面的結果全部不可信。

為什麼這支值得存在：這塊 UI 的驗收條件是「**不要把缺欄位畫成 0**」與「遠端層要講原因」，
而那兩件事失手的時候畫面**看起來完全正常**（一個 0、一片空白，都不像壞了）。
測試在不在，只有把它拆掉才知道。

用法：
    python3 tests/resource_ui_mutants.py            # 全部（Chromium，每條約 35 秒）
    python3 tests/resource_ui_mutants.py -k 遠端     # 只跑名稱含這段字的
"""
import glob
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# (名稱, 檔案, 舊字串, 新字串, 預期變紅的測試名稱前綴)
MUTANTS = [
    # 驗收條件①：available:false 畫成 0
    ("available:false 的欄位畫成 0（原則②失手）", "panel.html",
     "    row.appendChild(resCell('res-out', resReason(s.reason) + '（資源讀不到）'));",
     "    row.appendChild(resCell('res-num', '0%'));\n"
     "    row.appendChild(resCell('res-num', '0 MB'));",
     ["U1 資源不可用那支完全沒有 0", "U1 講出 reason", "U1 沒有 %"]),
    ("token 讀不到時畫成 0", "panel.html",
     "  return resCell('res-tok', 'token ' + (resReason(t && t.reason, RES_TOKEN_REASON) || '讀不到'));",
     "  return resCell('res-tok', 'token 0');",
     ["U3 token 不可用時畫原因不畫 0"]),
    ("tokens.available 跟著資源的 available 一起判（不獨立）", "panel.html",
     "  if (t && t.available === true)",
     "  if (false)",
     ["U2 資源不可用但 token 仍可用", "A2 token 總量畫出來"]),
    # 驗收條件②：遠端層退化
    ("遠端層不講 sessions_reason（畫成空白）", "panel.html",
     "  if (data.sessions_available === false){",
     "  if (false){",
     ["R1 把 sessions_reason 講出來"]),
    # 驗收條件③：不外洩
    ("id 不驗格式（什麼都畫）", "panel.html",
     "  const sessions = all.filter(s => /^[0-9a-f]{8}$/.test(String(s.id)));",
     "  const sessions = all;",
     ["L1 DOM 裡沒有完整 UUID"]),
    ("改用 innerHTML 畫 reason", "panel.html",
     "  el.textContent = text;                       // 一律 textContent：reason 是外部字串",
     "  el.innerHTML = text;",
     ["X1 reason 塞 HTML 不會變成元素"]),
    # 「一眼看出誰在吃資源」
    ("不排序（照後端給的順序畫）", "panel.html",
     "  const live = sessions.filter(s => s.available === true)\n"
     "    .sort((a, b) => (b.cpu_percent || 0) - (a.cpu_percent || 0) || (b.rss_bytes || 0) - (a.rss_bytes || 0));",
     "  const live = sessions.filter(s => s.available === true);",
     ["A1 依 CPU 由多到少排序"]),
    ("合計把資源讀不到的也算進去", "panel.html",
     "  if (live.length) list.appendChild(resSum(live));",
     "  if (live.length) list.appendChild(resSum(sessions));",
     ["A4 最上面一行是"]),
    ("rss 直接印位元組數", "panel.html",
     "    row.appendChild(resCell('res-num', resBytes(s.rss_bytes), '記憶體：近似值，共享頁會被重複計算'));",
     "    row.appendChild(resCell('res-num', String(s.rss_bytes)));",
     ["A2 記憶體轉成人看得懂的", "A2 rss 的原始位元組數不直接露出來"]),
    # 輪詢紀律（§6）
    # ⚠️ 2026-09-17 第一輪這一條 **SURVIVED**，而且不是 bug 是測試不足：輪詢是 toggle 才裝的，
    # 所以「關著時沒人叫它」本來就成立，拆掉 resTick() 裡的守門看不出來。補了一條直接
    # 呼叫 resTick() 的斷言（P0 第二條）之後才殺得掉。
    ("resTick() 自己不再守「關著不取樣」", "panel.html",
     "  if (!box || !box.open) return;                       // 關著不取樣（§6）",
     "  if (!box) return;",
     ["P0 直接呼叫 resTick()"]),
    # 上面那條守的是「被叫到也不取樣」，這條守的是「關起來要把 interval 收掉」——兩件事，
    # 而且**兩道機制互相遮蔽**：留著守門的話，漏掉的 timer 從 fetch 次數看不出來
    # （2026-09-17 第二輪這一條就是這樣 SURVIVED 的）。所以斷言改看 resTick 的呼叫次數。
    ("關抽屜不收 interval（timer 永遠在跳）", "panel.html",
     "    if (RES_TIMER){ clearInterval(RES_TIMER); RES_TIMER = null; }",
     "    if (false){ clearInterval(RES_TIMER); RES_TIMER = null; }",
     ["P4 關起來之後 resTick 連叫都不再被叫"]),
    ("sampled_at 沒變也重畫", "panel.html",
     "    if (data.sampled_at && data.sampled_at === RES_SEEN) return;   // 同一份，不重畫",
     "    if (false) return;",
     ["P2 sampled_at 沒變就不重畫"]),
    ("重畫把人點開的那顆收回去（不記狀態）", "panel.html",
     "    fold.open = RES_FOLD_OPEN;                       // 重畫不要把人打開的東西關回去",
     "    fold.open = false;",
     ["F3 重畫之後那顆仍然開著"]),
    ("只剩歷史用量的那群直接丟掉（不進 DOM）", "panel.html",
     "    dark.forEach(s => fold.appendChild(resRow(s, cats)));",
     "    void 0;",
     ["F1 收起來的列仍在 DOM"]),
    # 既有功能：容量三格
    ("資源那塊順手把容量三格蓋掉", "panel.html",
     "  document.getElementById('resource-sampled').textContent = resStamp(data.sampled_at);",
     "  document.getElementById('resource-sampled').textContent = resStamp(data.sampled_at);\n"
     "  document.getElementById('resource-busy').textContent = '0';",
     ["C1 容量狀態三格仍由 capacity 填"]),
]


def copy_tree(dst):
    os.makedirs(dst, exist_ok=True)
    for f in glob.glob(os.path.join(ROOT, "*.py")) + glob.glob(os.path.join(ROOT, "*.html")):
        shutil.copy2(f, os.path.join(dst, os.path.basename(f)))
    for d in ("js", "vendor", "tests", "worlds"):
        shutil.copytree(os.path.join(ROOT, d), os.path.join(dst, d))


def run(dst):
    r = subprocess.run(["node", "tests/resource-ui-browser.cjs"], cwd=dst,
                       capture_output=True, text=True, timeout=600)
    out = r.stdout + r.stderr
    reds = [l[5:] for l in out.splitlines() if l.startswith("FAIL ")]
    if r.returncode != 0 and not reds:
        reds = ["RUNNER-PARSE-BROKEN"]
    return reds, out


def main():
    job = os.environ.get("CLAUDE_JOB_DIR")
    base = tempfile.mkdtemp(prefix="resource-ui-mut-", dir=os.path.join(job, "tmp") if job else None)
    only = sys.argv[sys.argv.index("-k") + 1] if "-k" in sys.argv else ""
    mutants = [m for m in MUTANTS if only in m[0]]
    failures = 0

    plain = os.path.join(base, "plain")
    copy_tree(plain)
    reds, out = run(plain)
    print(("CONTROL-OK 對照組（未突變）全綠" if not reds
           else f"CONTROL-BROKEN 對照組就有紅燈 {reds}，下面的結果不可信"))
    if reds:
        print(out[-3000:])
        failures += 1

    for i, (name, rel, old, new, must_fail) in enumerate(mutants):
        dst = os.path.join(base, f"m{i}")
        copy_tree(dst)
        target = os.path.join(dst, rel)
        with open(target, encoding="utf-8") as fh:
            src = fh.read()
        if src.count(old) != 1:
            print(f"RUNNER-BROKEN {name}：替換目標在 {rel} 出現 {src.count(old)} 次（要剛好 1 次）")
            failures += 1
            continue
        with open(target, "w", encoding="utf-8") as fh:
            fh.write(src.replace(old, new))
        reds, _ = run(dst)
        caught = all(any(r.startswith(p) for r in reds) for p in must_fail)
        failures += not caught
        print(("KILLED   " if caught else "SURVIVED ") + f"{name}：預期紅 {must_fail} → 實際紅 {reds}")
    print(f"\n{len(mutants)} 條突變，{failures} 條沒抓到或 runner 壞掉（work dir: {base}）")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
