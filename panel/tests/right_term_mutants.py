#!/usr/bin/env python3
"""把右欄常駐終端（2026-09-14）的每一道守門**拆掉**，確認對應的測試會變紅。

「全綠」只證明守門在時測試是綠的；沒證明守門不在時測試會紅
（契約：沒測過失敗路徑的偵測器等於沒測過）。

做法同 tests/term_mutants.py：複製 repo 到暫存目錄、對單一檔案做字串替換（一處都替換不到就算
runner 自己壞了）、只跑相關的那一支測試，看**指定的那幾條**是否紅。

用法：
    python3 tests/right_term_mutants.py              # 伺服器端＋純函式（快，約 1 分鐘）
    python3 tests/right_term_mutants.py --browser    # 另加瀏覽器那幾條（Chromium，每條約 40 秒）

每一條都印出來，包含沒抓到的。must_fail 空＝「預期存活」：那一條拆的是縱深的其中一層，
另一層（伺服器端）照樣擋得住——存活正是它要證明的事，印出來但不計入成績。
"""
import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# (名稱, 檔案, 舊字串, 新字串, 跑哪一支, 預期變紅的測試名稱前綴)
MUTANTS = [
    ("frame-ancestors 退回 *", "term.py",
     """ancestors = " ".join(panel_origins) if panel_origins else "'none'\"""",
     'ancestors = "*"',
     "term", ["A6 frame-ancestors 恰好是面板的兩個 origin"]),
    ("iframe 放行任意 origin（Referer 不比對）", "term.py",
     "return bool(m) and m.group(1) in self.panel_origins", "return True",
     "term", ["A6 /term 被同機別的 port 的頁面", "A6 /term 被沒帶 Referer 的 iframe 嵌入",
              "A6 /term 被 port 前綴相同的 origin 嵌入", "A6 /term 被 userinfo 夾帶面板 origin"]),
    ("iframe 放行任意 origin（嵌入守門整個拆掉）", "term.py",
     "if not self._embedder_ok(site):", "if False:",
     "term", ["A6 /term 被 evil.com 的 iframe 嵌入", "A6c 沒給面板 port 的終端"]),
    ("worker 也自動連線（不看登記檔）", "term.py",
     "autoconnect = bool(embedded and m and m.group(2) and sid in orchestrators)",
     "autoconnect = bool(embedded and m and m.group(2))",
     "term", ["A6b worker 帶 autoconnect=1"]),
    ("自動連線不看是不是被面板嵌入", "term.py",
     "autoconnect = bool(embedded and m and m.group(2) and sid in orchestrators)",
     "autoconnect = bool(m and m.group(2) and sid in orchestrators)",
     "term", ["A6b orchestrator 但頂層導覽帶 autoconnect=1"]),
    ("pending 摘要不跳脫（屬性 context）", "term.py",
     '.replace("__PENDING__", html.escape(pending, quote=True)))',
     '.replace("__PENDING__", pending))',
     "term", ["A6b pending_tool 由伺服器寫進 meta"]),
    ("淘汰改成淘汰 orchestrator", "js/right-term.js",
     "var workers = tabs.filter(function (t) { return t.kind === 'worker'; })",
     "var workers = tabs.filter(function (t) { return true; })",
     "node", ["fourth worker evicts the least recently used worker"]),
    # ── 2026-09-14 第二輪 ──
    ("淘汰最早開的（不看最近使用）", "js/right-term.js",
     ".sort(function (a, b) { return a.usedAt - b.usedAt; });",
     ".sort(function (a, b) { return a.openedAt - b.openedAt; });",
     "node", ["fourth worker evicts the least recently used worker"]),
    # ── 2026-09-15 淘汰規則（TAB-EVICT.md）──
    ("淘汰不跳過等權限的分頁", "js/right-term.js",
     "var free = workers.filter(function (t) { return !t.waiting; });", "var free = workers.slice();",
     "node", ["full: skips waiting tabs", "full and every worker is waiting"]),
    ("全部都在等權限時不問、直接淘汰", "js/right-term.js",
     "var pool = allowWaiting ? free.concat(held) : free;", "var pool = free.concat(held);",
     "node", ["full and every worker is waiting"]),
    ("復原不關剛開的那格（超過上限）", "js/right-term.js",
     "var drop = countWorkers(tabs) + 1 > limit ? [undo.opened] : [];", "var drop = [];",
     "node", ["undo puts the evicted tab back"]),
    ("復原放到最後（不回原位置）", "js/right-term.js",
     "var at = Math.min(Math.max(0, undo.index | 0), kept.length);", "var at = kept.length;",
     "node", ["undo puts the evicted tab back"]),
    ("MAX_WORKERS 寫死 3、不看伺服器的上限", "js/right-term.js",
     "    var n = Number(maxTerms);\n", "    return 3; var n = Number(maxTerms);\n",
     "node", ["worker tab limit is derived from the server terminal limit"]),
    ("worker 上限沒扣掉 orchestrator 那一條", "js/right-term.js",
     "return Math.max(1, n - 1);", "return Math.max(1, n);",
     "node", ["worker tab limit is derived from the server terminal limit"]),
    ("planOpen 不用傳進來的上限", "js/right-term.js",
     "var limit = Math.max(1, maxWorkers | 0);", "var limit = 3;",
     "node", ["the limit passed in is the limit used"]),
    ("面板頁的 TERM_MAX 寫死、不讀 term_pty", "panel.py",
     '.replace("__TERM_MAX__", str(term.term_pty.MAX_TERMS))', '.replace("__TERM_MAX__", "4")',
     "unittest", ["test_page_carries_term_max_from_term_pty"]),
    ("常駐挑登記檔第一支語法合法的（09-14 的 bug）", "panel_orch.py",
     "pid, why = pick_primary(recs, verdicts, presences)",
     'pid, why = next((r["id"] for r in recs if r["strict"]), None), ""',
     "unittest", ["test_ended_id_plus_live_id_picks_the_live_one", "test_two_live_ids_pick_the_last_registered",
                  "test_all_ended_attaches_nothing_and_says_why"]),
    ("兩支都活時取第一支", "panel_orch.py",
     'for rec in reversed([r for r in recs if r["strict"]]):', 'for rec in [r for r in recs if r["strict"]]:',
     "unittest", ["test_two_live_ids_pick_the_last_registered"]),
    ("讀不到 agents 當成已結束", "panel_orch.py",
     'return "unknown", "claude agents --all 讀不到，不知道它還在不在"', 'return "ended", "claude agents --all 讀不到"',
     "unittest", ["test_unreadable_agents_is_unknown_not_ended"]),
    ("常駐豁免改信前端旗標", "term.py",
     "resident = sid in self._orchestrators()",
     'resident = bool(body.get("orchestrator") or body.get("resident") or body.get("role"))',
     "term_resident", ["K1 超過 IDLE_S", "K1 同一段時間"]),
    ("常駐豁免整個拿掉（orchestrator 也套閒置逾時）", "term_pty.py",
     "elif not t.resident and now - t.last_input > IDLE_S:", "elif now - t.last_input > IDLE_S:",
     "term_resident", ["K1 同一段時間"]),
    ("最長開啟時間不看常駐", "term_pty.py",
     "elif not t.resident and now - t.created > MAX_LIFE_S:", "elif now - t.created > MAX_LIFE_S:",
     "term_resident", ["K2 orchestrator 沒斷"]),
    ("分隔線拿掉最小寬夾值", "js/splitter.js",
     "Math.max(MIN_RT, Math.round(width))", "Math.round(width)",
     "splitter", ["clamp keeps the terminal at least 320px"]),
    ("session 已結束仍開 PTY（沒有 410）", "term.py",
     "            if ended:\n", "            if False:\n",
     "term_resident", ["K3 orchestrator 的 session 確定已結束"]),
    ("orchestrator 那格可以被關掉", "js/right-term.js",
     "if (!tab || tab.kind === 'orch') return null;", "if (!tab) return null;",
     "node", ["the orchestrator tab cannot be closed"]),
    ("面板頁不看層級（遠端也給終端 port）", "panel.py",
     'str(TERM_PORT) if (TERM_ENABLED and local) else ""', 'str(TERM_PORT) if TERM_ENABLED else ""',
     "unittest", ["test_remote_peer_gets_no_terminal_port_control_local_does"]),
    ("層級不看對方 IP（一律本機）", "panel.py",
     'layer = "local" if _is_loopback(self.client_address[0]) else "remote"', 'layer = "local"',
     "unittest", ["test_remote_peer_gets_no_terminal_port_control_local_does"]),
    ("pending 摘要不看放行清單", "panel.py",
     'if sid not in _term_allowed_ids():\n        return ""\n    return _pending_tool(sid)',
     'return _pending_tool(sid)',
     "unittest", ["test_term_pending_tool_only_for_allowed_ids"]),
    # ── 2026-09-15 shell 分頁（SHELL-AND-JUMP.md）──
    ("shell 請求放行 cwd 參數", "term.py",
     'SHELL_KEYS = frozenset({"cols", "rows"})', 'SHELL_KEYS = frozenset({"cols", "rows", "cwd"})',
     "term_shell", ["S1 瀏覽器帶 ['cwd']", "S1 瀏覽器帶 ['cols', 'cwd', 'rows']"]),
    # env 是兩道鎖（父行程組、子行程 exec 前再組一次）。只拆一道要**存活**（另一道擋得住），兩道一起拆要紅。
    ("shell env 繼承面板環境（兩道都拆：token 帶進 env）", "term_pty.py",
     [("    env = shell_env()\n    return _popen_pty(", "    env = dict(os.environ, **shell_env())\n    return _popen_pty("),
      ("    env = {k: os.environ[k] for k in SHELL_ENV_KEYS if k in os.environ}\n",
       "    env = dict(os.environ)\n")], None,
     "term_shell", ["S0 子行程 env 的 key 恰為白名單", "S0 env 不含面板 secret"]),
    ("shell env 只拆父行程那一道（子行程那一道應該照樣擋住）", "term_pty.py",
     "    env = shell_env()\n    return _popen_pty(", "    env = dict(os.environ, **shell_env())\n    return _popen_pty(",
     "term_shell", []),
    ("shell 佔 attach 的額度", "term_pty.py",
     'if t.sid != sid and not t.closed and t.kind != "shell"]', "if t.sid != sid and not t.closed]",
     "term_shell", ["S3 shell 開滿時 attach 仍開得到 4 條"]),
    ("shell 關掉時不掃子孫（只靠 killpg／SIGHUP）", "term_pty.py",
     "        _sweep(tree)\n", "        pass\n",
     "term_shell", ["S5 關分頁（close）"]),
    ("shell 套閒置逾時", "term_pty.py",
     'Term("shell", proc, master, resident=True, kind="shell")', 'Term("shell", proc, master, resident=False, kind="shell")',
     "term_shell", ["S4 shell 不套閒置逾時"]),
    # ── 2026-09-15 分頁第一次打開就自動連線（C'）──
    ("自動連線信前端旗標（不問伺服器判定行程在跑）", "term.py",
     "                                    and self._process_live(sid))", "                                    )",
     "term_autoperm", ["P2 前端硬帶 autoconnect=1，但伺服器判定已停下", "P2 前端硬帶 autoconnect=1，但伺服器判定資料不足",
                       "P2 前端硬帶 autoconnect=1，但伺服器判定判定時出錯"]),
    ("shell 自動連線不看是不是被面板嵌入", "term.py",
     'autoconnect_once = bool(embedded and query.endswith("&autoconnect=1"))',
     'autoconnect_once = bool(query.endswith("&autoconnect=1"))',
     "term_autoperm", ["P4 shell 頂層導覽帶 autoconnect=1"]),
    ("遠端來源也吐終端頁（拆 GET 的本機檢查）", "term.py",
     '        if not self._peer_local():\n            self._send(403, {"error": "local only"})\n            return\n        if not self._host():',
     "        if not self._host():",
     "term_autoperm", ["P5 遠端層"]),
    ("自動連線不看行程在跑（會把停下的叫醒）", "panel_term_auto.py",
     "    if sid in roots:\n", "    if True:\n",
     "unittest_shell", ["test_process_gone_is_false_so_it_is_never_woken", "test_pid_reused_by_another_process_is_false"]),
    ("未知當成可以自動連線", "panel.py", "    return verdict is True\n", "    return verdict is not False\n",
     "unittest_shell", ["test_unknown_is_not_autoconnect"]),
    # ── 2026-09-15 雙向跳轉（純函式）──
    ("沒分頁也切（拿掉「沒分頁不動」）", "js/right-term.js",
     "if (!tabs.some(function (t) { return t.id === id; })) return null;", "",
     "node", ["reveal: an open tab is switched to"]),
    ("跳轉不算用到", "js/right-term.js",
     "return {tabs: touched(tabs, id, now), evict: [], active: id};", "return {tabs: tabs, evict: [], active: id};",
     "node", ["reveal: an open tab is switched to", "reveal counts as used"]),
    ("shell 算進 worker 分頁數", "js/right-term.js",
     "var workers = tabs.filter(function (t) { return t.kind === 'worker'; })",
     "var workers = tabs.filter(function (t) { return t.kind !== 'orch'; })",
     "node", ["shells do not count against the worker limit"]),
    ("shell 上限寫死、不看伺服器", "js/right-term.js",
     "var limit = Math.max(1, maxShells | 0);", "var limit = 99;",
     "node", ["shell tabs open up to their own limit"]),
]

