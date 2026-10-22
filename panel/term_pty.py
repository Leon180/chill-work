"""嵌入式終端的行程層：開 PTY、跑 `claude attach <id>` 或固定的登入 shell、收行程。**不碰 HTTP。**

## 這支檔案只會執行兩樣東西（argv 鎖）

    claude attach <8 碼十六進位>
    <Leon 的登入 shell> -l          （2026-09-15 Leon 核可：右欄「＋ Terminal」）

`ATTACH_ARGV` 與 `SHELL_ARGV_TAIL` 寫死，**不吃請求內容**。attach 的 id 在兩個地方驗：
開行程之前（`TermManager.open`）與 exec 之前（`_exec_attach`，另一個行程）。
第二次不是多餘的——那一段跑在子行程裡，是 exec 前的最後一道，不依賴父行程的記憶體狀態。

shell 那一條：執行檔取**面板行程自己的** `$SHELL`（絕對路徑、可執行，否則 `/bin/zsh`），
起始目錄是帳號資料庫裡的家目錄，環境變數是 `SHELL_ENV_KEYS` 這幾個、全部由這支檔案組出來——
**不繼承面板的環境**（面板的 `PANEL_*`、別的工具放在 env 裡的 token 都不會進去）。
瀏覽器能給的只有 cols／rows（term.py 擋掉其他任何欄位）。exec 前同樣在子行程再組一次。

⚠️ 這不代表「開出來的東西不能跑指令」：attach 裡 `!` 本來就是 bash，shell 分頁更直接就是 shell。
所以這一層擋的是「面板變成**任意** exec」（跑什麼、在哪跑、帶什麼 env 由請求決定），
**擋不住**「拿到這個終端的人等於拿到 shell」——後者只能靠 term.py 的連線認證（TERMINAL.md §2、§2.7）。

## 為什麼要自己設 controlling terminal

`Popen(start_new_session=True)` 只做 setsid，**macOS 不會在開 tty 時自動取得 ctty**
（BSD 行為，Linux 才會）。沒有 ctty 的後果有兩個，兩個都是這個功能的核心：
  1. 改尺寸時 kernel 不會送 SIGWINCH → TUI 不重排
  2. **面板被 kill -9 時，PTY master 關掉，kernel 對 ctty 的 session 送 SIGHUP**——
     沒有 ctty 就沒有這一下，`claude attach` 會變成孤兒。
所以 exec 前多一跳：`python3 term_pty.py --exec-attach <id>` 在子行程裡
`ioctl(0, TIOCSCTTY)` 之後才 exec。不用 `preexec_fn`：官方文件明說它在多執行緒行程裡不安全，
而面板是 ThreadingHTTPServer。
"""
import fcntl
import os
import pwd
import re
import secrets
import signal
import struct
import subprocess
import sys
import termios
import threading
import time

ATTACH_ARGV = ("claude", "attach")
_ID_RE = re.compile(r"^[0-9a-f]{8}$")

BUF_MAX = 512 * 1024      # 重連時補送的輸出。TUI 是全螢幕，會自己重畫，不需要更多
READ_CHUNK = 64 * 1024
KILL_STEP_S = 1.5         # SIGHUP → SIGTERM → SIGKILL 每一步等多久


def split_input(data, in_paste=False):
    """把一次輸入切成「各自 write 一次」的段。回 (段清單, 切完之後還在不在 paste 裡)。

    規則只有兩條：**paste 區間外，`\\r`／`\\n` 自己一段**；paste 區間內原樣不動。

    ⚠️ 已知邊界：貼上的內容若超過前端的分塊上限（4000 字元），`ESC[200~` 這組標記
    有可能剛好被切在兩個請求中間，那時這裡會漏認 paste 的開始。代價是那份貼上的內容
    會被一行一行送出（＝退回沒有這個修正之前的行為），不會造成資料遺失。
    """
    segs, buf, i, n = [], bytearray(), 0, len(data)
    while i < n:
        if not in_paste and data.startswith(PASTE_START, i):
            buf += PASTE_START
            i += len(PASTE_START)
            in_paste = True
            continue
        if in_paste and data.startswith(PASTE_END, i):
            buf += PASTE_END
            i += len(PASTE_END)
            in_paste = False
            continue
        b = data[i:i + 1]
        i += 1
        if not in_paste and b in (b"\r", b"\n"):
            if buf:
                segs.append(bytes(buf))
                buf.clear()
            segs.append(b)                    # Enter 自己一段
            continue
        buf += b
    if buf:
        segs.append(bytes(buf))
    return segs, in_paste


