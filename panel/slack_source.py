#!/usr/bin/env python3
"""面板讀 Slack（P1 唯讀）：輪詢、白名單、429 退避、記憶體快取、單一寫者鎖。

設計見 PANEL-SLACK-CHAT.md §2.2／§2.4／§4.1／§4.4。這一支是**讀取路徑的全部**：
面板 origin 上沒有任何能對 Slack 寫入的程式碼，`assert_read_only()` 是那句話的守門。

## 四條硬規則

**① 只打讀取類 method。** `READ_METHODS` 是白名單（不是黑名單）——黑名單會被新的
method 名字繞過去，白名單不會。`chat.postMessage`、`conversations.mark` 這類寫入
在 `SlackWeb.call()` 的第一行就被擋下，連 URL 都組不出來。
（比照 `tracking_sources.assert_read_only()`：那邊擋 `gh` 的 `-X`，這邊擋 method 名。）

**② token 只從兩個地方讀，而且不外流。** `SLACK_USER_TOKEN` 或
`~/.cat-cafe-panel/slack-token`（見 `resolve_token()`）。token 只出現在
`Authorization` 標頭裡——不進網址（網址會進 log 與錯誤訊息）、不進 HTML、
不進任何 API 回應、不進 `SlackError` 的訊息。錯誤訊息只由 method 名、HTTP 狀態碼、
Slack 自己回的 `error` 代碼組成，三樣都不含憑證。

**③ 訊息內文只放記憶體。** 磁碟上只有 `config.json`（白名單、間隔、靜音）與
`cursors.json`（面板上看到哪一則）。這跟 tracking 把 ClickUp 留言內文存進快照庫
是**刻意不同**的取捨：那是 Leon 自己的單，這是公司對話。面板重啟就沒了，
被偷也只偷得到那一份（PANEL-SLACK-CHAT.md §4.2-3）。

**④ 未讀是面板自己算的。** 頻道的未讀數沒有公開 API（§2.4：`unread_count` 只給 DM）。
所以 `unread` 是「快取裡 ts 大於 cursor 且不是自己發的」，畫面上必須寫「面板未讀」。
**不信任 Slack 回應裡的任何未讀欄位**——信了就等於宣稱跟 Slack 用戶端同步，而那是假的。

## 官方文件核對（2026-09-16 本輪自己開頁面確認，見 PANEL-SLACK-P1.md §1）

- rate limit 的單位：「Your app's requests to the Web API are evaluated per method,
  per workspace.」→ 所以退避是**每個 method 各自一份**（`SlackWeb.cooldown`），
  不是整支 client 一起停。
- 429：「Slack will return a `HTTP 429 Too Many Requests` error, and a `Retry-After`
  HTTP header containing the number of seconds until you can retry.」→ 照它退避。
- 訊息裡的 mention 長 `<@U012AB3CD>`；channel link 長 `<#C123ABC456>`；
  ts 長 `1355517523.000005`（10 位 . 6 位）。三個正規表達式都照這個。
"""
import json
import os
import stat
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from slack_actions import Actions
from slack_norm import (CHANNEL_RE, DEFAULT_INTERVAL_S, MAX_INTERVAL_S,  # noqa: F401
                        MIN_INTERVAL_S, NAME_MAX, SNIPPET_MAX, TOKEN_RE, TS_RE,
                        USER_RE, WATCH_MAX, _dict, _int, _list, _s,
                        norm_conversation, norm_message, norm_user)
from tracking_lock import StoreLock

SLACK_API = "https://slack.com/api/"

# ── ① 只讀白名單 ────────────────────────────────────────
# 加一條進來之前先問：它會不會改變 Slack 上的任何狀態？會就不要加。
# `conversations.mark`（標已讀）看起來很無害，但它改的是 Leon 在 Slack 用戶端的狀態——
# 那是寫入，P1 明文不做（PANEL-SLACK-CHAT.md §2.2 的 scope 表）。
READ_METHODS = frozenset({
    "auth.test",                # 我是誰（算 @我 與泡泡左右邊要用）；不需要任何 scope
    "users.conversations",      # 我在哪些對話裡 → 白名單的候選清單
    "conversations.history",    # 一個對話的訊息
    "conversations.replies",    # 一個串的回覆
    "users.info",               # U… → 名字
})

