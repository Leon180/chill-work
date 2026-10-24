#!/usr/bin/env python3
"""把 /api/resources 的每一道守門**拆掉**，確認 tests/test_panel_resources.py 會變紅。

做法同 tests/orch_mutants.py：複製 repo 到暫存目錄、對單一檔案做字串替換
（一處都替換不到就算 runner 自己壞了），跑測試，看**指定的**測試方法是否紅。
對照組（未突變）先跑，必須全綠。

用法：python3 tests/resources_mutants.py
"""
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from orch_mutants import copy_tree as _copy_tree, reds  # noqa: E402

TEST = "test_panel_resources.py"

# (名稱, 檔案, 舊字串, 新字串, 預期變紅的測試方法名)
MUTANTS = [
    ("拆 PID start time 驗證", "panel_proctree.py",
     'elif proc["start"] != normalize_start(rec.get("proc_start")):', "elif False:",
     ["test_3_pid_reuse_detected_by_start_time"]),
    ("ps 不設 TZ=UTC0（本地 lstart 與 UTC procStart 永遠對不上）", "panel_proctree.py",
     'PS_ENV = {"TZ": "UTC0", "LC_ALL": "C"}', 'PS_ENV = {"LC_ALL": "C"}',
     ["test_ps_runs_in_utc"]),
    ("拆子孫加總（只算根）", "panel_proctree.py",
     "stack.extend(c for c in kids.get(pid, ()) if c not in stop_at)", "stack.extend(())",
     ["test_1_one_root_with_nested_children", "test_8_nested_roots_are_not_double_counted"]),
    ("拆巢狀根的停止條件（重複計算）", "panel_proctree.py",
     "stack.extend(c for c in kids.get(pid, ()) if c not in stop_at)",
     "stack.extend(c for c in kids.get(pid, ()))",
     ["test_8_nested_roots_are_not_double_counted"]),
    ("attach 行也解析 --resume", "panel_proctree.py",
     '    if toks and toks[0] == "attach":\n        return None',
     '    if False:\n        return None',
     ["test_7_attach_process_is_not_counted"]),
    ("拆含空白路徑的接合（桌面 app 的 claude 認不出來）", "panel_proctree.py",
     '            if os.path.basename(path) == "claude":\n                return path, toks[i:]',
     '            if False:\n                return path, toks[i:]',
     ["test_9_desktop_app_claude_path_with_spaces"]),
    ("含空白路徑接合不限 claude（直譯器腳本被接成腳本名）", "panel_proctree.py",
     '            if os.path.basename(path) == "claude":', '            if True:',
     ["test_9b_space_join_only_accepts_a_claude_basename"]),
    ("拆遮蔽出口（leaks 永遠 False）", "panel_resources.py",
     "    if leaks(payload, secrets):", "    if False:",
     ["test_9b_leak_check_catches_a_path_smuggled_into_the_response"]),
    ("leaks 不檢查字串", "panel_resources.py",
     "if any(secret and len(secret) >= 8 and secret in text for secret in secrets):",
     "if False:",
     ["test_9b_leak_check_catches_a_path_smuggled_into_the_response"]),
    ("遠端層也給 session 細節", "panel_resources.py",
     "    if not local:", "    if False:",
     ["test_remote_layer_gets_only_global_load",
      "test_route_serves_board_and_registry_sessions_with_capacity"]),
    ("行程不在 → 回 0 而不是 unavailable", "panel_proctree.py",
     '        out[sid] = {"available": False, "reason": why}',
     '        out[sid] = {"available": True, "cpu_percent": 0.0, "rss_bytes": 0, "process_count": 0,'
     ' "top_process": "other", "confidence": "registry-root"}',
     ["test_4_registry_pid_missing_from_process_table", "test_5_process_exits_between_registry_and_sample"]),
    ("ps 失敗 → 回 0 而不是 unavailable", "panel_resources.py",
     '**(usage.get(s["id"]) or {"available": False, "reason": ps_error})',
     '**(usage.get(s["id"]) or {"available": True, "cpu_percent": 0.0, "rss_bytes": 0, "process_count": 0})',
     ["test_12_unavailable_is_never_zero"]),
    ("transcript 找不到 → 回 0 而不是 unavailable", "panel_tokens.py",
     '            return unavailable("transcript not found")',
     '            return {"available": True, "input": 0, "output": 0, "cache_read": 0,'
     ' "cache_creation": 0, "total": 0}',
     ["test_missing_transcript_is_unavailable", "test_12_unavailable_is_never_zero"]),
    ("拿掉 message id 去重", "panel_tokens.py",
     "        if mid in self.seen:\n            return", "        if False:\n            return",
     ["test_same_message_id_counts_once", "test_single_session_matches_token_audit"]),
    ("增量讀取每次從頭讀", "panel_tokens.py",
     "            fh.seek(state.offset)\n", "            fh.seek(0)\n",
     ["test_incremental_read_only_reads_appended_bytes"]),
    ("截短／輪替不重算", "panel_tokens.py",
     "            if state is not None and not self._unchanged(fh, st, head, state):",
     "            if False:",
     ["test_truncated_or_rotated_file_is_recomputed"]),
    ("壞行不計數", "panel_tokens.py",
     "            except ValueError:\n                state.bad += 1",
     "            except ValueError:\n                pass",
     ["test_bad_lines_skipped_and_counted_in_warnings"]),
    ("快取不合併同時請求（每次都重取）", "panel_resources.py",
     "if self._value is None or now - self._at >= TTL_S:", "if True:",
     ["test_10_cache_coalesces_simultaneous_requests"]),
    ("全域負載不走 capacity.snapshot()", "panel_resources.py",
     "        snap = capacity_snapshot()", '        snap = {"load1": 0, "cores": 0}',
     ["test_11_global_load_comes_from_capacity_snapshot"]),
]