BROWSER_MUTANTS = [
    ("嵌入時不用停留 1 秒就能連線", "js/term.js",
     "function armed(id) { return !EMBED || (armedAt[id] > 0 && Date.now() - armedAt[id] >= ARM_MS); }",
     "function armed(id) { return true; }",
     "browser", ["R3 一進去就按「連線」"]),
    ("右欄收合時不把焦點從 iframe 拿出來", "js/right-term.js",
     "Object.keys(frames).forEach(function (k) { if (document.activeElement === frames[k]) frames[k].blur(); });",
     "void 0;",
     "browser", ["R4d 右欄收合後打字"]),
    ("切換時不交焦點給新的 iframe", "js/right-term.js",
     "if (giveFocus) frames[id].focus();", "void 0;",
     "browser", ["R2 焦點明確交給新的那個 iframe"]),
    ("淘汰時不把 iframe 拿掉（只藏起來）", "js/right-term.js",
     "f.remove();                    // 拿掉 iframe", "void 0;                    // 拿掉 iframe",
     "browser", ["R5 被淘汰的 worker 伺服器端也收掉了"]),
    # 2026-09-15 起新開的分頁一律請求自動連線（伺服器判定）。「只有第一次」：復原放回來的分頁不請求。
    ("復原放回來的分頁也請求自動連線", "js/right-term.js",
     "      if (plan) { apply(plan, true); return; }", "      if (plan) { apply(plan, true, plan.active); return; }",
     "browser", ["E2 復原的那格不自動連線"]),
    # ── 2026-09-14 第二輪 ──
    ("#detail 回到右邊 right:0（蓋住右欄）", "panel.html",
     "#detail{grid-area:main;position:relative;justify-self:start;", "#detail{position:fixed;right:0;top:0;bottom:0;",
     "browser", ["D1 詳情開著時右欄終端"]),
    ("前端的上限與伺服器不一致（寫死 2）", "panel.html",
     "termUrl, maxTerms: TERM_MAX})", "termUrl, maxTerms: 2})",
     "browser", ["R5 前端的 worker 分頁上限"]),
    ("前端自己挑登記檔第一支（不看伺服器的 primary）", "js/orch.js",
     "return i.id === data.primary && i.attachable;", "return i.attachable;",
     "browser", ["R1 本機層"]),
    ("orchestrator 斷線不自動重連", "js/term.js",
     "if (AUTO && !userClosed && !/接管|你關閉了終端/.test(reason)) { scheduleRetry(reason); return; }", "void 0;",
     "browser", ["RC1 orchestrator 的 attach 行程結束"]),
    ("worker 也自動重連（不看伺服器准的 AUTO）", "js/term.js",
     "if (AUTO && !userClosed && !/接管|你關閉了終端/.test(reason))", "if (!userClosed && !/接管|你關閉了終端/.test(reason))",
     "browser", ["RC1 對照組"]),
    ("410 之後仍重連", "js/term.js",
     "if (res && res.status === 410) { stopRetry('已斷開，不再重連：' + msg); return; }",
     "if (res && res.status === 410) { scheduleRetry(msg); return; }",
     "browser", ["RC3 session 已結束"]),
    ("伺服器重啟後父頁不理 term-reload", "js/right-term.js",
     "      replaceFrame(d.id, true);\n", "      void 0;\n",
     "browser", ["RC2 終端伺服器重啟"]),
    ("分隔線拖曳時不關 iframe 的 pointer-events", "js/splitter.js",
     "document.body.classList.add('rt-dragging');", "void 0;",
     "browser", ["S1 拖曳期間 iframe 的 pointer-events"]),
    ("分隔線拿掉最小寬夾值（瀏覽器）", "js/splitter.js",
     "Math.max(MIN_RT, Math.round(width))", "Math.round(width)",
     "browser", ["S3 拖到最右"]),
    # ── 2026-09-15 淘汰提示（TAB-EVICT.md）──
    ("淘汰提示不自動消失", "js/right-term.js",
     "if (kind !== 'confirm') noticeTimer = setTimeout(expireNotice, NOTICE_MS);", "void 0;",
     "browser", ["E3 提示約 8 秒後自動消失"]),
    ("提示改用 innerHTML 放 id／標題", "js/right-term.js",
     "    if (text != null) n.textContent = text;", "    if (text != null) n.innerHTML = text;",
     "browser", ["E1 提示內容只經 textContent"]),
    ("取消後不把焦點還給 chip", "js/right-term.js",
     "if (back && typeof back.focus === 'function') back.focus();", "void 0;",
     "browser", ["E4 Esc 取消", "E4 滑鼠點「取消」"]),
    ("全部都在等權限時不問、直接淘汰（瀏覽器）", "js/right-term.js",
     "var pool = allowWaiting ? free.concat(held) : free;", "var pool = free.concat(held);",
     "browser", ["E4 3 支都等權限"]),
    # ── 2026-09-15 雙向跳轉／shell／條件式自動連線（tests/shell-jump-browser.cjs）──
    ("防迴圈拿掉（每次切換都通知面板）", "js/right-term.js",
     "if (fromUser && opts.onPick && tab)", "if (opts.onPick && tab)",
     "browser_shell", ["J1 沒有迴圈", "J1 鍵盤焦點留在詳情抽屜"]),
    ("點分頁後焦點留在詳情（不還給終端）", "panel.html",
     "  RIGHT.focusActive();\n}", "}",
     "browser_shell", ["J4 鍵盤焦點留在終端"]),
    ("任務 → 分頁把焦點搶進終端", "js/right-term.js",
     "activate(id, false, false);", "activate(id, true, false);",
     "browser_shell", ["J1 鍵盤焦點留在詳情抽屜"]),
    ("沒分頁也動（瀏覽器：收合的右欄被展開）", "js/right-term.js",
     "if (!tabs.some(function (t) { return t.id === id; })) return null;", "",
     "browser_shell", ["J2 右欄收合著"]),
    ("點分頁不捲到任務動態", "panel.html",
     "if (sec && sec.scrollIntoView) sec.scrollIntoView({block: 'start'});\n  RIGHT.focusActive();",
     "RIGHT.focusActive();",
     "browser_shell", ["J4 捲到「任務動態」區塊"]),
    ("前端 shell 上限不擋", "js/right-term.js",
     "var limit = Math.max(1, maxShells | 0);", "var limit = 99;",
     "browser_shell", ["J6 開滿 2 個"]),
    # ── 2026-09-15 C'（第一次打開就自動連線）／B'（動態 → 分頁）──
    ("新開的分頁不請求自動連線", "js/right-term.js",
     "        apply(plan, true, id);\n", "        apply(plan, true, null);\n",
     "browser_shell", ["J7 行程在跑的 session 從任務列表開"]),
    ("「＋ Terminal」不直接連線", "js/right-term.js",
     "apply(plan, true, plan.active);   // 按「＋」", "apply(plan, true);   // 按「＋」",
     "browser_shell", ["J6 按「＋」就直接連線"]),
    ("一次性自動連線斷線後也重連（不只第一次）", "js/term.js",
     "if (AUTO && !userClosed && !/接管|你關閉了終端/.test(reason)) { scheduleRetry(reason); return; }",
     "if ((AUTO || ONCE) && !userClosed && !/接管|你關閉了終端/.test(reason)) { scheduleRetry(reason); return; }",
     "browser_shell", ["J7 行程結束（斷線）之後同一格不自動再連"]),
    ("前端信網址上的 autoconnect（不看伺服器寫的 meta）", "js/term.js",
     "var ONCE = meta('term-autoconnect-once') === '1';", "var ONCE = /autoconnect=1/.test(location.search);",
     "browser_shell", ["J7 已停下／結束的 session 從權限 chip 開", "J7 資料不足的 session 從權限 chip 開"]),
    ("動態的 🐾 不切分頁（只開詳情）", "js/tracking.js",
     "(typeof openTask === 'function' ? openTask : openDetail)(k);", "openDetail(k);",
     "browser_shell", ["J9 點動態的「🐾 貓名」（有分頁）"]),
]

