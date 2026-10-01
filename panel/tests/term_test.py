#!/usr/bin/env python3
"""嵌入式終端的端到端測試。**完全不碰真的 claude。**

做法：在 PATH 最前面放一支假的 `claude`（stub），正式程式碼照樣 exec `claude attach <id>`，
只是解析到的是 stub。stub 把自己收到的 argv、是否為 session leader、是否有 ctty 寫進記錄檔，
並把收到的按鍵以十六進位回顯——所以「跑了什麼」「按了什麼」都能從外面驗。

**每一組「應該被擋」前面都有一個「應該會過」的對照組。** 沒有對照組的 403 只能證明
「伺服器壞了」，不能證明「防線有效」。

用法：python3 tests/term_test.py         （預設 port 8811/8812，TERM_TEST_PORT 可改）
"""
import base64
import http.client
import json
import os
import re
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASE = int(os.environ.get("TERM_TEST_PORT") or 8811)
PANEL_PORT, TERM_PORT = BASE, BASE + 1
# 背景 job 裡跑就放 job 自己的 tmp（job 刪掉時一起清），否則放系統 tmp
_JOB = os.environ.get("CLAUDE_JOB_DIR")
WORK = tempfile.mkdtemp(prefix="term-test-", dir=os.path.join(_JOB, "tmp") if _JOB else None)
STUB_DIR = os.path.join(WORK, "bin")
LOG_DIR = os.path.join(WORK, "log")
INPUT_DIR = os.path.join(WORK, "input")
os.makedirs(STUB_DIR)
os.makedirs(LOG_DIR)
os.makedirs(INPUT_DIR)

STUB = textwrap.dedent(r'''
    #!/usr/bin/env python3
    import fcntl, json, os, signal, struct, subprocess, sys, termios, tty
    args = sys.argv[1:]
    if args[:1] == ["agents"]:
        print("[]"); sys.exit(0)
    if args[:1] != ["attach"]:
        sys.exit(0)
    sid = args[1]
    kid = None
    # 孫行程只睡 60 秒：突變測試會故意讓它漏收，漏了也有上限
    if sid == "facefeed":                     # 孫行程（kernel 的 ctty SIGHUP 會一起收掉它）
        kid = subprocess.Popen(["sleep", "60"]).pid
    if sid == "cafebabe":                     # 不理 SIGHUP 的孫行程：只有「對整個群組送訊號」收得掉
        kid = subprocess.Popen(["nohup", "sleep", "60"], stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL).pid
    if sid in ("0badc0de", "deadbeef"):
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
    if sid == "deadbeef":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    rec = {"argv": sys.argv[1:], "exe": sys.argv[0], "pid": os.getpid(), "kid": kid,
           "leader": os.getsid(0) == os.getpid(), "isatty": os.isatty(0),
           "ctty_fg": os.tcgetpgrp(0) == os.getpgrp()}
    with open(os.path.join(os.environ["STUB_LOG_DIR"], f"{sid}.{os.getpid()}.json"), "w") as fh:
        json.dump(rec, fh)
    def winch(*_):
        rows, cols, _, _ = struct.unpack("HHHH", fcntl.ioctl(0, termios.TIOCGWINSZ, b"\0" * 8))
        os.write(1, f"\r\nWINCH {cols}x{rows}\r\n".encode())
    signal.signal(signal.SIGWINCH, winch)
    if sid == "abcdef01":                     # application cursor keys（全螢幕 TUI 常開）
        os.write(1, b"\x1b[?1h")
    # 先進 raw 再印橫幅：tty.setraw 預設 TCSAFLUSH，會丟掉「橫幅之後、setraw 之前」送到的鍵。
    # 看到橫幅＝已經 raw，測試等橫幅再打字就不會掉第一個鍵（2026-09-14 右欄 R4 4 次紅 1 次的成因）。
    tty.setraw(0)
    os.write(1, f"STUB ATTACH {sid}\r\n".encode())
    inp = os.environ.get("STUB_INPUT_DIR")    # 右欄瀏覽器測試用：誰的 PTY 收到了哪些鍵（伺服器端的證據）
    while True:
        data = os.read(0, 1024)
        if not data or data == b"\x1a":       # Ctrl+Z＝文件說的 detach，stub 就結束
            break
        if inp:
            with open(os.path.join(inp, f"{sid}.hex"), "a") as fh:
                fh.write(data.hex())
        os.write(1, b"ECHO:" + data.hex().encode() + b"\r\n")
''').lstrip()
with open(os.path.join(STUB_DIR, "claude"), "w") as fh:
    fh.write(STUB)
os.chmod(os.path.join(STUB_DIR, "claude"), 0o755)

# 假的登入 shell（右欄「＋ Terminal」，2026-09-15）。**正式程式碼照樣 exec `$SHELL -l`**，
# 只是這支測試行程的 $SHELL 指到它。它把 argv、cwd、**整份 env**、有沒有 ctty 寫進記錄檔，
# 並開兩個不理 SIGHUP 的孫行程：一個跟它同群組、一個在**自己的群組**（像 zsh job control 的背景工作）
# ——後者 killpg 收不到，只有「事先記下整棵樹再掃」收得掉。shebang 用絕對路徑：shell 的 PATH 是系統預設。
STUB_SHELL = os.path.join(STUB_DIR, "fake-login-shell")
SHELL_STUB = textwrap.dedent(r'''
    import json, os, subprocess, sys, tty
    quiet = dict(stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    same = subprocess.Popen(["nohup", "sleep", "60"], **quiet).pid
    group = subprocess.Popen(["nohup", "sleep", "61"], process_group=0, **quiet).pid
    rec = {"argv": sys.argv, "cwd": os.getcwd(), "env": dict(os.environ), "pid": os.getpid(),
           "kid": same, "kid_group": group, "leader": os.getsid(0) == os.getpid(),
           "ctty_fg": os.tcgetpgrp(0) == os.getpgrp()}
    with open(os.path.join(LOG_DIR, f"shell.{os.getpid()}.json"), "w") as fh:
        json.dump(rec, fh)
    tty.setraw(0)
    os.write(1, b"STUB SHELL\r\n")
    while True:
        data = os.read(0, 1024)
        if not data or data == b"\x04":
            break
        with open(os.path.join(INPUT_DIR, "shell.hex"), "a") as fh:
            fh.write(data.hex())
        os.write(1, b"ECHO:" + data.hex().encode() + b"\r\n")
''')
with open(STUB_SHELL, "w") as fh:
    fh.write(f"#!{sys.executable}\nLOG_DIR = {LOG_DIR!r}\nINPUT_DIR = {INPUT_DIR!r}\n" + SHELL_STUB)
os.chmod(STUB_SHELL, 0o755)
# 面板行程 env 裡的「秘密」：shell 子行程**不准**看到它（S0，突變「env 繼承面板環境」要變紅）
SHELL_SECRET = "panel-secret-" + secrets.token_hex(8)

os.environ.update({
    "PATH": STUB_DIR + os.pathsep + os.environ["PATH"],
    "STUB_LOG_DIR": LOG_DIR,
    "STUB_INPUT_DIR": INPUT_DIR,
    "PANEL_PORT": str(PANEL_PORT), "PANEL_TERMINAL": "1", "PANEL_TERM_PORT": str(TERM_PORT),
    "PANEL_HEADLESS": "1",
    "PANEL_TERM_IDLE_S": "12", "PANEL_TERM_GRACE_S": "3", "PANEL_TERM_MAX": "4",
    # ⚠️ 追蹤與便條一定要指到暫存路徑：追蹤只允許一個寫者，測試面板搶到鎖會讓
    # Leon 8787 上那個面板變唯讀（TRACKING.md）。便條同理，不要寫到他真的那一份。
    "PANEL_TRACKING_DIR": os.path.join(WORK, "tracking"),
    "PANEL_NOTES_PATH": os.path.join(WORK, "notes.json"),
    # ⚠️ orchestrator 登記檔也要指到暫存檔。F3 現在會讀它（2026-09-12 起終端放行
    # 「板上未結案 **或** 登記檔裡」），讀 Leon 真的那一份的話這組測試就跟著他交接
    # orchestrator 一起漂移——2026-09-12 實際踩到：F3 多出一個 `355af22c`。
    "PANEL_ORCH_REGISTRY": os.path.join(WORK, "dispatch-orchestrators"),
    "SHELL": STUB_SHELL, "PANEL_SHELL_MAX": "2",
    "PANEL_TEST_SECRET": SHELL_SECRET, "GITHUB_TOKEN": SHELL_SECRET,
})
with open(os.environ["PANEL_ORCH_REGISTRY"], "w", encoding="utf-8") as fh:
    fh.write("# 測試用的假登記檔\nfeedface  # orchestrator 甲\n"
             "0a1b2c3d\t# orchestrator 乙\nnot-hex-  # 寫壞的一行\n")
