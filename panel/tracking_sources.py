"""任務自動追蹤的「來源層」：怎麼抓（ClickUp REST／`gh api`）。怎麼比在 tracking_tree.py。

設計見 TRACKING.md。這支檔案**只讀**：沒有任何一條路徑會對 ClickUp 或 GitHub 發寫入。
ClickUp 只打 GET；GitHub 只走 `gh api -i [-H If-None-Match] <path>`（從不帶 `-X`／`-f`／`-F`）。
"""
import json
import math
import re
import subprocess
import time
import urllib.error
import urllib.request

import tracking_pace

CLICKUP_API = "https://api.clickup.com/api/v2"
SNIPPET = 280            # 事件內文只留這麼多，面板是提示不是閱讀器
RETRY_GAP_S = 2          # 暫時性錯誤同一輪重試 1 次，間隔 2 秒（PANEL-NEXT.md §1.2 C）

TRANSIENT, NEEDS_HUMAN = "transient", "needs_human"
# gh 沒給狀態列時（連不上），從 stderr 判斷是不是網路抖動
_GH_TRANSIENT_RE = re.compile(r"timed? ?out|timeout|connection reset|reset by peer|EOF|TLS handshake"
                              r"|temporarily unavailable|HTTP 50[0234]", re.I)


class SourceError(Exception):
    """抓取失敗。訊息會原樣顯示在面板上，所以**不得含 token**。

    kind：`transient`（逾時、連線重置、5xx——重試或下一輪多半會好）或 `needs_human`
    （401/403、token 失效、404 等重試不會好的）。**不確定的一律當 needs_human**：
    分錯的代價是「該紅的沒紅」，比「多紅一次」糟。"""

    def __init__(self, message, kind=NEEDS_HUMAN, retry_at=None):
        super().__init__(message)
        self.kind = kind
        self.retry_at = retry_at      # 429：到這個時間（epoch 秒）之前不要再打


def _retry_once(call, sleeper, allowed=lambda: True):
    """暫時性錯誤重試 1 次。`allowed()` 為假（例：本輪呼叫達上限）就不重試。"""
    try:
        return call()
    except SourceError as exc:
        if exc.kind != TRANSIENT or exc.retry_at or not allowed():   # 429 不立刻重試：等重設時間
            raise
    sleeper(RETRY_GAP_S)
    return call()


# ── 小工具：外部資料一律當不可信 ─────────────────────────
def _s(v, limit=SNIPPET):
    return ("" if v is None else str(v))[:limit]


def _int(v, default=0):
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _list(v):
    return v if isinstance(v, list) else []


def _dict(v):
    return v if isinstance(v, dict) else {}


# ── ClickUp REST ────────────────────────────────────────
class ClickUpREST:
    """最小的 ClickUp v2 REST 讀取器。`meter` 記下每次呼叫的位元組與毫秒，給成本實測用。"""

    def __init__(self, token, opener=None, timeout=30, sleeper=None, cap=None):
        if not token:
            raise SourceError("未設定 ClickUp token")
        self._token = token
        self._open = opener or urllib.request.urlopen
        self._timeout = timeout
        self._sleep = sleeper or time.sleep
        self.cap = cap           # 本輪呼叫上限；重試也算一次，所以到上限就不重試
        self.meter = []
        self.blocked_until = 0   # 回過 429 → 重設之前這個 client 一律不打

    def get(self, path):
        if self.blocked_until and time.time() < self.blocked_until:
            raise SourceError(f"ClickUp 達到速率上限，{int(self.blocked_until - time.time())} 秒後重設；{path} 這輪不抓",
                              TRANSIENT, self.blocked_until)
        return _retry_once(lambda: self._get_once(path), self._sleep,
                           lambda: self.cap is None or len(self.meter) < self.cap)

    def _get_once(self, path):
        req = urllib.request.Request(CLICKUP_API + path,
                                     headers={"Authorization": self._token})
        started = time.time()
        try:
            with self._open(req, timeout=self._timeout) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as exc:
            self.meter.append({"path": path, "status": exc.code, "bytes": 0,
                               "ms": round((time.time() - started) * 1000)})
            body = ""
            try:
                body = exc.read().decode("utf-8", "replace")[:160]
            except OSError:
                pass
            retry = exc.headers.get("Retry-After") if exc.headers else None
            if exc.code == 429:
                self.blocked_until = tracking_pace.retry_at(exc.headers, time.time())
                raise SourceError(f"ClickUp HTTP 429 {path}：速率上限，{int(self.blocked_until - time.time())} 秒後重設",
                                  TRANSIENT, self.blocked_until) from None
            raise SourceError(f"ClickUp HTTP {exc.code} {path}"
                              + (f"（Retry-After {retry}）" if retry else "")
                              + (f"：{body}" if body else ""),
                              TRANSIENT if exc.code >= 500 else NEEDS_HUMAN) from None
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            # 連不上也是一次呼叫——不記的話面板會顯示「0 次呼叫」配一條連線錯誤，自相矛盾
            self.meter.append({"path": path, "status": 0, "bytes": 0,
                               "ms": round((time.time() - started) * 1000)})
            raise SourceError(f"ClickUp 連線失敗 {path}：{exc}", TRANSIENT) from None
        self.meter.append({"path": path, "status": 200, "bytes": len(raw),
                           "ms": round((time.time() - started) * 1000)})
        try:
            return json.loads(raw.decode("utf-8"))
        except ValueError:
            raise SourceError(f"ClickUp 回了不是 JSON 的東西 {path}") from None