# WATCH_MAX（白名單上限 20）、DEFAULT/MIN/MAX_INTERVAL_S 在 slack_norm.py：
# 動作層與引擎層共用同一份上下界，理由見那支檔案。
KEEP_MESSAGES = 200             # 每個對話記憶體裡最多留幾則（§4.2-3）
CONV_REFRESH_S = 300            # `users.conversations` 每 5 分鐘一次（§2.2 的輪詢預算）
ROUND_CALL_CAP = 60             # 一輪最多打幾次；超過就停，下一輪再說
HISTORY_LIMIT = 50              # 每次 `conversations.history` 拿幾則（§3.2「往上捲載入更早」）
USERS_PER_ROUND = 10            # 一輪最多解幾個沒見過的 user id
MERGE_GAP_S = 300               # 同一人 5 分鐘內合併（§3.2）——前端用，放這裡是為了只有一份數字
DAY_GAP_S = 1800                # 間隔 30 分鐘插時間分隔（§3.2）
RETRY_AFTER_MAX_S = 300         # `Retry-After` 再長也不要睡超過這麼久，否則面板看起來像死了

TRANSIENT, NEEDS_HUMAN = "transient", "needs_human"

# 訊息／對話／使用者的格式檢查、token 的形狀、使用者可改值的上下界，全部在 slack_norm.py
# （連同它對過的官方例子）。這裡只放「怎麼抓」相關的常數。
TOKEN_ENV = "SLACK_USER_TOKEN"


def enabled():
    """`PANEL_SLACK=1` 才有這個功能。**預設關**（比照 `PANEL_TERMINAL`，但預設相反）。

    關閉時 panel.py 連端點都不註冊、輪詢執行緒不啟動，所以是**零對外連線**，
    不是「有連但被丟掉」。驗法見 tests/test_slack_offline.py。
    """
    return os.environ.get("PANEL_SLACK") == "1"


def user_dir():
    return os.path.expanduser(os.environ.get("PANEL_USER_DIR", "~/.cat-cafe-panel"))


def store_dir():
    return os.path.expanduser(os.environ.get("PANEL_SLACK_DIR", os.path.join(user_dir(), "slack")))


def resolve_token(token_dir=None):
    """回 (token, 來源說明, 警告)。**只看兩個地方**（§4.4），不去找任何其他地方的憑證。

    回傳的「來源說明」是路徑或環境變數名，**不是 token 本身**；它會被送進 API 回應，
    所以這裡絕對不能把值放進去。
    """
    token = (os.environ.get(TOKEN_ENV) or "").strip()
    if token:
        return token, f"環境變數 {TOKEN_ENV}", ""
    path = os.path.join(token_dir or user_dir(), "slack-token")
    try:
        with open(path) as fh:
            token = fh.readline().strip()
        mode = os.stat(path).st_mode
    except OSError:
        return "", "", ""
    warn = ("檔案權限可被其他使用者讀取，建議 chmod 600"
            if mode & (stat.S_IRGRP | stat.S_IROTH) else "")
    return token, path.replace(os.path.expanduser("~"), "~"), warn


class SlackError(Exception):
    """抓取失敗。訊息會**原樣顯示在面板上**，所以不得含 token。

    `kind`：`transient`（逾時、5xx、退避中）或 `needs_human`（401/403、token 被撤銷）。
    不確定的一律當 needs_human——分錯的代價是「該紅的沒紅」。
    """

    def __init__(self, message, kind=NEEDS_HUMAN):
        super().__init__(message)
        self.kind = kind


class RateLimited(SlackError):
    def __init__(self, message, retry_after):
        super().__init__(message, TRANSIENT)
        self.retry_after = retry_after