sys.path.insert(0, ROOT)
import term      # noqa: E402
import term_pty  # noqa: E402

term.HEARTBEAT_S = 1
BOARD = {"feedbeef", "0badc0de", "deadbeef", "facefeed", "cafebabe", "abcdef01", "abcdef02"}
# 右欄：abcdef02 當 orchestrator（准自動連線），feedbeef 當卡權限的 worker。
# pending 故意帶引號與角括號：它會進 term.html 的 <meta content="…">（屬性 context）。
ORCH_IDS = frozenset({"abcdef02"})
PENDING = {"feedbeef": 'Bash: echo "<x>" && rm -rf build/'}
# 「session 確定已結束」的假來源（真的是 panel._term_session_ended → panel_orch.liveness）。
# 放 "__raise__" 模擬查不到（callable 丟例外）。
ENDED = {}
# 「此刻行程在跑」的假來源（真的是 panel._term_process_live → panel_term_auto）。
# 值：True／False／None（資料不足）；放 "__raise__" 模擬判定時出錯。PERM_CALLS 記下被問了誰。
PERM = {}
PERM_CALLS = []
# 「已結束其實只是這一輪做完（done）」的假來源（真的是 panel._term_session_wakeable → panel_orch.wakeable）。
# 放 "__raise__" 模擬判定時出錯。
WAKEABLE = {}
RESULTS = []


def _session_ended(sid):
    if "__raise__" in ENDED:
        raise RuntimeError("測試：查不到 session 狀態")
    return ENDED.get(sid, "")


def _session_wakeable(sid):
    if "__raise__" in WAKEABLE:
        raise RuntimeError("測試：判定不了")
    return WAKEABLE.get(sid, False)


def _process_live(sid):
    PERM_CALLS.append(sid)
    if "__raise__" in PERM:
        raise RuntimeError("測試：判定不了")
    return PERM.get(sid, False)


def term_server(port, **kw):
    """跟 panel.py main() 一樣的接法：面板 port、orchestrator 集合、pending 摘要、session 是否已結束、
    分頁第一次打開的自動連線（行程在跑）。"""
    return term.make_server(port, lambda: BOARD, panel_port=PANEL_PORT,
                            orchestrator_ids=lambda: ORCH_IDS,
                            pending_tool=lambda sid: PENDING.get(sid, ""),
                            session_ended=_session_ended, process_live=_process_live,
                            session_wakeable=_session_wakeable, **kw)


def check(name, cond, detail=""):
    RESULTS.append((bool(cond), name, detail))
    print(("PASS " if cond else "FAIL ") + name + (f"  [{detail}]" if detail and not cond else ""))


