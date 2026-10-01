#!/usr/bin/env python3
"""Slack 唯讀路徑的突變測試：證明那批測試真的有射程。

跑法：python3 tests/mutations-slack.py
只跑後端那幾條（快，約 3 秒）：python3 tests/mutations-slack.py --backend

做法：一次壞一個地方（改原始碼的字面值），跑對應的測試，**期待它變紅**；
跑完 `git checkout --` 還原。沒變紅的那一條會被列成「沒抓到」——
那代表測試少了一條斷言，不是突變不夠壞。

⚠️ 這支會**就地**改檔案，再從開跑前讀進記憶體的那一份寫回去（見 `restore()` 的註解——
**不要**改成 `git checkout --`，那會把 panel.py 這一輪的改動一起丟掉）。
中途被中斷的話 `git diff` 與 `git status --short` 會告訴你有沒有殘留。

## 派工單指定的五條（前五條），以及為什麼要有它們

| # | 突變 | 沒被抓到代表什麼 |
|---|---|---|
| 1 | 拿掉 `esc()` | 訊息內文是遠端可觸發的不可信輸入，少了跳脫就是一個 XSS |
| 2 | 放寬連結 scheme | `javascript:` 進得了 href，同源就能指揮 session |
| 3 | 拿掉白名單上限 | 手改設定檔就能讓面板每分鐘打幾百次，燒光 Leon 的配額 |
| 4 | 拿掉單一寫者鎖 | 兩個面板搶寫同一份資料（TRACKING.md 有實例） |
| 5 | 未讀改成信任 Slack 的欄位 | 面板宣稱「跟 Slack 同步」，而那是假的（§2.4） |

後面幾條是這一輪自己加的，理由寫在各自的名字裡。
"""
import argparse
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

PY_TESTS = ("test_slack_source.py", "test_panel_slack.py")