ANSI = re.compile(r"\x1b\[[0-9;]*m")


def copy_tree(dst):
    for f in glob.glob(os.path.join(ROOT, "*.py")) + glob.glob(os.path.join(ROOT, "*.html")):
        os.makedirs(dst, exist_ok=True)
        shutil.copy2(f, os.path.join(dst, os.path.basename(f)))
    for d in ("js", "vendor", "tests", "worlds"):
        shutil.copytree(os.path.join(ROOT, d), os.path.join(dst, d))


def run(dst, runner, port):
    env = dict(os.environ, TERM_TEST_PORT=str(port))
    groups = {"term": "test_auth", "term_resident": "test_resident", "term_shell": "test_shell",
              "term_autoperm": "test_autoperm"}
    if runner in groups:
        out = subprocess.run([sys.executable, "tests/term_test.py", groups[runner]], cwd=dst, env=env,
                             capture_output=True, text=True, timeout=300).stdout
        return [l[5:] for l in out.splitlines() if l.startswith("FAIL ")], out
    if runner in ("node", "splitter"):
        cjs = "tests/right-term.cjs" if runner == "node" else "tests/splitter.cjs"
        r = subprocess.run(["node", "--test", cjs], cwd=dst, env=env,
                           capture_output=True, text=True, timeout=120)
        out = ANSI.sub("", r.stdout + r.stderr)
        return [l.strip()[2:] for l in out.splitlines() if l.strip().startswith("✖ ")], out
    if runner in ("unittest", "unittest_shell"):
        module = "tests.test_panel_orch" if runner == "unittest" else "tests.test_panel_shell_jump"
        r = subprocess.run([sys.executable, "-m", "unittest", "-v", module], cwd=dst, env=env,
                           capture_output=True, text=True, timeout=300)
        # Python 3.14 的 unittest 會上色：不剝 ANSI，「... FAIL」永遠比對不到，突變全部假存活
        # （2026-09-14 第一次跑就是這樣：3 條「SURVIVED、紅的：[]」，對照組也因此假綠）。
        out = ANSI.sub("", r.stdout + r.stderr)
        # 用結尾的「FAIL: test_x (...)」摘要行，不用「test_x ... FAIL」那一行：有 docstring 的測試，
        # -v 會把名稱與「... FAIL」印在**不同行**（2026-09-14 第二輪實測：兩條突變因此假存活，手動重跑都是紅的）。
        reds = [l for l in out.splitlines() if l.startswith(("FAIL: ", "ERROR: "))]
        if r.returncode != 0 and not reds:
            reds = ["RUNNER-PARSE-BROKEN（unittest 失敗但一條 FAIL 都沒解析到）"]
        return reds, out
    cjs = "tests/shell-jump-browser.cjs" if runner == "browser_shell" else "tests/right-term-browser.cjs"
    r = subprocess.run(["node", cjs], cwd=dst, env=env,
                       capture_output=True, text=True, timeout=600)
    out = r.stdout + r.stderr
    return [l[5:] for l in out.splitlines() if l.startswith("FAIL ")], out