# ── GitHub（本機 gh） ────────────────────────────────────
# `gh api` 沒帶這些旗標時就是 GET；帶了任何一個就可能變成寫入（-f／-F／--input 會讓預設方法變 POST）
_WRITE_FLAGS = frozenset({"-X", "--method", "-f", "--raw-field", "-F", "--field", "--input"})
_HEADERS_OK = ("If-None-Match: ", "If-Modified-Since: ")


def assert_read_only(cmd):
    """發出去之前最後一道：只准 `gh api -i [-H <條件標頭>]… <路徑>`。
    例如把通知標為已讀（`PATCH /notifications`）這種會改 GitHub 狀態的呼叫，在這裡就被擋下。"""
    if cmd[:3] != ["gh", "api", "-i"]:
        raise SourceError(f"只准 gh api -i：{cmd[:3]!r}")
    args, i = cmd[3:-1], 0
    while i < len(args):
        flag = args[i]
        value = args[i + 1] if i + 1 < len(args) else ""
        if flag in _WRITE_FLAGS or flag.split("=", 1)[0] in _WRITE_FLAGS or flag != "-H" \
                or not value.startswith(_HEADERS_OK) or "\n" in value or "\r" in value:
            raise SourceError(f"追蹤只讀，拒絕送出：{' '.join(cmd[:-1])}")
        i += 2
    if not cmd[-1] or cmd[-1].startswith("-"):
        raise SourceError(f"不合法的 GitHub 路徑：{cmd[-1]!r}")


class GitHubGh:
    """`gh api -i` 包裝：帶 `If-None-Match`，304 不算配額。

    🟢 2026-09-11 實測：304 時 `gh` 的 exit code 是 1、stderr 為 `gh: HTTP 304`，
    stdout 仍有完整標頭——所以狀態碼一律從 stdout 的狀態列讀，不看 exit code。
    """

    def __init__(self, runner=None, timeout=60, sleeper=None):
        self._run = runner or subprocess.run
        self._timeout = timeout
        self._sleep = sleeper or time.sleep
        self.meter = []

    def get(self, path, etag=None, modified_since=None):
        """回 (status, data, etag, headers)。304 時 data 為 None。暫時性錯誤重試 1 次。
        `modified_since`：通知列表用的 `If-Modified-Since`（值是上一次的 `Last-Modified` 原文）。"""
        if not path or path.startswith("-") or " " in path:
            raise SourceError(f"不合法的 GitHub 路徑：{path!r}")
        return _retry_once(lambda: self._get_once(path, etag, modified_since), self._sleep)

    def get_text(self, path, limit=200_000):
        """同 get，但回 (status, 純文字 body)——給 job log 這種不是 JSON 的端點（gh 會跟著 302 走到最後）。"""
        if not path or path.startswith("-") or " " in path:
            raise SourceError(f"不合法的 GitHub 路徑：{path!r}")
        status, body, _, _ = _retry_once(lambda: self._get_once(path, None, raw=True), self._sleep)
        return status, (body or "")[:limit]

    def _get_once(self, path, etag, modified_since=None, raw=False):
        cmd = ["gh", "api", "-i"]
        if etag:
            cmd += ["-H", f"If-None-Match: {etag}"]
        if modified_since:
            cmd += ["-H", f"If-Modified-Since: {modified_since}"]
        cmd.append(path)
        assert_read_only(cmd)
        started = time.time()
        try:
            proc = self._run(cmd, capture_output=True, text=True, timeout=self._timeout)
        except subprocess.TimeoutExpired as exc:
            raise SourceError(f"gh 逾時 {path}：{exc}", TRANSIENT) from None
        except (OSError, subprocess.SubprocessError) as exc:
            raise SourceError(f"gh 執行失敗：{exc}") from None
        status, headers, body = _parse_http(proc.stdout or "")
        self.meter.append({"path": path, "status": status, "bytes": len(body),
                           "ms": round((time.time() - started) * 1000)})
        if status == 304:
            return 304, None, headers.get("etag") or etag, headers
        if status != 200:
            err = (proc.stderr or "").strip().splitlines()
            last = err[-1][:160] if err else "（無訊息）"
            kind = TRANSIENT if status >= 500 or (status == 0 and _GH_TRANSIENT_RE.search(last)) else NEEDS_HUMAN
            raise SourceError(f"GitHub HTTP {status or '?'} {path}：{last}", kind)
        if raw:
            return 200, body, headers.get("etag"), headers
        try:
            data = json.loads(body) if body.strip() else None
        except ValueError:
            raise SourceError(f"GitHub 回了不是 JSON 的東西 {path}") from None
        return 200, data, headers.get("etag"), headers


