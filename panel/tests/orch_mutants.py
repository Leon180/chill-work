#!/usr/bin/env python3
"""把 orchestrator 的每一道守門**拆掉**，確認 tests/test_panel_orch.py 會變紅。

2026-09-16 右欄頂部那塊 orchestrator 專屬面板移除後，**這一份幾乎原封不動**——
因為這裡拆的從來不是那塊 UI，是板上排除、claude rm、全部復原、/api/tell 的守門，
以及終端放行清單的寬嚴。唯一換掉的是 transcript 取樣那一條（隨 `status()` 一起沒了），
換成「拆掉右欄常駐的挑人」——那是移除那輪最容易不小心弄壞的東西。

「25/25 通過」只證明守門在時測試是綠的；沒證明守門不在時測試會紅。
一條拆掉守門還是綠的測試等於沒有測試（契約：沒測過失敗路徑的偵測器等於沒測過）。

做法同 tests/term_mutants.py：複製 repo 到暫存目錄、對單一檔案做字串替換
（一處都替換不到就算 runner 自己壞了），跑 test_panel_orch.py，看**指定的那幾個**
測試方法是否紅。

用法：python3 tests/orch_mutants.py
"""
import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILES = ["tests/test_panel_orch.py"]
DIRS = ["js", "vendor"]