# ── HTTP 小工具 ──────────────────────────────────────────
def req(method, path, body=None, port=TERM_PORT, headers=None, raw_body=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    data = raw_body if raw_body is not None else (json.dumps(body).encode() if body is not None else None)
    h = {"Host": f"127.0.0.1:{port}"}
    h.update(headers or {})
    if data is not None:
        h.setdefault("Content-Type", "application/json")
        h["Content-Length"] = str(len(data))
    conn.request(method, path, body=data, headers=h)
    res = conn.getresponse()
    out = res.read()
    conn.close()
    return res.status, dict(res.getheaders()), out


def good(port=TERM_PORT, token=None):
    return {"Origin": f"http://127.0.0.1:{port}", "Sec-Fetch-Site": "same-origin",
            "X-Term-Token": token or term.TERM_TOKEN}


def post(path, body, headers=None):
    st, hd, out = req("POST", path, body, headers=headers if headers is not None else good())
    try:
        return st, json.loads(out or b"{}")
    except ValueError:
        return st, {"raw": out[:200]}


class Stream:
    """在背景讀 /api/term/stream，把輸出累積起來。"""

    def __init__(self, tid):
        self.text, self.events, self.status = "", [], None
        self.sock = socket.create_connection(("127.0.0.1", TERM_PORT), timeout=30)
        body = json.dumps({"tid": tid}).encode()
        hdr = "".join(f"{k}: {v}\r\n" for k, v in good().items())
        self.sock.sendall((f"POST /api/term/stream HTTP/1.1\r\nHost: 127.0.0.1:{TERM_PORT}\r\n{hdr}"
                           f"Content-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n")
                          .encode() + body)
        self.done = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        buf = b""
        try:
            while True:
                chunk = self.sock.recv(65536)
                if not chunk:
                    break
                buf += chunk
                if self.status is None and b"\r\n\r\n" in buf:
                    head, buf = buf.split(b"\r\n\r\n", 1)
                    self.status = int(head.split()[1])
                while b"\n\n" in buf:
                    block, buf = buf.split(b"\n\n", 1)
                    name, data = "message", ""
                    for line in block.decode().split("\n"):
                        if line.startswith("event: "):
                            name = line[7:]
                        elif line.startswith("data: "):
                            data = line[6:]
                    if name == "out":
                        self.text += base64.b64decode(data).decode("utf-8", "replace")
                    elif name == "exit":
                        self.events.append(("exit", json.loads(data)))
                    elif name == "message" and data:
                        self.events.append((name, data))
        except OSError:
            pass
        self.done.set()

    def wait_for(self, pattern, timeout=8):
        end = time.time() + timeout
        while time.time() < end:
            if re.search(pattern, self.text) or any(re.search(pattern, str(e[1])) for e in self.events):
                return True
            time.sleep(0.05)
        return False

    def kill(self):
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.sock.close()


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # zombie 也算「還在」嗎？不算：已結束、等著被收
    st = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(st) and not st.startswith("Z")


def gone_within(pid, secs):
    end = time.time() + secs
    while time.time() < end:
        if not alive(pid):
            return True
        time.sleep(0.1)
    return False


def stub_rec(sid, tid=None, timeout=5, pid=None):
    """讀 stub 的自述。**用 pid 精確對到這一次 open 的那支**——只看「最新的檔案」會在
    新行程還沒寫檔時拿到上一支（已死的）行程的紀錄，於是「行程已收掉」永遠成立（踩過）。"""
    t = term.MANAGER.get(tid) if tid else None
    pid = t.proc.pid if t else pid
    want = f"{sid}.{pid}.json" if pid else None
    end = time.time() + timeout
    while time.time() < end:
        names = [want] if want else sorted(
            (f for f in os.listdir(LOG_DIR) if f.startswith(sid + ".")),
            key=lambda f: os.path.getmtime(os.path.join(LOG_DIR, f)))[-1:]
        for name in names:
            try:
                with open(os.path.join(LOG_DIR, name)) as fh:
                    return json.load(fh)
            except (OSError, ValueError):
                pass
        time.sleep(0.05)
    # 等不到就把「為什麼等不到」一起帶出去：只回 None 的話，上面的檢查只會說
    # 「B1 失敗」，看不出是行程沒起來、還是起來了但還沒寫檔（踩過一次，查了半天）
    diag = {"_missing": want or f"{sid}.*", "_files": sorted(os.listdir(LOG_DIR))[-4:]}
    if t:
        diag["_exit"] = t.proc.poll()
        with t.cond:
            diag["_pty_tail"] = bytes(t.buf[-300:]).decode("utf-8", "replace")
    return diag


def open_term(sid, **kw):
    st, r = post("/api/term/open", dict({"id": sid, "cols": 100, "rows": 30}, **kw))
    if os.environ.get("TERM_TEST_DEBUG") and st != 200:
        print(f"  [debug] open {sid!r} → {st} {r}")
    return st, r


def close_all():
    term.MANAGER.close_all("測試清場")
    term.MANAGER._opens = []          # 每組測試各自從零算開啟頻率（H 組專門測它）
    time.sleep(0.2)


# ── A. 連線認證 ─────────────────────────────────────────
def test_auth():
    st, r = open_term("feedbeef")
    check("A0 對照組：正確的 Host/Origin/Sec-Fetch/token → 200 並拿到 tid", st == 200 and r.get("tid"), r)
    close_all()

    cases = [
        # 真實的 rebinding：瀏覽器認為自己在 evil.com 同源，所以 Host 與 Origin **一致地**是 evil.com，
        # Sec-Fetch-Site 是 same-origin，token 也拿得到（它就是從 rebinding 的 GET 洩出去的）。
        # 只有 Host 白名單擋得住這一個——Origin==http://Host 那一道在這裡是成立的。
        ("A1 Host 與 Origin 都是 evil.com（DNS rebinding）",
         {"Host": f"evil.com:{TERM_PORT}", "Origin": f"http://evil.com:{TERM_PORT}"}),
        ("A2 沒有 Origin", {"Origin": None}),
        ("A2 Origin 是面板的 origin（不同 port）", {"Origin": f"http://127.0.0.1:{PANEL_PORT}"}),
        ("A2 Origin 是 null（沙箱 iframe / data: URL）", {"Origin": "null"}),
        ("A2 Origin 是 evil.com", {"Origin": "http://evil.com"}),
        ("A2 Origin 與 Host 不一致（localhost vs 127.0.0.1）", {"Origin": f"http://localhost:{TERM_PORT}"}),
        ("A3 Sec-Fetch-Site: cross-site", {"Sec-Fetch-Site": "cross-site"}),
        ("A3 Sec-Fetch-Site: same-site（同機另一個 port 的頁面）", {"Sec-Fetch-Site": "same-site"}),
        ("A4 沒有 token", {"X-Term-Token": None}),
        ("A4 錯的 token", {"X-Term-Token": "x" * 32}),
    ]
    for name, override in cases:
        h = good()
        h.update(override)
        h = {k: v for k, v in h.items() if v is not None}
        st, hd, out = req("POST", "/api/term/open", {"id": "feedbeef"}, headers=h)
        check(name + " → 403，且沒有開出行程", st == 403 and not term.MANAGER.live(), (st, out[:80]))

    st, hd, out = req("OPTIONS", "/api/term/open", headers={"Origin": "http://evil.com",
                                                           "Access-Control-Request-Method": "POST",
                                                           "Access-Control-Request-Headers": "x-term-token"})
    check("A5 CORS preflight 失敗（無 OPTIONS 處理、無 ACAO）",
          st >= 400 and not any(k.lower().startswith("access-control-allow") for k in hd), (st, hd))

    test_frame_gate()
    st, hd, out = req("GET", "/term?id=feedbeef", headers={"Host": f"evil.com:{TERM_PORT}"})
    check("A1 rebinding 的 GET /term → 403 且沒洩出 token", st == 403 and term.TERM_TOKEN.encode() not in out, st)

    st, r = open_term("12345678")
    check("A7 id 格式對、但不在板子上 → 403", st == 403 and not term.MANAGER.live(), (st, r))
    for bad in ["../../x", "FEEDBEEF", "feedbeef0", "feedbee", "feedbee\n", "", "feed;id", 12345678]:
        st, r = open_term(bad)
        check(f"A7 壞 id {bad!r} → 400", st == 400 and not term.MANAGER.live(), (st, r))
    st, hd, out = req("POST", "/api/term/open", headers=good(), raw_body=b"{" + b" " * (70 * 1024) + b"}")
    check("A8 body 超過 64KB → 400（讀之前就擋）", st == 400, st)

    for path in ["/vendor/xterm/../../term.py", "/js/../term.py", "/term.py", "/term_pty.py",
                 "/vendor/xterm/LICENSE-xterm.txt"]:
        st, hd, out = req("GET", path)
        check(f"G 靜態路徑白名單擋 {path}", st == 404, st)
    st, hd, out = req("GET", "/vendor/xterm/xterm.js")
    check("G 對照組：/vendor/xterm/xterm.js 拿得到且 nosniff", st == 200 and len(out) > 100000
          and hd.get("X-Content-Type-Options") == "nosniff", st)


def _meta(page, name):
    m = re.search(rb'<meta name="' + name.encode() + rb'" content="([^"]*)">', page)
    return m.group(1).decode() if m else None


def test_frame_gate():
    """A6：誰能拿到 /term 這一頁（帶 token）、誰能把它框起來。2026-09-14 起面板 origin 可以框
    （右欄常駐終端），其他 origin 照舊不行。每一組擋下的都配一個會過的對照組。"""
    token = term.TERM_TOKEN.encode()
    panel_origin = f"http://127.0.0.1:{PANEL_PORT}"
    nav = {"Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "same-site"}
    frame = dict(nav, **{"Sec-Fetch-Dest": "iframe", "Referer": panel_origin + "/"})

    st, hd, page = req("GET", "/term?id=feedbeef", headers=nav)
    csp = hd.get("Content-Security-Policy", "")
    script_src = csp.split("script-src", 1)[1].split(";", 1)[0] if "script-src" in csp else ""
    ancestors = csp.split("frame-ancestors", 1)[1].split(";", 1)[0].split() if "frame-ancestors" in csp else []
    check("A6 對照組：從面板導覽過來（same-site document）→ 200，含 token 與 CSP",
          st == 200 and token in page and script_src.strip() == "'self'"
          and hd.get("X-Frame-Options") == "DENY" and _meta(page, "term-embed") == "0", (st, csp))
    check("A6 frame-ancestors 恰好是面板的兩個 origin（沒有 *、沒有別的 origin）",
          sorted(ancestors) == sorted([panel_origin, f"http://localhost:{PANEL_PORT}"]), csp)
    check("A6 term.html 沒有任何 inline <script>（CSP 不放 unsafe-inline 的前提）",
          not re.search(rb"<script(?![^>]*\bsrc=)[^>]*>", page), "")

    st, hd, out = req("GET", "/term?id=feedbeef", headers=frame)
    check("A6 對照組：面板 origin 的 iframe → 200、帶 token、標成嵌入",
          st == 200 and token in out and _meta(out, "term-embed") == "1", st)
    st, hd, out = req("GET", "/term?id=feedbeef",
                      headers=dict(frame, Host=f"localhost:{TERM_PORT}", Referer=f"http://localhost:{PANEL_PORT}/"))
    check("A6 對照組：從 localhost 開的面板 iframe → 200", st == 200 and token in out, st)

    for name, h in [
            ("A6 /term 被同機別的 port 的頁面（same-site）iframe 嵌入",
             dict(frame, Referer=f"http://127.0.0.1:{PANEL_PORT + 2}/")),
            ("A6 /term 被 evil.com 的 iframe 嵌入",
             dict(frame, **{"Sec-Fetch-Site": "cross-site", "Referer": "http://evil.com/"})),
            ("A6 /term 被沒帶 Referer 的 iframe 嵌入", {k: v for k, v in frame.items() if k != "Referer"}),
            ("A6 /term 被 Referer 是面板、但 Sec-Fetch-Site 是 cross-site 的 iframe 嵌入",
             dict(frame, **{"Sec-Fetch-Site": "cross-site"})),
            ("A6 /term 被 port 前綴相同的 origin 嵌入（:PORT0）",
             dict(frame, Referer=f"http://127.0.0.1:{PANEL_PORT}0/")),
            ("A6 /term 被 userinfo 夾帶面板 origin 的 Referer 嵌入",
             dict(frame, Referer=f"http://127.0.0.1:{PANEL_PORT}@evil.com/")),
            ("A6 /term 被 fetch() 讀頁", dict(nav, **{"Sec-Fetch-Dest": "empty", "Sec-Fetch-Mode": "cors"})),
            ("A6 /term 被別的網站導覽過來", dict(nav, **{"Sec-Fetch-Site": "cross-site"}))]:
        st, hd, out = req("GET", "/term?id=feedbeef", headers=h)
        check(f"{name} → 403 且沒洩出 token", st == 403 and token not in out, st)

    # A6b 自動連線由伺服器決定：只有「面板 iframe ＋ 登記檔裡的 orchestrator ＋ 有請求」三者都成立
    for name, query, h, want in [
            ("A6b 對照組：面板 iframe ＋ orchestrator ＋ autoconnect=1 → 自動連線", "id=abcdef02&autoconnect=1", frame, "1"),
            ("A6b worker 帶 autoconnect=1（面板 iframe）→ 不自動連線", "id=feedbeef&autoconnect=1", frame, "0"),
            ("A6b orchestrator 但頂層導覽帶 autoconnect=1 → 不自動連線", "id=abcdef02&autoconnect=1", nav, "0"),
            ("A6b orchestrator 在 iframe 但沒請求 autoconnect → 不自動連線", "id=abcdef02", frame, "0")]:
        st, hd, out = req("GET", "/term?" + query, headers=h)
        check(name, st == 200 and _meta(out, "term-autoconnect") == want, (st, _meta(out, "term-autoconnect")))
    st, hd, out = req("GET", "/term?id=abcdef02", headers=frame)
    st2, hd2, out2 = req("GET", "/term?id=feedbeef", headers=frame)
    check("A6b 角色由伺服器標：orchestrator 標 orchestrator、worker 空白",
          _meta(out, "term-role") == "orchestrator" and _meta(out2, "term-role") == "", "")
    check("A6b pending_tool 由伺服器寫進 meta，引號與角括號跳脫（屬性 context）",
          _meta(out2, "term-pending") == 'Bash: echo &quot;&lt;x&gt;&quot; &amp;&amp; rm -rf build/'
          and b'"<x>"' not in out2 and _meta(out, "term-pending") == "", _meta(out2, "term-pending"))

    # A6c 預設是關的：沒給面板 port 的終端伺服器，誰都框不了
    alt = PANEL_PORT + 2
    srv = term.make_server(alt, lambda: BOARD)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        st, hd, out = req("GET", "/term?id=feedbeef", port=alt, headers=nav)
        check("A6c 對照組：沒給面板 port 的終端，頂層導覽照樣 200、frame-ancestors 'none'",
              st == 200 and "frame-ancestors 'none'" in hd.get("Content-Security-Policy", ""), st)
        st, hd, out = req("GET", "/term?id=feedbeef", port=alt, headers=frame)
        check("A6c 沒給面板 port 的終端 → 連面板的 iframe 也 403", st == 403 and token not in out, st)
    finally:
        srv.shutdown()
        srv.server_close()


# ── B. 跑的是什麼 ────────────────────────────────────────
def test_command():
    st, r = open_term("feedbeef")
    rec = stub_rec("feedbeef", r.get("tid"))
    check("B1 argv 剛好是 ['attach', '<id>']，exec 的是 PATH 上的 claude，沒有 shell",
          rec and rec.get("argv") == ["attach", "feedbeef"] and rec.get("exe", "").endswith("/claude"), rec)
    check("B2 子行程是 session leader、stdin 是 tty、而且是那個 tty 的前景（有 ctty）",
          rec and rec.get("leader") and rec.get("isatty") and rec.get("ctty_fg"), rec)
    close_all()


# ── C. 串流與輸入 ────────────────────────────────────────
def test_io():
    st, r = open_term("feedbeef")
    tid = r["tid"]
    s = Stream(tid)
    check("C1 串流收得到 attach 的輸出", s.wait_for(r"STUB ATTACH feedbeef"), s.text[-200:])
    st, r1 = post("/api/term/input", {"tid": tid, "seq": 1, "data": "hi"})
    check("C2 輸入 seq=1 → 寫進 PTY（stub 回顯 6869）", st == 200 and s.wait_for(r"ECHO:6869"), (st, r1))
    st, r2 = post("/api/term/input", {"tid": tid, "seq": 1, "data": "hi"})
    check("C3 重送 seq=1 → 409（擋重送）", st == 409, (st, r2))
    st, r3 = post("/api/term/input", {"tid": tid, "seq": 3, "data": "x"})
    check("C3 跳號 seq=3 → 409（擋亂序）", st == 409, (st, r3))
    st, r4 = post("/api/term/input", {"tid": tid, "seq": 2, "data": "核"})
    check("C3 對照組：seq=2 → 200，UTF-8 原樣寫入", st == 200 and s.wait_for("ECHO:" + "核".encode().hex()), r4)
    st, _ = post("/api/term/input", {"tid": "nope", "seq": 3, "data": "x"})
    check("C4 錯的 tid → 404", st == 404, st)
    st, _ = post("/api/term/input", {"tid": tid, "seq": 3, "data": "x" * 20000})
    check("C4 單次輸入超過 16KB → 413", st == 413, st)
    st, _ = post("/api/term/resize", {"tid": tid, "cols": 120, "rows": 40})
    check("C5 改尺寸 → stub 收到 SIGWINCH、讀到 120x40", st == 200 and s.wait_for(r"WINCH 120x40"), s.text[-120:])
    st, hd, out = req("POST", "/api/term/stream", {"tid": tid}, headers=good())
    check("C6 同一條終端第二個串流讀者 → 409", st == 409, st)

    # C7–C9：Enter 必須自己一次 write。stub 把**每一次 read** 回顯成一行 ECHO:<hex>，
    # 所以「對面讀到幾次、每次讀到什麼」是直接看得見的。
    st, _ = post("/api/term/input", {"tid": tid, "seq": 3, "data": "ab\r"})
    ok = st == 200 and s.wait_for(r"ECHO:6162") and s.wait_for(r"ECHO:0d")
    check("C7 打完字馬上按 Enter → 對面是兩次 read（ab 與 \\r 分開），不是一次 ab\\r",
          ok and "ECHO:61620d" not in s.text, (st, s.text[-160:]))
    st, _ = post("/api/term/input", {"tid": tid, "seq": 4, "data": "c\nd\n"})
    check("C8 多行文字 → 每個換行自己一段（4 次 read）",
          st == 200 and s.wait_for(r"ECHO:63") and s.wait_for(r"ECHO:0a") and s.wait_for(r"ECHO:64")
          and "ECHO:630a" not in s.text, s.text[-160:])
    paste = "\x1b[200~x\ry\x1b[201~"
    st, _ = post("/api/term/input", {"tid": tid, "seq": 5, "data": paste})
    check("C9 對照組：bracketed paste 區間內**不切**（使用者真的貼上的多行仍是一次貼上）",
          st == 200 and s.wait_for("ECHO:" + paste.encode().hex()), s.text[-200:])
    s.kill()
    close_all()


# ── D. 一個 session 一條 ─────────────────────────────────
def test_single():
    st, r = open_term("feedbeef")
    first = stub_rec("feedbeef", r.get("tid"))
    st2, r2 = open_term("feedbeef")
    check("D1 同一個 session 再開一條 → 409", st2 == 409 and len(term.MANAGER.live()) == 1, (st2, r2))
    st3, r3 = open_term("feedbeef", takeover=True)
    old_tid_dead = post("/api/term/input", {"tid": r["tid"], "seq": 1, "data": "x"})[0] == 404
    check("D2 接管 → 200，舊行程收掉、舊 tid 失效",
          st3 == 200 and gone_within(first["pid"], 6) and old_tid_dead, (st3, r3))
    st4, _ = open_term("abcdef01")
    more = [open_term(s)[0] for s in ("abcdef02", "facefeed")]
    st5, r5 = open_term("cafebabe")
    check("D3 同時最多 4 條（PANEL_TERM_MAX=4：orchestrator 1＋worker 3）→ 第五條 429",
          st4 == 200 and more == [200, 200] and st5 == 429, (st4, more, st5, r5))
    close_all()
    codes = []
    for _ in range(11):                       # 開了馬上關，只看頻率限制
        st, r = open_term("feedbeef")
        codes.append(st)
        if st == 200:
            post("/api/term/close", {"tid": r["tid"]})
            time.sleep(0.3)
    check("H 一分鐘內第 11 次 open → 429（擋連點造成的行程風暴）；前 10 次 200",
          codes[:10] == [200] * 10 and codes[10] == 429, codes)
    close_all()


# ── E. 生命週期：不留孤兒 ─────────────────────────────────
def test_lifecycle():
    st, r = open_term("cafebabe")
    rec = stub_rec("cafebabe", r.get("tid"))
    st, _ = post("/api/term/close", {"tid": r["tid"]})
    check("E1 按中斷 → attach 行程與它開的（不理 SIGHUP 的）孫行程都不在了",
          st == 200 and gone_within(rec["pid"], 6) and gone_within(rec["kid"], 6), rec)

    for sid, want in (("0badc0de", "SIGTERM"), ("deadbeef", "SIGKILL")):
        st, r = open_term(sid)
        rec = stub_rec(sid, r.get("tid"))
        t0 = time.time()
        post("/api/term/close", {"tid": r["tid"]})
        ok = gone_within(rec["pid"], 8)
        check(f"E2 忽略 SIGHUP{'/TERM' if sid == 'deadbeef' else ''} 的行程 → 靠 {want} 收掉"
              f"（{time.time() - t0:.1f}s）", ok, rec)

    st, r = open_term("feedbeef")
    rec = stub_rec("feedbeef", r.get("tid"))
    s = Stream(r["tid"])
    got = s.wait_for(r"閒置", timeout=term_pty.IDLE_S + 6)
    check(f"E3 {term_pty.IDLE_S}s 沒按鍵 → 串流收到 exit（閒置），行程收掉",
          got and gone_within(rec["pid"], 6), s.events)
    s.kill()

    st, r = open_term("feedbeef")
    rec = stub_rec("feedbeef", r.get("tid"))
    t = term.MANAGER.get(r["tid"])
    gone = gone_within(rec["pid"], term_pty.STREAM_GRACE_S + 6)
    check(f"E4 開了卻沒有瀏覽器來讀 → {term_pty.STREAM_GRACE_S}s 寬限後收掉（理由要對，不是被閒置順手收掉）",
          gone and "沒有瀏覽器在看" in t.reason, (t.reason, rec))
    close_all()                               # E4 沒收掉時不要連坐 E5（突變測試抓到的）

    st, r = open_term("feedbeef")
    rec = stub_rec("feedbeef", r.get("tid"))
    t = term.MANAGER.get(r["tid"])
    s = Stream(r["tid"])
    s.wait_for(r"STUB ATTACH")
    s.kill()                                  # 模擬分頁當掉：不送 close
    gone = gone_within(rec["pid"], term.HEARTBEAT_S + term_pty.STREAM_GRACE_S + 6)
    check("E5 串流連線被硬切 → 心跳發現、寬限後收掉（理由要對）",
          gone and "沒有瀏覽器在看" in t.reason, (t.reason, rec))

    st, r = open_term("feedbeef")
    s = Stream(r["tid"])
    s.wait_for(r"STUB ATTACH")
    post("/api/term/input", {"tid": r["tid"], "seq": 1, "data": "\x1a"})
    got = s.wait_for(r"attach 行程已結束", timeout=6)
    time.sleep(1.5)
    st2, _ = open_term("feedbeef")
    check("E6 attach 自己結束（Ctrl+Z）→ 串流收到 exit、帳上清掉、可以再開", got and st2 == 200, (s.events, st2))
    s.kill()
    close_all()


# ── K. 右欄常駐的 orchestrator（2026-09-14 第二輪）──────────────
RESIDENT_FLAGS = {"orchestrator": True, "resident": True, "role": "orchestrator", "autoconnect": 1, "kind": "orch"}


def _spawned(sid):
    return len([n for n in os.listdir(LOG_DIR) if n.startswith(sid + ".")])


def test_resident():
    """K：orchestrator 不套閒置逾時／最長開啟時間；session 確定已結束回 410。
    **是不是常駐由伺服器依登記檔（ORCH_IDS）決定**，worker 在請求裡帶一堆「我是 orchestrator」也沒用。"""
    close_all()
    st_o, ro = open_term("abcdef02")
    st_w, rw = open_term("feedbeef", **RESIDENT_FLAGS)
    check("K0 對照組：兩條都開得起來；resident 只有登記檔裡的 orchestrator 是 true（worker 帶了旗標仍是 false）",
          st_o == 200 and st_w == 200 and ro.get("resident") is True and rw.get("resident") is False, (ro, rw))
    if st_o != 200 or st_w != 200:
        close_all()
        return
    so, sw = Stream(ro["tid"]), Stream(rw["tid"])
    t_o, t_w = term.MANAGER.get(ro["tid"]), term.MANAGER.get(rw["tid"])
    got = sw.wait_for(r"閒置", timeout=term_pty.IDLE_S + 6)
    check(f"K1 超過 IDLE_S（{term_pty.IDLE_S}s）沒按鍵：worker 照舊斷（帶了「我是 orchestrator」旗標也一樣）",
          got and t_w.closed and "閒置" in t_w.reason, (sw.events, t_w.reason))
    check("K1 同一段時間：orchestrator 沒斷（不套閒置逾時）",
          not t_o.closed and not so.events, (t_o.reason, so.events))
    so.kill()
    sw.kill()
    close_all()

    saved = (term_pty.IDLE_S, term_pty.MAX_LIFE_S)
    term_pty.IDLE_S, term_pty.MAX_LIFE_S = 600, 4
    so = sw = None
    try:
        st_o, ro = open_term("abcdef02")
        st_w, rw = open_term("feedbeef", **RESIDENT_FLAGS)
        so, sw = Stream(ro["tid"]), Stream(rw["tid"])
        t_o, t_w = term.MANAGER.get(ro["tid"]), term.MANAGER.get(rw["tid"])
        got = sw.wait_for(r"開啟超過", timeout=10)
        check("K2 超過 MAX_LIFE_S：worker 照舊斷", got and t_w.closed, (sw.events, t_w.reason))
        check("K2 orchestrator 沒斷（不套最長開啟時間）", not t_o.closed and not so.events, (t_o.reason, so.events))
    finally:
        term_pty.IDLE_S, term_pty.MAX_LIFE_S = saved
        for s in (so, sw):
            if s:
                s.kill()
        close_all()

    before = _spawned("abcdef02")
    ENDED["abcdef02"] = "~/.claude/jobs/abcdef02 不存在（測試）"
    ENDED["feedbeef"] = "worker 不該被問"
    try:
        st, r = open_term("abcdef02")
        check("K3 orchestrator 的 session 確定已結束 → 410、ended=true、理由照原話、沒開出行程",
              st == 410 and r.get("ended") is True and "不存在（測試）" in r.get("message", "")
              and _spawned("abcdef02") == before and not term.MANAGER.live(), (st, r))
        st, r = open_term("feedbeef")
        check("K3 worker 不問 session_ended（它的放行看板子）→ 200", st == 200, (st, r))
    finally:
        ENDED.clear()
        close_all()
    st, r = open_term("abcdef02")
    check("K3 對照組：同一支沒被判結束 → 200", st == 200 and r.get("resident") is True, (st, r))
    close_all()
    ENDED["__raise__"] = True
    try:
        st, r = open_term("abcdef02")
        check("K4 查「是否已結束」時出錯＝不知道，照開（200，不是 410）", st == 200, (st, r))
    finally:
        ENDED.clear()
        close_all()
    test_wake()


def test_wake():
    """K5（2026-09-22）：人在面板頂列點了 orchestrator＝同意叫醒一支**這一輪做完（done）**的。
    只有「body 的 wake 是 True 本身 ＋ 伺服器判定 wakeable」才放過 410；不點（自動重連）不會。"""
    ENDED["abcdef02"] = "agents 記 done（測試）"
    try:
        WAKEABLE["abcdef02"] = True
        before = _spawned("abcdef02")
        st, r = open_term("abcdef02")
        check("K5 不點（自動連線／重連，不帶 wake）：done 照舊 410、沒開出行程",
              st == 410 and r.get("ended") is True and _spawned("abcdef02") == before, (st, r))
        for bad in ("true", 1, "1", [True], {"x": 1}):
            st, r = open_term("abcdef02", wake=bad)
            check(f"K5 wake 不是 True 本身（{bad!r}）→ 仍 410", st == 410, (st, r))
        st, r = open_term("abcdef02", wake=True)
        check("K5 點了（wake=true）＋伺服器判定只是做完一輪 → 200、常駐、開出行程",
              st == 200 and r.get("resident") is True
              and any(t.sid == "abcdef02" for t in term.MANAGER.live()), (st, r))
        close_all()
        WAKEABLE["abcdef02"] = False
        st, r = open_term("abcdef02", wake=True)
        check("K5 點了但伺服器判定不是 done（stopped／jobs 不在）→ 410，前端說了不算", st == 410, (st, r))
        WAKEABLE.clear()
        WAKEABLE["__raise__"] = True
        st, r = open_term("abcdef02", wake=True)
        check("K5 判定能不能叫醒時出錯 → 410（不准的那一邊）", st == 410, (st, r))
        WAKEABLE.clear()
        WAKEABLE["12345678"] = True
        st, r = open_term("12345678", wake=True)
        check("K5 不在放行清單的 id 帶 wake（且假來源說可叫醒）→ 403，放行清單不因 wake 放寬",
              st == 403 and not term.MANAGER.live(), (st, r))
        ENDED["feedbeef"] = "worker 不該被問"
        st, r = open_term("feedbeef", wake=True)
        check("K5 worker 帶 wake：照常開（不是常駐、不問 session_ended）", st == 200 and r.get("resident") is False, (st, r))
    finally:
        ENDED.clear()
        WAKEABLE.clear()
        close_all()
    # W：頁面上的 term-wake 由伺服器寫，只有「面板 iframe ＋ orchestrator ＋ autoconnect ＋ wake=1」
    for name, query, h, want in [
            ("W1 對照組：iframe ＋ orchestrator ＋ autoconnect=1&wake=1 → term-wake=1",
             "id=abcdef02&autoconnect=1&wake=1", FRAME_HEADERS, "1"),
            ("W2 orchestrator 沒帶 wake=1 → 0", "id=abcdef02&autoconnect=1", FRAME_HEADERS, "0"),
            ("W3 worker 帶 wake=1 → 0", "id=feedbeef&autoconnect=1&wake=1", FRAME_HEADERS, "0"),
            ("W4 orchestrator 頂層導覽帶 wake=1（不是面板 iframe）→ 0",
             "id=abcdef02&autoconnect=1&wake=1", NAV_HEADERS, "0")]:
        st, hd, page = req("GET", "/term?" + query, headers=h)
        check(name, st == 200 and _meta(page, "term-wake") == want, (st, _meta(page, "term-wake")))
    st, hd, page = req("GET", "/term?id=abcdef02&wake=1", headers=FRAME_HEADERS)
    check("W5 wake=1 卻沒 autoconnect=1（不是右欄常駐那條）→ term-wake=0",
          st == 200 and _meta(page, "term-wake") == "0" and _meta(page, "term-autoconnect") == "0",
          (_meta(page, "term-wake"),))


# ── S. 右欄「＋ Terminal」：固定的登入 shell（2026-09-15）──────────────
FRAME_HEADERS = {"Sec-Fetch-Dest": "iframe", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "same-site",
                 "Referer": f"http://127.0.0.1:{PANEL_PORT}/"}
NAV_HEADERS = {"Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Site": "same-site"}


def _live_shells():
    return [t for t in term.MANAGER.live() if t.kind == "shell"]


def test_shell():
    """S：瀏覽器改不了 argv／cwd／env；env 不帶面板 secret；上限獨立；不套閒置；關掉連子孫一起收；遠端層開不了。"""
    import pwd
    close_all()
    account = pwd.getpwuid(os.getuid())
    st, r = post("/api/term/shell", {"cols": 90, "rows": 20})
    rec = stub_rec("shell", r.get("tid")) or {}
    check("S0 對照組：開 shell（只給 cols／rows）→ 200、kind=shell、不套閒置逾時",
          st == 200 and r.get("tid") and r.get("kind") == "shell" and r.get("resident") is True, (st, r))
    env = rec.get("env") or {}
    check("S0 argv 恰為 [$SHELL, '-l']（面板行程自己的 $SHELL）", rec.get("argv") == [STUB_SHELL, "-l"], rec)
    check("S0 起始目錄＝帳號的家目錄",
          os.path.realpath(rec.get("cwd") or "?") == os.path.realpath(account.pw_dir), rec.get("cwd"))
    # 假 shell 是 Python：直譯器啟動時會自己往 os.environ 加 key（macOS 實測：__CF_USER_TEXT_ENCODING）。
    # 對照組：用**同一份白名單 env** 直接跑同一個直譯器，量出它自己加的那幾個，只扣掉那幾個——
    # 而且那幾個必須是已知的 CoreFoundation／locale key，免得「扣掉」變成放水。
    base = term_pty.shell_env()
    probe = subprocess.run([sys.executable, "-c", "import os, json; print(json.dumps(sorted(os.environ)))"],
                           env=base, capture_output=True, text=True).stdout
    added = set(json.loads(probe or "[]")) - set(base)
    check("S0 對照組：直譯器自己加的 env key 只有 CoreFoundation／locale 那幾個",
          added <= {"__CF_USER_TEXT_ENCODING", "LC_CTYPE"}, sorted(added))
    check("S0 子行程 env 的 key 恰為白名單 " + ",".join(term_pty.SHELL_ENV_KEYS) + "（扣掉直譯器自己加的）",
          sorted(set(env) - added) == sorted(term_pty.SHELL_ENV_KEYS), sorted(env))
    blob = json.dumps(env)
    check("S0 env 不含面板 secret：沒有 PANEL_*、沒有 GITHUB_TOKEN、測試放的秘密與 TERM_TOKEN 都不在任何值裡",
          env and not any(k.startswith("PANEL_") for k in env) and "GITHUB_TOKEN" not in env
          and SHELL_SECRET not in blob and term.TERM_TOKEN not in blob, sorted(env))
    check("S0 HOME／USER 取帳號資料庫、SHELL 是 $SHELL、PATH 是系統預設",
          env.get("HOME") == account.pw_dir and env.get("USER") == account.pw_name
          and env.get("SHELL") == STUB_SHELL and env.get("PATH") == term_pty.SHELL_BASE_PATH, env)
    check("S0 shell 是 session leader 且有 ctty（job control、SIGHUP 保險都靠它）",
          rec.get("leader") and rec.get("ctty_fg"), rec)

    for extra in ({"cmd": "echo pwned"}, {"argv": ["/bin/sh", "-c", "id"]}, {"cwd": "/tmp"},
                  {"env": {"PANEL_X": "1"}}, {"shell": "/bin/sh"}, {"id": "feedbeef"},
                  {"cols": 90, "rows": 20, "cwd": "/tmp"}):
        st, r = post("/api/term/shell", extra)
        check(f"S1 瀏覽器帶 {sorted(extra)} → 400，沒有多開 shell", st == 400 and len(_live_shells()) == 1, (st, r))

    st, hd, page = req("GET", "/term?shell=1", headers=FRAME_HEADERS)
    check("S2 對照組：面板 iframe 要 /term?shell=1（沒請求自動連線）→ 200、kind=shell、兩種自動連線都是 0、沒有 session id",
          st == 200 and _meta(page, "term-kind") == "shell" and _meta(page, "term-autoconnect") == "0"
          and _meta(page, "term-autoconnect-once") == "0" and _meta(page, "term-sid") == "", st)
    for q in ("shell=1&cmd=id", "shell=2", "shell=1&autoconnect=1&cmd=id"):
        st, hd, page = req("GET", "/term?" + q, headers=FRAME_HEADERS)
        check(f"S2 /term?{q} 不是 shell 頁、不自動連線（網址上沒有可變的東西）",
              st == 200 and _meta(page, "term-kind") == "" and _meta(page, "term-autoconnect") == "0"
              and _meta(page, "term-autoconnect-once") == "0", (_meta(page, "term-kind"),))

    st2, r2 = post("/api/term/shell", {})
    st3, r3 = post("/api/term/shell", {})
    check("S3 shell 上限 2（PANEL_SHELL_MAX）：第二個 200、第三個 429「已開滿 2 個 Terminal」",
          st2 == 200 and st3 == 429 and "已開滿 2 個 Terminal" in r3.get("message", ""), (st2, st3, r3))
    codes = [open_term(s)[0] for s in ("feedbeef", "abcdef01", "facefeed", "abcdef02")]
    st5, _ = open_term("cafebabe")
    check("S3 shell 開滿時 attach 仍開得到 4 條（額度分開），第 5 條照舊 429",
          codes == [200] * 4 and st5 == 429, (codes, st5))
    check("S3 開 shell 沒有關掉任何 attach、attach 也沒擠掉 shell",
          len(_live_shells()) == 2 and len([t for t in term.MANAGER.live() if t.kind == "attach"]) == 4,
          [(t.kind, t.sid) for t in term.MANAGER.live()])
    close_all()

    saved = (term_pty.IDLE_S, term_pty.MAX_LIFE_S)
    term_pty.IDLE_S, term_pty.MAX_LIFE_S = 3, 5
    ss = sw = None
    try:
        st, rs = post("/api/term/shell", {})
        st, rw = open_term("feedbeef")
        ss, sw = Stream(rs["tid"]), Stream(rw["tid"])
        t_s, t_w = term.MANAGER.get(rs["tid"]), term.MANAGER.get(rw["tid"])
        got = sw.wait_for(r"閒置|開啟超過", timeout=12)
        check("S4 對照組：同一段時間 worker 被閒置／最長時間斷掉", got and t_w.closed, (sw.events, t_w.reason))
        check("S4 shell 不套閒置逾時與最長開啟時間（沒斷）", not t_s.closed and not ss.events, (t_s.reason, ss.events))
    finally:
        term_pty.IDLE_S, term_pty.MAX_LIFE_S = saved
        for s in (ss, sw):
            if s:
                s.kill()
        close_all()

    st, r = post("/api/term/shell", {})
    rec = stub_rec("shell", r.get("tid")) or {}
    pids = [rec.get("pid"), rec.get("kid"), rec.get("kid_group")]
    up = all(p and alive(p) for p in pids)
    post("/api/term/close", {"tid": r.get("tid")})
    check("S5 關分頁（close）→ shell、同群組的 nohup 孫行程、**另一個群組**的 nohup 孫行程全部結束",
          up and all(gone_within(p, 8) for p in pids), (up, pids))

    st, r = post("/api/term/shell", {})
    rec = stub_rec("shell", r.get("tid")) or {}
    t = term.MANAGER.get(r.get("tid"))
    gone = gone_within(rec.get("pid") or 0, term_pty.STREAM_GRACE_S + 6) and gone_within(rec.get("kid_group") or 0, 6)
    check(f"S5 開了卻沒有瀏覽器在讀（分頁當掉）→ {term_pty.STREAM_GRACE_S}s 寬限後連子孫一起收",
          gone and t and "沒有瀏覽器在看" in t.reason, (t and t.reason, rec.get("pid")))
    close_all()

    orig = term._is_loopback
    term._is_loopback = lambda addr: False
    try:
        n0 = len(os.listdir(LOG_DIR))
        st, hd, out = req("POST", "/api/term/shell", {}, headers=good())
        st2, hd2, page = req("GET", "/term?shell=1", headers=FRAME_HEADERS)
        time.sleep(0.5)
        check("S6 遠端來源：POST /api/term/shell 403、/term?shell=1 403 且不洩 token、沒開出任何行程",
              st == 403 and st2 == 403 and term.TERM_TOKEN.encode() not in page
              and not _live_shells() and len(os.listdir(LOG_DIR)) == n0, (st, st2))
    finally:
        term._is_loopback = orig
    st, r = post("/api/term/shell", {})
    check("S6 對照組：本機來源照樣開得了", st == 200, (st, r))
    close_all()


# ── P. 分頁第一次打開的一次性自動連線（2026-09-15 Leon 追加 C'）──────────────
def test_autoperm():
    """P：worker 只有「面板 iframe ＋ 網址請求 ＋ 伺服器判定此刻行程在跑（不論在不在等權限）」才寫
    term-autoconnect-once=1；shell 要「面板 iframe ＋ 網址請求」。"""
    PERM.clear()
    PERM_CALLS.clear()
    once = lambda page: _meta(page, "term-autoconnect-once")    # noqa: E731
    PERM["feedbeef"] = True
    st, hd, page = req("GET", "/term?id=feedbeef&autoconnect=1", headers=FRAME_HEADERS)
    check("P0 對照組：第一次打開（iframe＋autoconnect=1）＋伺服器判定行程在跑 → autoconnect-once=1",
          st == 200 and once(page) == "1" and _meta(page, "term-autoconnect") == "0" and _meta(page, "term-role") == "",
          (st, once(page)))
    PERM_CALLS.clear()
    st, hd, page = req("GET", "/term?id=feedbeef", headers=FRAME_HEADERS)
    check("P1 網址沒請求（例如復原放回來的分頁）→ 不自動連線，而且根本沒去問判定",
          st == 200 and once(page) == "0" and PERM_CALLS == [], (once(page), PERM_CALLS))
    st, hd, page = req("GET", "/term?id=feedbeef&autoconnect=1", headers=NAV_HEADERS)
    check("P1 頂層導覽帶 autoconnect=1（不是面板 iframe）→ 不自動連線", st == 200 and once(page) == "0", once(page))
    for value, why in ((False, "已停下／已結束（行程不在）"), (None, "資料不足（unknown）"), ("__raise__", "判定時出錯")):
        PERM.clear()
        if value == "__raise__":
            PERM["__raise__"] = True
        else:
            PERM["feedbeef"] = value
        st, hd, page = req("GET", "/term?id=feedbeef&autoconnect=1", headers=FRAME_HEADERS)
        check(f"P2 前端硬帶 autoconnect=1，但伺服器判定{why} → 不自動連線（頁照吐）",
              st == 200 and once(page) == "0" and _meta(page, "term-autoconnect") == "0", (st, once(page)))
    PERM.clear()
    PERM["abcdef02"] = True
    st, hd, page = req("GET", "/term?id=abcdef02&autoconnect=1", headers=FRAME_HEADERS)
    check("P3 orchestrator 走自己的常駐那條（autoconnect=1），不是一次性的那條",
          _meta(page, "term-autoconnect") == "1" and once(page) == "0", (once(page),))
    PERM_CALLS.clear()
    st, hd, page = req("GET", "/term?shell=1&autoconnect=1", headers=FRAME_HEADERS)
    check("P4 對照組：按「＋ Terminal」開的 shell（iframe＋請求）→ kind=shell、autoconnect-once=1、不去問行程判定",
          st == 200 and _meta(page, "term-kind") == "shell" and once(page) == "1"
          and _meta(page, "term-autoconnect") == "0" and PERM_CALLS == [], (once(page), PERM_CALLS))
    st, hd, page = req("GET", "/term?shell=1&autoconnect=1", headers=NAV_HEADERS)
    check("P4 shell 頂層導覽帶 autoconnect=1（不是面板 iframe）→ 不自動連線", st == 200 and once(page) == "0", once(page))
    st, hd, page = req("GET", "/term?shell=1", headers=FRAME_HEADERS)
    check("P4 shell 網址沒請求 → 不自動連線", st == 200 and once(page) == "0", once(page))
    PERM["feedbeef"] = True
    PERM_CALLS.clear()
    orig = term._is_loopback
    term._is_loopback = lambda addr: False
    try:
        st, hd, page = req("GET", "/term?id=feedbeef&autoconnect=1", headers=FRAME_HEADERS)
        check("P5 遠端層：403、不吐頁、不去問判定", st == 403 and b"term-autoconnect-once" not in page
              and PERM_CALLS == [], (st, PERM_CALLS))
    finally:
        term._is_loopback = orig
    PERM.clear()


# ── E7. 面板被 kill -9：子行程不能變孤兒 ────────────────────
PARENT = textwrap.dedent('''
    import os, sys, time
    sys.path.insert(0, {root!r})
    import term
    srv = term.start({port}, lambda: {{"facefeed", "0badc0de"}})
    ok1, _, t1, _ = term.MANAGER.open("facefeed")
    ok2, _, t2, _ = term.MANAGER.open("0badc0de")
    print(t1.proc.pid, t2.proc.pid, flush=True)
    time.sleep(600)
''')


def test_parent_kill():
    code = PARENT.format(root=ROOT, port=TERM_PORT + 10)
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    line = p.stdout.readline().split()
    time.sleep(1.0)
    a = stub_rec("facefeed", pid=int(line[0])) if len(line) == 2 else None
    b = stub_rec("0badc0de", pid=int(line[1])) if len(line) == 2 else None
    os.kill(p.pid, signal.SIGKILL)
    p.wait()
    check("E7 面板 kill -9 → attach 行程收到 ctty 的 SIGHUP 結束，孫行程也結束",
          a and gone_within(a["pid"], 6) and gone_within(a["kid"], 6), (line, a))
    check("E7 連 SIGHUP 都忽略的行程 → 讀 PTY 得到 EIO 也結束（第二道保險）",
          b and gone_within(b["pid"], 6), (line, b))


# ── F. 面板本體：Origin 擴到所有 POST ─────────────────────
def test_panel():
    import panel
    srv = panel.ThreadingHTTPServer(("127.0.0.1", PANEL_PORT), panel.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = {"X-Panel-Token": panel.TOKEN, "Sec-Fetch-Site": "same-origin"}
    for name, origin, want in [
            ("F0 對照組：Origin 是面板自己", f"http://127.0.0.1:{PANEL_PORT}", 404),
            ("F0 對照組：沒送 Origin（curl／腳本）", None, 404),
            ("F1 Origin 是 evil.com", "http://evil.com", 403),
            ("F1 Origin 是 null", "null", 403),
            ("F1 Origin 是終端的 origin（高權限那一邊不能反打面板）", f"http://127.0.0.1:{TERM_PORT}", 403)]:
        h = dict(base, **({"Origin": origin} if origin else {}))
        st, hd, out = req("POST", "/api/no-such-route", {"id": "feedbeef"}, port=PANEL_PORT, headers=h)
        check(f"{name} → {want}", st == want, (st, out[:80]))
    st, hd, page = req("GET", "/", port=PANEL_PORT)
    check("F2 首頁帶出終端的 port（PANEL_TERMINAL=1）",
          st == 200 and f'const TERM_PORT = "{TERM_PORT}"'.encode() in page, st)
    panel.state = lambda: {"cats": [{"id": "feedbeef", "group": "waiting"},
                                    {"id": "abcdef01", "group": "working"},
                                    {"id": "0badc0de", "group": "closed"}]}
    got = panel._term_allowed_ids()
    # 2026-09-12 起放寬：板上未結案 **或** orchestrator 登記檔裡（嚴格解析）。
    # 那個「或」是刻意的例外，理由與代價見 TERMINAL.md §2.5。
    check("F3 可開終端的 = 板上未結案 ∪ 登記檔（嚴格）",
          got == {"feedbeef", "abcdef01", "feedface", "0a1b2c3d"}, got)
    for sid, why in [("0badc0de", "板上但已結案"), ("deadbeef", "兩類都不在"),
                     ("not-hex-", "登記檔裡但格式壞掉——授權用嚴格解析")]:
        check(f"F3 {why} 的 {sid} 不在放行清單", sid not in got, got)
    # 登記檔不見了要退回原本的行為（只有板上未結案），不是「放行全部」也不是「全部拒絕」
    reg = os.environ["PANEL_ORCH_REGISTRY"]
    os.rename(reg, reg + ".bak")
    try:
        check("F3 登記檔不存在 → 退回「只有板上未結案」",
              panel._term_allowed_ids() == {"feedbeef", "abcdef01"}, panel._term_allowed_ids())
    finally:
        os.rename(reg + ".bak", reg)
    srv.shutdown()


EVIL_PAGE = """<!doctype html><meta charset=utf-8><title>xss-sim</title><script>
/* 模擬「面板 origin 被 XSS」：這一頁跟面板同 origin（同一個 port 由 panel.Handler 以外的
 * 測試伺服器吐出），試著碰終端那個 origin。每一條的預期結果寫在 tests/term-browser.cjs。 */
(async () => {
  const T = location.search.slice(1), r = {};
  try { const x = await fetch(T + '/term?id=feedbeef'); r.readPage = 'READ ' + (await x.text()).length; }
  catch (e) { r.readPage = 'blocked'; }
  try { await fetch(T + '/api/term/open', {method: 'POST', mode: 'no-cors',
        headers: {'Content-Type': 'text/plain'}, body: JSON.stringify({id: 'feedbeef'})});
        r.simplePost = 'sent-opaque'; } catch (e) { r.simplePost = 'blocked'; }
  try { await fetch(T + '/api/term/open', {method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-Term-Token': 'guess'}, body: '{"id":"feedbeef"}'});
        r.preflight = 'SENT'; } catch (e) { r.preflight = 'blocked'; }
  const f = document.createElement('iframe');
  f.src = T + '/term?id=feedbeef';
  document.body.appendChild(f);
  await new Promise(ok => { f.onload = ok; setTimeout(ok, 1500); });
  try { r.iframeRead = 'READ ' + f.contentDocument.documentElement.outerHTML.length; }
  catch (e) { r.iframeRead = 'blocked'; }
  window.__r = r; document.title = 'DONE';
})();
</script>"""


NEST_PAGE = """<!doctype html><meta charset=utf-8><title>nest</title><body style="margin:0"><script>
/* 模擬「別的網站把整個面板框起來」（tests/right-term-browser.cjs R6）：面板在 iframe 裡照常載入，
 * 它自己的右欄再框終端——這一層的 Referer 是真的面板，伺服器那一道放行，
 * 只剩瀏覽器照 frame-ancestors 檢查整條祖先鏈。**必須由真的伺服器吐**：用 Playwright route
 * 攔下來吐的頁，Chromium 會以 Local Network Access 在更前面擋掉面板本身，測不到 CSP。 */
const f = document.createElement('iframe');
f.src = location.search.slice(1) + '/';
f.style.cssText = 'width:1400px;height:860px;border:0';
document.body.appendChild(f);
</script>"""


def _pty_cols():
    """每條活著的終端現在的 PTY 欄數（TIOCGWINSZ）：分隔線拖完之後「終端真的收到新尺寸」的伺服器端證據。"""
    import fcntl
    import struct
    import termios
    out = {}
    for t in term.MANAGER.live():
        try:
            out[t.sid] = struct.unpack("HHHH", fcntl.ioctl(t.master, termios.TIOCGWINSZ, b"\0" * 8))[1]
        except OSError:
            pass                              # 剛好在關：這一輪不報
    return out


def serve_fixture():
    """給 tests/term-browser.cjs 用。三個 port：
      BASE   ：真的 panel.Handler（/api/state 由瀏覽器端攔截換成假資料，不會叫 claude）
      BASE+1 ：term server（stub）
      BASE+2 ：「別的 origin 的頁面」模擬器：/evil.html（XSS 模擬頁）與 /__live
    /__live 回目前活著的終端數、stub 被叫起來過幾次——讓瀏覽器測試能從**伺服器端**
    確認「沒有開出行程」，而不是只看瀏覽器說了什麼。

    XSS 模擬頁放在 BASE+2 而不是面板的 BASE：從終端 origin 的角度兩者是同一種情況
    （跨 origin、同 site），而 BASE 要留給真的 panel.Handler 測入口。"""
    import panel
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    rejected, page_rejected = [], []
    orig_gate = term.TermHandler._post_gate
    orig_send = term.TermHandler._send

    def gate(self):                           # 記下伺服器端擋掉了誰、為什麼
        err = orig_gate(self)
        if err:
            rejected.append({"path": self.path, "err": err, "origin": self.headers.get("Origin")})
        return err
    term.TermHandler._post_gate = gate

    def send(self, code, obj, extra=None):    # /term 被擋的 GET（iframe 從哪裡來）也記下來
        if code == 403 and self.path.startswith("/term"):
            page_rejected.append({"dest": self.headers.get("Sec-Fetch-Dest"),
                                  "referer": self.headers.get("Referer")})
        return orig_send(self, code, obj, extra)
    term.TermHandler._send = send

    class Sim(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path.startswith("/evil.html"):
                body, ctype = EVIL_PAGE.encode(), "text/html; charset=utf-8"
            elif self.path.startswith("/nest.html"):
                body, ctype = NEST_PAGE.encode(), "text/html; charset=utf-8"
            elif self.path.startswith(("/__kill?sid=", "/__end?sid=")):
                # 右欄自動重連（tests/right-term-browser.cjs RC）：/__kill＝attach 行程自己死掉（session 還在），
                # /__end＝session 確定已結束（之後 open 回 410）再把行程殺掉
                sid = self.path.split("=", 1)[1]
                if self.path.startswith("/__end"):
                    ENDED[sid] = f"~/.claude/jobs/{sid} 不存在（測試：模擬 session 已被刪除）"
                killed = []
                for t in term.MANAGER.live():
                    if t.sid == sid:
                        os.killpg(t.proc.pid, signal.SIGKILL)
                        killed.append(t.proc.pid)
                body, ctype = json.dumps({"killed": killed}).encode(), "application/json"
            elif self.path == "/__unend":
                ENDED.clear()
                body, ctype = b"{}", "application/json"
            elif self.path.startswith("/__perm?"):
                # 權限 chip 的條件式自動連線（tests/shell-jump-browser.cjs）：/__perm?sid=<id>&v=1|0|unknown
                q = dict(p.split("=", 1) for p in self.path.split("?", 1)[1].split("&") if "=" in p)
                PERM[q.get("sid", "")] = {"1": True, "0": False}.get(q.get("v"), None)
                body, ctype = json.dumps({"perm": {k: v for k, v in PERM.items()}}).encode(), "application/json"
            elif self.path == "/__restart":
                # 模擬面板（終端伺服器）重啟：token 換新、所有 attach 行程收掉
                term.TERM_TOKEN = secrets.token_urlsafe(24)
                term.MANAGER.close_all("面板結束")
                body, ctype = b"{}", "application/json"
            elif self.path == "/__live":
                inputs = {}
                for name in os.listdir(INPUT_DIR):
                    with open(os.path.join(INPUT_DIR, name), encoding="utf-8") as fh:
                        inputs[name[:-len(".hex")]] = fh.read()
                shells = []
                for name in os.listdir(LOG_DIR):
                    if name.startswith("shell."):
                        try:
                            with open(os.path.join(LOG_DIR, name), encoding="utf-8") as fh:
                                s = json.load(fh)
                        except (OSError, ValueError):
                            continue
                        shells.append({"pid": s["pid"], "alive": [alive(p) for p in (s["pid"], s["kid"], s["kid_group"])]})
                body = json.dumps({"live": len(term.MANAGER.live()), "max_terms": term_pty.MAX_TERMS,
                                   "live_kinds": sorted(t.kind for t in term.MANAGER.live()),
                                   "shells": shells, "perm_calls": list(PERM_CALLS),
                                   "cols": _pty_cols(),
                                   "token": term.TERM_TOKEN[:6],
                                   "live_sids": sorted(t.sid for t in term.MANAGER.live()),
                                   "spawned": len(os.listdir(LOG_DIR)),
                                   "spawned_sids": sorted(n.split(".")[0] for n in os.listdir(LOG_DIR)),
                                   "inputs": inputs,
                                   "rejected": rejected, "page_rejected": page_rejected}).encode()
                ctype = "application/json"
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    # 瀏覽器測試不測閒置逾時（那是 E3 的事），但右欄測試一輪要走 20–40 秒：沿用 12 秒會讓
    # 「orchestrator 連線還在」在機器忙的時候被閒置收掉而假紅（2026-09-14 突變測試實際踩到）。
    term_pty.IDLE_S = 600
    srv = term_server(TERM_PORT)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    sim = ThreadingHTTPServer(("127.0.0.1", PANEL_PORT + 2), Sim)
    threading.Thread(target=sim.serve_forever, daemon=True).start()
    psrv = panel.ThreadingHTTPServer(("127.0.0.1", PANEL_PORT), panel.Handler)
    threading.Thread(target=psrv.serve_forever, daemon=True).start()
    term.MANAGER.start_reaper(0.2)
    print(f"READY {PANEL_PORT} {TERM_PORT} {PANEL_PORT + 2} {WORK}", flush=True)
    try:
        sys.stdin.read()                      # 父行程（node）關掉 stdin＝收工
    finally:
        close_all()
        srv.shutdown()
        sim.shutdown()
        psrv.shutdown()


def main():
    if "--serve" in sys.argv:
        serve_fixture()
        return
    srv = term_server(TERM_PORT)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    term.MANAGER.start_reaper(0.2)
    only = set(sys.argv[1:])
    try:
        for fn in (test_auth, test_command, test_io, test_single, test_lifecycle, test_resident,
                   test_shell, test_autoperm, test_parent_kill, test_panel):
            if only and fn.__name__ not in only:
                continue
            try:
                fn()
            except Exception as exc:                  # noqa: BLE001 一組炸掉不該讓後面的不跑
                check(f"{fn.__name__} 例外", False, f"{type(exc).__name__}: {exc}")
                close_all()
    finally:
        close_all()
        srv.shutdown()
    left = [t.proc.pid for t in term.MANAGER.live()]
    check("Z 收工時沒有留下任何 attach 行程", not left, left)
    n_ok = sum(1 for ok, *_ in RESULTS if ok)
    print(f"\n{n_ok}/{len(RESULTS)} passed   (work dir: {WORK})")
    sys.exit(0 if n_ok == len(RESULTS) else 1)


if __name__ == "__main__":
    main()