def valid_id(sid):
    """與 panel._valid_id 同一條規則。**用 fullmatch 的 regex，不用 `in`**——
    這一條是 exec 前的最後一道，寫法要一眼看得出沒有漏洞。"""
    return isinstance(sid, str) and bool(_ID_RE.fullmatch(sid))


def _env_int(name, default, lo, hi):
    """逾時可調，**argv 不可調**。數字夾在 [lo, hi]，壞值回預設。"""
    try:
        return max(lo, min(hi, int(os.environ.get(name, default))))
    except ValueError:
        return default


# ── Enter 必須自己一次 write ──────────────────────────────
# 2026-09-11 真機實測（orchestrator）：打完字**馬上**按 Enter，Enter 不送出——
# 游標換行、文字留在輸入框，隔幾秒單獨按 Enter 才正常。
#
# 成因在這一層：前端的輸入佇列會把「還沒送出的按鍵」併成一個 POST（那是為了保證順序），
# 於是 `hi\r` 變成**一次** `os.write`，TUI 的一次 `read()` 就拿到 `hi\r`。
# 🟡 對 TUI 那一側的解釋是推論（我沒有 Claude Code 的原始碼）：一次讀到「多個字元且含 \r」
# 被當成貼上的多行文字，於是 \r 變成字面換行而不是送出——這與實測到的症狀（游標換行、不送出）一致。
# 🟢 我能驗、也已經驗的是這一層：修完之後 `hi\r` 會變成兩次 write、TUI 那側是兩次 read。
#
# 所以：**Enter（\r／\n）自己一段、自己一次 write，並與前一段隔開一小段時間。**
#
# 分段是**確定的**（測得到：C7/C8，拆掉就變紅）。
# 那個時間間隔是**機率性的**：🟢 實測把 sleep 拿掉、其餘不動，C7 在 5 次裡紅 **2 次**
# （有 sleep 的對照組 0/5）——所以它有用，但用它當偵測器會 flaky。兩件事要分開講：
#   - tty 的輸入佇列會累積：對面如果正在忙（重繪），兩次連續的 write 仍可能被一次 read 讀走。
#     實體終端機也有這個性質，差別只在人打字的間隔天生就有幾十毫秒。分段之後我們的行為
#     與終端機模擬器相同（一次按鍵一次 write），這個間隔是把「被前端併成一批」的那幾個鍵
#     還原成接近人手的間距。
#   - **沒有可靠的「對面讀走了沒」訊號可用**：🟢 實測 master 的 `TIOCOUTQ` 回的是
#     **對面寫給我們、我們還沒讀的量**（未讀的 "ab" 時是 0；對面印了 9 bytes 之後變 9），
#     不是我們寫過去還沒被讀走的量。所以做不到「等它讀完再送 Enter」。
#   - 因此 `tests/term_mutants.py` 把這個 sleep 列為**機率性偵測**（不計入成績），
#     不是漏測：拿它當必須變紅的項目會讓整組測試時好時壞。
#
# ⚠️ bracketed paste（`ESC[200~ … ESC[201~`）區間內**不切**：那本來就是一次貼上，
# 切開會把使用者真正貼上的多行內容變成一行一行送出。
KEY_GAP_S = _env_int("PANEL_TERM_KEY_GAP_MS", 20, 0, 200) / 1000.0
PASTE_START = b"\x1b[200~"
PASTE_END = b"\x1b[201~"

# 閒置逾時與最長開啟時間**只對 worker**。右欄常駐的 orchestrator（`Term.resident`）不套這兩條
# （Leon 2026-09-14「持續在最右邊有一個 terminal 可以輸入」）。resident 由 term.py 在 open 時
# 依登記檔決定，**不看請求內容**；代價寫在 TERMINAL.md §2.6 R12／R14。
IDLE_S = _env_int("PANEL_TERM_IDLE_S", 600, 5, 3600)          # 多久沒按鍵就斷（worker）
MAX_LIFE_S = _env_int("PANEL_TERM_MAX_LIFE_S", 3600, 10, 4 * 3600)   # 最長開多久（worker）
STREAM_GRACE_S = _env_int("PANEL_TERM_GRACE_S", 15, 2, 300)   # 沒人在看多久就斷（兩種都套）
# 記憶體吃緊：同時最多幾條。預設 4＝orchestrator 1＋worker 3（右欄分頁數由面板從這個值算出來）。
MAX_TERMS = _env_int("PANEL_TERM_MAX", 4, 1, 4)
# shell 分頁**另外算**：不佔上面那 4 條（orchestrator＋worker），也不會讓 worker 被淘汰。
SHELL_MAX = _env_int("PANEL_SHELL_MAX", 2, 1, 4)