def _parse_http(out):
    """把 `gh api -i` 的輸出拆成 (status, headers, body)。"""
    # 取**最早出現**的空行當分隔——body 裡也可能有 \r\n\r\n
    cuts = [(i, len(s)) for s in ("\r\n\r\n", "\n\n") for i in [out.find(s)] if i >= 0]
    if cuts:
        i, n = min(cuts)
        head, body = out[:i], out[i + n:]
    else:
        head, body = out, ""
    lines = head.splitlines()
    status = 0
    if lines and lines[0].startswith("HTTP/"):
        parts = lines[0].split()
        status = _int(parts[1]) if len(parts) > 1 else 0
    headers = {}
    for line in lines[1:]:
        k, _, v = line.partition(":")
        if k:
            headers[k.strip().lower()] = v.strip()
    return status, headers, body


def last_page_of(link_header):
    """從 `Link` 標頭取 rel="last" 的頁碼；沒有就是 1。"""
    for part in (link_header or "").split(","):
        if 'rel="last"' in part and "page=" in part:
            url = part.split(";")[0].strip(" <>")
            for kv in url.split("?", 1)[-1].split("&"):
                k, _, v = kv.partition("=")
                if k == "page" and v.isdigit():
                    return int(v)
    return 1


# ── ClickUp：抓一張單 ────────────────────────────────────
CLICKUP_PAGE = 25          # /task/<id>/comment 一頁的則數（REST v2 文件）
DEEP_PAGE_CAP = 8          # 深抓最多往前翻幾頁（200 則）


def fetch_clickup(client, task_id, prev_tree, deep):
    """抓一張單。回 {task, comments, replies, window_complete}。

    **淺抓**（每輪）：單的欄位（含子任務、附件）＋最新一頁頂層留言（帶 `reply_count`）；
    只對「`reply_count` 與上一版串內回覆數不同」的留言抓串。
    **深抓**（每 N 輪）：翻完所有留言頁，並抓**每一個**有回覆的串——
    淺抓看不出來的串內回覆改寫、增刪相抵、較舊留言的變動，要靠這一輪。

    ⚠️ 前人實測（CLICKUP-WATCH.md Q9）：串內回覆增刪、留言改寫與刪除、子任務新增
    都不推進 `date_updated`，所以這裡完全不看 `date_updated`。
    """
    task = _dict(client.get(f"/task/{task_id}?include_subtasks=true"))
    page = _list(_dict(client.get(f"/task/{task_id}/comment")).get("comments"))
    comments, complete = list(page), len(page) < CLICKUP_PAGE
    if deep:
        for _ in range(DEEP_PAGE_CAP - 1):
            if complete or not page:
                break
            last = _dict(page[-1])
            page = _list(_dict(client.get(
                f"/task/{task_id}/comment?start={_int(last.get('date'))}&start_id={_s(last.get('id'), 40)}"
            )).get("comments"))
            page = [c for c in page if _s(_dict(c).get("id"), 40) not in {_s(_dict(x).get("id"), 40) for x in comments}]
            comments += page
            complete = len(page) < CLICKUP_PAGE
    known = _dict(_dict(prev_tree).get("comments"))
    replies = {}
    for c in comments:
        c = _dict(c)
        cid, rc = _s(c.get("id"), 40), _int(c.get("reply_count"))
        if not cid or rc <= 0:
            continue
        had = _dict(known.get(cid)).get("replies")
        if not deep and isinstance(had, dict) and len(had) == rc:
            continue
        replies[cid] = _list(_dict(client.get(f"/comment/{cid}/reply")).get("comments"))
    # 最後抓到的那一頁沒滿 → 沒有更舊的頁 → 看到的就是全部，不在清單上的留言才能判「被刪」。
    # 淺抓時第一頁就沒滿（多數單）也算完整；滿 25 則的單要等深抓翻完才判得了刪除
    return {"task": task, "comments": comments, "replies": replies, "window_complete": complete}


