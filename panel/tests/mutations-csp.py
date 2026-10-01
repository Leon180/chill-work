#!/usr/bin/env python3
"""CSP 的突變測試：證明 tests/test_panel_csp.py 真的有射程。

跑法：python3 tests/mutations-csp.py

做法：一次壞一個地方（改 panel.py 的字面值），跑 test_panel_csp，**期待它變紅**；
跑完用 `git checkout -- panel.py` 還原。沒變紅的那一條會被列成「沒抓到」——
那代表測試少了一條斷言，不是突變不夠壞。

⚠️ 這支會**就地**改 panel.py 再還原（不是改副本）。中途被中斷的話，
panel.py 可能停在被改壞的狀態，用 `git checkout -- panel.py` 救回來；
`git diff panel.py` 會告訴你有沒有殘留。
"""
import subprocess
import sys
import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = os.path.join(ROOT, "panel.py")

# (名字, 原字串, 換成什麼, 預期哪一條會抓到)
MUTATIONS = [
    ("拿掉 _send 的 CSP（HTML 主要路徑）",
     '''        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy",
                             _csp(_is_loopback(self.client_address[0])))
        self.end_headers()''',
     "        self.end_headers()",
     "test_panel_page_carries_the_policy / graph"),

    ("拿掉 _send_file 的 CSP（開發頁那條路）",
     '''        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy",
                             _csp(_is_loopback(self.client_address[0])))
        for k, v in (extra or {}).items():''',
     "        for k, v in (extra or {}).items():",
     "test_dev_page_carries_the_policy"),

    ("connect-src 放寬成 *（XSS 又能把讀到的送出去）",
     '"connect-src \'self\'",',
     '"connect-src *",',
     "test_exfiltration_paths_are_closed_in_both_layers"),

    ("img-src 放寬成 *（追蹤像素回來了）",
     '"img-src \'self\' data:",',
     '"img-src *",',
     "test_exfiltration_paths_are_closed_in_both_layers"),

    ("frame-ancestors 放寬成 *（TERMINAL.md R16 又開著）",
     '"frame-ancestors \'self\'",',
     '"frame-ancestors *",',
     "test_exfiltration_paths_are_closed_in_both_layers"),

    ("遠端層也給終端 origin（不看 local）",
     "    if local and TERM_ENABLED:",
     "    if TERM_ENABLED:",
     "test_remote_layer_has_no_frame_src_at_all"),

    ("CSP 也掛到 JSON 上（證明那兩條『不該有』的斷言有作用）",
     '''            self.send_header("Content-Security-Policy",
                             _csp(_is_loopback(self.client_address[0])))
        self.end_headers()''',
     '''            self.send_header("Content-Security-Policy",
                             _csp(_is_loopback(self.client_address[0])))
        if not ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy", _csp(True))
        self.end_headers()''',
     "test_json_responses_do_not_carry_it"),
]


def run_tests():
    r = subprocess.run([sys.executable, "-m", "unittest", "discover",
                        "-s", "tests", "-p", "test_panel_csp.py"],
                       cwd=ROOT, capture_output=True, text=True)
    return r.returncode == 0


def restore():
    subprocess.run(["git", "checkout", "--", "panel.py"], cwd=ROOT, check=True)


def main():
    original = open(TARGET).read()
    if not run_tests():
        sys.exit("對照組就已經是紅的——先把 test_panel_csp 修綠再跑突變")
    print("對照組：綠 ✅\n")

    missed = []
    for name, old, new, expect in MUTATIONS:
        if original.count(old) != 1:
            missed.append((name, f"錨點不唯一（出現 {original.count(old)} 次），沒測到"))
            print(f"⚠️  {name}：錨點不唯一，跳過")
            continue
        open(TARGET, "w").write(original.replace(old, new, 1))
        caught = not run_tests()
        restore()
        print(f"{'✅ 抓到' if caught else '❌ 沒抓到'}  {name}　→ 期待 {expect}")
        if not caught:
            missed.append((name, "測試沒變紅"))

    print()
    if missed:
        print(f"{len(missed)}/{len(MUTATIONS)} 條沒被抓到：")
        for name, why in missed:
            print(f"  - {name}：{why}")
        sys.exit(1)
    print(f"{len(MUTATIONS)}/{len(MUTATIONS)} 條全部被抓到")


if __name__ == "__main__":
    main()
