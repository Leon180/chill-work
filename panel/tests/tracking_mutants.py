#!/usr/bin/env python3
"""把任務動態「紅字分級」與「保留策略」的每一條規則**拆掉**，確認 tests/test_tracking.py 會變紅。

做法同 tests/orch_mutants.py：複製 repo 到暫存目錄、對單一檔案做字串替換
（一處都替換不到就算 runner 自己壞了），跑 test_tracking.py，看**指定的那幾個**測試方法是否紅。
對照組（未突變）先跑，必須全綠。

用法：python3 tests/tracking_mutants.py
"""
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from orch_mutants import copy_tree as _copy_tree, reds  # noqa: E402

import orch_mutants  # noqa: E402

FILES = ["tests/test_tracking.py", "tests/test_tracking_watch.py", "tests/orch_mutants.py",
         # 2026-09-15 任務進度。第一次忘了列進來 → 23 個突變全部 SURVIVED 且「實際變紅 []」——不是測試弱，是測試根本沒被複製過去
         "tests/test_tracking_progress.py", "tests/test_tracking_progress_stages.py", "tests/test_tracking_progress_engine.py",
         "tests/test_tracking_tasks.py"]

# (名稱, 檔案, 舊字串, 新字串, 預期變紅的測試方法名)
MUTANTS = [
    ("「連續 2 輪」改成 1", "tracking.py",
     "ESCALATE_STREAK = 2 ", "ESCALATE_STREAK = 1 ",
     ["test_transient_once_is_yellow_only_two_rounds_in_a_row_is_red",
      "test_success_in_between_resets_the_streak"]),
    ("保留策略改回「合計 300」", "tracking.py",
     "self.events = trim_events(self.events, now)", "self.events = self.events[:300]",
     ["test_unread_is_not_pushed_out_by_newer_read", "test_read_kept_seven_days_from_read_time"]),
    ("needs_human 也要等連續輪數", "tracking.py",
     'return err.get("kind") != src.TRANSIENT or int(err.get("streak") or 0) >= ESCALATE_STREAK',
     'return int(err.get("streak") or 0) >= ESCALATE_STREAK',
     ["test_needs_human_is_red_immediately"]),
    ("不判「已恢復」（舊行為：last_error 有值就紅）", "tracking.py",
     "recovered = max(v.get(\"last_ok_at\") or 0, v.get(\"last_clean_at\") or 0) > at",
     "recovered = False",
     ["test_recovered_error_leaves_top_but_stays_in_source_block"]),
    ("一輪只留最後一個失敗（舊行為）", "tracking.py",
     's["errs"].append({"message": message, "kind": kind, "streak": streak})',
     's["errs"][:] = [{"message": message, "kind": kind, "streak": streak}]',
     ["test_every_failed_target_is_kept_not_just_the_last"]),
    ("暫時性錯誤不重試", "tracking_sources.py",
     "    sleeper(RETRY_GAP_S)\n    return call()",
     "    raise SourceError(\"不重試\", TRANSIENT)",
     ["test_transient_is_retried_once_in_the_same_round", "test_clickup_transient_retry_counts_against_cap"]),
    ("重試不看本輪上限", "tracking_sources.py",
     "lambda: self.cap is None or len(self.meter) < self.cap", "lambda: True",
     ["test_clickup_transient_retry_counts_against_cap"]),
    ("標已讀不記 read_at（7 天從偵測時間算）", "tracking_actions.py",
     '{**e, "read": True, "read_at": now}', '{**e, "read": True}',
     ["test_read_sets_read_at_and_undo_restores"]),
    # ── 2026-09-15 GitHub 追蹤擴充（tests/test_tracking_watch.py）─────────────
    ("通知不過濾 org", "tracking_notify.py",
     'if owner.lower() not in {o.lower() for o in orgs}:\n        return None, "org"',
     'if False:\n        return None, "org"',
     ["test_only_example_org_org"]),
    ("通知不過濾 reason", "tracking_notify.py",
     "    if reason not in REASONS:\n", "    if False:\n",
     ["test_reason_filter"]),
    ("第一次輪詢也補列", "tracking_notify.py",
     '"backfill_since": None if first else spec["updated_at"] - BACKFILL_S,',
     '"backfill_since": spec["updated_at"] - BACKFILL_S,',
     ["test_first_poll_is_silent_new_thread_backfills__portal_api_140"]),
    ("新發現的通知目標不補列", "tracking_notify.py",
     '"backfill_since": None if first else spec["updated_at"] - BACKFILL_S,',
     '"backfill_since": None,',
     ["test_first_poll_is_silent_new_thread_backfills__portal_api_140"]),
    ("mention 不出通知動態", "tracking_notify.py",
     '"announce": (not first) and spec["reason"] in ASK}',
     '"announce": False}',
     ["test_mention_is_announced_author_is_not"]),
    ("已綁定的同一目標重複追", "tracking_watch.py",
     "            key = lower.get(tid.lower())\n", "            key = None\n",
     ["test_already_bound_target_is_not_polled_twice"]),
    ("通知目標關閉後不停追", "tracking_watch.py",
     'if tid in polled and (targets.get(tid) or {}).get("origins") == ["notification"]:',
     "if False:",
     ["test_closed_notification_target_gets_one_more_round_then_stops"]),
    ("關閉後不收尾，直接停", "tracking_notify.py",
     'return {**thread, "status": "closing"} if status == "active" else \\',
     'return {**thread, "status": "stopped", "stopped_at": now} if status == "active" else \\',
     ["test_closed_notification_target_gets_one_more_round_then_stops"]),
    # 第一版寫成 `in (["notification"], ["pinned"])` → SURVIVED：只釘選的目標根本沒有通知串，那個突變等於沒改。
    # 會真的改變行為的是「同時被釘選、也由通知帶進來」的目標
    ("有釘選的也走收尾停追", "tracking_watch.py",
     '(targets.get(tid) or {}).get("origins") == ["notification"]:',
     '"notification" in ((targets.get(tid) or {}).get("origins") or []):',
     ["test_pinned_target_does_not_auto_stop"]),
    ("gh 指令帶 -X PATCH（例：把通知標為已讀）", "tracking_sources.py",
     'cmd = ["gh", "api", "-i"]\n        if etag:',
     'cmd = ["gh", "api", "-i", "-X", "PATCH"]\n        if etag:',
     ["test_no_non_get_request_is_ever_sent"]),
    ("拿掉只讀守門", "tracking_sources.py",
     '    if cmd[:3] != ["gh", "api", "-i"]:\n        raise SourceError(f"只准 gh api -i：{cmd[:3]!r}")\n    args, i = cmd[3:-1], 0\n',
     '    return\n    args, i = cmd[3:-1], 0\n',
     ["test_assert_read_only_rejects_writes"]),
    ("通知不帶 If-Modified-Since", "tracking_notify.py",
     'modified_since=None if first else state.get("last_modified")',
     "modified_since=None",
     ["test_304_uses_if_modified_since"]),
    ("不照 X-Poll-Interval", "tracking_notify.py",
     'if now < float(state.get("poll_after") or 0):', "if False:",
     ["test_x_poll_interval_is_obeyed"]),
    ("新目標基準線不排隊", "tracking_watch.py",
     "elif is_new and new >= GH_NEW_PER_ROUND:", "elif False:",
     ["test_new_baselines_per_round_are_capped_rest_queued"]),
    ("每輪 GitHub 目標不設上限", "tracking_watch.py",
     "if polled >= GH_ROUND_TARGET_CAP:", "if False:",
     ["test_round_target_cap_keeps_session_targets_first"]),
    ("通知目標上限不出聲", "tracking_watch.py",
     "        if report[\"over_cap\"]:\n            msg =", "        if False:\n            msg =",
     ["test_active_cap_is_loud"]),
    ("遠端層可以釘選", "tracking_actions.py",
     "if action in LOCAL_ONLY_ACTIONS and local is not True:", "if False:",
     ["test_remote_layer_cannot_pin_or_unpin"]),
    ("釘選不設上限", "tracking_pins.py",
     "if len(pins) >= PIN_CAP:", "if False:",
     ["test_pin_cap_rejects_without_truncating"]),
    ("釘選不限 org", "tracking_pins.py",
     "if not org_allowed(owner, orgs):", "if False:",
     ["test_pin_url_validation"]),
    ("釘選網址不驗長度", "tracking_pins.py",
     "if len(text) > URL_MAX:", "if False:",
     ["test_pin_url_validation"]),
    ("壞掉的釘選檔照樣覆寫", "tracking_pins.py",
     '        if err:\n            return False, f"{err}；為了不覆寫你的釘選，這次不寫入（修好或移走這個檔再試）"',
     '        if False:\n            return False, ""',
     ["test_pins_persist_and_broken_file_is_not_overwritten"]),
    # ── 2026-09-15 任務進度（tests/test_tracking_progress*.py）─────────────
    ("單號比對不看邊界（數字相似的單號會配到）", "progress_stages.py",
     'rf"(?<![0-9a-z])(?:cu-)?{re.escape(ticket.lower())}(?![0-9a-z])"', 'rf"(?:cu-)?{re.escape(ticket.lower())}"',
     ["test_title_branch_case_insensitive_and_near_misses"]),
    ("包含判定只看祖先（squash／cherry-pick 判成沒進）", "progress_git.py",
     '        proc = self._git("merge-tree", "--write-tree"', '        return False, "absent"\n        proc = self._git("merge-tree", "--write-tree"',
     ["test_squash_cherry_pick_is_content_not_ancestor__7315", "test_7315_shape"]),
    ("合併衝突當成「沒進」", "progress_git.py",
     'return None, "conflict"', 'return False, "absent"',
     ["test_conflict_is_unknown_not_false"]),
    ("包含判定不快取", "progress_git.py",
     "        if key in self.cache:\n", "        if False:\n",
     ["test_result_is_cached_by_three_shas"]),
    ("git 守門放行 checkout 等寫入", "progress_git.py",
     "    if sub not in READ_ONLY:\n", "    if False:\n",
     ["test_writes_rejected"]),
    ("git 守門整個拿掉", "progress_git.py",
     "        assert_git_allowed(cmd, self.dir)\n", "\n",
     ["test_mirror_runner_goes_through_guard"]),
    ("dev 部署看 run 不看 job 名稱", "progress_sources.py",
     'return str(name or "").split(" / ")[-1].strip() == want', 'return True',
     ["test_job_name_decides_not_run_title", "test_update_deploys_uses_jobs_and_caches_completed_runs"]),
    ("kubectl 守門拿掉", "progress_sources.py",
     '    if len(cmd) != 7 or cmd[:3] != ["kubectl", "get", "pods"]', '    if False and cmd[:3] != ["kubectl", "get", "pods"]',
     ["test_kubectl_guard"]),
    ("kubectl 讀不到當成版本空字串照算（不標 unknown）", "progress_stages.py",
     'return _st(UNKNOWN, reason=target.get("error") or f"讀不到 {name} 版本")', 'return _st(PENDING)',   # 09-22 prod_stage → env_stage（test／stg 同一條）
     ["test_prod_unreadable_is_unknown_with_reason", "test_kubectl_unreadable_is_unknown_and_tries_fallback"]),
    ("prod 退路採用從 main 觸發的 run", "progress_sources.py",
     "    if not m:\n        return \"\", f\"最近一次 prod 部署", "    if False:\n        return \"\", f\"最近一次 prod 部署",
     ["test_fallback_only_when_triggered_from_tag"]),
    ("hotfix 線不能替 main 線的 PR 算 prod", "progress_stages.py",
     "if hot_done and not is_hotfix(p) and st.get(\"state\") != DONE else st", "if False else st",
     ["test_hotfix_excluded_from_develop_but_covers_prod"]),
    ("多支 PR 部分到也算全到", "progress_stages.py",
     "    elif done:\n        state = PARTIAL", "    elif done:\n        state = DONE",
     ["test_all_vs_partial"]),
    ("第一次看到的單也發事件", "progress_stages.py",
     "    if old is None:\n        return []", "    if old is None:\n        old = {\"prs\": {}}",
     ["test_baseline_is_silent"]),
    ("CI 同結論新 commit 也發", "progress_stages.py",
     'and was != now:', 'and (was != now or before.get("ci_sha") != pr.get("ci_sha")):',
     ["test_ci_only_on_verdict_change"]),
    ("dev 事件鍵帶空白（標已讀送不回來）", "progress_stages.py",
     'dev_batch.setdefault(f"run{run.group(1)}" if run else "run", []).append(num)',
     'dev_batch.setdefault(str(new_st[stage].get("detail", "")).split("（")[0], []).append(num)',
     ["test_stage_transitions"]),
    ("開著的 PR 空變更不擋（誤報已上 prod）", "progress_stages.py",
     "    if base == tip:\n", "    if False:\n",
     ["test_open_pr_whose_head_is_already_in_base_is_not_reported_in_prod"]),
    ("ClickUp 不濾 done 類狀態", "progress_sources.py",
     'if t["id"] and t["status_type"] not in CLOSED_TYPES]', 'if t["id"]]',
     ["test_only_get_requests_and_done_types_filtered"]),
    ("追蹤關閉時任務進度照跑", "progress.py",
     'if not self.t.config.get("enabled") or not self.t.lock.claim():', 'if not self.t.lock.claim():',
     ["test_disabled_makes_zero_calls"]),
    ("唯讀面板也跑任務進度", "progress.py",
     'if not self.t.config.get("enabled") or not self.t.lock.claim():', 'if not self.t.config.get("enabled"):',
     ["test_passive_panel_does_not_poll"]),
    ("超過上限不說還有幾張", "progress.py",
     "return ranked[:TICKET_CAP], max(0, len(ranked) - TICKET_CAP), notes", "return ranked[:TICKET_CAP], 0, notes",
     ["test_ticket_cap_reports_more"]),
    ("回應帶本機路徑", "progress.py",
     '    return _PATH_RE.sub("<本機路徑>", out)[:400]', '    return str(text or "")[:400]',
     ["test_snapshot_has_no_local_paths"]),
    ("ClickUp 請求變成 POST", "tracking_sources.py",
     'req = urllib.request.Request(CLICKUP_API + path,\n                                     headers={"Authorization": self._token})',
     'req = urllib.request.Request(CLICKUP_API + path, method="POST",\n                                     headers={"Authorization": self._token})',
     ["test_only_get_requests_and_done_types_filtered"]),
    # ── 2026-09-15 追加：動態 ↔ 任務關聯（tests/test_tracking_tasks.py）─────────────
    ("關聯不看單號邊界", "progress_stages.py",
     'rf"(?<![0-9a-z])(?:cu-)?{re.escape(ticket.lower())}(?![0-9a-z])"', 'rf"(?:cu-)?{re.escape(ticket.lower())}"',
     ["test_bare_id_only_when_known_and_near_misses_rejected"]),
    ("裸英數字也當單號（猜）", "tracking_tasks.py",
     "    patterns = {t: stg.ticket_pattern(t) for t in known}",
     "    patterns = {t: stg.ticket_pattern(t) for t in known}\n    patterns.update({'86abcdefg': stg.ticket_pattern('86abcdefg')})",
     ["test_no_ticket_is_left_alone"]),
    ("不補綁定的 session", "tracking_tasks.py",
     "            cats += [c for c in cats_of.get(tid) or [] if c not in cats]", "            pass",
     ["test_notification_pr_event_gets_task_and_bound_sessions__7315", "test_round_links_new_and_old_events"]),
    ("補掛時覆寫 cats（丟掉原本的）", "tracking_tasks.py",
     "        cats = list(e.get(\"cats\") or [])", "        cats = []",
     ["test_any_example_org_repo_and_name_optional__portal_api_138"]),
    ("補掛時把舊事件改成未讀", "tracking_tasks.py",
     'new = {**e, "task": task, "cats": cats,', 'new = {**e, "read": False, "task": task, "cats": cats,',
     ["test_old_event_relink_keeps_read_and_is_idempotent", "test_round_links_new_and_old_events"]),
    ("tracker 一輪不補掛", "tracking.py",
     "            self._link_tasks()                        # 動態", "            pass                                      # 動態",
     ["test_round_links_new_and_old_events"]),
    ("分支不參與比對", "tracking_tasks.py",
     "return ticket_ids(f\"{event.get('title') or ''} {head}\", patterns)",
     "return ticket_ids(f\"{event.get('title') or ''}\", patterns)",
     ["test_branch_counts"]),
    ("PR 索引第一頁不帶 ETag", "progress_sources.py",
     'gh.get(path, etag if page == 1 and prs else None)', 'gh.get(path, None)',
     ["test_pulls_first_page_uses_etag"]),
]