# (名稱, 檔案, 舊字串, 新字串, 預期變紅的測試方法名)
MUTANTS = [
    ("拆「orchestrator 不准停止」", "panel.py",
     'refusal = _refuse_orchestrator(sid, "停止") if _valid_id(sid) else ""',
     'refusal = ""',
     ["test_forbidden_actions_are_refused_server_side_with_a_control_group"]),
    ("拆「orchestrator 不准喚醒」（--wake 會先停下它）", "panel.py",
     'refusal = _refuse_orchestrator(sid, "喚醒（--wake 會先停下它）")',
     'refusal = ""',
     ["test_forbidden_actions_are_refused_server_side_with_a_control_group"]),
    ("拆「orchestrator 不准叫回」", "panel.py",
     'refusal = _refuse_orchestrator(body.get("id"), "叫回（respawn）")',
     'refusal = ""',
     ["test_forbidden_actions_are_refused_server_side_with_a_control_group"]),
    ("拆 _refuse_orchestrator 本體（三條同時失效）", "panel.py",
     "if str(sid)[:8] in _orchestrator_ids():", "if False:",
     ["test_forbidden_actions_are_refused_server_side_with_a_control_group"]),
    ("拆 claude rm 的 orchestrator 保護", "panel_remove.py",
     "if sid in protected:", "if False:",
     ["test_rm_refuses_orchestrator_and_never_runs_claude"]),
    ("拆「全部復原跳過 orchestrator」", "panel_restore.py",
     "if not _ID_RE.match(sid) or sid in protected:", "if not _ID_RE.match(sid):",
     ["test_restore_preview_skips_orchestrators"]),
    ("拆 /api/orch/tell 的登記檔白名單", "panel.py",
     "if sid not in panel_orch.attachable_ids():", "if False:",
     ["test_orch_tell_writes_inbox_only_for_registered_ids"]),
    ("終端放行改用寬鬆集合（壞掉的登記行也能開 PTY）", "panel.py",
     "return on_board | set(panel_orch.attachable_ids())",
     "return on_board | set(panel_orch.ids())",
     ["test_everything_outside_those_two_classes_is_absent"]),
    ("attachable_ids 不再嚴格", "panel_orch.py",
     'return frozenset(e["id"] for e in entries(path)[0] if e["strict"])',
     'return frozenset(e["id"] for e in entries(path)[0])',
     ["test_liberal_set_protects_malformed_line_strict_set_does_not_authorise_it",
      "test_truncation_cannot_smuggle_an_id_into_the_strict_set"]),
    ("登記檔只認第一行", "panel_orch.py",
     "lines = fh.read().splitlines()[:MAX_LINES]", "lines = fh.read().splitlines()[:1]",
     ["test_every_line_is_recognised_not_just_the_first"]),
    ("讀不到登記檔就靜靜當成「沒有 orchestrator」", "panel_orch.py",
     'return (), f"讀不到 orchestrator 登記檔 {target}：{exc.strerror or exc}"',
     'return (), ""',
     ["test_unreadable_file_is_reported_not_swallowed"]),
    # 右欄第一格的來源。**移除 UI 那一輪最容易不小心弄壞的就是這條**：
    # 常駐誰由伺服器挑，挑錯（例如退回「第一支語法合法的」）→ 右欄 attach 一支已經被 kill 的。
    ("右欄常駐改回「登記檔第一支」（不看死活）", "panel_orch.py",
     "    cur, pres = pick_current(recs, presences)\n    if cur is None:",
     "    cur, pres = (strict[0][\"id\"], PRESENCE_ALIVE) if strict else (None, \"\")\n    if cur is None:",
     ["test_ended_id_plus_live_id_picks_the_live_one",
      "test_stopped_done_or_absent_from_agents_counts_as_ended"]),
    # 2026-09-21：現任這一輪做完（done）時右欄退回前一任——Leon 兩次找不到 orchestrator 的機制之一
    ("現任 done 就當成消失（右欄跳回前一任）", "panel_orch.py",
     "        return PRESENCE_IDLE\n", "        return PRESENCE_GONE\n",
     ["test_done_current_does_not_hand_the_terminal_to_the_previous_one", "test_presence_table"]),
    ("現任取登記檔第一支沒消失的（不是最後一支）", "panel_orch.py",
     'for rec in reversed([r for r in recs if r["strict"]]):', 'for rec in [r for r in recs if r["strict"]]:',
     ["test_two_live_ids_pick_the_last_registered", "test_known_alive_beats_unknown"]),
    ("現任 done 時照樣自動 attach（授權語意被改掉）", "panel_orch.py",
     "    if pres == PRESENCE_IDLE:\n        return None,", "    if False:\n        return None,",
     ["test_done_current_does_not_hand_the_terminal_to_the_previous_one"]),
    ("現任不回給前端（頂列那一格沒得畫）", "panel_orch.py",
     '        "current": cur,', '        "current": pid,',
     ["test_done_current_does_not_hand_the_terminal_to_the_previous_one"]),
    ("常駐那一支不回給前端（右欄第一格就沒有 id 可用）", "panel_orch.py",
     '        "primary": pid,', '        "primary": None,',
     ["test_orch_primary_endpoint_returns_only_the_resident_one",
      "test_reports_the_primary_with_label_and_state"]),
    # 2026-09-22：頂列點了＝同意叫醒。放過 410 的只有「嚴格集合 ＋ done ＋ jobs 目錄在」
    ("叫醒連 stopped／查無也准（復活被停下的）", "panel_orch.py",
     "    if presence(sid, agents, jobs_dir) != PRESENCE_IDLE:", "    if presence(sid, agents, jobs_dir) == PRESENCE_ALIVE:",
     ["test_wakeable_is_only_done"]),
    ("叫醒不看 jobs 目錄在不在", "panel_orch.py",
     "        os.stat(os.path.join(jobs_dir or JOBS_DIR, sid))\n    except OSError:\n        return False\n    return True",
     "        pass\n    except OSError:\n        return False\n    return True",
     ["test_wakeable_is_only_done"]),
    ("叫醒不看嚴格集合（寬鬆的截斷 id 也准）", "panel.py",
     "    if sid not in _term_orchestrator_ids():\n        return False\n    return panel_orch.wakeable",
     "    return panel_orch.wakeable",
     ["test_session_wakeable_only_for_strict_registry_ids_and_only_done"]),
    ("頂列那一格恆為可點", "panel_orch.py",
     '"attachable": bool(cur) and cur in attachable_ids(path),', '"attachable": True,',
     ["test_attachable_follows_the_strict_set"]),
    ("claude agents 讀不到時當成「查無此 orchestrator」", "panel_orch.py",
     '    agents_error = ("claude agents --all 讀不到，state 這一欄是「不知道」不是「不存在」"\n'
     '                    if agents is None else "")',
     '    agents_error = ""',
     ["test_agents_unreadable_is_unknown_not_missing"]),
    ("拆 /api/tell 的 orchestrator 守門（入口開關就管不住那條路了）", "panel.py",
     'refusal = _refuse_orchestrator(sid, "說話（請走 /api/orch/tell）") if _valid_id(sid) else ""',
     'refusal = ""',
     ["test_plain_tell_also_refuses_orchestrators"]),
    ("入口關掉時終端放行清單沒縮回去", "panel.py",
     "    if not ORCH_ENTRY_ENABLED:\n        return on_board",
     "    if False:\n        return on_board",
     ["test_switch_off_closes_endpoints_and_narrows_the_terminal_allowlist"]),
    ("全部復原的執行退回遠端層", "panel.py",
     '"/api/restore/run", "/api/board/refresh",', '"/api/board/refresh",',
     ["test_restore_run_is_local_layer_preview_is_remote_layer",
      "test_local_only_posts_are_exactly_the_process_opening_ones"]),
    ("拆面板的本機層檢查", "panel.py",
     "if self.path in LOCAL_ONLY_POSTS and not _is_loopback(self.client_address[0]):",
     "if False:",
     ["test_local_only_posts_are_refused_from_a_non_local_peer"]),
    ("拆終端 POST 的本機層檢查", "term.py",
     '        if not self._peer_local():\n            return "local only"',
     '        if False:\n            return "local only"',
     ["test_non_local_peer_is_refused_on_get_and_post_and_leaks_no_token"]),
    ("拆終端 GET 的本機層檢查（token 就是從 GET 洩出去的）", "term.py",
     '        if not self._peer_local():\n            self._send(403, {"error": "local only"})\n            return',
     '        if False:\n            self._send(403, {"error": "local only"})\n            return',
     ["test_non_local_peer_is_refused_on_get_and_post_and_leaks_no_token"]),
]