# (名字, 檔案, 原字串, 換成什麼, 用哪一組測試驗, 預期哪一條會抓到)
MUTATIONS = [
    # ── 派工單指定的五條 ────────────────────────────────
    ("① 拿掉 esc()（mrkdwn 直接吃原文）",
     "js/slack.js",
     "    let s = esc(text);",
     "    let s = String(text == null ? '' : text);",
     "browser", "(a) 沒有任何 script 執行"),

    ("② 放寬連結 scheme（https → 任何 scheme）",
     "js/slack.js",
     "    const m = /^(https:\\/\\/[^|\\s]+)(?:\\|([\\s\\S]*))?$/.exec(inner);",
     "    const m = /^([a-z]+:[^|\\s]*)(?:\\|([\\s\\S]*))?$/.exec(inner);",
     "browser", "有非 https 的連結進了 DOM／(a) 沒有任何 script 執行"),

    ("③ 拿掉白名單上限（引擎那一層）",
     "slack_source.py",
     "        return out[:WATCH_MAX]",
     "        return out",
     "py", "WatchList.test_cap_holds_even_when_the_config_file_was_hand_edited"),

    ("③b 拿掉白名單上限（動作那一層）",
     "slack_actions.py",
     "                if len(watch) >= WATCH_MAX:\n                    return False, f\"最多只能追蹤 {WATCH_MAX} 個對話（先取消一個再加）\"\n",
     "",
     "py", "WatchList.test_action_refuses_the_twenty_first"),

    ("④ 拿掉單一寫者鎖（誰都可以輪詢、寫檔）",
     "slack_source.py",
     "        if not self.lock.claim():            # 別的面板在輪詢這份資料\n            return 0\n",
     "",
     "py", "Lock.test_second_panel_is_read_only"),

    ("④b 動作也不看鎖",
     "slack_actions.py",
     "        if not self.lock.claim():\n            return False, self.lock.message()\n",
     "",
     "py", "Lock.test_second_panel_is_read_only"),

    ("⑤ 未讀改成信任 Slack 回應裡的欄位",
     "slack_source.py",
     "            unread, mention = self._unread(c[\"id\"])",
     "            unread, mention = _int(c.get(\"unread_count\")), False",
     "py", "Unread.test_unread_is_computed_not_taken_from_slack"),

    # ── 這一輪自己加的 ──────────────────────────────────
    ("⑥ 拿掉只讀守門（chat.postMessage 就打得出去了）",
     "slack_source.py",
     "        assert_read_only(method)                      # ← 第一行，連 URL 都還沒組",
     "        pass",
     "py", "ReadOnly.test_write_methods_are_refused_before_any_request"),

    ("⑦ 只讀白名單改成黑名單（下一個沒想到的 method 就繞過去了）",
     "slack_source.py",
     "    if method not in READ_METHODS:",
     "    if method.startswith(\"chat.\"):",
     "py", "ReadOnly.test_write_methods_are_refused_before_any_request"),

    ("⑧ 429 不退避（照 Retry-After 睡的那一步拿掉）",
     "slack_source.py",
     "        left = self.blocked_for(method)\n        if left > 0:",
     "        left = 0.0\n        if left > 0:",
     "py", "Backoff.test_429_honours_retry_after_and_blocks_the_next_call"),

    ("⑨ 退避改成整支 client 一起停（跟官方的 per method 不一致）",
     "slack_source.py",
     "        return max(0.0, self.cooldown.get(method, 0.0) - self._now())",
     "        return max([0.0] + [v - self._now() for v in self.cooldown.values()])",
     "py", "Backoff.test_backoff_is_per_method_because_the_limit_is_per_method"),

    ("⑩ 沒勾選的對話也讀得到（白名單只剩流量限制）",
     "slack_source.py",
     "        if channel not in self.watch():\n            return {\"error\": \"這個對話不在白名單裡（先在訊息列表勾選）\"}, 400",
     "        if False:\n            return {\"error\": \"x\"}, 400",
     "py", "WatchList.test_unwatched_conversations_are_not_readable"),

    ("⑪ 把 Slack 的私有網址帶進回應（url_private／image_url）",
     "slack_norm.py",
     '    return {"name": _s(d.get("name") or d.get("title"), NAME_MAX) or "（無檔名）",\n'
     '            "size": max(0, _int(d.get("size")))}',
     '    return {"name": _s(d.get("name") or d.get("title"), NAME_MAX) or "（無檔名）",\n'
     '            "size": max(0, _int(d.get("size"))), "url": _s(d.get("url_private"), 400)}',
     "py", "NoLeak.test_no_private_urls_reach_the_response"),

    ("⑫ 錯誤訊息帶上 token（「只講形狀」那一步拿掉）",
     "slack_actions.py",
     '            return False, "形狀不像 Slack user token（要 xoxp- 開頭、20–255 個英數或連字號）"',
     '            return False, f"形狀不像 Slack user token：{token}"',
     "py", "NoLeak.test_bad_token_message_does_not_echo_the_value"),

    ("⑬ 訊息內文寫進磁碟（記憶體快取順手落地）",
     "slack_source.py",
     "            self.msgs[cid] = sorted(cur.values(), key=lambda m: m[\"ts\"])[-KEEP_MESSAGES:]",
     "            self.msgs[cid] = sorted(cur.values(), key=lambda m: m[\"ts\"])[-KEEP_MESSAGES:]\n"
     "            _write_json(self._path(\"messages.json\"), {cid: self.msgs[cid]})",
     "py", "NoLeak.test_only_two_files_ever_land_on_disk"),

    ("⑭ 關閉時照樣輪詢（PANEL_SLACK 那一道拿掉）",
     "slack_source.py",
     "        if not enabled():\n            return 0\n        if not self.lock.claim():",
     "        if not self.lock.claim():",
     "py", "Switch.test_disabled_means_no_call_at_all／ZeroOutbound"),

    ("⑮ 端點層不看開關（關著也回資料）",
     "panel.py",
     "            if not slack_source.enabled():",
     "            if False:",
     "py", "Http.test_off_means_the_endpoints_do_not_exist"),

    # ⚠️ 原本這一條是「把 panel.py 的 `elif action not in SLACK_ACTIONS` 改成 `elif False`」，
    # 它**沒有被抓到**——而且我認為那條突變本身是無效的：兩層的名單一致時，
    # slack_actions 會用一模一樣的字回絕，外面那層拿掉觀察不到任何差別。
    # 真正的風險是**兩份名單長歪**（加了新動作只改一邊），所以改成釘住那件事。
    # （TRACKING.md 也記過一次同樣形狀的事：「那個突變寫錯了，改了等於沒改」。）
    ("⑯ 兩份動作名單長歪（panel.py 多開一條 slack_actions 不認的）",
     "panel.py",
     'SLACK_ACTIONS = frozenset({"watch", "read", "token", "poll"})',
     'SLACK_ACTIONS = frozenset({"watch", "read", "token", "poll", "mark"})',
     "py", "Http.test_the_two_action_lists_cannot_drift"),

    ("⑰ Slack 的 GET 不分層（遠端也看得到公司對話）",
     "panel.py",
     "            elif not _is_loopback(self.client_address[0]):",
     "            elif False:",
     "py", "LocalOnly.test_remote_client_is_refused"),
]


