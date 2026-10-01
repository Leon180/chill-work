#!/usr/bin/env python3
"""Slack 回應的**邊界驗證與正規化**：把不可信的外部 JSON 收斂成固定形狀。

為什麼自成一檔：這是整條 Slack 路徑上唯一「外部資料進來」的關卡，而它的正確性
跟「怎麼輪詢」「怎麼退避」完全無關。分開之後，要稽核「面板會不會把 Slack 的
網址帶進畫面」只需要讀這一支（`slack_source.py` 有 800 行的引擎，混在一起沒人讀得完）。

## 這一層負責什麼、不負責什麼

**負責**：型別、長度、格式（ts／channel id／user id 的正規表達式）、**欄位白名單**
——沒列進來的欄位一律不會出現在面板的 API 回應裡。所以
`url_private`、`thumb_1024`、`image_url`、`permalink` 這些網址欄位**進不來**，
不是「前端沒畫」而是「伺服器沒送」。

**不負責**：HTML 跳脫。那是前端 `esc()` 的事（PANEL-XSS-AUDIT.md §2.3 驗過的順序）。
兩道分開：這裡保證型別與長度，前端保證它進 DOM 時是文字。少任何一道都不夠——
「任何同事、任何 bot、任何被 unfurl 的網站標題都寫得進來」（PANEL-SLACK-CHAT.md §4.2-1）。

## 格式（2026-09-16 對過官方文件的字面例子）

| 東西 | 官方原文的例子 | 出處 |
|---|---|---|
| ts | `"1355517523.000005"` | docs.slack.dev/reference/events/message 的範例 payload |
| channel id | `"C123ABC456"`、`"D01ABCDEFG9"` | 同上 |
| user id | `"U012AB3CD"` | docs.slack.dev/messaging/formatting-message-text |
| 串的廣播 | subtype `"thread_broadcast"` | docs.slack.dev/reference/events/message/thread_broadcast |

⚠️ `reply_broadcast` **不是讀取端的欄位**：它是 `chat.postMessage` 的請求參數
（「Used in conjunction with `thread_ts` and indicates whether reply should be made
visible to everyone in the channel or conversation. Defaults to `false`.」）。
讀回來時看到的是 subtype `thread_broadcast`。PANEL-SLACK-CHAT.md §3.2 那句
「Slack 的 `reply_broadcast`」對讀取路徑是錯的，見 PANEL-SLACK-P1.md §1.4。
"""
import re

TEXT_MAX = 4000                 # Slack 單則訊息上限就是 4000 字元
NAME_MAX = 120
SNIPPET_MAX = 200

TS_RE = re.compile(r"^\d{10}\.\d{6}$")                  # "1355517523.000005"
CHANNEL_RE = re.compile(r"^[CDG][A-Z0-9]{7,20}$")       # "C123ABC456"、"D01ABCDEFG9"
USER_RE = re.compile(r"^[UWB][A-Z0-9]{7,20}$")          # "U012AB3CD"；bot 是 B…、Enterprise 是 W…

# xoxp-… 只驗形狀不驗真假：真假下一輪打 auth.test 就知道，而且驗不出來也**不能印它**。
TOKEN_RE = re.compile(r"^xoxp-[0-9A-Za-z-]{20,255}$")

# 使用者能改的值的上下界。放在這一層是因為**動作層（slack_actions.py）與引擎層
# （slack_source.py）都要用同一份**——分成兩份的那天，「動作擋住了、引擎沒擋」
# 就會變成一個沒人發現的漏洞（設定檔是使用者手改得到的）。
WATCH_MAX = 20                  # 白名單上限：60 秒一輪 × 20 ≈ 20 次/分，在 Tier 3（50+/分）內
DEFAULT_INTERVAL_S = 60
MIN_INTERVAL_S, MAX_INTERVAL_S = 30, 900


# ── 小工具：外部資料一律當不可信 ─────────────────────────
def _s(v, limit=SNIPPET_MAX):
    return ("" if v is None else str(v))[:limit]


def _int(v, default=0):
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    return n if -2 ** 31 < n < 2 ** 31 else default


def _list(v):
    return v if isinstance(v, list) else []


def _dict(v):
    return v if isinstance(v, dict) else {}


def _ts(v):
    s = _s(v, 32)
    return s if TS_RE.match(s) else ""


def conversation_kind(raw):
    """`im`（DM）／`mpim`（群組 DM）／`private`／`channel`。

    順序有意義：Slack 對 im 也給 `is_private: true`，所以 im／mpim 要先判，
    否則所有 DM 都會被歸成「私人頻道」而排錯段。
    """
    d = _dict(raw)
    if d.get("is_im"):
        return "im"
    if d.get("is_mpim"):
        return "mpim"
    return "private" if d.get("is_private") else "channel"