# ── 登入 shell（右欄「＋ Terminal」）──────────────────────
FALLBACK_SHELL = "/bin/zsh"
SHELL_ARGV_TAIL = ("-l",)
# 傳給 shell 子行程的**全部** env。PATH 給系統預設，其餘交給登入 shell 自己讀 /etc/zprofile 等建立。
SHELL_ENV_KEYS = ("HOME", "USER", "LOGNAME", "SHELL", "PATH", "TERM", "COLORTERM", "LANG")
SHELL_BASE_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"
_LANG_RE = re.compile(r"^[A-Za-z]{2,8}(_[A-Za-z0-9]{2,8})?(\.[A-Za-z0-9-]{1,16})?(@[A-Za-z0-9]{1,16})?$")


def login_shell(environ=None):
    """面板行程自己的 `$SHELL`；不是絕對路徑、不存在或不可執行就退回 `/bin/zsh`。**不看請求。**"""
    shell = (os.environ if environ is None else environ).get("SHELL") or ""
    if os.path.isabs(shell) and os.path.isfile(shell) and os.access(shell, os.X_OK):
        return shell
    return FALLBACK_SHELL


def shell_env(environ=None):
    """組出 shell 子行程的 env（只有 SHELL_ENV_KEYS）。HOME／USER 取帳號資料庫，不取面板的 env。
    LANG：zsh 登入時不會自己設，沒有它中文會變問號，所以沿用面板的值（格式不對就 en_US.UTF-8）。"""
    environ = os.environ if environ is None else environ
    account = pwd.getpwuid(os.getuid())
    lang = environ.get("LANG") or ""
    return {"HOME": account.pw_dir, "USER": account.pw_name, "LOGNAME": account.pw_name,
            "SHELL": login_shell(environ), "PATH": SHELL_BASE_PATH,
            "TERM": "xterm-256color", "COLORTERM": "truecolor",
            "LANG": lang if _LANG_RE.fullmatch(lang) else "en_US.UTF-8"}


