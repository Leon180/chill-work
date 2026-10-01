#!/usr/bin/env python3
"""把每一道防線**拆掉**，確認 term_test.py 對應的那一條真的會變紅。

「66/66 通過」只證明防線在時測試是綠的；沒證明防線不在時測試會紅。
一條拆掉防線還是綠的測試，等於沒有測試（契約：沒測過失敗路徑的偵測器等於沒測過）。

做法：把 repo 複製到暫存目錄，對單一檔案做字串替換（全部出現處；一處都替換不到就算 runner 自己壞了），
只跑相關的測試組，然後看**指定的那幾條**是否 FAIL。
"""
import glob
import os
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# **根目錄下所有 .py 與 .html 都複製**，不列白名單：`panel.py` 會 import 哪些模組
# 是會變的（追蹤 v2 一次就多了 8 支），寫死清單的話下次有人加模組，突變測試會在
# 「import panel 失敗」這種與突變無關的地方紅掉。
FILES = ["tests/term_test.py"]
DIRS = ["js", "vendor"]

MUTANTS = [
    ("拆 Origin 檢查", "term.py",
     'if (self.headers.get("Origin") or "").strip() != f"http://{host}":', "if False:",
     "test_auth", ["A2 沒有 Origin", "A2 Origin 是 evil.com"]),
    ("拆 Host 白名單", "term.py",
     "return host if host in _hosts(self.port) else None", 'return host or "x"',
     "test_auth", ["A1 Host 與 Origin 都是 evil.com", "A1 rebinding 的 GET /term"]),
    ("拆 token", "term.py",
     "if not secrets.compare_digest(tok.encode(), TERM_TOKEN.encode()):", "if False:",
     "test_auth", ["A4 沒有 token", "A4 錯的 token"]),
    ("拆「只准板上的 session」", "term.py", "if sid not in allowed:", "if False:",
     "test_auth", ["A7 id 格式對、但不在板子上"]),
    ("拆 /term 的頂層導覽限制", "term.py",
     'if dest not in ("", "document") or site not in ("", "none", "same-origin", "same-site"):',
     # 2026-09-14 起 iframe 走 `_embedder_ok` 那一支（右欄），這一行只剩 fetch 讀頁與跨站導覽；
     # iframe 那一道的突變在 tests/right_term_mutants.py。
     "if False:", "test_auth", ["A6 /term 被 fetch() 讀頁", "A6 /term 被別的網站導覽過來"]),
    # E7（面板 kill -9）**不列進預期**：它的結果有兩個各自獨立的成因——ctty 的 SIGHUP，
    # 以及「master 關掉後對面讀 PTY 得到 EIO」。拆掉 ctty 之後 EIO 那條照樣讓行程結束，
    # 所以 E7 有時紅有時綠（2026-09-12 實測到一次綠）。ctty 這道防線由 B2／C5 確定性地釘住，
    # E7 釘的是「不留孤兒」這個結果本身（兩條保險至少有一條有效）。
    ("拆 TIOCSCTTY（沒有 controlling tty）", "term_pty.py",
     "fcntl.ioctl(0, termios.TIOCSCTTY, 0)", "pass",
     "test_command test_io test_parent_kill", ["B2 子行程是 session leader", "C5 改尺寸"]),
    ("killpg 全部改成只殺 leader", "term_pty.py", "os.killpg(", "os.kill(",
     "test_lifecycle", ["E1 按中斷"]),
    ("拆輸入序號檢查", "term_pty.py", "if seq != self.seq + 1:", "if False:",
     "test_io", ["C3 重送 seq=1", "C3 跳號 seq=3"]),
    # 2026-09-14 第二輪：閒置逾時只對 worker（常駐的 orchestrator 豁免，豁免的突變在 right_term_mutants.py）
    # 2026-09-22：頂列點 orchestrator＝同意叫醒 done 的那支。三個條件缺一不可（K5／W 在 test_wake，由 test_resident 呼叫）
    ("拆「不點就不叫醒」（重連也能叫醒 done 的）", "term.py",
     'if ended and body.get("wake") is True and self._session_wakeable(sid):',
     'if ended and self._session_wakeable(sid):',
     "test_resident", ["K5 不點（自動連線／重連，不帶 wake）"]),
    ("wake 只要 truthy 就算同意", "term.py", 'body.get("wake") is True and', 'body.get("wake") and',
     "test_resident", ["K5 wake 不是 True 本身（'true'）", "K5 wake 不是 True 本身（1）"]),
    ("拆「伺服器判定能不能叫醒」（前端說了算）", "term.py",
     'if ended and body.get("wake") is True and self._session_wakeable(sid):',
     'if ended and body.get("wake") is True:',
     "test_resident", ["K5 點了但伺服器判定不是 done", "K5 判定能不能叫醒時出錯"]),
    ("判定能不能叫醒出錯時當成准", "term.py",
     '            return self.session_wakeable(sid) is True\n        except Exception as exc:                  # noqa: BLE001 判定不了＝不准叫醒（維持 410），但要講出來\n            sys.stderr.write(f"[term] 判定不了 {sid} 能不能叫醒：{type(exc).__name__}\\n")\n            return False',
     '            return self.session_wakeable(sid) is True\n        except Exception as exc:                  # noqa: BLE001\n            return True',
     "test_resident", ["K5 判定能不能叫醒時出錯"]),
    ("term-wake 不看 iframe／orchestrator", "term.py",
     "wake = bool(autoconnect and m.group(3))", "wake = bool(m and m.group(3))",
     "test_resident", ["W3 worker 帶 wake=1", "W4 orchestrator 頂層導覽帶 wake=1"]),
    ("拆閒置逾時", "term_pty.py", "elif not t.resident and now - t.last_input > IDLE_S:", "elif False:",
     "test_lifecycle", ["E3 "]),
    ("拆無人讀串流的寬限", "term_pty.py",
     "elif not t.streaming and now - t.stream_seen > STREAM_GRACE_S:", "elif False:",
     "test_lifecycle", ["E4 開了卻沒有瀏覽器來讀", "E5 串流連線被硬切"]),
    ("拆「Enter 自己一段」（整串一次寫進去）", "term_pty.py",
     "segs, self.in_paste = split_input(data, self.in_paste)", "segs = [data]",
     "test_io", ["C7 打完字馬上按 Enter", "C8 多行文字"]),
    # must_fail 空＝**這一條是機率性的，不計入成績**（但照樣跑、照樣印出實際結果）。
    # 🟢 量過：拿掉 sleep，C7 在 5 次裡紅 2 次；留著 sleep 的對照組 0/5。
    # 也就是說它**確實有用**，只是拿它當必須變紅的項目會讓整組測試時好時壞。
    # 沒有可靠的「對面讀走了沒」訊號可以讓它變確定（TIOCOUTQ 的實測見 term_pty.py）。
    ("拆「兩段之間隔一小段時間」（機率性，2/5）", "term_pty.py", "time.sleep(KEY_GAP_S)", "pass",
     "test_io", []),
    ("paste 區間內也切", "term_pty.py", 'if not in_paste and b in (b"\\r", b"\\n"):',
     'if b in (b"\\r", b"\\n"):', "test_io", ["C9 對照組"]),
    ("拆面板所有 POST 的 Origin 檢查", "panel.py",
     'return origin.strip() in {f"http://{h}" for h in ALLOWED_HOSTS}', "return True",
     "test_panel", ["F1 Origin 是 evil.com", "F1 Origin 是 null"]),
]