def norm_conversation(raw, names=None):
    """`users.conversations` 的一列 → 面板要的形狀。認不得的直接丟掉（回 None）。"""
    d = _dict(raw)
    cid = _s(d.get("id"), 32)
    if not CHANNEL_RE.match(cid):
        return None
    kind = conversation_kind(d)
    if kind == "im":
        uid = _s(d.get("user"), 32)
        name = _dict(_dict(names).get(uid)).get("name") or uid or "（未知的人）"
    else:
        name = _s(d.get("name"), NAME_MAX) or cid
    return {"id": cid, "kind": kind, "name": _s(name, NAME_MAX),
            "user": _s(d.get("user"), 32) if kind == "im" else "",
            "topic": _s(_dict(d.get("topic")).get("value"), SNIPPET_MAX)}


def norm_user(raw):
    d = _dict(raw)
    uid = _s(d.get("id"), 32)
    if not USER_RE.match(uid):
        return None
    profile = _dict(d.get("profile"))
    name = (_s(profile.get("display_name"), NAME_MAX) or _s(profile.get("real_name"), NAME_MAX)
            or _s(d.get("name"), NAME_MAX) or uid)
    # 頭像刻意不取（`image_48` 等）：那是外部網址，自動載入會把「Leon 正在看誰」
    # 送到外站，而且 CSP 的 img-src 'self' data: 會擋。前端用首字＋底色。
    return {"id": uid, "name": name, "bot": bool(d.get("is_bot"))}


def norm_message(raw, self_id=""):
    """一則訊息 → 面板要的形狀。**回應裡沒有任何網址欄位。**

    附件只留檔名與大小：`url_private`／`thumb_*` 都要 Bearer token 才拿得到
    （PANEL-SLACK-CHAT.md §2.7-9），前端的 `<img src>` 帶不了，而把 token 放進網址
    是絕對不做的事。unfurl 只留標題與服務名，不留 `image_url`——自動載圖等於把 IP 與
    「此刻在看哪一則」送給任意第三方。
    """
    d = _dict(raw)
    ts = _ts(d.get("ts"))
    if not ts:
        return None                       # ts 是去重與游標的鍵；認不出來的那則不要
    user = _s(d.get("user"), 32)
    if not USER_RE.match(user):
        user = ""
    text = _s(d.get("text"), TEXT_MAX)
    subtype = _s(d.get("subtype"), 40)
    return {
        "ts": ts,
        "user": user,
        "bot": "" if user else _s(d.get("bot_id"), 32),
        "text": text,
        "subtype": subtype,
        "broadcast": subtype == "thread_broadcast",     # 見檔案上方：不是 reply_broadcast
        "thread_ts": _ts(d.get("thread_ts")),
        "reply_count": max(0, _int(d.get("reply_count"))),
        "latest_reply": _ts(d.get("latest_reply")),
        "edited": bool(_dict(d.get("edited")).get("ts")),
        "mine": bool(self_id) and user == self_id,
        "mention": bool(self_id) and f"<@{self_id}>" in text,
        "reactions": [r for r in (_reaction(x) for x in _list(d.get("reactions"))[:20]) if r],
        "files": [f for f in (_file(x) for x in _list(d.get("files"))[:10]) if f],
        "unfurls": [a for a in (_unfurl(x) for x in _list(d.get("attachments"))[:5]) if a],
    }


def _reaction(raw):
    d = _dict(raw)
    name = _s(d.get("name"), 64)
    return {"name": name, "count": max(0, _int(d.get("count")))} if name else None


def _file(raw):
    """**只有檔名與大小**。任何 `url_private`／`url_private_download`／`thumb_*` 一律不帶出去。"""
    d = _dict(raw)
    if not d:
        return None
    return {"name": _s(d.get("name") or d.get("title"), NAME_MAX) or "（無檔名）",
            "size": max(0, _int(d.get("size")))}


def _unfurl(raw):
    """連結預覽：**只有文字**。沒有 image_url、沒有 thumb_url、沒有 from_url、沒有 title_link。"""
    d = _dict(raw)
    title = _s(d.get("title"), NAME_MAX)
    service = _s(d.get("service_name"), NAME_MAX)
    text = _s(d.get("text"), SNIPPET_MAX)
    if not (title or service or text):
        return None
    return {"title": title, "service": service, "text": text}
