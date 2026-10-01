#!/usr/bin/env python3
"""把「訊息還在等牠讀／看起來停了」的每一道判斷**拆掉**，確認對應的測試會變紅。

做法同 tests/right_term_mutants.py：複製 repo 到暫存目錄、對單一檔案做字串替換
（一處都替換不到就算 runner 自己壞了），只跑相關的那一支測試，看**指定的那幾條**是否紅。
每個 runner 先跑一次未突變的對照組，對照組有紅就整份結果不可信。

用法：
    python3 tests/tell_pending_mutants.py              # 後端（unittest，快）
    python3 tests/tell_pending_mutants.py --browser    # 另加前端（Chromium，每條約 40 秒）
"""
import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# (名稱, 檔案, 舊字串, 新字串, runner, 預期變紅的測試名稱前綴)
MUTANTS = [
    ("拿掉 .done 排除（已遞送的也算 pending）", "panel_inbox.py",
     "        entries = _top_level(box)\n",
     "        entries = _top_level(box) + (_top_level(os.path.join(box, DONE_DIR))"
     " if os.path.isdir(os.path.join(box, DONE_DIR)) else [])\n",
     "unittest", ["test_counts_only_undelivered_top_level_md_and_txt",
                  "test_delivered_moves_to_done_and_count_drops_to_zero"]),
    ("點開頭的暫存檔也算", "panel_inbox.py",
     'if entry.name.startswith(".") or not entry.name.endswith(DELIVERABLE):',
     "if not entry.name.endswith(DELIVERABLE):",
     "unittest", ["test_counts_only_undelivered_top_level_md_and_txt"]),
    ("jobs 目錄不存在回 0（而不是 known:false）", "panel_inbox.py",
     "        if not os.path.isdir(job_dir):\n            return dict(UNKNOWN)\n",
     "        pass\n",
     "unittest", ["test_missing_job_dir_is_unknown_not_zero"]),
    ("回傳 inbox 路徑", "panel_inbox.py",
     'return {"known": True, "pending": len(entries),',
     'return {"known": True, "path": box, "pending": len(entries),',
     "unittest", ["test_output_has_no_content_names_or_paths"]),
    ("likely_stopped 拿掉 transcript 條件", "panel_inbox.py",
     '    if idle_s is not None and idle_s < threshold:\n        return False, "transcript 最近還在長"',
     '    if False:\n        return False, "transcript 最近還在長"',
     "unittest", ["test_each_missing_condition_is_false", "test_recent_transcript_is_not_stopped"]),
    ("資料不足時猜（不回 null）", "panel_inbox.py",
     '    if idle_s is None:\n        return None, ',
     '    if False:\n        return None, ',
     "unittest", ["test_insufficient_data_is_null_not_a_guess"]),
    ("likely_stopped 不看 pending", "panel_inbox.py",
     '    if box.get("known") and box.get("pending", 0) == 0:\n        return False, "沒有等著的訊息"',
     '    if False:\n        return False, "沒有等著的訊息"',
     "unittest", ["test_each_missing_condition_is_false", "test_no_pending_is_not_stopped"]),
    ("快取不持鎖（同時請求各取樣一次）", "panel_inbox.py",
     "        with self._lock:          # 持鎖計算", "        if True:          # 持鎖計算",
     "unittest", ["test_concurrent_requests_share_one_sample"]),
    ("送出後不讓 inbox 快取失效", "panel.py",
     "    panel_inbox.invalidate()\n    _cache[\"at\"] = 0\n", "    _cache[\"at\"] = 0\n",
     "unittest", ["test_tell_then_state_shows_pending_without_content"]),
    ("/api/state 沒有加 inbox／alive", "panel.py",
     "    rows = panel_inbox.annotate(rows)\n", "",
     "unittest", ["test_tell_then_state_shows_pending_without_content"]),
    # 2026-09-16：`status()` 的 allowed／forbidden 是講給右欄那塊卡片聽的，卡片移除後沒了。
    # 「不准 wake」本來就不是靠那張清單擋的，是 panel.py 的 `_refuse_orchestrator`——
    # 那一條的突變在 tests/orch_mutants.py（拆「orchestrator 不准喚醒」）。
    ("orchestrator 的 inbox 計數改回傳內容", "panel_orch.py",
     '"inbox": (panel_inbox.pending(pid, now, jobs_dir) if pid else dict(panel_inbox.UNKNOWN)),',
     '"inbox": (dict(panel_inbox.pending(pid, now, jobs_dir), box=os.path.join(jobs_dir or JOBS_DIR, pid, "inbox")) if pid else dict(panel_inbox.UNKNOWN)),',
     "unittest", ["test_orch_primary_carries_inbox_counts_without_content"]),
]