def copy_tree(dst):
    for f in FILES + [os.path.basename(x) for x in glob.glob(os.path.join(ROOT, "*.py"))
                      + glob.glob(os.path.join(ROOT, "*.html"))]:
        os.makedirs(os.path.dirname(os.path.join(dst, f)) or dst, exist_ok=True)
        shutil.copy2(os.path.join(ROOT, f), os.path.join(dst, f))
    for d in DIRS:
        shutil.copytree(os.path.join(ROOT, d), os.path.join(dst, d))


def main():
    job = os.environ.get("CLAUDE_JOB_DIR")
    base = tempfile.mkdtemp(prefix="term-mut-", dir=os.path.join(job, "tmp") if job else None)
    failures = untestable = 0
    for i, (name, rel, old, new, groups, must_fail) in enumerate(MUTANTS):
        dst = os.path.join(base, f"m{i}")
        copy_tree(dst)
        path = os.path.join(dst, rel)
        src = open(path, encoding="utf-8").read()
        if src.count(old) < 1:
            print(f"RUNNER-BROKEN {name}: 替換目標在 {rel} 出現 0 次")
            failures += 1
            continue
        open(path, "w", encoding="utf-8").write(src.replace(old, new))
        env = dict(os.environ, TERM_TEST_PORT=str(8830 + i * 3))
        out = subprocess.run([sys.executable, os.path.join(dst, "tests/term_test.py"), *groups.split()],
                             capture_output=True, text=True, env=env, timeout=240).stdout
        reds = [l[5:].strip() for l in out.splitlines() if l.startswith("FAIL ")]
        if not must_fail:                     # 機率性的那種：照跑、印結果，但不計入成績
            untestable += 1
            print(f"PROBABILISTIC {name}：這一次變紅的是 {[r.split('  ')[0] for r in reds]}")
            continue
        red = [m for m in must_fail if any(l.startswith("FAIL " + m) for l in out.splitlines())]
        ok = len(red) == len(must_fail)
        failures += not ok
        print(("KILLED " if ok else "SURVIVED ") + f"{name}：預期變紅 {must_fail} → 實際變紅 {red}")
    n = len(MUTANTS) - untestable
    print(f"\n{n - failures}/{n} 個突變被測試抓到"
          + (f"（另有 {untestable} 個機率性項目不計入，見程式碼註解）" if untestable else "")
          + f"   (work dir: {base})")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
