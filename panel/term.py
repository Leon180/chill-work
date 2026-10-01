"""嵌入式終端的 HTTP 層。**跑在面板旁邊的另一個 port，也就是另一個 origin。**

## 為什麼是另一個 origin（這是整個設計最重要的一個決定）

面板的 origin（`127.0.0.1:8787`）會把**不可信的內容**畫進 DOM：transcript 的歷史紀錄
（agent 抓回來的網頁內容會進 transcript）、使用者匯入的素材、session 自報的文字。
那裡只要出一個 XSS，攻擊者的 JS 就跑在面板 origin 上。

終端機一旦掛在同一個 origin，**那個 XSS 就等於本機 shell**：同源的 JS 讀得到 token、
開得了終端、打得了 `!` 指令。token、cookie、HttpOnly 都擋不住同源的 JS。

所以把「能寫進 PTY」這個能力搬到另一個 origin（`127.0.0.1:8788`）。這個 origin：
  - 只吐一頁靜態的 `term.html` 與幾支固定的 JS/CSS，**不畫任何來自 session 的 HTML**
    （終端輸出由 xterm.js 當文字畫，不經過 innerHTML）
  - 有自己的 token（`TERM_TOKEN`），**面板 origin 的頁面拿不到**：跨 origin 讀不到回應、
    自訂 header 觸發的 preflight 在這裡沒有 OPTIONS 處理而失敗
  - 每個 POST 要求 `Origin` **存在且等於本 origin**（`http://` + 驗過的 Host）

面板被 XSS 之後最多能做的，是替你**打開**終端頁——連線還是要你在那一頁按「連線」。

## 這一層的每一道防線（驗證方式見 TERMINAL.md §5）

  1. 只綁 127.0.0.1
  2. `Host` 白名單（擋 DNS rebinding）——GET 與 POST 都擋
  3. POST：`Origin` 必須存在且等於本 origin；`Sec-Fetch-Site` 有送就必須是 same-origin
  4. POST：`X-Term-Token`（只寫在 term.html 的 meta 裡）
  5. 每條終端的 `tid`（open 時發一次）才碰得到那個 PTY
  6. `/term` 頁本身只給「頂層導覽」或「**面板**把它嵌進右欄的 iframe」：
     `Sec-Fetch-Dest` 是 document（或沒送）照舊；是 iframe 時，`Sec-Fetch-Site` 必須是 same-site
     且 `Referer` 的 origin 必須是面板（`_embedder_ok`）。fetch 讀頁（Dest=empty）一律擋。
  7. CSP `frame-ancestors` **只列面板 origin**（沒給面板 port 時退回 `'none'`）＋
     `X-Frame-Options: DENY`。2026-09-14 Leon 裁示放寬（PANEL-NEXT.md §3、TERMINAL.md §2.3 #4／§2.6）：
     右欄常駐終端需要面板能框它；別的 origin 照舊框不起來。frame-ancestors 檢查的是**整條祖先鏈**，
     所以「別的網站先把面板框起來、面板再框終端」也會被瀏覽器擋。
     XFO 留 DENY：支援 CSP2 的瀏覽器看到 frame-ancestors 就不看 XFO（兩引擎實測可框），
     不支援的舊瀏覽器則是一律不准框——失敗的方向是關，不是開。
  7b. 自動連線**由伺服器決定**：只有「被面板嵌進 iframe」且「id 在 orchestrator 登記檔（嚴格）」
     才在頁面寫 `term-autoconnect=1`（常駐、會自動重連）。
     2026-09-15 Leon 追加（TERMINAL.md §2.7 C'）：分頁第一次打開另有 `term-autoconnect-once=1`（只連一次、不重連）——
     worker 要「面板 iframe ＋ 網址請求 ＋ **伺服器判定此刻行程在跑**」三者成立；
     shell 要「面板 iframe ＋ 網址請求」（按「＋ Terminal」那一下就是人的明確動作，沒有行程要判定）。
     網址上的 `autoconnect=1` 永遠只是請求；worker 的判定是 `process_live`（panel_term_auto.py），不看前端說什麼。
  7c. shell 分頁（`/term?shell=1[&autoconnect=1]`、`POST /api/term/shell`）：請求只收 cols／rows，其他任何欄位 400；
     跑什麼、在哪、帶什麼 env 全在 term_pty.py 決定。
  8. 只准 attach 面板板子上看得到且未結案的 session，**或 orchestrator 登記檔裡的**
     （2026-09-12 的放寬；那兩類之外一律 403，見 panel.py 的 `_term_allowed_ids()`
     與 TERMINAL.md §2.5）
  9. **連線來源必須是本機**（`_peer_local`）。今天綁 127.0.0.1，所以這一道擋不掉任何東西；
     它存在是因為「終端＝本機層」是一條**授權判準**，不該是綁定位址的副作用——
     哪天為了手機改了 bind 或擺了反向代理，這一道是唯一還站著的。
"""
import atexit
import base64
import html
import ipaddress
import json
import os
import re
import secrets
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import term_pty