def main():
    mutants = MUTANTS + (BROWSER_MUTANTS if "--browser" in sys.argv else [])
    if "-k" in sys.argv:                      # 只跑名稱含這段字的突變（重跑單一條用）
        key = sys.argv[sys.argv.index("-k") + 1]
        mutants = [m for m in mutants if key in m[0]]
        if not mutants:
            sys.exit(f"-k {key!r} 一條都沒選到")
    job = os.environ.get("CLAUDE_JOB_DIR")
    base = tempfile.mkdtemp(prefix="right-term-mut-", dir=os.path.join(job, "tmp") if job else None)

    # 對照組：沒突變的副本，每一支 runner 都必須全綠——不然「變紅」可能是副本本身壞了
    ctrl = os.path.join(base, "control")
    copy_tree(ctrl)
    for runner in sorted({m[4] for m in mutants}):
        reds, out = run(ctrl, runner, 8900)
        if reds:
            print(f"CONTROL-RED {runner}: {reds}\n{out[-1500:]}")
            sys.exit(2)
    print("CONTROL-OK 對照組（未突變）每一支都全綠")

    failures = expected_survivors = 0
    for i, (name, rel, old, new, runner, must_fail) in enumerate(mutants):
        dst = os.path.join(base, f"m{i}")
        copy_tree(dst)
        path = os.path.join(dst, rel)
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        edits = old if isinstance(old, list) else [(old, new)]     # 多道鎖要一起拆的，給一串 (舊, 新)
        missing = [o for o, _ in edits if src.count(o) < 1]
        if missing:
            print(f"RUNNER-BROKEN {name}: 替換目標在 {rel} 出現 0 次：{missing[0][:60]!r}")
            failures += 1
            continue
        for o, n in edits:
            src = src.replace(o, n)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(src)
        reds, out = run(dst, runner, 8904 + i * 4)
        if not must_fail:
            expected_survivors += 1
            print(f"{'SURVIVED(預期)' if not reds else 'KILLED(非預期)'} {name}：變紅 {reds}")
            continue
        hit = [m for m in must_fail if any(r.startswith(m) or m in r for r in reds)]
        ok = len(hit) == len(must_fail)
        failures += not ok
        print(("KILLED " if ok else "SURVIVED ") + f"{name}：預期變紅 {must_fail} → 實際 {hit}")
        if not ok:
            print("   其餘紅的：", reds[:6])
    n = len(mutants) - expected_survivors
    print(f"\n{n - failures}/{n} 個突變被測試抓到"
          + (f"（另有 {expected_survivors} 個預期存活的縱深項目不計入）" if expected_survivors else "")
          + f"   (work dir: {base})")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