def copy_tree(dst):
    """根目錄下所有 .py 與 .html 都複製，不列白名單——理由同 term_mutants.py。"""
    for f in FILES + [os.path.basename(x) for x in glob.glob(os.path.join(ROOT, "*.py"))
                      + glob.glob(os.path.join(ROOT, "*.html"))]:
        os.makedirs(os.path.dirname(os.path.join(dst, f)) or dst, exist_ok=True)
        shutil.copy2(os.path.join(ROOT, f), os.path.join(dst, f))
    for d in DIRS:
        src = os.path.join(ROOT, d)
        if os.path.isdir(src):
            shutil.copytree(src, os.path.join(dst, d))


_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def reds(output):
    """unittest 的紅燈行：`FAIL: name (...)` 與 `ERROR: name (...)`。

    ⚠️ **先把 ANSI 色碼拿掉。** 3.14 的 unittest 會上色，於是那一行真正長這樣：
    `\\x1b[31mFAIL\\x1b[0m\\x1b[1;31m: test_x …`——`^(?:FAIL|ERROR): ` 一個都不會命中。
    2026-09-12 第一次跑就是這樣拿到「0/16 個突變被抓到」，而對照組是綠的：
    **全滅通常是方法壞了，不是零命中**（契約裡那一條，這次自己撞上）。
    """
    return set(re.findall(r"^(?:FAIL|ERROR): (\w+)", _ANSI.sub("", output), re.M))


def main():
    job = os.environ.get("CLAUDE_JOB_DIR")
    base = tempfile.mkdtemp(prefix="orch-mut-", dir=os.path.join(job, "tmp") if job else None)
    # 對照組先跑：沒有突變時必須全綠。跳過這一步的話，下面每一個「變紅」都可能
    # 是測試本來就壞了，而不是突變被抓到。
    plain = os.path.join(base, "plain")
    copy_tree(plain)
    out = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests",
                          "-p", "test_panel_orch.py"], capture_output=True, text=True,
                         cwd=plain, timeout=300)
    baseline = reds(out.stdout + out.stderr)
    print(("CONTROL-OK 對照組（未突變）全綠" if not baseline
           else f"CONTROL-BROKEN 對照組就有紅燈 {sorted(baseline)}，下面的結果不可信"))
    failures = 1 if baseline else 0

    for i, (name, rel, old, new, must_fail) in enumerate(MUTANTS):
        dst = os.path.join(base, f"m{i}")
        copy_tree(dst)
        path = os.path.join(dst, rel)
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        if src.count(old) < 1:
            print(f"RUNNER-BROKEN {name}：替換目標在 {rel} 出現 0 次")
            failures += 1
            continue
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(src.replace(old, new))
        out = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests",
                              "-p", "test_panel_orch.py"], capture_output=True, text=True,
                             cwd=dst, timeout=300)
        got = reds(out.stdout + out.stderr)
        red = [m for m in must_fail if m in got]
        ok = len(red) == len(must_fail)
        failures += not ok
        print(("KILLED   " if ok else "SURVIVED ")
              + f"{name}：預期變紅 {must_fail} → 實際變紅 {sorted(got)}")

    n = len(MUTANTS)
    print(f"\n{n - (failures - (1 if baseline else 0))}/{n} 個突變被測試抓到"
          f"   (work dir: {base})")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