def run_py():
    for pattern in PY_TESTS:
        r = subprocess.run([sys.executable, "-W", "ignore::ResourceWarning",
                            "-m", "unittest", "discover", "-s", "tests", "-p", pattern],
                           cwd=ROOT, capture_output=True, text=True)
        if r.returncode != 0:
            return False
    return True


def run_browser():
    r = subprocess.run([sys.executable, "tests/run-browser-engines.py",
                        "--engine", "chromium", "-k", "slack-xss"],
                       cwd=ROOT, capture_output=True, text=True)
    return r.returncode == 0


RUNNERS = {"py": run_py, "browser": run_browser}


def restore(originals):
    """從**開跑前讀進記憶體的那一份**寫回去，不是 `git checkout --`。

    兩個理由，都是這一輪踩到的：
      1. 新檔案還沒 commit 時 `git checkout --` 會回 `did not match any file(s) known to git`，
         於是突變留在磁碟上，而後面每一條都在被汙染的原始碼上跑。
      2. `panel.py` 是**既有的、而且這一輪有改的**檔案——`git checkout -- panel.py`
         會把那些改動一起丟掉。tests/mutations-csp.py 用 git 還原是因為它只動一個
         已經 commit 的檔案；這裡的前提不成立，照抄就會把工作弄不見。
    """
    for rel, text in originals.items():
        with open(os.path.join(ROOT, rel), "w") as fh:
            fh.write(text)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backend", action="store_true", help="只跑不需要瀏覽器的那幾條")
    args = ap.parse_args()

    picked = [m for m in MUTATIONS if not (args.backend and m[4] == "browser")]
    files = {m[1] for m in picked}
    originals = {f: open(os.path.join(ROOT, f)).read() for f in files}

    # 對照組：沒有突變時必須全綠。少了這一步，「全部抓到」可能只是因為測試本來就紅。
    print("對照組……", end="", flush=True)
    needed = {m[4] for m in picked}
    for kind in sorted(needed):
        if not RUNNERS[kind]():
            sys.exit(f"\n對照組的 {kind} 就已經是紅的——先修綠再跑突變")
    print(" 綠 ✅\n")

    missed = []
    for name, rel, old, new, kind, expect in picked:
        src = originals[rel]
        if src.count(old) != 1:
            missed.append((name, f"錨點不唯一（出現 {src.count(old)} 次）"))
            print(f"⚠️  {name}：錨點在 {rel} 裡出現 {src.count(old)} 次，跳過")
            continue
        with open(os.path.join(ROOT, rel), "w") as fh:
            fh.write(src.replace(old, new, 1))
        caught = not RUNNERS[kind]()
        restore(originals)
        print(f"{'✅ 抓到' if caught else '❌ 沒抓到'}  {name}　→ 期待 {expect}")
        if not caught:
            missed.append((name, "測試沒變紅"))

    print()
    if missed:
        print(f"{len(missed)}/{len(picked)} 條沒被抓到：")
        for name, why in missed:
            print(f"  - {name}：{why}")
        sys.exit(1)
    print(f"{len(picked)}/{len(picked)} 條全部被抓到")


if __name__ == "__main__":
    main()