class Term:
    """一條嵌入連線＝一個 `claude attach` 行程＋一個 PTY。

    `tid` 是這條連線的能力憑證（capability）：只在 open 的回應裡出現一次，
    之後串流／輸入／改尺寸／關閉都要帶。拿不到 tid 就碰不到這個 PTY。
    """

    def __init__(self, sid, proc, master, resident=False, kind="attach"):
        self.sid = sid
        self.kind = kind                 # "attach"＝claude attach；"shell"＝右欄的登入 shell
        self.resident = bool(resident)   # 常駐的 orchestrator 與 shell：不套 IDLE_S／MAX_LIFE_S
        self.tid = secrets.token_urlsafe(24)
        self.proc = proc
        self.master = master
        now = time.monotonic()
        self.created = now
        self.last_input = now
        self.stream_seen = now        # 最近一次「有人在讀串流」的時間
        self.streaming = False
        self.seq = 0                  # 輸入的序號，擋亂序與重送
        self.bytes_in = 0
        self.buf = bytearray()
        self.base = 0                 # buf[0] 在整條輸出裡的絕對位移
        self.cond = threading.Condition()
        self.closed = False
        self.eof = False
        self.reason = ""
        self.wlock = threading.Lock()  # 檢查序號＋寫入要是同一個臨界區，否則 n 與 n+1 仍可能交錯
        self.in_paste = False          # bracketed paste 可能跨兩個請求，狀態要留著
        self.reader = None

    # ── 輸出 ───────────────────────────────────────────────
    def _reader(self):
        """**只讀，不收尾。** fd 由 close() 在 join 這條執行緒之後才關——
        反過來（reader 還在讀時就把 fd 關掉）的話，fd 號碼可能被別的 open 重用，
        reader 會讀到不相干的東西。"""
        while not self.closed:
            try:
                chunk = os.read(self.master, READ_CHUNK)
            except OSError:           # EIO＝slave 那端全關了（行程結束）
                chunk = b""
            with self.cond:
                if not chunk:
                    self.eof = True
                    self.cond.notify_all()
                    return
                self.buf += chunk
                if len(self.buf) > BUF_MAX:
                    drop = len(self.buf) - BUF_MAX
                    del self.buf[:drop]
                    self.base += drop
                self.cond.notify_all()

    def claim_stream(self):
        """同一條終端同時只准一個讀者。回 False＝已經有人在讀。"""
        with self.cond:
            if self.streaming or self.closed:
                return False
            self.streaming = True
            return True

    def release_stream(self):
        with self.cond:
            self.streaming = False
            self.stream_seen = time.monotonic()

    def read_from(self, offset, timeout):
        """回 (新位移, bytes, 是否已關閉)。等不到新資料就在 timeout 後回空的，給心跳用。"""
        with self.cond:
            if offset >= self.base + len(self.buf) and not (self.closed or self.eof):
                self.cond.wait(timeout)
            start = max(offset, self.base)
            data = bytes(self.buf[start - self.base:])
            return self.base + len(self.buf), data, (self.closed or self.eof)

    # ── 輸入 ───────────────────────────────────────────────
    def write(self, seq, data):
        """seq 必須剛好是上一次 +1。瀏覽器的 fetch 可能平行送出、到達順序不保證，
        而按鍵順序錯了就是錯的指令——所以不是「盡量排好」，是「不對就拒絕」。"""
        with self.wlock:
            if self.closed or self.eof:
                return False, "終端已關閉"
            if seq != self.seq + 1:
                return False, f"輸入序號不符（預期 {self.seq + 1}，收到 {seq}）"
            self.seq = seq
            segs, self.in_paste = split_input(data, self.in_paste)
            for k, seg in enumerate(segs):
                if k:
                    time.sleep(KEY_GAP_S)     # 讓對面先把上一段讀走（見 KEY_GAP_S 上方）
                view = memoryview(seg)
                while view:
                    try:
                        n = os.write(self.master, view)
                    except OSError as exc:
                        return False, f"寫入失敗：{exc.strerror}"
                    view = view[n:]
            self.last_input = time.monotonic()
            self.bytes_in += len(data)
        return True, ""

    def resize(self, cols, rows):
        fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    # ── 收尾 ───────────────────────────────────────────────
    def close(self, reason):
        """冪等。順序是刻意的：標記關閉 → 收行程 → 等 reader 結束 → 才關 fd。"""
        with self.cond:
            if self.closed:
                return
            self.closed = True
            self.reason = reason
            self.cond.notify_all()
        # shell 有 job control：背景工作在**自己的**行程群組，killpg 收不到，要先記下整棵樹
        tree = _descendants(self.proc.pid) if self.kind == "shell" else {}
        _terminate(self.proc)
        _sweep(tree)
        if self.reader and self.reader is not threading.current_thread():
            self.reader.join(timeout=3)
        with self.wlock:
            try:
                os.close(self.master)
            except OSError:
                pass
        sys.stderr.write(f"[term] close {self.sid} ({reason}); 輸入 {self.bytes_in} bytes\n")


def _terminate(proc):
    """SIGHUP（像關掉終端機視窗）→ SIGTERM → SIGKILL，對**整個行程群組**送。

    群組而不是單一 pid：`claude attach` 若自己再開子行程，只殺 leader 會留孤兒。
    start_new_session=True 讓子行程是自己群組的 leader，pgid == pid，不會誤殺面板自己。
    """
    for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGKILL):
        if proc.poll() is not None:
            break
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            break
        try:
            proc.wait(timeout=KILL_STEP_S)
        except subprocess.TimeoutExpired:
            continue
    try:
        proc.wait(timeout=KILL_STEP_S)
    except subprocess.TimeoutExpired:
        sys.stderr.write(f"[term] ⚠️ pid {proc.pid} 在 SIGKILL 之後仍未結束\n")
    # leader 走了不代表群組清空：它開的子行程可能還在。最後對群組補一發 SIGKILL，
    # 群組已空時是 ProcessLookupError，那正是我們要的狀態。
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _descendants(root):
    """root 底下所有子孫 → {pid: 啟動時間}。讀不到行程表就回 {}（講出來，不當成沒有子孫）。"""
    import panel_proctree                     # 同一個 repo；只有 shell 收尾用得到
    try:
        r = subprocess.run(panel_proctree.PS_ARGS, capture_output=True, text=True, timeout=10,
                           env={**os.environ, **panel_proctree.PS_ENV})
    except (OSError, subprocess.SubprocessError) as exc:
        sys.stderr.write(f"[term] ⚠️ 讀不到行程表，shell {root} 的子孫只靠 killpg／SIGHUP 收：{type(exc).__name__}\n")
        return {}
    procs, _ = panel_proctree.parse_ps(r.stdout)
    kids, out, stack = panel_proctree.children_of(procs), {}, [root]
    while stack:
        for kid in kids.get(stack.pop(), ()):
            if kid not in out:
                out[kid] = procs[kid]["start"]
                stack.append(kid)
    return out