def copy_tree(dst):
    orch_mutants.FILES = FILES
    _copy_tree(dst)


def run_tests(cwd):
    env = dict(os.environ, PANEL_TRACKING_DIR=os.path.join(cwd, "_trk"), PANEL_USER_DIR=os.path.join(cwd, "_user"))
    out = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-p", "test_tracking*.py"],
                         capture_output=True, text=True, cwd=cwd, timeout=300, env=env)
    return reds(out.stdout + out.stderr), out


def main():
    job = os.environ.get("CLAUDE_JOB_DIR")
    base = tempfile.mkdtemp(prefix="trk-mut-", dir=os.path.join(job, "tmp") if job else None)
    plain = os.path.join(base, "plain")
    copy_tree(plain)
    baseline, out = run_tests(plain)
    ran = "Ran " in out.stderr
    print(("CONTROL-OK 對照組（未突變）全綠" if not baseline and ran and out.returncode == 0
           else f"CONTROL-BROKEN 對照組 rc={out.returncode} 紅燈 {sorted(baseline)}，下面的結果不可信\n{out.stderr[-800:]}"))
    failures = 0 if (not baseline and ran and out.returncode == 0) else 1

    killed = 0
    for i, (name, rel, old, new, must_fail) in enumerate(MUTANTS):
        dst = os.path.join(base, f"m{i}")
        copy_tree(dst)
        path = os.path.join(dst, rel)
        with open(path, encoding="utf-8") as fh:
            src = fh.read()
        if src.count(old) != 1:
            print(f"RUNNER-BROKEN {name}：替換目標在 {rel} 出現 {src.count(old)} 次（要剛好 1 次）")
            failures += 1
            continue
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(src.replace(old, new))
        got, _ = run_tests(dst)
        ok = all(m in got for m in must_fail)
        killed += ok
        failures += not ok
        print(("KILLED   " if ok else "SURVIVED ") + f"{name}：預期變紅 {must_fail} → 實際變紅 {sorted(got)}")

    print(f"\n{killed}/{len(MUTANTS)} 個突變被測試抓到   (work dir: {base})")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