HERE = os.path.dirname(os.path.abspath(__file__))
TERM_TOKEN = secrets.token_urlsafe(24)
MAX_BODY = 64 * 1024
MAX_INPUT = 16 * 1024      # 一次 POST 的輸入上限；大段貼上由前端切塊依序送
HEARTBEAT_S = 10           # 串流沒有新輸出時多久送一次 ping（也藉此發現瀏覽器已經走了）
PENDING_MAX = 400          # 頁面上「它在等核可什麼」最多幾個字（完整內容在 TUI 裡）
SHELL_KEYS = frozenset({"cols", "rows"})   # shell 分頁的請求**只准**這兩個欄位（第 7c 道）

STATIC = {                  # **精確路徑白名單**，同 panel.py 的 JS_FILES
    "/js/term.js": ("js/term.js", "application/javascript"),
    "/js/term-proto.js": ("js/term-proto.js", "application/javascript"),
    "/vendor/xterm/xterm.js": ("vendor/xterm/xterm.js", "application/javascript"),
    "/vendor/xterm/addon-fit.js": ("vendor/xterm/addon-fit.js", "application/javascript"),
    "/vendor/xterm/xterm.css": ("vendor/xterm/xterm.css", "text/css"),
}

COMMON_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Resource-Policy": "same-origin",
}
def panel_origins_for(panel_port):
    """面板的 origin。**只有這兩個**：面板的 Host 白名單還有 `[::1]`，但右欄用
    `location.hostname` 組終端網址，從 `[::1]` 開面板的人會看到右欄框不起來——
    寧可少一個能用的網址，不多一個能框的 origin。沒給 port（測試、舊呼叫端）＝不准任何人框。"""
    if not panel_port:
        return ()
    return (f"http://127.0.0.1:{panel_port}", f"http://localhost:{panel_port}")


def page_headers(panel_origins):
    # 沒有 'unsafe-inline' 的 script-src：term.html 一行 inline script 都沒有，
    # token 與 id 放在 <meta>，由 js/term.js 讀。xterm 會插 <style>，所以 style 放寬。
    ancestors = " ".join(panel_origins) if panel_origins else "'none'"
    return {
        "Content-Security-Policy": (
            "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "connect-src 'self'; img-src 'self' data:; font-src 'self' data:; "
            f"frame-ancestors {ancestors}; base-uri 'none'; form-action 'none'"),
        # 見檔案開頭第 7 道：CSP2 瀏覽器以 frame-ancestors 為準，舊瀏覽器一律不框。
        "X-Frame-Options": "DENY",
        # iframe 裡的文件不套 COOP（只有頂層有 opener 關係），所以這一行不影響嵌入，
        # 而頂層開的 term 頁仍然拿不到 window.opener（TERMINAL.md §2.4 R11）。
        "Cross-Origin-Opener-Policy": "same-origin",
    }