def assert_read_only(method):
    """送出前的守門。**白名單**，不是黑名單。

    黑名單（「不准 chat.*」）會被下一個沒想到的寫入 method 繞過去；白名單不會，
    而且新增一條讀取 method 時會強迫人回到這裡想一次。
    """
    if method not in READ_METHODS:
        raise SlackError(f"拒絕呼叫 {method}：面板只打讀取類 method（{'、'.join(sorted(READ_METHODS))}）")
    return method


# ── ② HTTP 客戶端 ───────────────────────────────────────
class SlackWeb:
    """最小的 Slack Web API 讀取器。`opener` 可注入，測試整組換成假 transport。

    `meter` 記下每一次呼叫（method、狀態碼、毫秒、位元組）——**不記參數也不記 token**。
    測試靠它斷言「從來沒打過寫入 method」。
    """

    def __init__(self, token, opener=None, timeout=20, clock=None, cap=ROUND_CALL_CAP):
        if not token:
            raise SlackError("未設定 Slack token")
        self._token = token
        self._open = opener or urllib.request.urlopen
        self._timeout = timeout
        self._now = clock or time.time
        self.cap = cap
        self.meter = []
        # 退避是**每個 method 各自一份**：官方說 rate limit 是 per method per workspace，
        # 所以 conversations.history 被限流時，users.info 沒有理由跟著停。
        self.cooldown = {}

    def blocked_for(self, method):
        """還要退避幾秒（0＝沒有）。給 snapshot 顯示用，不打網路。"""
        return max(0.0, self.cooldown.get(method, 0.0) - self._now())

    def call(self, method, params=None):
        assert_read_only(method)                      # ← 第一行，連 URL 都還沒組
        left = self.blocked_for(method)
        if left > 0:
            raise RateLimited(f"{method} 收到 429，還在退避（剩 {round(left)} 秒）", left)
        if self.cap is not None and len(self.meter) >= self.cap:
            raise SlackError(f"這一輪的呼叫數已達上限 {self.cap}，其餘留到下一輪", TRANSIENT)
        url = SLACK_API + method
        query = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v not in (None, "")})
        if query:
            url += "?" + query
        req = urllib.request.Request(url, headers={
            "Authorization": f"Bearer {self._token}",      # ← token 只出現在這裡
            "Accept": "application/json",
        })
        started = self._now()
        try:
            with self._open(req, timeout=self._timeout) as resp:
                raw = resp.read()
                status = getattr(resp, "status", 200) or 200
        except urllib.error.HTTPError as exc:
            self._record(method, exc.code, started, 0)
            raise self._http_error(method, exc) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            # 連不上也是一次呼叫——不記的話面板會顯示「0 次呼叫」配一條連線錯誤，自相矛盾
            self._record(method, 0, started, 0)
            raise SlackError(f"Slack 連線失敗（{method}）：{exc}", TRANSIENT) from None
        self._record(method, status, started, len(raw))
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            raise SlackError(f"Slack 回的不是 JSON（{method}）", TRANSIENT) from None
        if not isinstance(data, dict):
            raise SlackError(f"Slack 回的不是物件（{method}）", TRANSIENT)
        if not data.get("ok"):
            code = str(data.get("error") or "unknown")[:80]
            if code == "ratelimited":                  # 官方偶爾用 200 + ok:false 回這個
                wait = self._cool(method, data.get("retry_after"))
                raise RateLimited(f"{method} 被限流（ratelimited），退避 {round(wait)} 秒", wait)
            raise SlackError(f"Slack 回 {code}（{method}）", self._kind_of(code))
        return data

    # ── 內部 ────────────────────────────────────────────
    def _record(self, method, status, started, size):
        self.meter.append({"method": method, "status": int(status or 0),
                           "ms": round((self._now() - started) * 1000), "bytes": size})

    def _cool(self, method, retry_after):
        """設定這個 method 的退避時間，回實際等幾秒。`Retry-After` 不可信，夾住上下界。"""
        try:
            wait = float(retry_after)
        except (TypeError, ValueError):
            wait = 60.0
        wait = min(RETRY_AFTER_MAX_S, max(1.0, wait))
        self.cooldown[method] = self._now() + wait
        return wait

    def _http_error(self, method, exc):
        if exc.code == 429:
            retry = exc.headers.get("Retry-After") if exc.headers else None
            wait = self._cool(method, retry)
            return RateLimited(f"{method} 收到 HTTP 429，依 Retry-After 退避 {round(wait)} 秒", wait)
        # **不讀 body**：Slack 的錯誤 body 不含 token，但少讀一份外部資料就少一條路。
        kind = TRANSIENT if exc.code >= 500 else NEEDS_HUMAN
        return SlackError(f"Slack HTTP {exc.code}（{method}）", kind)

    @staticmethod
    def _kind_of(code):
        fatal = {"invalid_auth", "not_authed", "token_revoked", "token_expired",
                 "account_inactive", "missing_scope", "not_allowed_token_type",
                 "channel_not_found", "not_in_channel"}
        return NEEDS_HUMAN if code in fatal else TRANSIENT