BROWSER_MUTANTS = [
    ("詳情不隨輪詢更新 pending（重開才看得到）", "panel.html",
     "  refreshDetailInbox(s);\n", "",
     "browser", ["T1 送出後顯示", "T3 pending 歸零"]),
    ("chip／列表不加 📨N", "panel.html",
     "  markInbox(cats);\n", "",
     "browser", ["C1 chip 有", "C1 任務列表"]),
    ("遠端層也給叫醒按鈕", "panel.html",
     "const canWake = stuck && LAYER === 'local';", "const canWake = stuck;",
     "browser", ["R1 遠端層沒有"]),
    ("likely_stopped 是 null 也當停了", "panel.html",
     "k.alive.likely_stopped === true", "k.alive.likely_stopped !== false",
     "browser", ["S4 對照組：likely_stopped null"]),
    ("叫醒改走 /api/tell", "panel.html",
     "followWake(await (await fetch('/api/wake',", "followWake(await (await fetch('/api/tell',",
     "browser", ["S3 叫醒走 /api/wake"]),
    ("orchestrator 說話框也給叫醒按鈕", "js/orch.js",
     "send.addEventListener('click', function () { tell(ta, send, out); });",
     "box.append(el('button', null, '叫醒並送出'));\n    send.addEventListener('click', function () { tell(ta, send, out); });",
     "browser", ["O2 orchestrator 沒有叫醒按鈕"]),
    ("orchestrator 不顯示 pending", "js/orch.js",
     "    SAY.pend.textContent = inboxText(data.inbox);", "    SAY.pend.textContent = '';",
     "browser", ["O1 orchestrator 說話框顯示 pending"]),
]

ANSI = re.compile(r"\x1b\[[0-9;]*m")


def copy_tree(dst):
    os.makedirs(dst, exist_ok=True)
    for f in glob.glob(os.path.join(ROOT, "*.py")) + glob.glob(os.path.join(ROOT, "*.html")):
        shutil.copy2(f, os.path.join(dst, os.path.basename(f)))
    for d in ("js", "vendor", "tests", "worlds"):
        shutil.copytree(os.path.join(ROOT, d), os.path.join(dst, d))


def run(dst, runner):
    if runner == "unittest":
        r = subprocess.run([sys.executable, "-m", "unittest", "tests.test_panel_tell_pending"], cwd=dst,
                           capture_output=True, text=True, timeout=300)
        out = ANSI.sub("", r.stdout + r.stderr)
        reds = [l.split(": ", 1)[1] for l in out.splitlines() if l.startswith(("FAIL: ", "ERROR: "))]
        if r.returncode != 0 and not reds:
            reds = ["RUNNER-PARSE-BROKEN"]
        return reds, out
    r = subprocess.run(["node", "tests/tell-pending-browser.cjs"], cwd=dst,
                       capture_output=True, text=True, timeout=600)
    out = r.stdout + r.stderr
    reds = [l[5:] for l in out.splitlines() if l.startswith("FAIL ")]
    if r.returncode != 0 and not reds:
        reds = ["RUNNER-PARSE-BROKEN"]
    return reds, out


def main():
    browser = "--browser" in sys.argv
    job = os.environ.get("CLAUDE_JOB_DIR")
    base = tempfile.mkdtemp(prefix="tell-pending-mut-", dir=os.path.join(job, "tmp") if job else None)
    only = sys.argv[sys.argv.index("-k") + 1] if "-k" in sys.argv else ""
    mutants = [m for m in MUTANTS + (BROWSER_MUTANTS if browser else []) if only in m[0]]
    failures = 0
    for runner in sorted({m[4] for m in mutants}):
        plain = os.path.join(base, "plain-" + runner)
        copy_tree(plain)
        reds, out = run(plain, runner)
        print(("CONTROL-OK " if not reds else "CONTROL-BROKEN ") + f"{runner} 對照組（未突變）"
              + ("全綠" if not reds else f"就有紅燈 {reds}，下面的結果不可信"))
        if reds:
            print(out[-3000:])
            failures += 1
    for i, (name, rel, old, new, runner, must_fail) in enumerate(mutants):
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
        reds, _ = run(dst, runner)
        caught = all(any(r.startswith(p) for r in reds) for p in must_fail)
        failures += not caught
        print(("KILLED   " if caught else "SURVIVED ") + f"{name}：預期紅 {must_fail} → 實際紅 {reds}")
    print(f"\n{len(mutants)} 條突變，{failures} 條沒抓到或 runner 壞掉（work dir: {base}）")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