def _sweep(tree):
    """leader 收掉之後，把事先記下、**仍是同一個行程**（啟動時間相同）的子孫逐一 SIGKILL。
    比對啟動時間是為了不誤殺 PID 被重用後的無關行程。"""
    if not tree:
        return
    import panel_proctree
    try:
        r = subprocess.run(panel_proctree.PS_ARGS, capture_output=True, text=True, timeout=10,
                           env={**os.environ, **panel_proctree.PS_ENV})
        now, _ = panel_proctree.parse_ps(r.stdout)
    except (OSError, subprocess.SubprocessError) as exc:
        sys.stderr.write(f"[term] ⚠️ 收 shell 子孫時讀不到行程表：{type(exc).__name__}\n")
        return
    for pid, start in tree.items():
        if pid in now and now[pid]["start"] == start:
            try:
                os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass


def _spawn(sid, cols, rows):
    env = dict(os.environ, TERM="xterm-256color", COLORTERM="truecolor")
    return _popen_pty(["--exec-attach", sid], cols, rows, env, os.path.expanduser("~"))


def _spawn_shell(cols, rows):
    """登入 shell：argv、起始目錄、env 全部在這裡決定，參數只有尺寸。"""
    env = shell_env()
    return _popen_pty(["--exec-shell"], cols, rows, env, env["HOME"])


def _popen_pty(mode, cols, rows, env, cwd):
    master, slave = os.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
    try:
        proc = subprocess.Popen(
            [sys.executable, os.path.realpath(__file__), *mode],      # R3：子程序跟面板同一版 release
            stdin=slave, stdout=slave, stderr=slave,
            start_new_session=True, close_fds=True, cwd=cwd, env=env)
    except OSError:
        os.close(master)
        raise
    finally:
        os.close(slave)
    return proc, master