# ── GitHub：抓一個 issue／PR ─────────────────────────────
GH_PAGE_CAP = 10


def _slim(path, data):
    """只留建樹要用的欄位——這份要跟著 ETag 存檔，304 時拿它重建樹。"""
    if path.endswith("/check-runs?per_page=100"):
        return {"check_runs": [{"name": _s(r.get("name"), 80), "status": _s(r.get("status"), 20),
                                "conclusion": _s(r.get("conclusion"), 30)}
                               for r in map(_dict, _list(_dict(data).get("check_runs")))]}
    if isinstance(data, list):
        return [{"id": _dict(x).get("id"), "user": {"login": _s(_dict(_dict(x).get("user")).get("login"), 60)},
                 "body": _s(_dict(x).get("body"), 20000), "state": _s(_dict(x).get("state"), 30),
                 "created_at": _s(_dict(x).get("created_at"), 30),
                 "submitted_at": _s(_dict(x).get("submitted_at"), 30)} for x in data]
    d = _dict(data)
    return {"title": _s(d.get("title"), 300), "state": _s(d.get("state"), 20), "merged_at": d.get("merged_at"),
            "draft": bool(d.get("draft")), "body": _s(d.get("body"), 20000), "comments": _int(d.get("comments")),
            "assignees": [{"login": _s(_dict(a).get("login"), 60)} for a in _list(d.get("assignees"))],
            "head": {"sha": _s(_dict(d.get("head")).get("sha"), 40),
                     "ref": _s(_dict(d.get("head")).get("ref"), 200)}}      # 分支名：動態 ↔ 任務關聯用（不進樹）


def fetch_github(client, repo, number, kind, etags, cache):
    """抓一個 issue 或 PR 的全部（留言與 review 翻完所有頁，上限 10 頁）。

    每個端點各自帶 ETag，**不拿某個端點當另一個的閘門**（CI 跑完不會推進 PR 的 `updated_at`）。
    304 沒有 body，所以用上一輪存下的精簡 body（`cache`）重建。
    回 {main, comments, reviews, checks, etags, cache}——新的 etags／cache 只含這一輪用到的路徑。
    """
    out = {"main": None, "comments": [], "reviews": [], "checks": None, "etags": {}, "cache": {}}

    def get(path):
        tag = (etags or {}).get(path) if path in (cache or {}) else None
        status, data, new_tag, headers = client.get(path, tag)
        body = cache[path] if status == 304 else _slim(path, data)
        if new_tag:
            out["etags"][path] = new_tag
        out["cache"][path] = body
        return body, headers

    main, _ = get(f"repos/{repo}/{'pulls' if kind == 'pr' else 'issues'}/{number}")
    out["main"] = main
    pages = min(GH_PAGE_CAP, math.ceil(_int(main.get("comments")) / 100))
    for p in range(1, pages + 1):
        body, _ = get(f"repos/{repo}/issues/{number}/comments?per_page=100&page={p}")
        out["comments"] += _list(body)
    if kind == "pr":
        base = f"repos/{repo}/pulls/{number}/reviews?per_page=100"
        body, headers = get(base)
        out["reviews"] += _list(body)
        for p in range(2, min(GH_PAGE_CAP, last_page_of(headers.get("link"))) + 1):
            body, _ = get(f"{base}&page={p}")
            out["reviews"] += _list(body)
        sha = _s(_dict(main.get("head")).get("sha"), 40)
        if sha:
            out["checks"], _ = get(f"repos/{repo}/commits/{sha}/check-runs?per_page=100")
    return out