# ── 檔案（只有這兩份會落地）─────────────────────────────
def _read_json(path, default):
    try:
        with open(path) as fh:
            data = json.load(fh)
        return data if isinstance(data, type(default)) else default
    except FileNotFoundError:
        return default
    except (OSError, ValueError):
        # 壞掉的設定不覆寫、不靜默當成空的——回預設值讓面板能用，但下一次寫入會蓋掉它。
        return default


def _write_json(path, data):
    """原子寫入（tmp + rename），權限 600。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh, ensure_ascii=False)
    os.replace(tmp, path)


class SlackLock(StoreLock):
    """單一寫者鎖，邏輯完全沿用 `tracking_lock.StoreLock`（flock 那段才是重點），
    只換掉給人看的句子。TRACKING.md 記載過兩個面板搶寫同一份資料的實例。"""

    def message(self):
        return (f"這份 Slack 資料由另一個面板（pid {self.holder()}）負責輪詢；"
                f"這個面板只唯讀，不輪詢、不接受設定變更（{os.path.dirname(self.path)}）")


def _iso(ts):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)) if ts else ""


# ── ④ 引擎：輪詢、快取、未讀 ─────────────────────────────
class Source(Actions):
    """輪詢引擎。所有外部依賴都由建構子注入（`clients`、`sleeper`、`clock`），
    測試整組換成假 transport，一行真的網路都不打。

    面板的動作（watch／read／token／poll）在 slack_actions.py，用 mixin 混進來——
    分開是因為「抓資料」與「使用者按了什麼」的變動節奏不同，跟 tracking 的
    `tracking.py` ／ `tracking_actions.py` 同一個切法。
    """

    def __init__(self, dir_=None, clients=None, sleeper=None, clock=None, token_dir=None):
        self.dir = dir_ or store_dir()
        self.token_dir = token_dir or user_dir()
        self.c = clients or {"web": SlackWeb}
        self.now = clock or time.time
        self._lock = threading.RLock()
        self._round_lock = threading.Lock()
        self._wake = threading.Event()
        self._sleep = sleeper or self._wake.wait
        self.lock = SlackLock(self.dir)
        # 落地的只有這兩份（§4.4）
        self.config = {"interval_s": DEFAULT_INTERVAL_S, "watch": [], "muted": [],
                       **_read_json(self._path("config.json"), {})}
        self.cursors = _read_json(self._path("cursors.json"), {})
        # 以下全部只在記憶體：訊息內文不落地
        self.me = {"id": "", "name": "", "team": ""}
        self.convs, self.users, self.msgs, self.threads = [], {}, {}, {}
        self.last_round = {}
        self.next_at = 0.0
        self._web, self._web_token = None, ""
        self._convs_at, self._manual_at, self._fetch_at = 0.0, 0.0, 0.0

    def _path(self, name):
        return os.path.join(self.dir, name)

    # ── 落地：只有這兩份（§4.4）。訊息內文一個位元組都不寫。────
    def _save_config(self):
        _write_json(self._path("config.json"), self.config)

    def _save_cursors(self):
        _write_json(self._path("cursors.json"), self.cursors)

    # ── 白名單 ──────────────────────────────────────────
    def watch(self):
        """要輪詢哪些對話。**上限在這裡**（不是只在動作那一層）：設定檔是使用者能改的檔案，
        手改成 500 個也不該讓面板每分鐘打 500 次。"""
        seen, out = set(), []
        for cid in _list(self.config.get("watch")):
            cid = _s(cid, 32)
            if CHANNEL_RE.match(cid) and cid not in seen:
                seen.add(cid)
                out.append(cid)
        return out[:WATCH_MAX]

    def muted(self):
        return [c for c in (_s(x, 32) for x in _list(self.config.get("muted"))) if CHANNEL_RE.match(c)]

    def interval(self):
        n = _int(self.config.get("interval_s"), DEFAULT_INTERVAL_S)
        return min(MAX_INTERVAL_S, max(MIN_INTERVAL_S, n))

    # ── 一輪 ────────────────────────────────────────────
    def _client(self):
        """回 (client, 來源說明, 權限警告, 錯誤)。同一把 token 只建一個 client——
        **退避狀態要跨輪存活**，每輪重建等於每輪都把 429 的記憶忘掉。"""
        token, where, warn = resolve_token(self.token_dir)
        if not token:
            return None, where, warn, "未設定 Slack token（放進 ~/.cat-cafe-panel/slack-token 或 SLACK_USER_TOKEN）"
        if not TOKEN_RE.match(token):
            # 只講形狀，**不印 token 本身**，連前幾碼都不印
            return None, where, warn, "Slack token 的形狀不對（user token 應以 xoxp- 開頭）"
        if self._web is None or self._web_token != token:
            self._web = self.c["web"](token, clock=self.now)
            self._web_token = token
        self._web.meter = []                 # meter 是「這一輪打了什麼」
        return self._web, where, warn, ""

    def run_round(self):
        """跑一輪。回本輪新收到的訊息數（不含自己發的）。"""
        if not enabled():
            return 0
        if not self.lock.claim():            # 別的面板在輪詢這份資料
            return 0
        if not self._round_lock.acquire(blocking=False):
            return 0
        started = self.now()
        try:
            web, where, warn, err = self._client()
            if err:
                self._finish(started, None, where, warn, [err])
                return 0
            errors = []
            self._refresh_identity(web, errors)
            self._refresh_conversations(web, errors)
            fresh = self._poll_watched(web, errors)
            self._resolve_users(web, errors)
            self._finish(started, web, where, warn, errors)
            return fresh
        finally:
            self._round_lock.release()

    def _refresh_identity(self, web, errors):
        if self.me["id"]:
            return
        try:
            data = web.call("auth.test")
        except SlackError as exc:
            errors.append(str(exc))
            return
        uid = _s(data.get("user_id"), 32)
        with self._lock:
            self.me = {"id": uid if USER_RE.match(uid) else "",
                       "name": _s(data.get("user"), NAME_MAX),
                       "team": _s(data.get("team_id"), 32)}

    def _refresh_conversations(self, web, errors):
        if self.now() - self._convs_at < CONV_REFRESH_S and self.convs:
            return
        try:
            data = web.call("users.conversations", {
                "types": "public_channel,private_channel,im,mpim",
                "exclude_archived": "true", "limit": 200})
        except SlackError as exc:
            errors.append(str(exc))
            return
        rows = [c for c in (norm_conversation(x, self.users) for x in _list(data.get("channels"))) if c]
        with self._lock:
            self.convs = rows[:400]
            self._convs_at = self.now()

    def _poll_watched(self, web, errors):
        fresh = 0
        for cid in self.watch():
            newest = self._newest_ts(cid)
            params = {"channel": cid, "limit": HISTORY_LIMIT}
            if newest:
                params["oldest"] = newest        # 只要比上次最新一則更新的
            try:
                data = web.call("conversations.history", params)
            except RateLimited as exc:
                # 官方：限流是 per method per workspace。這個 method 停了，
                # 這一輪剩下的對話再打也是 429 —— 停下來，下一輪再說。
                errors.append(str(exc))
                break
            except SlackError as exc:
                errors.append(str(exc))
                continue
            rows = [m for m in (norm_message(x, self.me["id"]) for x in _list(data.get("messages"))) if m]
            fresh += self._merge(cid, rows)
        return fresh

    def _resolve_users(self, web, errors):
        """沒見過的 user id 才打 `users.info`，一輪最多幾個。名字只在記憶體。"""
        wanted = []
        with self._lock:
            for rows in list(self.msgs.values()):
                for m in rows:
                    if m["user"] and m["user"] not in self.users and m["user"] not in wanted:
                        wanted.append(m["user"])
            for c in self.convs:
                if c["user"] and c["user"] not in self.users and c["user"] not in wanted:
                    wanted.append(c["user"])
        for uid in wanted[:USERS_PER_ROUND]:
            try:
                data = web.call("users.info", {"user": uid})
            except RateLimited as exc:
                errors.append(str(exc))
                break
            except SlackError as exc:
                errors.append(str(exc))
                continue
            row = norm_user(data.get("user"))
            if row:
                with self._lock:
                    self.users[row["id"]] = row

    def _newest_ts(self, cid):
        with self._lock:
            rows = self.msgs.get(cid) or []
            return rows[-1]["ts"] if rows else ""

    def _merge(self, cid, incoming):
        """併進記憶體快取。回「新增了幾則不是自己發的」。

        用 ts 當鍵：同一則被抓到兩次（重疊區間、編輯過）只會取代，不會變成兩則。
        ts 是固定寬度的 `10位.6位`，所以字串排序＝時間排序（TS_RE 就是為了這件事）。
        """
        added = 0
        with self._lock:
            cur = {m["ts"]: m for m in self.msgs.get(cid, [])}
            for m in incoming:
                if m["ts"] not in cur and not m["mine"]:
                    added += 1
                cur[m["ts"]] = m
            self.msgs[cid] = sorted(cur.values(), key=lambda m: m["ts"])[-KEEP_MESSAGES:]
        return added

    def _finish(self, started, web, where, warn, errors):
        calls = list(web.meter) if web else []
        with self._lock:
            self.last_round = {
                "started_at": started, "finished_at": self.now(),
                "calls": len(calls), "methods": sorted({c["method"] for c in calls}),
                "errors": [_s(e, 300) for e in errors[:8]],
                "token_from": where, "token_warn": warn,
            }
            self.next_at = self.now() + self.interval()

    # ── 執行緒 ──────────────────────────────────────────
    def loop(self):
        while True:
            self._wake.clear()
            if enabled() and self.now() >= self.next_at:
                try:
                    self.run_round()
                except Exception as exc:              # noqa: BLE001 背景執行緒不能靜默死掉
                    with self._lock:
                        self.last_round = {"started_at": self.now(), "finished_at": self.now(),
                                           "calls": 0, "methods": [],
                                           "errors": [f"{type(exc).__name__}: {exc}"[:300]],
                                           "token_from": "", "token_warn": ""}
                        self.next_at = self.now() + self.interval()
            self._sleep(max(1.0, min(15.0, self.next_at - self.now())) if enabled() else 15.0)

    def release(self):
        self.lock.release()

    # ── 未讀（面板自己算的）──────────────────────────────
    def _unread(self, cid):
        """回 (未讀數, 有沒有 @我)。**只看快取與游標**，不碰 Slack 回應裡的任何未讀欄位。"""
        cur = _s(_dict(self.cursors.get(cid)).get("seen_ts"), 32)
        n, mention = 0, False
        with self._lock:
            rows = list(self.msgs.get(cid) or [])
        for m in rows:
            if m["mine"] or (cur and m["ts"] <= cur):
                continue
            n += 1
            mention = mention or m["mention"]
        return n, mention

    def _name_of(self, uid):
        row = self.users.get(uid)
        return row["name"] if row else (uid or "")

    def _decorate(self, m):
        """加上顯示用的名字。頭像由前端用「首字＋由 id 雜湊出的底色」畫，
        **不帶任何圖片網址**（§3.1；CSP 的 img-src 也會擋，兩道都要成立）。"""
        return {**m, "name": self._name_of(m["user"]) or (m["bot"] and "bot") or "（未知）"}

    # ── 面板 API ────────────────────────────────────────
    def snapshot(self):
        if not self.lock.claim():
            return {"enabled": True, "passive": True, "error": self.lock.message(),
                    "conversations": [], "unread": 0, "mentions": 0}
        token, where, warn = resolve_token(self.token_dir)
        watch, muted = self.watch(), set(self.muted())
        with self._lock:
            convs = list(self.convs)
            known = {c["id"] for c in convs}
            # 白名單裡有、但 users.conversations 還沒回來的（例：剛開面板）也要列，
            # 不然使用者會以為自己勾的對話不見了
            convs += [{"id": cid, "kind": "channel", "name": cid, "user": "", "topic": ""}
                      for cid in watch if cid not in known]
        rows, total, mentions = [], 0, 0
        for c in convs:
            unread, mention = self._unread(c["id"])
            last = (self.msgs.get(c["id"]) or [None])[-1]
            is_muted = c["id"] in muted
            if not is_muted:                      # 靜音不算未讀（§3.1）
                total += unread
                mentions += 1 if mention else 0
            rows.append({
                "id": c["id"], "kind": c["kind"], "name": c["name"], "topic": c["topic"],
                "watched": c["id"] in watch, "muted": is_muted,
                "unread": unread, "mention": mention and not is_muted,
                "last_ts": last["ts"] if last else "",
                "preview": _s(last["text"], SNIPPET_MAX) if last else "",
                "last_name": self._name_of(last["user"]) if last else "",
                "cached": len(self.msgs.get(c["id"]) or []),
            })
        rows.sort(key=lambda r: (0 if r["kind"] in ("im", "mpim") else 1, -float(r["last_ts"] or 0), r["name"]))
        lr = dict(self.last_round)
        return {
            "enabled": True, "passive": False, "error": "",
            "me": {"id": self.me["id"], "name": self.me["name"], "team": self.me["team"]},
            "interval_s": self.interval(), "watch_max": WATCH_MAX,
            "merge_gap_s": MERGE_GAP_S, "day_gap_s": DAY_GAP_S,
            "token": {"configured": bool(token), "from": where, "warn": warn},
            "cooldown": [{"method": k, "seconds": round(max(0.0, v - self.now()))}
                         for k, v in sorted((self._web.cooldown if self._web else {}).items())
                         if v > self.now()],
            "last_round": {**lr, "started_at": _iso(lr.get("started_at")),
                           "finished_at": _iso(lr.get("finished_at"))},
            "next_at": _iso(self.next_at) if enabled() else "",
            "unread": total, "mentions": mentions,
            "watch": watch, "muted": sorted(muted), "conversations": rows,
        }

    def history(self, channel, before=""):
        """一個對話的訊息（記憶體快取）。`before` 有值時**同步**向 Slack 要更早的一頁。

        只服務白名單內的對話：沒勾的不輪詢、也不給讀——否則「白名單」只限制了流量，
        沒有限制面板手上會有哪些對話。
        """
        channel = _s(channel, 32)
        if not CHANNEL_RE.match(channel):
            return {"error": "channel 格式不對"}, 400
        if channel not in self.watch():
            return {"error": "這個對話不在白名單裡（先在訊息列表勾選）"}, 400
        before = _s(before, 32)
        err = ""
        if before:
            if not TS_RE.match(before):
                return {"error": "before 要是 Slack 的 ts（10 位.6 位）"}, 400
            err = self._fetch_older(channel, before)
        with self._lock:
            rows = [self._decorate(m) for m in (self.msgs.get(channel) or [])]
        cur = _s(_dict(self.cursors.get(channel)).get("seen_ts"), 32)
        return {"channel": channel, "messages": rows, "seen_ts": cur, "error": err,
                "merge_gap_s": MERGE_GAP_S, "day_gap_s": DAY_GAP_S,
                "me": self.me["id"], "kind": self._kind_of(channel)}, 200

    def replies(self, channel, ts):
        channel, ts = _s(channel, 32), _s(ts, 32)
        if not CHANNEL_RE.match(channel):
            return {"error": "channel 格式不對"}, 400
        if not TS_RE.match(ts):
            return {"error": "ts 要是 Slack 的 ts（10 位.6 位）"}, 400
        if channel not in self.watch():
            return {"error": "這個對話不在白名單裡"}, 400
        err = self._fetch(lambda web: web.call("conversations.replies",
                                               {"channel": channel, "ts": ts, "limit": HISTORY_LIMIT}),
                          lambda data: self._store_thread(channel, ts, data))
        with self._lock:
            rows = [self._decorate(m) for m in (self.threads.get((channel, ts)) or [])]
        return {"channel": channel, "ts": ts, "messages": rows, "error": err,
                "merge_gap_s": MERGE_GAP_S, "me": self.me["id"]}, 200

    def _kind_of(self, cid):
        for c in self.convs:
            if c["id"] == cid:
                return c["kind"]
        return "channel"

    def _store_thread(self, channel, ts, data):
        rows = [m for m in (norm_message(x, self.me["id"]) for x in _list(data.get("messages"))) if m]
        with self._lock:
            self.threads[(channel, ts)] = sorted(rows, key=lambda m: m["ts"])[:KEEP_MESSAGES]
            if len(self.threads) > 200:              # 串的快取也要封頂
                self.threads.pop(next(iter(self.threads)))

    def _fetch_older(self, channel, before):
        def store(data):
            rows = [m for m in (norm_message(x, self.me["id"]) for x in _list(data.get("messages"))) if m]
            self._merge(channel, rows)
        return self._fetch(lambda web: web.call("conversations.history",
                                                {"channel": channel, "latest": before,
                                                 "limit": HISTORY_LIMIT}), store)

    def _fetch(self, call, store):
        """使用者按下去才發生的一次呼叫（往上捲、展開串）。回錯誤字串（空＝成功）。

        有冷卻：這條路徑是**同源 JS 叫得動的**，沒有節流的話一個 XSS 就能把配額燒光，
        而配額用完受害的是 Leon 在 Slack 上的其他 app。
        """
        if not enabled():
            return "Slack 讀取沒有啟用"
        if self.now() - self._fetch_at < 2.0:
            return "太頻繁了，稍等一下再試"
        web, _where, _warn, err = self._client()
        if err:
            return err
        self._fetch_at = self.now()
        try:
            data = call(web)
        except SlackError as exc:
            return str(exc)
        store(data)
        return ""


# ── 模組層：給 panel.py 用 ──────────────────────────────
_source = None


def start():
    """panel.py 啟動時呼叫。`PANEL_SLACK=1` 才會真的起執行緒。"""
    global _source
    if not enabled():
        return None
    _source = Source()
    threading.Thread(target=_source.loop, daemon=True, name="slack").start()
    return _source


def source():
    return _source


_OFF = {"enabled": False, "passive": False, "error": "Slack 讀取沒有啟用（PANEL_SLACK=1）",
        "conversations": [], "unread": 0, "mentions": 0}


def snapshot():
    return _source.snapshot() if _source else dict(_OFF)


def history(channel, before=""):
    return (_source.history(channel, before) if _source else (dict(_OFF), 404))


def replies(channel, ts):
    return (_source.replies(channel, ts) if _source else (dict(_OFF), 404))


def handle_post(action, body, local=False):
    if not _source:
        return False, "Slack 讀取沒有啟用（PANEL_SLACK=1）"
    return _source.handle_post(action, body, local=local)