class TermManager:
    """所有嵌入連線的帳。**同一個 session 同時只准一條**，全體最多 MAX_TERMS 條。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._by_tid = {}
        self._opens = []              # 最近 60 秒內 open 的時間，擋連點造成的行程風暴

    def live(self):
        with self._lock:
            return [t for t in self._by_tid.values() if not t.closed]

    def open(self, sid, cols=100, rows=30, takeover=False, resident=False):
        """回 (ok, 訊息, Term 或 None, http 狀態碼)。`resident` 只准 term.py 依登記檔傳。"""
        if not valid_id(sid):
            return False, "session id 格式不符（只接受 8 碼十六進位）", None, 400
        with self._lock:
            now = time.monotonic()
            self._opens = [t for t in self._opens if now - t < 60]
            if len(self._opens) >= 10:
                return False, "一分鐘內開太多次了，稍後再試", None, 429
            same = [t for t in self._by_tid.values() if t.sid == sid and not t.closed]
            if same and not takeover:
                return False, "這個 session 已經在另一個分頁開著終端", None, 409
            others = [t for t in self._by_tid.values()
                      if t.sid != sid and not t.closed and t.kind != "shell"]
            if len(others) >= MAX_TERMS:
                return False, f"同時最多 {MAX_TERMS} 條終端（記憶體考量），先關掉一條", None, 429
            self._opens.append(now)
        for t in same:
            t.close("被新的分頁接管")
        proc, master = _spawn(sid, cols, rows)
        term = Term(sid, proc, master, resident)
        term.reader = threading.Thread(target=term._reader, daemon=True, name=f"term-read-{sid}")
        term.reader.start()
        with self._lock:
            self._by_tid = {k: v for k, v in self._by_tid.items() if not v.closed}
            self._by_tid[term.tid] = term
        sys.stderr.write(f"[term] open {sid} pid={proc.pid}\n")
        return True, "", term, 200

    def open_shell(self, cols=100, rows=30):
        """開一個登入 shell。上限 SHELL_MAX **與 attach 分開算**；不套閒置逾時（resident），
        沒有瀏覽器在讀照樣會收（STREAM_GRACE_S）。回 (ok, 訊息, Term 或 None, http 狀態碼)。"""
        with self._lock:
            now = time.monotonic()
            self._opens = [t for t in self._opens if now - t < 60]
            if len(self._opens) >= 10:
                return False, "一分鐘內開太多次了，稍後再試", None, 429
            shells = [t for t in self._by_tid.values() if t.kind == "shell" and not t.closed]
            if len(shells) >= SHELL_MAX:
                return False, f"已開滿 {SHELL_MAX} 個 Terminal", None, 429
            self._opens.append(now)
        proc, master = _spawn_shell(cols, rows)
        term = Term("shell", proc, master, resident=True, kind="shell")
        term.reader = threading.Thread(target=term._reader, daemon=True, name="term-read-shell")
        term.reader.start()
        with self._lock:
            self._by_tid = {k: v for k, v in self._by_tid.items() if not v.closed}
            self._by_tid[term.tid] = term
        sys.stderr.write(f"[term] open shell pid={proc.pid}\n")
        return True, "", term, 200

    def get(self, tid):
        """用 compare_digest 比對。量很小（≤ MAX_TERMS），逐一比是可以接受的。"""
        if not isinstance(tid, str) or not tid:
            return None
        with self._lock:
            terms = list(self._by_tid.values())
        for t in terms:
            if secrets.compare_digest(t.tid, tid):
                return t
        return None

    def reap_once(self):
        now = time.monotonic()
        for t in self.live():
            if t.eof or t.proc.poll() is not None:
                t.close("attach 行程已結束")
            elif not t.resident and now - t.last_input > IDLE_S:
                t.close(f"閒置超過 {IDLE_S} 秒")
            elif not t.resident and now - t.created > MAX_LIFE_S:
                t.close(f"開啟超過 {MAX_LIFE_S} 秒")
            elif not t.streaming and now - t.stream_seen > STREAM_GRACE_S:
                t.close(f"沒有瀏覽器在看超過 {STREAM_GRACE_S} 秒")

    def start_reaper(self, every=1.0):
        def loop():
            while True:
                time.sleep(every)
                try:
                    self.reap_once()
                except Exception as exc:          # noqa: BLE001 背景執行緒，不能靜默死掉
                    sys.stderr.write(f"[term] reaper 例外：{type(exc).__name__}: {exc}\n")
        threading.Thread(target=loop, daemon=True, name="term-reaper").start()

    def close_all(self, reason):
        for t in self.live():
            t.close(reason)


def _exec_attach(sid):
    """子行程端：取得 ctty，然後 exec。**這裡的 id 再驗一次**（見檔案開頭）。"""
    if not valid_id(sid):
        sys.stderr.write("bad id\n")
        os._exit(2)
    try:
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    except OSError as exc:
        sys.stderr.write(f"TIOCSCTTY 失敗：{exc}\n")
        os._exit(3)
    try:
        os.execvp(ATTACH_ARGV[0], [*ATTACH_ARGV, sid])
    except OSError as exc:
        sys.stderr.write(f"exec {ATTACH_ARGV[0]} 失敗：{exc}\n")
        os._exit(127)


def _exec_shell():
    """子行程端：取得 ctty，**在這裡重新組一次 env**（只留 SHELL_ENV_KEYS），exec 登入 shell。
    執行檔再過一次 login_shell()：父行程傳進來的 SHELL 不合格一樣退回 /bin/zsh。"""
    env = {k: os.environ[k] for k in SHELL_ENV_KEYS if k in os.environ}
    shell = login_shell(env)
    env["SHELL"] = shell
    try:
        fcntl.ioctl(0, termios.TIOCSCTTY, 0)
    except OSError as exc:
        sys.stderr.write(f"TIOCSCTTY 失敗：{exc}\n")
        os._exit(3)
    try:
        os.execve(shell, [shell, *SHELL_ARGV_TAIL], env)
    except OSError as exc:
        sys.stderr.write(f"exec {shell} 失敗：{exc}\n")
        os._exit(127)


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--exec-attach":
        _exec_attach(sys.argv[2])
    if len(sys.argv) == 2 and sys.argv[1] == "--exec-shell":
        _exec_shell()
    sys.exit("用法：由 term.py 內部呼叫，不要直接執行")