def copy_tree(dst):
    _copy_tree(dst)
    src = os.path.join(os.path.dirname(os.path.abspath(__file__)), TEST)
    with open(src, encoding="utf-8") as fh, open(os.path.join(dst, "tests", TEST), "w") as out:
        out.write(fh.read())


def run(cwd):
    out = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", TEST],
                         capture_output=True, text=True, cwd=cwd, timeout=300)
    return reds(out.stdout + out.stderr), out


def main():
    job = os.environ.get("CLAUDE_JOB_DIR")
    base = tempfile.mkdtemp(prefix="res-mut-", dir=os.path.join(job, "tmp") if job else None)
    plain = os.path.join(base, "plain")
    copy_tree(plain)
    baseline, out = run(plain)
    ran = "Ran " in out.stderr
    print("CONTROL-OK 對照組（未突變）全綠" if not baseline and ran and out.returncode == 0
          else f"CONTROL-BROKEN 對照組就有紅燈 {sorted(baseline)} rc={out.returncode}\n{out.stderr[-2000:]}")
    failures = 0 if (not baseline and ran and out.returncode == 0) else 1

    for i, (name, rel, old, new, must_fail) in enumerate(MUTANTS):
        dst = os.path.join(base, f"m{i}")
        copy_tree(dst)
        path = os.path.join(dst, rel)
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        if src.count(old) != 1:
            print(f"RUNNER-BROKEN {name}：替換目標在 {rel} 出現 {src.count(old)} 次")
            failures += 1
            continue
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(src.replace(old, new))
        got, _ = run(dst)
        ok = all(m in got for m in must_fail)
        failures += not ok
        print(("KILLED   " if ok else "SURVIVED ") + f"{name}：預期變紅 {must_fail} → 實際變紅 {sorted(got)}")

    print(f"\n失敗 {failures}（含對照組與 runner）／突變 {len(MUTANTS)} 個   (work dir: {base})")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