MANAGER = term_pty.TermManager()


def _hosts(port):
    return frozenset({f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"})


def _is_loopback(addr):
    """`ipaddress` 而不是字串白名單：`::ffff:127.0.0.1`（IPv4-mapped）與 `127.0.0.2`
    都是 loopback，字串比對兩個都會漏。IPv6 的 scope 尾綴（`%lo0`）先切掉。"""
    try:
        return ipaddress.ip_address(str(addr).split("%", 1)[0]).is_loopback
    except ValueError:
        return False


class TermHandler(BaseHTTPRequestHandler):
    port = 0                          # 由 make_server 設定
    allowed_ids = staticmethod(lambda: set())
    panel_origins = ()                                  # 准框這一頁的 origin；空＝誰都不准
    orchestrator_ids = staticmethod(lambda: frozenset())  # 准自動連線的 id（登記檔，嚴格）
    pending_tool = staticmethod(lambda sid: "")         # 它在等核可的那一次工具呼叫
    session_ended = staticmethod(lambda sid: "")        # orchestrator 確定已結束的理由；"" = 活著或不知道
    session_wakeable = staticmethod(lambda sid: False)  # 「已結束」其實只是這一輪做完（done）：人明確同意才准叫醒
    process_live = staticmethod(lambda sid: False)      # worker 此刻行程在跑（只有 True 才算）

    def log_message(self, *a):
        pass

    # ── 回應 ───────────────────────────────────────────────
    def _send(self, code, obj, extra=None):
        raw = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        for k, v in {**COMMON_HEADERS, **(extra or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _send_raw(self, raw, ctype, extra=None):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        for k, v in {**COMMON_HEADERS, **(extra or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    # ── 守門 ───────────────────────────────────────────────
    def _host(self):
        host = (self.headers.get("Host") or "").strip()
        return host if host in _hosts(self.port) else None

    def _peer_local(self):
        """對方的 IP 是不是本機。**這一層整個是本機層**（見檔案開頭第 9 道）：
        終端等於本機 shell，所以不管 Host／Origin 寫得多漂亮，非本機來源一律拒絕。"""
        return _is_loopback((self.client_address or ("",))[0])

    def _post_gate(self):
        """回錯誤訊息（擋下）或 None（放行）。順序是愈便宜的愈前面。"""
        if not self._peer_local():
            return "local only"
        host = self._host()
        if not host:
            return "bad host"
        # **Origin 必填。** 瀏覽器對所有非 GET/HEAD 的請求都會送 Origin（含同源 fetch），
        # 所以「沒有 Origin」只可能是非瀏覽器——而這個 origin 只服務瀏覽器裡的那一頁。
        if (self.headers.get("Origin") or "").strip() != f"http://{host}":
            return "bad origin"
        site = (self.headers.get("Sec-Fetch-Site") or "").strip()
        if site not in ("", "same-origin"):
            return "cross-site request"
        tok = self.headers.get("X-Term-Token") or ""
        if not secrets.compare_digest(tok.encode(), TERM_TOKEN.encode()):
            return "bad token"
        return None

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if n < 0 or n > MAX_BODY:
            return None
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except (ValueError, OSError):
            return None
        return body if isinstance(body, dict) else None

    # ── GET ────────────────────────────────────────────────
    def do_GET(self):
        # GET 也擋非本機來源：`/term` 那一頁帶著 TERM_TOKEN，只擋 POST 等於沒擋
        # （同 panel.py 的 `_local_ok()` 為什麼要蓋在 GET 上）。
        if not self._peer_local():
            self._send(403, {"error": "local only"})
            return
        if not self._host():
            self._send(403, {"error": "bad host"})
            return
        path, _, query = self.path.partition("?")
        if path in STATIC:
            rel, ctype = STATIC[path]
            try:
                with open(os.path.join(HERE, rel), "rb") as fh:
                    self._send_raw(fh.read(), ctype)
            except OSError:
                self._send(404, {"error": "not found"})
        elif path == "/term":
            self._page(query)
        else:
            self._send(404, {"error": "not found"})

    def _embedder_ok(self, site):
        """`<iframe>` 載入這一頁時，嵌入它的必須是面板。**伺服器端的這一道是縱深**，
        真正擋框架的是瀏覽器照 CSP frame-ancestors 做的祖先鏈檢查；這一道讓帶 token 的頁
        根本不吐給別人的 iframe（同機另一個 port 的頁面也是 same-site，只看 Sec-Fetch-Site 不夠）。

        判準：`Sec-Fetch-Site` 是 same-site（面板與終端同 host 不同 port），而且 `Referer`
        的 origin 在面板 origin 裡。瀏覽器裡的頁面**偽造不了** Referer，只能拿掉它——
        拿掉就擋（右欄的 iframe 自己帶 `referrerpolicy="strict-origin"`）。"""
        if not self.panel_origins or site != "same-site":
            return False
        m = re.match(r"(http://[^/?#]+)(?:[/?#]|$)", (self.headers.get("Referer") or "").strip())
        return bool(m) and m.group(1) in self.panel_origins

    def _orchestrators(self):
        try:
            return frozenset(self.orchestrator_ids())
        except Exception as exc:                  # noqa: BLE001 讀不到就當沒有：少一條自動連線，不是多一條
            sys.stderr.write(f"[term] 讀不到 orchestrator 登記檔：{type(exc).__name__}\n")
            return frozenset()

    def _session_ended(self, sid):
        try:
            why = self.session_ended(sid)
        except Exception as exc:                  # noqa: BLE001 查不到＝不知道，照開（不是證據）；但要講出來
            sys.stderr.write(f"[term] 查不到 {sid} 是否已結束：{type(exc).__name__}\n")
            return ""
        return why if isinstance(why, str) else ""

    def _session_wakeable(self, sid):
        try:
            return self.session_wakeable(sid) is True
        except Exception as exc:                  # noqa: BLE001 判定不了＝不准叫醒（維持 410），但要講出來
            sys.stderr.write(f"[term] 判定不了 {sid} 能不能叫醒：{type(exc).__name__}\n")
            return False

    def _process_live(self, sid):
        try:
            return self.process_live(sid) is True
        except Exception as exc:                  # noqa: BLE001 判定不了＝不自動連線（要人按），但要講出來
            sys.stderr.write(f"[term] 判定不了 {sid} 的行程是否在跑：{type(exc).__name__}\n")
            return False

    def _pending(self, sid):
        try:
            text = self.pending_tool(sid)
        except Exception as exc:                  # noqa: BLE001 摘要讀不到不影響連線，但要講出來
            sys.stderr.write(f"[term] 讀不到 {sid} 在等的工具呼叫：{type(exc).__name__}\n")
            return ""
        return text[:PENDING_MAX] if isinstance(text, str) else ""

    def _page(self, query):
        # 頂層導覽照舊；iframe 只給面板（_embedder_ok）；fetch()/XHR 的 Dest 是 empty——不給。
        # 沒送這組 header 的（curl、舊瀏覽器）放行：本機行程不是這一道的對象（TERMINAL.md §2.4）。
        dest = (self.headers.get("Sec-Fetch-Dest") or "").strip()
        site = (self.headers.get("Sec-Fetch-Site") or "").strip()
        embedded = dest == "iframe"
        if embedded:
            if not self._embedder_ok(site):
                self._send(403, {"error": "只有面板可以把這一頁嵌進來"})
                return
        elif dest not in ("", "document") or site not in ("", "none", "same-origin", "same-site"):
            self._send(403, {"error": "只能從面板開啟這一頁"})
            return
        # 右欄的登入 shell：網址只有這兩種寫法，沒有任何可變的東西（7c）
        shell = query in ("shell=1", "shell=1&autoconnect=1")
        m = None if shell else re.fullmatch(r"id=([0-9a-f]{8})(&autoconnect=1)?(&wake=1)?", query)
        sid = m.group(1) if m else ""
        orchestrators = self._orchestrators() if sid else frozenset()
        # 自動連線只給「面板的 iframe ＋ 登記檔裡的 orchestrator」。網址上的 autoconnect=1
        # 是父頁說了算的，所以它只是「請求」，**准不准由這一行決定**（見檔案開頭 7b）。
        autoconnect = bool(embedded and m and m.group(2) and sid in orchestrators)
        # wake=1：人在面板頂列點了 orchestrator 那一格（2026-09-22）。只讓**這一頁第一次連線**帶上
        # 「同意叫醒」；准不准叫醒仍由 `_open` 問 session_wakeable（只有 done，stopped 照舊 410）。
        wake = bool(autoconnect and m.group(3))
        # 第一次打開的一次性自動連線（7b）。worker 另外要伺服器此刻判定「行程在跑」；
        # 判定放最後：沒有請求就不去問（它會跑 ps）。
        if shell:
            autoconnect_once = bool(embedded and query.endswith("&autoconnect=1"))
        else:
            autoconnect_once = bool(embedded and m and m.group(2) and not autoconnect
                                    and self._process_live(sid))
        pending = self._pending(sid) if sid else ""
        try:
            with open(os.path.join(HERE, "term.html"), encoding="utf-8") as fh:
                page = fh.read()
        except OSError as exc:
            self._send(500, {"error": f"讀不到 term.html：{exc.strerror}"})
            return
        # pending 是 transcript 裡的任意文字、放進 <meta content="…">：屬性 context，html.escape 帶引號。
        # 放最後替換：插進去的文字就算長得像 __SID__ 也不會再被替換一次。
        page = (page.replace("__TERM_TOKEN__", TERM_TOKEN)
                    .replace("__SID__", sid)
                    .replace("__IDLE_S__", str(term_pty.IDLE_S))
                    .replace("__EMBED__", "1" if embedded else "0")
                    .replace("__AUTOCONNECT__", "1" if autoconnect else "0")
                    .replace("__AUTOCONNECT_ONCE__", "1" if autoconnect_once else "0")
                    .replace("__WAKE__", "1" if wake else "0")
                    .replace("__KIND__", "shell" if shell else "")
                    .replace("__ROLE__", "orchestrator" if sid in orchestrators else "")
                    .replace("__PENDING__", html.escape(pending, quote=True)))
        self._send_raw(page.encode(), "text/html; charset=utf-8", page_headers(self.panel_origins))

    # ── POST ───────────────────────────────────────────────
    def do_POST(self):
        err = self._post_gate()
        if err:
            self._send(403, {"ok": False, "message": err})
            return
        body = self._body()
        if body is None:
            self._send(400, {"ok": False, "message": "bad body"})
            return
        route = {
            "/api/term/open": self._open,
            "/api/term/shell": self._open_shell,
            "/api/term/stream": self._stream,
            "/api/term/input": self._input,
            "/api/term/resize": self._resize,
            "/api/term/close": self._close,
        }.get(self.path)
        if not route:
            self._send(404, {"ok": False, "message": "not found"})
            return
        route(body)

    def _term(self, body):
        term = MANAGER.get(body.get("tid"))
        if not term:
            self._send(404, {"ok": False, "message": "查無此終端（可能已逾時關閉）"})
        return term

    def _open(self, body):
        # **不做 str()**：`12345678` 這個整數 str() 之後剛好是合法的十六進位 id。
        # 型別不對就是不對（測試 A7 抓到的）。
        sid = body.get("id")
        if not term_pty.valid_id(sid):
            self._send(400, {"ok": False, "message": "session id 格式不符"})
            return
        try:
            allowed = self.allowed_ids()
        except Exception as exc:                  # noqa: BLE001 讀板子失敗要講出來，不能當成允許
            self._send(503, {"ok": False, "message": f"讀不到板子：{type(exc).__name__}"})
            return
        if sid not in allowed:
            self._send(403, {"ok": False, "message": "只能開板子上、未結案的 session"})
            return
        # 常駐（不套閒置逾時／最長開啟時間）**由伺服器依登記檔決定**。請求裡帶什麼旗標都不看——
        # 被 XSS 的面板若能說「我是 orchestrator」，就能讓任何 worker 的 PTY 永遠開著（TERMINAL.md §2.6 R14）。
        resident = sid in self._orchestrators()
        if resident:
            ended = self._session_ended(sid)
            # 例外只有一種：人明確同意叫醒（body 的 wake 必須是 True 本身），**而且**伺服器判定
            # 它只是這一輪做完（done）。stopped／jobs 不在／agents 查無 → 照舊 410：那不是叫醒，是復活。
            if ended and body.get("wake") is True and self._session_wakeable(sid):
                sys.stderr.write(f"[term] {sid} 這一輪做完了，人明確要求 attach（會叫醒它）\n")
                ended = ""
            if ended:
                # 410：前端（js/term.js）看到就停止自動重連並照原話顯示
                self._send(410, {"ok": False, "ended": True, "message": f"session 已結束：{ended}"})
                return
        cols, rows = _dims(body)
        try:
            ok, msg, term, code = MANAGER.open(sid, cols, rows, bool(body.get("takeover")), resident)
        except OSError as exc:
            self._send(500, {"ok": False, "message": f"開不了行程：{exc.strerror}"})
            return
        if not ok:
            self._send(code, {"ok": False, "message": msg})
            return
        self._send(200, {"ok": True, "tid": term.tid, "idle_s": term_pty.IDLE_S, "resident": term.resident,
                         "max_life_s": term_pty.MAX_LIFE_S, "grace_s": term_pty.STREAM_GRACE_S})

    def _open_shell(self, body):
        """右欄「＋ Terminal」。**請求只決定尺寸**：多一個欄位（cmd、argv、cwd、env、shell…）就 400，
        不是「忽略」——忽略的話哪天有人在 term_pty 裡順手讀了 body，這一道不會出聲。"""
        extra = sorted(str(k)[:40] for k in set(body) - SHELL_KEYS)
        if extra:
            self._send(400, {"ok": False, "message": "Terminal 只接受 cols／rows；跑什麼、在哪個目錄、"
                             "帶什麼環境變數由伺服器決定（多出來的欄位：" + "、".join(extra[:5]) + "）"})
            return
        cols, rows = _dims(body)
        try:
            ok, msg, term, code = MANAGER.open_shell(cols, rows)
        except OSError as exc:
            self._send(500, {"ok": False, "message": f"開不了 shell：{exc.strerror}"})
            return
        if not ok:
            self._send(code, {"ok": False, "message": msg})
            return
        self._send(200, {"ok": True, "tid": term.tid, "kind": "shell", "resident": term.resident,
                         "grace_s": term_pty.STREAM_GRACE_S})

    def _stream(self, body):
        term = self._term(body)
        if not term:
            return
        if not term.claim_stream():
            self._send(409, {"ok": False, "message": "這條終端已經有一個畫面在讀"})
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            for k, v in COMMON_HEADERS.items():
                self.send_header(k, v)
            self.end_headers()
            self.close_connection = True
            offset = 0
            while True:
                offset, data, done = term.read_from(offset, HEARTBEAT_S)
                for i in range(0, len(data), 48 * 1024):
                    chunk = base64.b64encode(data[i:i + 48 * 1024]).decode()
                    self.wfile.write(f"event: out\ndata: {chunk}\n\n".encode())
                if done:
                    why = term.reason or "attach 行程已結束"
                    self.wfile.write(f"event: exit\ndata: {json.dumps(why, ensure_ascii=False)}\n\n"
                                     .encode())
                    self.wfile.flush()
                    return
                if not data:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
        except OSError:
            pass                              # 瀏覽器走了；reaper 會在寬限期後收掉行程
        finally:
            term.release_stream()

    def _input(self, body):
        term = self._term(body)
        if not term:
            return
        data = body.get("data")
        seq = body.get("seq")
        if not isinstance(data, str) or not isinstance(seq, int) or isinstance(seq, bool):
            self._send(400, {"ok": False, "message": "bad input"})
            return
        raw = data.encode("utf-8", "surrogatepass")
        if len(raw) > MAX_INPUT:
            self._send(413, {"ok": False, "message": f"一次最多 {MAX_INPUT} bytes"})
            return
        ok, msg = term.write(seq, raw)
        self._send(200 if ok else 409, {"ok": ok, "message": msg})

    def _resize(self, body):
        term = self._term(body)
        if not term:
            return
        cols, rows = _dims(body)
        try:
            term.resize(cols, rows)
        except OSError as exc:
            self._send(409, {"ok": False, "message": exc.strerror})
            return
        self._send(200, {"ok": True})

    def _close(self, body):
        term = self._term(body)
        if not term:
            return
        # 收行程最多要幾秒（SIGHUP→TERM→KILL），不讓請求等
        threading.Thread(target=term.close, args=("你關閉了終端",), daemon=True).start()
        self._send(200, {"ok": True})


def _dims(body):
    def clamp(v, lo, hi, default):
        return max(lo, min(hi, v)) if isinstance(v, int) and not isinstance(v, bool) else default
    return clamp(body.get("cols"), 20, 400, 100), clamp(body.get("rows"), 5, 150, 30)


def make_server(port, allowed_ids, panel_port=None, orchestrator_ids=None, pending_tool=None,
                session_ended=None, process_live=None, session_wakeable=None):
    """回一個還沒開始跑的 server。拆出來是為了測試能拿到它、在自己的執行緒裡跑。

    `panel_port` 沒給＝誰都不准框（frame-ancestors 'none'、iframe 一律 403），
    `orchestrator_ids` 沒給＝沒有人會自動連線、也沒有人常駐（全部套閒置逾時），
    `process_live` 沒給＝worker 一律不自動連線，
    `session_wakeable` 沒給＝已結束的一律 410、誰都叫不醒。預設值都是關的那一邊。"""
    attrs = {"port": port, "allowed_ids": staticmethod(allowed_ids),
             "panel_origins": panel_origins_for(panel_port)}
    if orchestrator_ids is not None:
        attrs["orchestrator_ids"] = staticmethod(orchestrator_ids)
    if pending_tool is not None:
        attrs["pending_tool"] = staticmethod(pending_tool)
    if session_ended is not None:
        attrs["session_ended"] = staticmethod(session_ended)
    if process_live is not None:
        attrs["process_live"] = staticmethod(process_live)
    if session_wakeable is not None:
        attrs["session_wakeable"] = staticmethod(session_wakeable)
    handler = type("BoundTermHandler", (TermHandler,), attrs)
    return ThreadingHTTPServer(("127.0.0.1", port), handler)


def start(port, allowed_ids, panel_port=None, orchestrator_ids=None, pending_tool=None,
          session_ended=None, process_live=None, session_wakeable=None):
    """面板 main() 呼叫。背景執行緒跑 server 與 reaper；面板結束時收掉所有 attach／shell 行程。

    面板被 kill -9 時 atexit 不會跑——那一條靠 PTY 的 ctty：master 關掉時
    kernel 對 attach 行程送 SIGHUP（見 term_pty.py 開頭，TERMINAL.md §5 有實測）。
    """
    srv = make_server(port, allowed_ids, panel_port, orchestrator_ids, pending_tool, session_ended,
                      process_live, session_wakeable)
    MANAGER.start_reaper()
    atexit.register(MANAGER.close_all, "面板結束")
    threading.Thread(target=srv.serve_forever, daemon=True, name="term-http").start()
    sys.stderr.write(f"[term] 嵌入式終端：http://127.0.0.1:{port}/term?id=<8 碼 id>\n")
    return srv
