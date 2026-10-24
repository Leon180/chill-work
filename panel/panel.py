#!/usr/bin/env python3
"""辦公室面板：一個畫面看完所有 session，點下去就進 Claude Code 自己的輸入框。

## 設計上的三個硬決定

**① 唯讀 + 一組封閉動作。**
可見性是唯讀的；寫入是**列舉出來的固定幾條**，`do_POST()` 裡一條一個 `elif`，
每一條的 id 都先過 `_valid_id()`（8 碼十六進位）：
`attach` / `close` / `stop` / `tell` / `wake` / `respawn` / `note` / `rm` / `restore/run` / `board/refresh`。
（`rm` 是 2026-09-11 起才有的；不可逆，所以另有強認證守門，見 panel_remove.py。）
**不做通用指令 API。** 面板能執行任意指令的那一刻，瀏覽器就變成本機的 shell，
而任何你造訪的網站都能 POST 到 127.0.0.1。最壞情況必須是「開了一個終端機」，
不是「執行了什麼」。（同 `verify.py` 的封閉述詞原則。）

**要加第 N+1 條寫入，驗證強度不能比現有的低。** `attach` 的 id 會被塞進
AppleScript 字串，所以那條線的驗證是整組動作的下限，不是它自己的特例。

**② 輸入沿用 Claude Code 自己的框，不自製。**
`claude attach <id>` 給的是真的輸入框——權限提示能用手機核可、peek panel、
斜線指令全都在。自製輸入框接不到那些，而且會變成第二個要維護的介面。
附帶好處：`attach` 會把 `stopped` 的 session **叫回 agent view**
（2026-09-07 實測：`state: stopped → working`）。

**③ 只畫已經驗證過是對的訊號。**
被刻意排除的兩個，每一個都曾經騙過人：
  - `fan` 裡的 todo —— 完成的會被移出，`0/9` 是「還剩 9 項」不是「0% 完成」
  - `pid` —— 指向共用的 `bg-spare`，不是 session 自己的行程
**可愛會讓人更相信它，所以錯的訊號在這裡的傷害比在純文字清單裡大。**

⚠️ **2026-09-08 更正：`done` 原本也在這張排除清單上，理由是「只代表 agent loop
正常結束」（實測 `ccea6efd`：done、34,398 tokens、零 commit）。那個理由只證明了
「done ≠ 做完了」，不是「done 不該出現」——而把它整個排掉的代價是：worker 一交件
就從板子上消失，連它交件時要人裁示的問題一起消失**（實測 `cc817c9b`：done，
自報 `7 gaps found (G1/G5 critical)`，泡泡裡是「G1/G5 要不要開單修」，
而 Leon 的畫面上什麼都沒有）。

所以做法不是排除，是**換一個講得出來源的說法**：`done` 在畫面上叫「交件待看」，
意思是「它不再動了，等你看」——不是「它做完了」。它照樣掛 🎒（未提交／未推）
與 ❌（近 48h 失敗過），那兩個訊號本來就是用來拆穿自報的。
"""
import html
import ipaddress
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# ── 與 dispatch 的耦合，明寫在這裡 ─────────────────────────
# 這個面板**不是獨立的**：它讀的是 dispatch skill 算出來的狀態
# （capacity.py 的容量與評審頻寬、inbox.py 的 blocked/working/stopped 分類）。
# 分成兩個 repo 是因為它們的變動節奏不同——面板是外觀與互動，
# dispatch 是編排邏輯——但**耦合是真的，不要假裝它獨立**。
#
# 找不到 dispatch 時直接失敗，不要退化成「畫得出來但數字是空的」——
# 那正是這支檔案一路在對抗的東西。
# realpath（DESIGN-release-deploy R4）：經由 ~/.chill-work/current-<實例> 連結啟動時，abspath 會跟著連結走——
# 切換版本後才 import 的模組就會從新版載入，同一個行程新舊混跑。realpath 把整個行程釘在啟動時那一版。
DISPATCH = os.environ.get("DISPATCH_DIR") or os.path.normpath(
    os.path.join(os.path.dirname(os.path.realpath(__file__)), os.pardir, "dispatch"))
if not os.path.isdir(DISPATCH):
    sys.exit(f"找不到 dispatch skill：{DISPATCH}\n"
             f"用 DISPATCH_DIR=<path> 指定，或先安裝 example-org/orchestrator。")
sys.path.insert(0, DISPATCH)
import capacity          # noqa: E402
import inbox             # noqa: E402

import panel_import      # noqa: E402  自訂匯入（第二個素材根、寫入端點）
import panel_inbox       # noqa: E402  訊息還在等牠讀／看起來在工作其實停了（唯讀；見 panel_inbox.py）
import panel_next_action  # noqa: E402  交件的 NEXT_ACTION.json 判定（只跑 check、不執行；見該檔）
import panel_liveness    # noqa: E402  背景喚醒偵測（唯讀、有快取）
import panel_notes       # noqa: E402  個人便條紙（完全不碰 Claude）
import panel_decisions   # noqa: E402  決策收件匣（orchestrator 寫、Leon 在面板回覆；見 ADR-0021）
import panel_mail        # noqa: E402  報告檢視：指標倉（orch-mail）＋段落評論（見該檔）
import panel_orch        # noqa: E402  orchestrator 入口（登記檔、狀態；見 ORCH-ENTRY.md）
import panel_load        # noqa: E402  系統負載分整台電腦／目前 orchestrator（見該檔）
import panel_release     # noqa: E402  版本與 release 切換（DESIGN-release-deploy §7；見該檔）
import panel_instance    # noqa: E402  多 orchestrator 實例：只畫本實例的 worker（見該檔）
import panel_default_pick  # noqa: E402  伺服端預設角色組合（多實例共用；見該檔）
import open_items        # noqa: E402  未結案清單（卡在誰／下一步／停滯；純函式，見該檔）
import panel_respawn     # noqa: E402  respawn 按鈕（檢查全在 orch.sh 那邊）
import panel_remove      # noqa: E402  claude rm（強認證：未推就拒、打字確認、不刪 orchestrator）
import panel_restore     # noqa: E402  全部復原：預覽（零副作用）
import panel_restore_run  # noqa: E402  全部復原：執行（只做預覽列過、而且現在仍成立的動作）
import panel_resources   # noqa: E402  每個 session 的 CPU／RSS／token（唯讀；見 RESOURCE-TELEMETRY.md）
import panel_close_sweep        # noqa: E402  結案盤點：可結案的 session＋依據（唯讀；見 PANEL-CLOSE-SWEEP.md）
import panel_close_sweep_close  # noqa: E402  結案盤點的批次結案（只寫結案帳本）
import panel_term_auto   # noqa: E402  worker 分頁第一次打開就自動連線：此刻行程在跑（唯讀）
import slack_source      # noqa: E402  Slack 唯讀（PANEL_SLACK=1 才啟用；見 PANEL-SLACK-P1.md）
import tracking          # noqa: E402  任務自動追蹤（預設關；見 TRACKING.md）
import tracking_bus      # noqa: E402  追蹤事件 → 事件匯流（orchestrator/event_bus.py）＋「等你回」投影
import progress          # noqa: E402  任務進度（跟著追蹤的開關；見 TRACKING.md「任務進度」）
import term              # noqa: E402  嵌入式終端（另一個 port／origin，見 TERMINAL.md）

TOKEN = secrets.token_urlsafe(16)

# ── DNS rebinding ────────────────────────────────────────
# 只綁 127.0.0.1 **擋不住** DNS rebinding：攻擊者的 `evil.com`（TTL 0）第二次解析回
# 127.0.0.1 之後，瀏覽器認為 `http://evil.com:8787/` 與這個面板**同源**——
# 同源判準是 hostname 不是 IP。於是那個頁面 `fetch('/')` 讀得到 HTML，
# 而 **TOKEN 就寫在 HTML 裡**（panel.html 的 `const TOKEN`），
# 之後每一個 POST 都是帶著正確 token 的合法請求。
#
# 唯一擋得住的是**看瀏覽器送來的 `Host`**：rebinding 之下它是 `evil.com:8787`，
# 不是 `127.0.0.1:8787`。這一道要蓋在 **GET 也蓋在 POST**——
# 只擋 POST 沒有用，因為 token 是從 GET / 洩出去的。
PORT = int(os.environ.get("PANEL_PORT", "8787"))
ALLOWED_HOSTS = frozenset({
    f"127.0.0.1:{PORT}", f"localhost:{PORT}", f"[::1]:{PORT}",
    # 沒有 Host 的 HTTP/1.0 請求不會是瀏覽器發的（瀏覽器一律送 Host），
    # 但 curl / 腳本會。這裡不放行空值：本機腳本自己帶 Host 就好。
})

# 嵌入式終端：本機預設開啟，`PANEL_TERMINAL=0` 可明確關閉。它讓瀏覽器能打字進 `claude attach`，
# 而 Claude Code 裡 `!` 就是 bash。這個本機工具依 Leon 的工作習慣預設啟用；
# 需要唯讀面板時必須用 `PANEL_TERMINAL=0` 明確關閉，殘餘風險見 TERMINAL.md §2.4。
TERM_ENABLED = os.environ.get("PANEL_TERMINAL", "1") != "0"
TERM_PORT = int(os.environ.get("PANEL_TERM_PORT") or PORT + 1)

# ── Content-Security-Policy ───────────────────────────────────────────
# 為什麼現在加（PANEL-SLACK-CHAT.md §4.2）：面板接下來要顯示 Slack 訊息——那是公司任何人、
# 任何 bot、任何被 unfurl 的網站標題都寫得進來的不可信內容；而面板同源打得到
# /api/tell、/api/wake、/api/rm。沒有 CSP 時，一個 XSS 不只能指揮 session，
# 還能把讀到的訊息 fetch 到外站。PANEL-XSS-AUDIT.md §8-2 早就把這條列為建議。
#
# **這一版刻意還留著 `script-src 'unsafe-inline'`。** panel.html 裡還有一塊
# 1,385 行的內嵌 <script>（1059–2444），要搬成 /js/*.js 才拿得掉那個關鍵字。
# 那是全 repo 最熱檔案上的大 diff（24 小時內 8 個 commit 動過 panel.html，
# 而且當下還有別的 session 在改），所以排成第二步，不跟這一版綁在一起。
#
# 先上的這幾條**都不依賴**搬 script，擋掉的正是這次真正要防的事：
#   connect-src 'self'   → XSS 讀到的 Slack 訊息送不出去
#   img-src 'self' data: → 追蹤像素帶不走 IP 與「此刻正在讀哪一則」
#   frame-ancestors      → 既有的 TERMINAL.md R16（面板自己沒有防框）
#   object-src/base-uri/form-action → 順手關掉的老路
def _csp(local):
    """面板頁的 CSP。

    `local`：對方是不是本機。右欄的常駐終端 iframe **只有本機層畫得出來**
    （見 do_GET 的 layer），所以遠端層直接 `frame-src 'none'`——
    與「遠端層連終端的 port 都不給」同一個判斷，不是多寫一份。
    """
    if local and TERM_ENABLED:
        frame_src = f"frame-src http://127.0.0.1:{TERM_PORT} http://localhost:{TERM_PORT}"
    else:
        frame_src = "frame-src 'none'"
    return "; ".join((
        "default-src 'self'",
        "script-src 'self' 'unsafe-inline'",   # 第二步：搬完內嵌 script 後拿掉 'unsafe-inline'
        "style-src 'self' 'unsafe-inline'",    # 刻意保留，理由見 PANEL-SLACK-CHAT.md §6.0
        "connect-src 'self'",
        "img-src 'self' data:",
        frame_src,
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'self'",          # 不是 'none'：#resource-search 是真的 <form>，'none' 會擋掉它的送出
        "frame-ancestors 'self'",
    ))


# orchestrator 入口：**預設開**，`PANEL_ORCH_ENTRY=0` 關掉。
#
# ⚠️ **2026-09-16 起這個開關不再管任何 UI 區塊。** 右欄頂部那塊 orchestrator 專屬面板
# （狀態卡片＋跟牠說話＋在右欄開終端）已經移除——右欄第一格從 `b4a20de` 起預設就是
# orchestrator 的嵌入式終端，那塊卡片講的是終端裡看得到的同一件事。移除的原委與
# 「原本能做的事移除後改用什麼做」寫在 `ORCH-ENTRY.md` 開頭的移除註記。
#
# 為什麼預設開：Leon 2026-09-12 要的就是這件事（「work panel 上的人可以做所有
# orchestrator 的功能」），而面板今天只綁 127.0.0.1、剛結束的 XSS 稽核也沒找到
# 遠端可觸發的 XSS（🟡 那是別人的結論，我沒有重跑）。
#
# 為什麼還是留一個開關：它讓**面板 origin 上的 JS 拿得到 orchestrator 的 id、
# 連得上它的終端、寫得進它的 inbox**——而 orchestrator 的工作就是開新 session。
# 威脅模型與這個取捨寫在 TERMINAL.md §2.5。**關掉時消失的是這四件事**：
#   1. `GET /api/orch/primary` 與 `POST /api/orch/tell` → 404
#   2. 嵌入式終端的放行清單**不再包含** orchestrator（`_term_allowed_ids()`，
#      回到只有「板上未結案」）——面板連不上 orchestrator 的終端
#   3. 自動連線的放行清單是空的（`_term_orchestrator_ids()`）——右欄第一格不常駐
#   4. 前端拿不到 primary，右欄第一格空著並講出理由（panel.html 的 `ORCH_ENTRY`）
# 保護（不刪、不停、不叫回、不喚醒、不進復原批次、不結案）與開關無關，一律成立。
ORCH_ENTRY_ENABLED = os.environ.get("PANEL_ORCH_ENTRY", "1") != "0"

_cache = {"at": 0.0, "data": None}
_lock = threading.Lock()
CACHE_TTL = 3.0          # `claude agents --json` 要 1–3 秒，別讓輪詢疊起來


def _says(jid, limit=1):
    """撈這支 session 最近說的幾句短話，給頭上的思考泡泡用。

    **只對活動中的貓呼叫。** 每支 transcript 動輒數 MB，24 隻全讀會讓
    3 秒的更新週期變成十幾秒——那會把「即時看到在發生什麼」這件事本身弄壞。
    活動中的通常只有 1–3 隻，成本可以接受。

    取的是**最後一則 assistant 文字**裡的短句：去掉程式碼區塊與表格，
    留 4–46 字的行。太長的塞不進泡泡，太短的（`ok`、`是`）沒有資訊。
    """
    try:
        msgs = inbox.last_messages(jid, 1)
    except (OSError, ValueError):
        return []
    if not msgs:
        return []
    out, in_code = [], False
    for line in msgs[0].splitlines():
        t = line.strip()
        if t.startswith("```"):
            in_code = not in_code
            continue
        if in_code or not t or t.startswith(("|", ">", "#")):
            continue
        t = t.lstrip("-*0123456789. ").strip()
        if 4 <= len(t) <= 46:
            out.append(t)
    return out[-limit:]


# 歷史紀錄的快取。**鍵是「檔案大小」不是時間**——transcript 只會往後 append，
# 大小沒變就代表沒有新內容，不必重解。
#
# 不做 localStorage：transcript 本來就是本機檔案，前端存一份只是多一層會失效的
# 東西去解一個不存在的問題（Leon 2026-09-07 指出）。
# 真正的成本是解析 5.9MB 的 jsonl，那該由後端快取，而且它天生知道何時失效。
_hist = {}
_hist_lock = threading.Lock()
HIST_KEEP = 120          # 每支 session 最多留這麼多則，避免 23 支把記憶體吃光


def _tool_summary(block):
    """把一次工具呼叫壓成一行。**不放完整輸入**——一次 Write 的 input 可以是整個檔案，
    塞進歷史會把真正的對話淹掉。要看細節去 `claude attach`。"""
    name = block.get("name") or "tool"
    inp = block.get("input") or {}
    if not isinstance(inp, dict):
        return name, ""
    for key in ("command", "file_path", "path", "pattern", "query", "url", "prompt"):
        if key in inp and isinstance(inp[key], str):
            v = " ".join(inp[key].split())
            return name, (v[:96] + "…") if len(v) > 96 else v
    return name, ""


def _load_history(jid):
    """回 (訊息清單, 是否被截斷)。最新的在最後。

    **要貼近 Claude Code 的畫面就不能只有 assistant 的文字**——
    你問了什麼、它做了哪些工具呼叫，才是判斷「它到底做了沒」的依據。
    所以三種都收：user 的真實輸入、assistant 的文字、工具呼叫的一行摘要。

    **刻意不收 tool_result**：一次 Bash 的輸出可以是幾十 KB，
    塞進來會把對話本身淹掉，而它們幾乎都能從 assistant 後續的敘述看出來。
    """
    path = (inbox._job(jid) or {}).get("linkScanPath") or ""
    if not path or not os.path.exists(path):
        return [], False
    size = os.path.getsize(path)
    with _hist_lock:
        c = _hist.get(jid)
        if c and c["size"] == size:
            return c["msgs"], c["truncated"]
    msgs, truncated, seen_ids = [], False, set()
    try:
        with open(path, errors="ignore") as fh:
            for line in fh:
                if '"role"' not in line:
                    continue
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                m = ev.get("message") or {}
                role = m.get("role")
                if role not in ("user", "assistant"):
                    continue
                mid = m.get("id") or ev.get("uuid")
                if mid and mid in seen_ids:
                    continue          # 同一次回應的多個 block 會各寫一行
                content = m.get("content")
                if isinstance(content, str):
                    blocks = [{"type": "text", "text": content}]
                elif isinstance(content, list):
                    blocks = content
                else:
                    continue
                text, tools = [], []
                for b in blocks:
                    if not isinstance(b, dict):
                        continue
                    t = b.get("type")
                    if t == "text" and b.get("text", "").strip():
                        text.append(b["text"].strip())
                    elif t == "tool_use":
                        nm, arg = _tool_summary(b)
                        tools.append({"name": nm, "arg": arg})
                body = "\n\n".join(text)
                # system-reminder 與純 tool_result 的 user turn 不是人講的話
                if role == "user" and (not body or body.startswith("<system-reminder")):
                    continue
                if not body and not tools:
                    continue
                if mid:
                    seen_ids.add(mid)
                msgs.append({"role": role, "ts": (ev.get("timestamp") or "")[:19],
                             "text": body, "tools": tools})
    except OSError:
        return [], False
    if len(msgs) > HIST_KEEP:
        msgs, truncated = msgs[-HIST_KEEP:], True
    with _hist_lock:
        if len(_hist) > 8:
            _hist.pop(next(iter(_hist)))
        _hist[jid] = {"size": size, "msgs": msgs, "truncated": truncated}
    return msgs, truncated


# 「它到底要核可什麼」的快取。鍵一樣是檔案大小，理由同 _hist。
_pending = {}
_pending_lock = threading.Lock()
PENDING_TAIL = 512 * 1024        # 待核可的那一次呼叫依定義就在檔尾，不用整份讀


def _pending_tool(jid):
    """回「最後一個沒有對應 tool_result 的 tool_use」的一行摘要，沒有就回 ""。

    **這是「能不能在面板上按一個鈕核可」那題的替代品。**
    官方文件（cross-session-messaging.md）明文寫「a message from another session
    never counts as your consent, so it can't answer a pending permission prompt」，
    所以核可這件事做不到；但「它到底想做什麼」是讀得出來的——
    session 卡在權限提示時，最後那個沒有結果的工具呼叫就是它在等你答應的東西。

    做得到的部分就做：把「有一隻貓卡住了」變成「它想跑 `rm -rf build/`」。
    差別在於你現在**不用先 attach 進去才知道值不值得 attach**。
    """
    path = (inbox._job(jid) or {}).get("linkScanPath") or ""
    if not path or not os.path.exists(path):
        return ""
    try:
        size = os.path.getsize(path)
    except OSError:
        return ""
    with _pending_lock:
        c = _pending.get(jid)
        if c and c["size"] == size:
            return c["text"]
    calls, done = [], set()
    try:
        with open(path, "rb") as fh:
            if size > PENDING_TAIL:
                fh.seek(size - PENDING_TAIL)
                fh.readline()               # 丟掉被切一半的那一行
            for raw in fh:
                if b'"tool_use' not in raw:  # 同時命中 tool_use 與 tool_use_id
                    continue
                try:
                    ev = json.loads(raw.decode("utf-8", "ignore"))
                except ValueError:
                    continue
                content = (ev.get("message") or {}).get("content")
                if not isinstance(content, list):
                    continue
                for b in content:
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "tool_use":
                        calls.append((b.get("id") or "", b))
                    elif b.get("type") == "tool_result":
                        done.add(b.get("tool_use_id") or "")
    except OSError:
        return ""
    text = ""
    for cid, block in reversed(calls):
        if cid and cid not in done:
            name, arg = _tool_summary(block)
            text = f"{name}: {arg}" if arg else name
            break
    with _pending_lock:
        if len(_pending) > 16:
            _pending.pop(next(iter(_pending)))
        _pending[jid] = {"size": size, "text": text}
    return text


def history(jid, before=None, n=8):
    """往上捲的分頁。`before` 是上一批最舊那則的索引；不給就從最新開始。"""
    msgs, truncated = _load_history(jid)
    end = len(msgs) if before is None else max(0, int(before))
    start = max(0, end - n)
    return {
        "messages": [dict(m, idx=start + i) for i, m in enumerate(msgs[start:end])],
        "has_more": start > 0,
        "oldest_idx": start,
        "total": len(msgs),
        "truncated_at_source": truncated,
    }


# ── 族群 ────────────────────────────────────────────────
# **族群是「這一群人現在跟你的關係」，不是 session 的 state 字面值。**
# 這一層之所以要存在：`_snap()` 原本只組三個桶，判準直接寫死成 state 的字面值
# （working / blocked / stopped），於是 **`done` 不屬於任何一桶**——
# worker 一交件就從板子上消失。最糟的個案是帶著要人裁示的問題交件的那些：
# 問題跟著貓一起不見，而畫面上看起來像「都處理完了」。
#
# 加一個場景解不掉這件事（`night/scene.json` 自己就寫著「場景只管背景與邊界」），
# 缺的是「這個場景顯示哪一群」。族群是那個缺掉的名詞。
GROUP_WORKING = "working"       # 在跑
GROUP_WAITING = "waiting"       # 等你回答（提問或權限）
GROUP_STOPPED = "stopped"       # 被停下
GROUP_DELIVERED = "delivered"   # 交件待看：state=done 且**未**結案
GROUP_CLOSED = "closed"         # 已結案：在 inbox.closed() 帳本裡
GROUPS = (GROUP_WORKING, GROUP_WAITING, GROUP_STOPPED, GROUP_DELIVERED, GROUP_CLOSED)

# 交件待看的時間窗。**為什麼一定要有窗**：2026-09-08 實測 80 支 done、其中
# 0 支結案，全部倒進咖啡廳等於一次湧進 80 隻——「什麼都標記」與「什麼都不標記」
# 的訊號量一樣，都是零。48 小時內是 19 支，那是看得完的量。
#
# ⚠️ **被窗擋掉的必須數出來給人看**（見 `_snap()` 回傳的 `groups.delivered_hidden`）。
# 靜默截斷會讓人以為「剩下的都看完了」，那正是這一整輪在修的那個錯，
# 只是換成由我們自己製造。
DELIVERED_WINDOW_H = float(os.environ.get("PANEL_DELIVERED_WINDOW_H") or 48)


def _mark_dispatcher(rows):
    """標出每支 session 是哪一個 orchestrator 派的。來源：共用意向書的 `dispatched_by`。

    v1 與 v2 共用同一個 fleet（`~/.claude/jobs`、`sessions/`、`claude agents` 都是 runtime
    擁有的，隔離不了），所以**兩邊的板子長得一樣**——分得出誰是誰派的，靠的是這個欄位，
    不是兩個網頁。

    ⚠️ **缺鍵不等於缺資料。** v1 比 `dispatched_by` 早存在，它派的那些意向書裡沒有這個 key，
    所以「有這筆意向書但沒這個 key」＝ v1。但「整筆意向書都不在」是另一回事（手動起的、
    意向書機制之前派的），那要回 None —— 一律當 v1 會把來源不明的東西講成有來源。
    """
    book = inbox.intents() or {}
    by_prefix = {k[:8]: v for k, v in book.items() if isinstance(v, dict)}
    for r in rows:
        rec = by_prefix.get(str(r["id"])[:8])
        r["by"] = None if rec is None else (rec.get("dispatched_by") or "v1")


# 面板畫的是 **worker**。orchestrator 自己也登記在 `~/.claude/jobs/`（它就是一支
# background session），所以不排掉的話它會把自己畫成一隻貓——Leon 2026-09-08 指出。
#
# ⚠️ 判準用**明寫的登記檔**，不用推論。試過但不採用的三種：
#   - 「意向書裡沒這筆」→ 手動起的 session 也沒有，會連真工作一起藏掉
#     （`_mark_dispatcher` 的 docstring 已經說過這個坑）
#   - 「cwd 等於 orchestrator home」→ 派去修 orchestrator 自己的 worker 也會中
#   - 「名字含 orchestrator」→ 字串比對，改個名字就失效且不出聲
# 檔案不存在＝不排除任何東西，回到今天的行為；壞掉的方向是「多畫一隻」不是「少畫一隻」。
#
# 2026-09-12：解析搬到 `panel_orch.py`，因為 orchestrator 入口要的不只是 id 集合
# （還要註解、要分「寬鬆給保護用／嚴格給授權用」兩種）。**這裡的語意一個字都沒變**：
# `_orchestrator_ids()` 仍是那個寬鬆集合，仍然只用在排除與拒絕。
ORCH_REGISTRY = panel_orch.REGISTRY


def _orchestrator_ids():
    """讀登記檔，回 orchestrator 自己的 session 短 id 集合。一行一個，`#` 起頭是註解。

    **寬鬆解析**（壞行也算一個 id）。用途是排除與拒絕，多認一個的方向是安全的。
    要放行嵌入式終端用的是 `panel_orch.attachable_ids()`——那邊嚴格，理由見該檔。

    多實例（2026-10-03）：再併上**所有實例**的 orchestrator——別的實例的 orchestrator
    也不能從這個面板被 stop／rm。只會多認，不會少認。
    """
    return panel_orch.ids() | panel_instance.all_orchestrator_ids()


class _OrchSources:
    """orchestrator 的證據來源。同 `_RestoreSources`：用 lambda 在呼叫時才查名字，
    測試 mock 掉 `inbox.*` 才會生效。

    2026-09-16 只剩 `agents`：原本還有 `job`／`stale_hours`，那是右欄頂部那塊
    orchestrator 卡片要畫 transcript 與閒置時數用的，卡片已移除（見 ORCH_ENTRY_ENABLED）。
    `panel_orch.primary()` 與 `_term_session_ended()` 都只問 `claude agents`。"""
    agents = staticmethod(lambda: inbox._agents_all())


def _refuse_orchestrator(sid, what):
    """回拒絕訊息，或 ""（不是 orchestrator，放行）。

    ⚠️ **這一道要在伺服器端**，不是把前端按鈕藏起來。入口出現之後，
    orchestrator 的 id 第一次變成瀏覽器手上拿得到的東西（`GET /api/orch` 就會給），
    所以「按鈕看不到」不再等於「碰不到」。
    """
    if str(sid)[:8] in _orchestrator_ids():
        return f"拒絕：{sid} 是 orchestrator，面板不對它做「{what}」。"
    return ""


# ── 本機層 vs 遠端層（Leon 2026-09-12 定的界線）───────────
# 面板的最終目標是電腦與手機都能用。界線**現在就定**，不要等到接上 Tailscale 才回頭補。
#
#   本機層：只准 127.0.0.1，將來也不對手機開放。判準是「會不會開出新行程」——
#           嵌入式終端等於本機 shell（attach 畫面裡 `!` 就是 bash），
#           而 attach／stop／rm／respawn／wake 每一條都 fork 一支指令出去。
#   遠端層：看狀態、看動態、跟牠說話、核可、便條、全部復原的**預覽**。
#
# **全部復原的執行（`/api/restore/run`）是本機層。** 它會跑 `orch.sh --respawn`／
# `dispatch.sh --wake`（開行程）。原本的界線文字把「全部復原」整個列在遠端層，
# 與判準矛盾；Leon 2026-09-14 裁示照判準：遠端（將來的手機）**只能看預覽**
# （`GET /api/restore/preview`，零副作用），執行只收本機來源。
# `/api/board/refresh` 界線沒列到，它會逐 worktree 打 `gh` 打四分鐘，依判準放本機層。
#
# 現在只綁 127.0.0.1，所以這一道**今天不會擋掉任何東西**。仍然要寫，理由是
# 「綁定位址」與「授權判準」是兩件事：哪天有人為了手機把 bind 改成 0.0.0.0
# 或在前面擺一個反向代理，這一道是唯一還站著的。
LOCAL_ONLY_POSTS = frozenset({
    "/api/attach", "/api/stop", "/api/rm", "/api/respawn", "/api/wake",
    "/api/restore/run", "/api/board/refresh",
    # 釘選／停止追蹤 PR／issue：加一條＝之後每一輪都對 GitHub 開 `gh` 行程（2026-09-15，TRACKING.md「手動釘選」）
    "/api/tracking/pin", "/api/tracking/unpin",
    # 切換 release：會開 chill_release.py 行程、重啟面板與 hwmon（DESIGN-release-deploy §7）
    "/api/releases/switch",
})

# Slack 的封閉動作集合。名單在 panel.py 這一層**再列一次**（slack_actions.py 裡也有一份）
# 不是重複：這一份決定「路由存不存在」，那一份決定「參數合不合法」。
# 想加第五條的人，兩個地方都要動——那正是我們希望它有的摩擦。
SLACK_ACTIONS = frozenset({"watch", "read", "token", "poll"})


def _is_loopback(addr):
    """對方的位址是不是本機。`ipaddress` 而不是字串比對——`::ffff:127.0.0.1`
    （IPv4-mapped）與 `127.0.0.2` 都是 loopback，字串白名單兩個都會漏。"""
    try:
        return ipaddress.ip_address(str(addr).split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def _settled_row(jid, agent, job, risk_reader=inbox._at_risk):
    """交件與結案兩群共用的一列。兩邊的來源都不是 `inbox.<桶>()`——那三個桶
    只認 working / blocked / stopped，`done` 與「已結案」在它們之外，所以這裡
    直接從 `claude agents --json --all` 那一份加上 job state 自己組。"""
    return {
        "id": jid,
        "name": (agent.get("name") or job.get("name") or jid),
        "tokens": job.get("tokens") or 0,
        "detail": (job.get("detail") or "").strip(),
        "stale_h": inbox._stale_hours(job.get("updatedAt")),
        "risk": risk_reader(job.get("worktreePath") or ""),
    }


def _settled(closed, agents, risk_reader=inbox._at_risk):
    """把 `done` 與「已結案」這兩群組出來。回 (交件待看, 已結案, 被窗擋掉的, 查無此貓的)。

    分界只有一條、而且是**人做的決定**：在 `inbox.closed()` 帳本裡的就是已結案，
    不在的就還在等人看。刻意不用「很久沒動就當作結案」那種推論——
    那會把「我還沒看」講成「我看完了」，而這支面板整個賣點是不製造假訊號。

    ⚠️ **已結案不限於 `done`。** 帳本裡目前 13 筆有 blocked 與 stopped
    （2026-09-08 實測），它們原本被三個桶各自 `continue` 掉、同樣從板子上消失。
    現在一律進已結案那一群，所以「結案」在畫面上真的是「走到另一個場景去」。

    ⚠️ **算不出年齡的一律當成窗外。** `updatedAt` 缺值時是「不知道多久」，
    不是「很新」——把不知道的當成新的，就是拿沉默當證據。
    """
    delivered, archive, hidden, missing = [], [], [], []
    by_id = {str(a.get("id") or ""): a for a in (agents or [])}

    for jid, rec in (closed or {}).items():
        agent = by_id.get(jid)
        if agent is None:
            # 帳本有、`claude agents --all` 沒有＝那支已經被刪掉（`claude rm`）。
            # 畫不出來，但**數得出來**，所以往上報而不是靜靜跳過。
            missing.append(jid)
            continue
        row = _settled_row(jid, agent, inbox._job(jid) or {}, risk_reader)
        row.update(pose="archive", group=GROUP_CLOSED, says=[],
                   closed_at=(rec or {}).get("at") or "",
                   closed_reason=(rec or {}).get("reason") or "",
                   note="已結案：" + ((rec or {}).get("reason") or "（沒寫理由）"))
        archive.append(row)

    for agent in (agents or []):
        jid = str(agent.get("id") or "")
        if str(agent.get("state")) != "done" or jid in (closed or {}):
            continue
        row = _settled_row(jid, agent, inbox._job(jid) or {}, risk_reader)
        age = row["stale_h"]
        if age is None or age > DELIVERED_WINDOW_H:
            hidden.append({"id": jid, "name": row["name"], "stale_h": age})
            continue
        # ⚠️ **交件的貓刻意不給 says（＝不出泡泡）。** 第一版給了，截圖一看就知道
        # 為什麼不行：19 個泡泡在下緣連成一整條字牆，一句都讀不到，
        # 而且蓋掉了交件檯與每一隻的 📬。泡泡的設計目的是「進行中的貓偶爾說一句」，
        # 一整群同時說話就不是訊號了。最後一句改放進 note，側邊欄一點就看得到。
        last = ([x for x in _says(jid) if x] or [""])[-1]
        row.update(pose="deliver", group=GROUP_DELIVERED, says=[],
                   note=("交件了，等你看。看完按「標記結案」牠就會走到已結案場景"
                         + (" ／ 最後一句：" + last if last else "")))
        delivered.append(row)

    delivered.sort(key=lambda r: (r["stale_h"] if r["stale_h"] is not None else 1e9))
    archive.sort(key=lambda r: r.get("closed_at") or "", reverse=True)
    hidden.sort(key=lambda r: (r["stale_h"] if r["stale_h"] is not None else 1e9))
    return delivered, archive, hidden, missing


# registry 說「沒在動」、但活體訊號說在跑時，**改畫成工作中**的那幾群。
# 已結案不在內：結案是人做的決定，不是活體主張，所以只掛 `waking`、不搬家。
_WAKE_PROMOTES = (GROUP_STOPPED, GROUP_DELIVERED, GROUP_WAITING)


def _process_signals(row, agent, registered, ps_error):
    """「這支現在有沒有行程」的每一個證據，一條一句。空清單＝三個訊號都說沒有。

    三個訊號取聯集（有一個說有就算有），方向是**寧可少給一個 respawn 鈕**：
    `pid`（respawn.py 自己的第 2 道就看它）、`~/.claude/sessions/` 登記檔
    （`dispatch.sh --tell` 用它判斷有沒有行程）、背景喚醒。
    ps 讀不到時無法證明「沒有 --resume 行程」，所以也算一條。
    """
    signals = []
    if agent.get("pid"):
        signals.append(f"pid={agent.get('pid')}")
    if str(row["id"])[:8] in registered:
        signals.append("~/.claude/sessions 有它的登記檔")
    if row.get("waking"):
        signals.append("背景喚醒中（" + row["waking"]["why"] + "）")
    if ps_error:
        signals.append("讀不到行程表，無法確認沒有 --resume 行程：" + ps_error)
    return signals


def _liveness(rows, agents):
    """補上背景喚醒與行程訊號。回 (新的 rows, ps 錯誤訊息)。不改動傳進來的 rows。"""
    by_id = {str(a.get("id") or ""): a for a in (agents or [])}
    meta = []
    for r in rows:
        if r["group"] == GROUP_WORKING:
            continue
        job = inbox._job(r["id"]) or {}
        uuid = job.get("sessionId") or (by_id.get(r["id"]) or {}).get("sessionId") or ""
        meta.append((r["id"], uuid, job.get("updatedAt")))
    waking, ps_error = panel_liveness.probe(meta)
    registered = inbox._live_session_ids()
    out = []
    for r in rows:
        w = waking.get(r["id"])
        row = dict(r, waking=w)
        if w and r["group"] in _WAKE_PROMOTES:
            # pose 給 typing：送訊息因此走 tell 不走 wake——喚醒中的再喚一次，
            # 同一個 session 會有兩個 --resume 行程寫同一份 transcript。
            row.update(group=GROUP_WORKING, pose="typing", stale_h=None,
                       says=_says(r["id"]),
                       note=f"背景喚醒中，正在工作（registry 仍記 {r['group']}）：{w['why']}")
        elif w:
            row["note"] = (r.get("note") or "") + f" ／ ⚠️ 背景喚醒中：{w['why']}"
        signals = _process_signals(row, by_id.get(r["id"]) or {}, registered,
                                   ps_error if r["group"] != GROUP_WORKING else "")
        row.update(proc=signals,
                   respawnable=(row["group"] != GROUP_WORKING and not signals))
        out.append(row)
    return out, ps_error


class _RestoreSources:
    """「全部復原」要的證據，全部從面板既有的來源拿。每次呼叫都是現值（不用 state 快取）。
    用 lambda 在呼叫時才查名字——測試 mock 掉 inbox.* 才會生效。"""
    agents = staticmethod(lambda: inbox._agents_all())
    job = staticmethod(lambda sid: inbox._job(sid))
    registered = staticmethod(lambda: inbox._live_session_ids())
    closed = staticmethod(lambda: inbox.closed() or {})
    protected = staticmethod(lambda: _orchestrator_ids())
    ps_targets = staticmethod(lambda: panel_liveness.read_resume_targets())


def _restore_run(body):
    """POST /api/restore/run → (http 狀態碼, 回應)。檢查在 panel_restore_run.check()。"""
    try:
        accepted, rejected, err = panel_restore_run.check(body, _RestoreSources)
    except ValueError as exc:
        return 400, {"ok": False, "message": str(exc)}
    if err:
        return 409, {"ok": False, "message": err, "rejected": rejected}
    if not accepted:
        return 409, {"ok": False, "rejected": rejected,
                     "message": "勾選的每一支都跟預覽時不一樣了，沒有執行任何動作。請重新預覽。"}
    jid, err = panel_restore_run.start(accepted, rejected, _RestoreSources)
    if err:
        return 409, {"ok": False, "message": err, "rejected": rejected}
    _cache["at"] = 0
    return 200, {"ok": True, "job": jid, "rejected": rejected,
                 "accepted": [{"id": s, "action": a} for s, a in accepted]}


def _remove_session(body):
    """`/api/rm` 的證據收集：**每次請求現查**，不用 3 秒的 state 快取——
    要刪東西的那一刻，看到的必須是現在的值。檢查本身在 panel_remove.refusals()。"""
    sid = body.get("id")
    if not isinstance(sid, str) or not _valid_id(sid):
        return False, "session id 格式不符（只接受 8 碼十六進位）", {}
    agents = inbox._agents_all()
    if agents is None:
        return False, "拒絕：claude agents --all 讀不到，無法確認這支的狀態，不刪。", {}
    agent = next((a for a in agents if str(a.get("id") or "") == sid), None)
    if agent is None:
        return False, f"拒絕：claude agents --all 查無 {sid}（可能已經刪掉了）。", {}
    job = inbox._job(sid) or {}
    running, ps_error = panel_liveness.resume_running(sid, job.get("sessionId") or agent.get("sessionId") or "")
    row = {"id": sid, "waking": {"why": "行程表裡有 claude --resume 在跑這一支"} if running else None}
    signals = _process_signals(row, agent, inbox._live_session_ids(), ps_error)

    def still_listed():
        after = inbox._agents_all()
        return after is None or any(str(a.get("id") or "") == sid for a in after)

    return panel_remove.remove(sid, body.get("confirm"), body.get("dry_run", False),
                               _orchestrator_ids(), job, signals, still_listed)


def _own_risk_reader(agents, reader):
    """`reader(worktree)`，但別的實例（與歸不到實例）的 worktree 直接回 None（＝未知）。

    `claude agents --all` 是全機的；實例過濾（split_groups）在 _snap 很後面才做，
    先前每個實例的面板都替全機每個 done／closed session 排一次 `git status`
    （2026-10-23 實測：app 實例的一次請求掃了 56 個不屬於它的 worktree；
    2026-10-24：四個面板各掃全機，/api/state p50 18–28 秒）。
    那些列最後會被 split_groups 丟掉或只剩 id／name，risk 用不到；列本身照建，
    hidden／missing／unattributed 的數字不變。同一個 worktree 若也有本實例的 session 用，照讀。
    """
    rows = [a for a in (agents or []) if a.get("id")]
    mine, _unknown, _err = panel_instance.split_rows(rows)
    mine_ids = {str(a["id"]) for a in mine}

    def worktree_of(agent):
        return (inbox._job(str(agent["id"])) or {}).get("worktreePath") or ""

    own = {worktree_of(a) for a in rows if str(a["id"]) in mine_ids}
    foreign = {worktree_of(a) for a in rows if str(a["id"]) not in mine_ids} - own - {""}

    def read(worktree):
        return None if worktree in foreign else reader(worktree)

    return read


def _snap():
    """組出整張板子。**每一欄都要說得出來源**，說不出來的就不要放。"""
    closed = inbox.closed()
    rows = []
    # Every board section needs the same `claude agents --all` data.  Taking it once
    # bounds `/api/state` to one short CLI wait; worker pets poll this endpoint too.
    agents = inbox._agents_all()
    risk_reader = _own_risk_reader(agents, inbox._at_risk_background)

    for r in (inbox.working(agents) or []):
        if r["id"] in closed:
            continue
        rows.append({"id": r["id"], "name": r["name"], "pose": "typing",
                     "group": GROUP_WORKING,
                     "tokens": r["tokens"], "detail": r["detail"],
                     "says": _says(r["id"]),
                     "note": "", "stale_h": None, "risk": None})

    for r in (inbox.collect(agents, risk_reader=risk_reader) or []):
        if r["id"] in closed:
            continue
        gate = "permission" in (r.get("waiting_for") or "").lower()
        # 卡權限的那一群，`needs` 通常是空的（那個欄位裝的是「它問了什麼問題」）。
        # 空白的守門等於盲按同意，所以把它在等的那一次工具呼叫撈出來。
        pending = _pending_tool(r["id"]) if gate else ""
        rows.append({"id": r["id"], "name": r["name"],
                     "pose": "sign" if gate else "hand",
                     "group": GROUP_WAITING,
                     "tokens": r["tokens"],
                     "detail": r["needs"] or (f"正在等你核可這一次呼叫：\n  {pending}"
                                              if pending else ""),
                     "pending_tool": pending,
                     "note": (f"要核可：{pending}" if pending else
                              "要核可（進去那支答，或用手機）") if gate else "有問題要問",
                     "stale_h": r["stale_h"], "risk": r.get("risk")})

    for r in (inbox.stopped(agents, risk_reader=risk_reader) or []):
        if r["id"] in closed:
            continue
        # registry 說 stopped。它是不是其實正被 --wake 喚起中，由下面的 _liveness() 判定。
        rows.append({"id": r["id"], "name": r["name"], "pose": "sleep",
                     "group": GROUP_STOPPED,
                     "tokens": r["tokens"], "detail": r["detail"], "says": [],
                     "note": "被 --wake 停下；desktop agent view 看不到，手機仍看得到",
                     "stale_h": r["stale_h"], "risk": r.get("risk")})

    # The single snapshot above is also shared by settled rows and liveness checks.
    agent_rows = agents or []
    delivered, archive, hidden, missing = _settled(closed, agent_rows, risk_reader)
    rows += delivered + archive
    rows, liveness_error = _liveness(rows, agent_rows)

    # 近 48 小時失敗過的，頭上加 X。來源是 timeline.jsonl——
    # state.json 的失敗一旦自我恢復就被覆蓋，看不到。
    since = time.strftime("%Y-%m-%dT%H:%M:%S",
                          time.gmtime(time.time() - 48 * 3600))
    failed = {e["id"]: e for e in inbox.errors(since)}
    for r in rows:
        e = failed.get(r["id"])
        if e:
            r["failed"] = {"n": e["n"], "recovered": e["recovered"],
                           "last": e["last"][1]}

    # orchestrator 不是 worker，不畫在板子上（見 ORCH_REGISTRY）
    orch_ids = _orchestrator_ids()
    rows = [r for r in rows if str(r["id"])[:8] not in orch_ids]
    # 多實例：只畫本實例的 worker。2026-10-15 起嚴格歸屬：歸不到實例的（沒標記、不在任何登記檔）不混進主清單，
    # 另列 groups.unattributed（personal 早期派的 worker 以前被當成 work 畫在這裡）。要在 counts 之前，數字才一致。
    rows, hidden, missing, unattributed, instance_error = panel_instance.split_groups(rows, hidden, missing)
    # 每隻加 inbox（訊息還在等牠讀）與 alive（看起來在工作、其實停了）。只 listdir／stat，有快取。
    rows = panel_inbox.annotate(rows)
    # 交件／等你回覆而且交了 NEXT_ACTION.json 的：附 `next_action.py check` 的判定（只標不執行；背景跑、有快取）
    rows = panel_next_action.annotate(rows, inbox._job)

    _mark_dispatcher(rows)

    ok, reason, snap = _admit(agents)
    counts = {g: 0 for g in GROUPS}
    for r in rows:
        counts[r["group"]] = counts.get(r["group"], 0) + 1
    return {
        "at": time.strftime("%H:%M:%S"),
        "capacity": _capacity_view(ok, reason, snap),
        # 族群的帳。`counts` 是**畫得出來的**那些，`hidden`／`missing` 是
        # 畫不出來但存在的那些——兩邊都報，否則畫面上的沉默會被讀成「沒有」。
        "groups": {
            "counts": counts,
            "window_h": DELIVERED_WINDOW_H,
            "hidden": hidden,           # done 未結案但落在時間窗之外
            "missing": missing,         # 帳本裡已結案、但 session 已被 claude rm
            # 歸不到任何實例的 session（主清單不畫；用 dispatch 的 untagged_report.py 看建議、instances.py tag 歸屬）
            "unattributed": unattributed,
        },
        # ps 讀不到時，「沒有人在背景喚醒」是不知道，不是沒有。講出來。
        "liveness_error": liveness_error,
        # 多實例：這張板子是哪個實例的；error 非空＝沒過濾成功，畫的是全部。
        "instance": dict(panel_instance.describe(), error=instance_error),
        "cats": rows,
    }


def _instance_agents():
    """`claude agents --all` 只留本實例的列。結案盤點與批次結案用：別的實例的 session
    不出現在清單，也就過不了 close_batch 的「還在清單上」驗證——從這個面板結不掉別人的貓。"""
    rows = inbox._agents_all()
    if rows is None:
        return None
    return panel_instance.filter_rows(rows)[0]


def _sweep_agents():
    """同 `panel_close_sweep.Sources.agents` 的 (列, 錯誤) 形狀，只留本實例。"""
    rows, err = panel_close_sweep.Sources.agents()
    return (rows, err) if rows is None else (panel_instance.filter_rows(rows)[0], err)


class _SweepSources(panel_close_sweep.Sources):
    agents = staticmethod(_sweep_agents)


def _capacity_view(ok, reason, snap):
    """工作狀態只數本實例（Leon 2026-10-15）；系統負載分「整台電腦」與「目前 orchestrator」兩層（panel_load）。
    單實例的舊安裝（snapshot 沒有 instance 欄）：數字與以前相同。"""
    max_awaiting = capacity.config.setting("capacity.max_awaiting_human")
    max_active = capacity.config.setting("capacity.max_active_workers")
    layers = panel_load.view(snap, panel_instance.name(), max_active, max_awaiting,
                             resolve=lambda sid: panel_instance._module().instance_of_strict(sid))
    inst = layers["instance"]
    return {"ok": ok, "reason": reason,
            "busy": snap.get("busy_count") if inst is None else len(snap.get("instance_busy") or []),
            "load": snap.get("load_ratio"),
            "awaiting": snap.get("awaiting_human") if inst is None else inst["awaiting"],
            "max_awaiting": max_awaiting if inst is None else inst["max_awaiting"],
            **layers}


def _admit(agents=None):
    """容量閘門。實例面板問自己實例的配額；dispatch 還沒套多實例 patch（admit 不收 instance）時退回舊呼叫。"""
    current = panel_instance.name()
    if current is None:
        return capacity.admit()
    try:
        return capacity.admit(instance=current, agents=agents)
    except TypeError:
        return capacity.admit()


VERIFY_DIR = os.path.expanduser(os.environ.get("PANEL_VERIFY_DIR") or "~/.claude/dispatch-verify")


def _verify_results(ids):
    """{id8: auto_verify 結果}，只讀畫面上有的 id。讀不到或壞檔就略過（未結案清單照樣出得來）。"""
    out = {}
    for sid in {str(i)[:8] for i in ids if _valid_id(str(i)[:8])}:
        try:
            with open(os.path.join(VERIFY_DIR, f"{sid}.json"), encoding="utf-8") as handle:
                data = json.load(handle)
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            out[sid] = {"status": str(data.get("status") or ""), "at": data.get("at")}
    return out


def open_items_view():
    """/api/open-items：state＋決策＋任務進度＋auto_verify，全部是面板已經在讀的來源。"""
    snap = state()
    try:
        decisions, _err = panel_instance.filter_decisions(panel_decisions.listing())
        decisions = panel_mail.link_decisions(decisions)        # 未結案清單要能篩「有報告的決策」
    except (panel_decisions.DecisionsError, OSError, ValueError):
        decisions = []
    ids = [c.get("id", "") for c in snap.get("cats") or []] + \
          [h.get("id", "") for h in (snap.get("groups") or {}).get("hidden") or []]
    replies, rerr = tracking_bus.replies_view()                 # 別人留言、你還沒回（事件匯流投影）
    try:
        releases = panel_release.releases()                     # 新版可用（DESIGN-release-deploy §7）
    except (OSError, ValueError) as exc:
        releases, rerr = None, (rerr + "；" if rerr else "") + f"release 清單讀不到：{type(exc).__name__}"
    view = open_items.build(time.time(), snap, decisions, progress.snapshot(), _verify_results(ids), replies=replies,
                            releases=releases)
    return {**view, **({"replies_error": rerr} if rerr else {})}


# 過期但不太舊的快取可以先回，背景補算一份（stale-while-revalidate）；`_cache["at"] = 0`
# （寫入動作後的失效）不算「過期」，一律等新的。
STALE_OK_S = 30.0
_flight = {"event": None}      # 正在算的那一份；有就等它，不再開第二份


def state():
    """單飛：同一時間只算一份 `_snap()`。以前每個過期後的請求（桌寵、主面板、/api/resources、
    open-items 同時輪詢）各自重算，機器忙時 N 份疊起來互相拖慢。"""
    while True:
        with _lock:
            age = time.time() - _cache["at"]
            if _cache["data"] and age < CACHE_TTL:
                return _cache["data"]
            running = _flight["event"]
            if running is None:
                running = _flight["event"] = threading.Event()
                leader = True
            else:
                leader = False
                if _cache["data"] and _cache["at"] and age < STALE_OK_S:
                    return _cache["data"]
        if leader:
            break
        running.wait()
    try:
        data = _snap()
        with _lock:
            _cache.update(at=time.time(), data=data)
        return data
    finally:
        with _lock:
            _flight["event"] = None
        running.set()


def attach(sid):
    """在新終端機開 `claude attach <id>`。**這是唯一的寫入動作。**

    只接受 8 碼十六進位的 session id——id 會被塞進 AppleScript 字串，
    不驗就等於讓 POST body 決定要執行什麼。
    """
    if not (len(sid) == 8 and all(c in "0123456789abcdef" for c in sid)):
        return False, "session id 格式不符（只接受 8 碼十六進位）"
    script = f'tell application "Terminal" to do script "claude attach {sid}"'
    try:
        subprocess.run(["osascript", "-e", script], capture_output=True, timeout=15)
        subprocess.run(["osascript", "-e",
                        'tell application "Terminal" to activate'],
                       capture_output=True, timeout=10)
        return True, f"已在終端機開啟 claude attach {sid}"
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)


# 送訊息的背景工作。`--wake` 的固定成本實測 10 秒（614K 前綴、最小問題），
# 但 session 真的開始做事時可以是幾十分鐘——**那是工作不是開銷**。
# 所以 HTTP 不能同步等：送出立刻回一個 job id，前端輪詢結果。
_jobs = {}
_jobs_lock = threading.Lock()
MAX_TEXT = 8000          # 訊息長度上限。面板是下決定的地方，不是寫規格的地方。


def _valid_id(sid):
    return len(sid) == 8 and all(c in "0123456789abcdef" for c in sid)


def _job_set(jid, **kw):
    with _jobs_lock:
        _jobs.setdefault(jid, {}).update(kw)


def _write_new(box, base, text):
    """寫一個新檔，不蓋掉既有的：同一秒、同一個 tag 再送一次（例：同一份報告連評兩次）就加 -2、-3。
    2026-10-14 決策＋評論一次送出的瀏覽器測試抓到：舊寫法 open(…, "w") 會把前一則評論指標蓋掉。"""
    for n in range(1, 100):
        name = f"{base}-panel.md" if n == 1 else f"{base}-{n}-panel.md"
        try:
            with open(os.path.join(box, name), "x") as fh:
                fh.write(text)
            return name
        except FileExistsError:
            continue
    raise OSError("同一秒內的投遞太多")


def do_tell(sid, text, tag=""):
    """寫進 worker 的 inbox。它的 Stop hook 會在**回合結束時**遞給它。

    對正在工作的 session 用這條——不打斷它。代價是它要等到目前這一輪做完。

    `tag`（決策收件匣用，例：`dec-<12 hex>`）放進檔名，讓同一秒送給同一支的兩則不會同名互蓋；
    檔名仍以 `-panel.md` 結尾，panel_inbox 的 from_panel 計數與 deliver-inbox.sh 的 glob 都照舊。
    呼叫端只傳固定格式的 tag，這裡再驗一次，不讓它變成路徑的一部分。
    """
    if tag and not re.match(r"^[a-z0-9-]{1,32}$", tag):
        return False, "tag 格式不符"
    # PANEL_JOBS_DIR 可覆寫（測試用暫存目錄）；沒設就是 ~/.claude/jobs，行為同前。
    # 桌面 app 的 orchestrator 沒有 jobs 目錄：信箱是 chill-inbox/<id>/（panel_inbox.box_for）。
    box, parent = panel_inbox.box_for(sid)
    if not os.path.isdir(parent):
        return False, f"查無此 job：{sid}"
    os.makedirs(box, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    name = _write_new(box, f"{stamp}-{tag}" if tag else stamp, text + "\n")
    # 下一輪 /api/state 立刻看得到「📨 等牠讀」，不等快取過期
    panel_inbox.invalidate()
    _cache["at"] = 0
    if tag.endswith("-int"):                   # interrupt（§5.7）：工作中下一次工具呼叫就收到；閒置的排進叫醒佇列
        why = panel_mail.request_wake(sid, text, name, jobs_dir=panel_inbox.JOBS_DIR)
        return True, "已投遞（打斷）。工作中的話下一次工具呼叫就會收到；閒置的由 orchestrator 叫醒。" + (f"（{why}）" if why else "")
    return True, "已投遞。它會在**結束目前這一輪**時收到（Stop hook 的觸發點）。"


def _orch_tell(body):
    """orchestrator 入口的「跟牠說話」。回 (ok, 訊息)。

    走的是既有的 `do_tell()`——訊息寫進 `~/.claude/jobs/<id>/inbox`（桌面 app 的 orchestrator：
    `~/.claude/chill-inbox/<id>/`），它的 Stop hook
    在**回合結束時**遞給它。**這條路一個行程都不開**，所以歸遠端層。

    跟 `/api/tell` 的差別只有一個、而且是刻意的：這裡要求 id **在登記檔裡**。
    反向白名單的意思是「入口只能對入口列出來的那幾支說話」，
    而不是「入口的按鈕剛好只畫了那幾支」。
    """
    sid = str(body.get("id", ""))
    text = str(body.get("text", ""))[:MAX_TEXT].strip()
    if not _valid_id(sid):
        return False, "id 格式不符（只接受 8 碼十六進位）"
    if not text:
        return False, "訊息是空的"
    # 嚴格集合：登記檔寫壞的那一行不該變成可以說話的對象。
    if sid not in panel_orch.attachable_ids():
        return False, (f"{sid} 不在 orchestrator 登記檔（{panel_orch.REGISTRY}）裡。"
                       "這個端點只對登記過的 orchestrator 開放；一般 session 請用「跟牠說話」。")
    return do_tell(sid, text)


# ── 決策收件匣（ADR-0021；邏輯在 panel_decisions.py）─────────────
# 這裡只接三條線：收件人是誰（現任 orchestrator）、怎麼送（do_tell）、URL 長什麼樣。
# **請求裡沒有收件人欄位**：orchestrator 由登記檔＋agents 決定，來源 session 由決策檔決定。
_DECISION_POST_RE = re.compile(r"^/api/decisions/([0-9a-f]{12})/(answer|withdraw)$")
# 報告檢視（panel_mail）：id＝指標倉的 16 碼 hex；只有讀與「留評論」兩種。
_MAIL_GET_RE = re.compile(r"^/api/mail/[0-9a-f]{16}$")
_MAIL_POST_RE = re.compile(r"^/api/mail/[0-9a-f]{16}/review$")
_MAIL_STATE_RE = re.compile(r"^/api/mail/[0-9a-f]{16}/state$")


def _notify_orchestrator_line(text):
    """事件匯流 → 現任 orchestrator 的一行指標（tracking_bus.notify_round 用）。回 (ok, 訊息)。"""
    cur, why = _current_orchestrator()
    if not cur:
        return False, why
    return _deliver(cur, text, "event")


def _feed_mail(summary, tldr, body):
    """變更 feed 的一封批次 → 指標倉（kind fyi、寄件者 tracking-feed、收件＝本實例現任 orchestrator）＋一行指標投遞。
    fyi＝inbox 模式（§5.7）：工作中的 orchestrator 回合結束時收到；不打斷。回 (ok, 訊息)。"""
    orch, why = _current_orchestrator()
    if not orch:
        return False, why
    if panel_mail.om is None:
        return False, panel_mail.IMPORT_ERROR
    try:
        meta, path, _created = panel_mail.om.put(body, "fyi", "tracking-feed", orch, summary, tldr=tldr, recipient=orch)
    except (panel_mail.om.MailError, OSError) as exc:
        return False, f"指標倉寫不進去：{exc}"
    return _deliver(orch, panel_mail.om.pointer_line(meta, path), "feed")


def _current_orchestrator():
    """現任 orchestrator（同右欄頂列的「現任」：done 也算，只有確定消失才讓位）。回 (id 或 None, 理由)。

    done（這一輪做完、在等你）照樣投遞：訊息在它的 inbox 裡，下次回合結束時遞送。"""
    recs, err = panel_orch.entries()
    if err and not recs:
        return None, err
    agents = _OrchSources.agents()
    presences = {r["id"]: panel_orch.presence(r["id"], agents) for r in recs if r["strict"]}
    cur, _ = panel_orch.pick_current(recs, presences)
    return (cur, "") if cur else (None, "登記檔裡沒有還在的 orchestrator")


def _deliver(sid, text, tag):
    """do_tell 的例外轉成 (False, 訊息)：寫 inbox 失敗要讓決策維持未回覆，不是 500。"""
    try:
        return do_tell(sid, text, tag)
    except OSError as exc:
        return False, f"寫不進 inbox：{type(exc).__name__}"


def _decision_post(path, body):
    """`POST /api/decisions/<id>/(answer|withdraw)` → (http 狀態碼, payload)。"""
    m = _DECISION_POST_RE.match(path)
    if not m:
        return 404, {"ok": False, "message": "not found"}
    if not ORCH_ENTRY_ENABLED:
        return 404, {"ok": False, "message": "orchestrator 入口已關閉（PANEL_ORCH_ENTRY=0），回覆沒有地方送"}
    review = body.pop("review", None) if isinstance(body, dict) else None
    if m.group(2) == "answer" and review is not None:
        return _answer_with_review(m.group(1), body, review)
    fn = panel_decisions.answer if m.group(2) == "answer" else panel_decisions.withdraw
    code, payload = fn(m.group(1), body, deliver=_deliver, current_orch=_current_orchestrator,
                       orch_ids=_orchestrator_ids())
    panel_inbox.invalidate()
    _cache["at"] = 0
    return code, payload


def _answer_with_review(did, body, review):
    """決策＋報告一次送出（Leon：「報告和決策應該要一起」）。順序：先驗段落評論 → 回覆決策 → 存評論信並把指標投遞給報告作者。
    評論不合法 → 400，決策**不回覆**（不會出現「決策送出了、評論沒送」又要 Leon 重送一次的情況）。"""
    if not isinstance(review, dict) or not re.match(r"^[0-9a-f]{16}$", str(review.get("mail") or "")):
        return 400, {"ok": False, "message": "review.mail 必須是 16 碼的報告 id"}
    try:
        comments = panel_mail.check_comments(review["mail"], review.get("comments") or [])
    except panel_mail.MailViewError as exc:
        return 400, {"ok": False, "message": f"段落評論有問題，決策沒有送出：{exc}"}
    code, payload = panel_decisions.answer(did, body, deliver=_deliver, current_orch=_current_orchestrator,
                                           orch_ids=_orchestrator_ids())
    panel_inbox.invalidate()
    _cache["at"] = 0
    if code != 200 or not comments:
        return code, payload
    overall = str(body.get("text") or "") + (f"（選擇：{body.get('choice')}）" if body.get("choice") else "")
    # 決策回覆已經（以 interrupt）送到 orchestrator，評論信不再另外通知它
    rcode, rpay = panel_mail.review(review["mail"], {"overall": overall, "comments": comments,
                                                     "delivery": review.get("delivery", "interrupt")}, deliver=_deliver)
    payload = {**payload, "review": rpay.get("review"), "review_pointer": rpay.get("pointer"),
               "message": (payload.get("message") or "") + "；評論：" + (rpay.get("message") or "")}
    return code, payload


def _wake_worker(jid, sid, text):
    """背景執行 `dispatch.sh --wake <id> <訊息檔>`，結果（exit code 與原文）放進 _jobs 等前端來拿。

    2026-09-11 前這裡自己跑 `claude stop` → `claude --resume <uuid> --print`：無頭、不登記，
    面板與 agents 整輪都顯示上一輪的狀態（Leon：「還是得一個一個回到 claude code ui 上看」）；
    而 stop 後立刻 resume 在新版會分岔成新 id 的複本。現在一律交給 dispatch.sh——它擋 working
    （exit 2）、等 12 秒、檢查分岔（exit 3），接回的是**同一個 id**，會登記回 agents。
    代價：不再同步等回覆，回覆在那支的完整紀錄裡。
    """
    started = time.time()
    try:
        # 舊式 --resume --print 行程還活著時不再喚（兩個行程寫同一份 transcript）。要現值，不用快取。
        running, ps_error = panel_liveness.resume_running(sid, (inbox._job(sid) or {}).get("sessionId") or "")
        if running or ps_error:
            _job_set(jid, state="error", secs=0, text=(
                "它正被舊式 claude --resume 行程喚醒中，再喚一次會有兩個行程寫同一份 transcript。等它跑完再送。"
                if running else "讀不到行程表，無法確認它沒有正被喚醒，所以不送：" + ps_error))
            return
        fd, path = tempfile.mkstemp(prefix="panel-wake-", suffix=".md")     # 0600
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text + "\n")
            rc, out, err = panel_restore_run.wake(sid, path)
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass
        body = "\n".join(x for x in (err.strip(), out.strip()) if x) or f"rc={rc}（沒有輸出）"
        _job_set(jid, state="done" if rc == 0 else "error", rc=rc, text=body,
                 secs=round(time.time() - started))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        _job_set(jid, state="error", text=str(exc), secs=round(time.time() - started))


# ── 任務圖 ──────────────────────────────────────────────
# `board.build()` 實測要 **237 秒**（逐 worktree 打 gh）。所以：
#   1. 絕不在請求裡現算——四分鐘的請求等於當掉
#   2. 背景重算，服務最後一份快照
#   3. **「資料多舊」必須顯示在畫面上**。四分鐘前的圖當成即時看，
#      就是今天一路在修的假訊號，只是換成任務狀態這個更貴的題目。
_board = {"at": 0.0, "data": None, "building": False, "error": ""}
_board_lock = threading.Lock()


def _board_worker():
    try:
        import board
        data = board.build()
        with _board_lock:
            _board.update(at=time.time(), data=data, building=False, error="")
    except Exception as exc:                       # noqa: BLE001 背景執行緒，不能讓它靜默死掉
        with _board_lock:
            _board.update(building=False, error=f"{type(exc).__name__}: {exc}"[:200])


def board_snapshot():
    with _board_lock:
        d = dict(_board)
    return {
        "at": d["at"], "age_s": round(time.time() - d["at"]) if d["at"] else None,
        "building": d["building"], "error": d["error"],
        "data": d["data"],
    }


def board_refresh():
    with _board_lock:
        if _board["building"]:
            return False, "已經在重算了"
        _board["building"] = True
    threading.Thread(target=_board_worker, daemon=True).start()
    return True, "開始重算（約 4 分鐘，完成前畫面會標示資料時間）"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):        # 每 3 秒一筆 access log 沒有意義
        pass

    def _send(self, code, body, ctype="application/json"):
        raw = body if isinstance(body, bytes) else body.encode()
        self.send_response(code)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy",
                             _csp(_is_loopback(self.client_address[0])))
            # HTML 裡寫死了這次啟動的 TOKEN：不能讓瀏覽器快取／bfcache 拿舊頁面（舊 token）出來。
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _send_file(self, path, ctype, extra=None):
        """**每次請求重讀**，理由同 page()——調外觀時「改完重整就看得到」差別很大。"""
        try:
            with open(path, "rb") as fh:
                raw = fh.read()
        except OSError as exc:
            self._send(404, json.dumps({"error": f"讀不到 {os.path.basename(path)}: {exc}"},
                                       ensure_ascii=False))
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        # 素材是本機檔案，改了要立刻看到；不要讓瀏覽器快取住舊的圖
        self.send_header("Cache-Control", "no-store")
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy",
                             _csp(_is_loopback(self.client_address[0])))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _local_ok(self):
        """瀏覽器送來的 Host 必須真的是本機。擋 DNS rebinding（見檔案上方 ALLOWED_HOSTS）。

        **GET 也要擋**——token 是從 `GET /` 的 HTML 洩出去的，只擋 POST 等於沒擋。
        """
        return (self.headers.get("Host") or "").strip() in ALLOWED_HOSTS

    def _same_site_ok(self):
        """第二層，只當補強。沒送這個 header 的（舊瀏覽器、curl）不擋——
        擋了會讓本機腳本無法使用，而它們本來就不是這一道要防的對象。"""
        site = (self.headers.get("Sec-Fetch-Site") or "").strip()
        return site in ("", "same-origin", "none")

    def _origin_ok(self):
        """`Origin` 有送就必須是本機這個 port 自己。Leon 2026-09-11：面板要能做完所有動作，
        所以**所有 POST** 都要有 Origin／Host 檢查——動作越多，被別的網頁借刀的代價越大。

        瀏覽器對 POST 一律送 Origin（同源 fetch 也送），所以這一道對瀏覽器是硬擋；
        沒送的（curl、本機腳本）不擋，理由同 `_same_site_ok`。`Origin: null`
        （沙箱 iframe、file://、某些跳轉）不在白名單裡，會被擋。"""
        origin = self.headers.get("Origin")
        if origin is None:
            return True
        return origin.strip() in {f"http://{h}" for h in ALLOWED_HOSTS}

    def _slack_get(self):
        """`GET /api/slack/{conversations,history,replies}`。**封閉的三條**，其餘 404。

        query 逐一驗型別與格式（channel id、ts 的正規表達式在 slack_norm.py，
        對過官方文件的字面例子）。驗不過回 400，**不把收到的值回印**——
        那是外部可控的字串，回印就多一條進 DOM 的路。
        """
        path, _, raw_query = self.path.partition("?")
        q = {}
        for kv in raw_query.split("&"):
            k, _, v = kv.partition("=")
            if k:
                q[k] = urllib.parse.unquote_plus(v)[:64]
        if path == "/api/slack/conversations":
            self._send(200, json.dumps(slack_source.snapshot(), ensure_ascii=False))
        elif path == "/api/slack/history":
            payload, code = slack_source.history(q.get("channel", ""), q.get("before", ""))
            self._send(code, json.dumps(payload, ensure_ascii=False))
        elif path == "/api/slack/replies":
            payload, code = slack_source.replies(q.get("channel", ""), q.get("ts", ""))
            self._send(code, json.dumps(payload, ensure_ascii=False))
        else:
            self._send(404, json.dumps({"error": "not found"}))

    def do_GET(self):
        if not self._local_ok():
            self._send(403, json.dumps({"error": "bad host"}))
            return
        if self.path.startswith("/api/board"):
            self._send(200, json.dumps(board_snapshot(), ensure_ascii=False, default=str))
        elif self.path == "/api/tracking":
            self._send(200, json.dumps(tracking.snapshot(), ensure_ascii=False, default=str))
        elif self.path == "/api/tasks/progress":
            # 任務進度：唯讀、不收參數、遠端層可看（回應裡沒有可操作的東西，也不含本機路徑）。
            self._send(200, json.dumps(progress.snapshot(), ensure_ascii=False, default=str))
        elif self.path in ("/graph", "/graph.html"):
            self._send(200, graph_page().replace("__TOKEN__", TOKEN), "text/html")
        elif self.path.startswith("/api/history"):
            q = {}
            if "?" in self.path:
                for kv in self.path.split("?", 1)[1].split("&"):
                    k, _, v = kv.partition("=")
                    q[k] = v
            sid = q.get("id", "")
            if not _valid_id(sid):
                self._send(400, json.dumps({"error": "bad id"}))
            else:
                before = q.get("before")
                self._send(200, json.dumps(
                    history(sid, int(before) if (before or "").isdigit() else None),
                    ensure_ascii=False))
        elif self.path.startswith("/api/reply"):
            jid = self.path.split("job=")[-1] if "job=" in self.path else ""
            with _jobs_lock:
                j = dict(_jobs.get(jid) or {"state": "unknown"})
            if j.get("at"):
                j["elapsed"] = round(time.time() - j["at"])
            self._send(200, json.dumps(j, ensure_ascii=False))
        elif self.path.startswith("/api/state"):
            self._send(200, json.dumps(state(), ensure_ascii=False))
        elif self.path == "/api/orch/primary":
            # 右欄第一格要常駐哪一支 orchestrator。**唯讀、遠端層**：只讀登記檔與
            # `claude agents`，一個行程都不開。
            #
            # 這是 2026-09-16 取代 `GET /api/orch` 的最小端點。舊的那條回整份狀態
            # （每一支的 state、transcript 有沒有在長、能做不能做哪些動作），是右欄頂部
            # 那塊 orchestrator 卡片要的；卡片移除後**只剩「常駐誰」這件事還有人要**
            # （js/orch.js → right-term.setOrchestrator）。少回的每一欄都是少交給
            # 面板 origin 的一份 orchestrator 資料。
            if not ORCH_ENTRY_ENABLED:
                self._send(404, json.dumps({"error": "orchestrator 入口已關閉（PANEL_ORCH_ENTRY=0）"},
                                           ensure_ascii=False))
            else:
                self._send(200, json.dumps(panel_orch.primary(_OrchSources.agents()),
                                           ensure_ascii=False))
        elif self.path == "/api/resources":
            # 每個 session 的資源與 token 用量。唯讀、不收參數；session 細節只給本機層。
            self._send(200, json.dumps(panel_resources.snapshot(
                lambda: [c["id"] for c in state().get("cats", [])], capacity.snapshot,
                local=_is_loopback(self.client_address[0])), ensure_ascii=False))
        elif self.path.split("?", 1)[0].startswith("/api/slack/"):
            # Slack 唯讀（PANEL_SLACK=1 才有；沒開就 404，連端點都不存在）。
            #
            # **本機層**：判準不是「會不會開行程」——這三條都不會——而是
            # PANEL-SLACK-CHAT.md §4.1 的第二個理由：回應內容是**公司對話**，
            # 而遠端（手機）那條路的威脅模型還沒設計過。先保守，之後要放寬是一行。
            if not slack_source.enabled():
                self._send(404, json.dumps({"error": "Slack 讀取沒有啟用（PANEL_SLACK=1）"},
                                           ensure_ascii=False))
            elif not _is_loopback(self.client_address[0]):
                self._send(403, json.dumps(
                    {"error": "local only", "message": "Slack 訊息只給本機面板看。"},
                    ensure_ascii=False))
            else:
                self._slack_get()
        elif self.path == "/api/close-sweep":
            # 結案盤點：唯讀但會逐 worktree 開 git／gh 行程（可能數十秒），
            # 依 LOCAL_ONLY_POSTS 上方的判準（會開行程＝本機層）只收本機來源。
            if not _is_loopback(self.client_address[0]):
                self._send(403, json.dumps({"error": "local only", "message": "結案盤點會對每個 worktree 跑 git／gh，只接受本機來源。"},
                                           ensure_ascii=False))
            else:
                self._send(200, json.dumps(panel_close_sweep.sweep(_SweepSources), ensure_ascii=False))
        elif self.path == "/api/restore/preview":
            # 全部復原的預覽。**零副作用**：只讀 agents／state.json／timeline／transcript mtime／
            # daemon.log／行程表，存一份預覽在記憶體裡給執行時比對。
            self._send(200, json.dumps(panel_restore.preview(_RestoreSources), ensure_ascii=False))
        elif self.path.startswith("/api/restore/job?id="):
            jid = self.path.split("=", 1)[1]
            run = panel_restore_run.status(jid) if re.match(r"^[A-Za-z0-9_-]{6,32}$", jid) else None
            self._send(200 if run else 404, json.dumps(run or {"error": "查無這一批"},
                                                       ensure_ascii=False))
        elif self.path == "/api/token":
            # 2026-10-14 Leon 在面板回覆時遇到 403「bad token」：TOKEN 每次啟動重產，重啟前開著的分頁
            # 送出就失敗（草稿還在畫面上）。前端遇到 bad token 會打這條換新 token、重送一次（panel.html）。
            # 曝露程度＝GET / 的 HTML（本來就內嵌 token）：同樣過 Host 檢查（上面）；另外跨站來的直接拒絕。
            # 別的網站讀不到回應（沒有 CORS 標頭）。
            if not self._same_site_ok() or not self._origin_ok():
                self._send(403, json.dumps({"error": "cross-site request"}))
                return
            self.send_response(200)
            body = json.dumps({"token": TOKEN}).encode()
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/api/notes":
            # 便條是 Leon 自己的字，跟 /api/history 同一個保護等級（Host 檢查、
            # 不送 CORS 標頭＝別的網站讀不到回應）。
            # path 回給前端，側欄才不會在 PANEL_NOTES_PATH 被覆寫時還寫著預設路徑。
            where = panel_notes.NOTES_PATH.replace(os.path.expanduser("~"), "~", 1)
            try:
                payload = {"notes": panel_notes.all_notes(), "error": "", "path": where}
            except panel_notes.NotesError as exc:
                payload = {"notes": {}, "error": str(exc), "path": where}
            self._send(200, json.dumps(payload, ensure_ascii=False))
        elif self.path == "/api/mail" or _MAIL_GET_RE.match(self.path):
            # 報告檢視（指標倉）：唯讀。內容是別的 session 寫的、不可信——前端一律 escape 後才畫。
            try:
                payload = panel_mail.listing() if self.path == "/api/mail" else panel_mail.read(self.path.rsplit("/", 1)[1])
                self._send(200, json.dumps(payload, ensure_ascii=False, default=str))
            except panel_mail.MailViewError as exc:
                self._send(404 if self.path != "/api/mail" else 200,
                           json.dumps({"mails": [], "error": str(exc)}, ensure_ascii=False))
        elif self.path in ("/api/version", "/api/releases"):
            # 版本資訊（DESIGN-release-deploy R6）：唯讀、不開行程。切換走 POST /api/releases/switch。
            payload = panel_release.version() if self.path == "/api/version" else panel_release.releases()
            self._send(200, json.dumps(payload, ensure_ascii=False, default=str))
        elif self.path == "/api/open-items":
            # 未結案清單（A-1）：唯讀、不開行程、不打外部 API；保護等級同 /api/decisions。
            self._send(200, json.dumps(open_items_view(), ensure_ascii=False, default=str))
        elif self.path == "/api/decisions":
            # 決策收件匣：保護等級同 /api/notes（Host 檢查、不送 CORS 標頭）。唯讀、不開行程。
            where = panel_decisions.DECISIONS_PATH.replace(os.path.expanduser("~"), "~", 1)
            try:
                # 多實例：決策檔本來就一實例一份；掛了別的實例 worker 的那幾條再濾掉
                rows, inst_err = panel_instance.filter_decisions(panel_decisions.listing())
                # 每則決策連上它的報告（指標倉；連結裡的 .md 路徑會自動放進倉庫）。連結失敗不影響決策本身。
                try:
                    rows = panel_mail.link_decisions(rows)
                except (OSError, ValueError) as exc:
                    inst_err = (inst_err + "；" if inst_err else "") + f"報告連結失敗：{type(exc).__name__}"
                payload = {"decisions": rows, "error": inst_err, "path": where}
            except panel_decisions.DecisionsError as exc:
                payload = {"decisions": [], "error": str(exc), "path": where}
            self._send(200, json.dumps(payload, ensure_ascii=False))
        elif self.path.startswith("/api/world"):
            self._send(200, json.dumps(world_catalog(), ensure_ascii=False))
        elif self.path in PETS_FILES:
            # 桌面寵物頁與對應表：精確比對（不吃 query），內容是 repo 裡的靜態檔。
            name, ctype = PETS_FILES[self.path]
            self._send_file(os.path.join(HERE, name), ctype)
        elif self.path.split("?", 1)[0] in DEV_PAGES:
            # 開發用的對照頁。**加進來是因為匯入功能製造了一個盲點**：
            # dev-preview.html 原本硬寫 ./worlds/... 的路徑，看不到 /imported/ 的東西，
            # 於是「使用者匯入的角色在 20 隻固定假 session 底下長什麼樣」變成驗不到。
            # 它要打 /api/world，就必須由這台服務吐出來（同源）。
            self._send_file(os.path.join(HERE, DEV_PAGES[self.path.split("?", 1)[0]]),
                            "text/html; charset=utf-8")
        elif self.path in JS_FILES:
            self._send_file(os.path.join(HERE, "js", JS_FILES[self.path]),
                            "application/javascript")
        elif self.path.startswith("/worlds/"):
            target = _worlds_file(self.path)
            if not target:
                self._send(404, json.dumps({"error": "not found"}))
            else:
                ext = os.path.splitext(target)[1].lower()
                self._send_file(target, _WORLD_CTYPE.get(ext, "application/octet-stream"))
        elif self.path.startswith("/imported/"):
            # 使用者匯入的素材。與 /worlds/ 分開一個前綴，**是為了讓「這張圖是誰給的」
            # 從網址就看得出來**——內建素材與使用者素材套的回應標頭不同（見 _IMPORT_HEADERS）。
            target = _imported_file(self.path)
            if not target:
                self._send(404, json.dumps({"error": "not found"}))
            else:
                ext = os.path.splitext(target)[1].lower()
                self._send_file(target, _WORLD_CTYPE.get(ext, "application/octet-stream"),
                                _IMPORT_HEADERS)
        elif self.path.split("?", 1)[0] in ("/", "/index.html"):
            # 首頁吃 query（?actor=…&props=… 直接指定要看哪一組角色／擺設／場景），
            # 所以比對前要把 query 切掉。其他路由**刻意不吃 query**——
            # 靜態路由多一個可變的輸入就多一類要防的東西。
            # 層級**由伺服器看對方 IP 決定**，寫進頁面；前端照它決定右欄畫終端還是退化版。
            # 遠端層連終端的 port 都不給（__TERM_PORT__ 空字串），不是只靠 CSS 藏起來。
            layer = "local" if _is_loopback(self.client_address[0]) else "remote"
            self._send(200, page(layer).replace("__TOKEN__", TOKEN), "text/html")
        else:
            self._send(404, json.dumps({"error": "not found"}))

    def do_POST(self):
        # CSRF 四道，順序是刻意的（愈便宜的愈前面），**每一條 POST 端點都過**：
        #   1. Host —— 擋 DNS rebinding。**這一道是新加的**，見上方 ALLOWED_HOSTS：
        #      在它之前，token 這一道在 rebinding 之下形同虛設。
        #   2. Sec-Fetch-Site —— 補強，沒送的不擋。
        #   2b. Origin —— 有送就必須是本機這個 port（見 _origin_ok），2026-09-11 補。
        #   3. token —— 任何你造訪的網站都能對 127.0.0.1 發 POST；
        #      token 在啟動時產生、只寫進本機服務自己吐的那份 HTML。
        if not self._local_ok():
            self._send(403, json.dumps({"error": "bad host"}))
            return
        if not self._same_site_ok():
            self._send(403, json.dumps({"error": "cross-site request"}))
            return
        if not self._origin_ok():
            self._send(403, json.dumps({"error": "bad origin"}))
            return
        if self.headers.get("X-Panel-Token") != TOKEN:
            self._send(403, json.dumps({"error": "bad token"}))
            return
        # 第五道：**本機層的動作只收本機來源**（見 LOCAL_ONLY_POSTS 上方）。
        # 今天綁 127.0.0.1，所以這一道不會擋掉任何東西；它存在是為了讓
        # 「哪些動作將來也不給手機」變成一條看得到、測得到的檢查，而不是綁定位址的副作用。
        if self.path in LOCAL_ONLY_POSTS and not _is_loopback(self.client_address[0]):
            self._send(403, json.dumps(
                {"error": "local only", "message": "這個動作會開出新行程，只接受本機來源。"},
                ensure_ascii=False))
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            self._send(400, json.dumps({"error": "bad body"}))
            return
        # 上限在**讀之前**檢查。讀完再檢查等於讓對方決定要配置多少記憶體。
        limit = MAX_IMPORT_BYTES if self.path.startswith("/api/import/") else MAX_BODY_BYTES
        if n > limit:
            self._send(413, json.dumps({"ok": False, "message": f"body 超過 {limit} bytes"},
                                       ensure_ascii=False))
            return
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
        except (ValueError, OSError):
            self._send(400, json.dumps({"error": "bad body"}))
            return
        if self.path.startswith("/api/import/"):
            kind = self.path[len("/api/import/"):]
            fn = {"actor": import_actor, "prop": import_prop, "scene": import_scene}.get(kind)
            if not fn:
                self._send(404, json.dumps({"error": "not found"}))
                return
            try:
                ok, msg, extra = fn(body if isinstance(body, dict) else {})
            except ImportError_ as exc:          # 使用者輸入的問題，回原話
                ok, msg, extra = False, str(exc), {}
            except (OSError, ValueError, TypeError) as exc:
                ok, msg, extra = False, f"匯入失敗：{type(exc).__name__}: {exc}", {}
            payload = {"ok": ok, "message": msg}
            payload.update(extra or {})
            self._send(200 if ok else 400, json.dumps(payload, ensure_ascii=False))
            return
        if not isinstance(body, dict):
            # `[]` 或 `"x"` 也是合法 JSON；下面的 body.get 會炸成 500。
            self._send(400, json.dumps({"ok": False, "message": "body 必須是 JSON 物件"},
                                       ensure_ascii=False))
            return
        if self.path == "/api/note":
            # 便條：**只寫便條檔**，不碰任何 session、不碰控制平面（見 panel_notes.py）。
            # 參數不經下面那行共用的 strip／截斷——那會靜靜改掉 Leon 寫的字。
            ok, msg, entry = panel_notes.save(body.get("id"), body.get("text"))
            self._send(200 if ok else 400, json.dumps(
                {"ok": ok, "message": msg, "note": entry}, ensure_ascii=False))
            return
        if self.path == "/api/note/delete":
            ok, msg = panel_notes.delete(body.get("id"))
            self._send(200 if ok else 400, json.dumps({"ok": ok, "message": msg},
                                                      ensure_ascii=False))
            return
        if _MAIL_POST_RE.match(self.path):
            # 報告評論：寫一封新的 review 信進指標倉，再把**一行指標**投遞給寫報告的 session。
            # 只寫倉庫與 inbox、不開行程（同 /api/tell 的等級）。超限一律拒絕，不截斷 Leon 寫的字。
            code, payload = panel_mail.review(self.path.split("/")[3], body, deliver=_deliver,
                                              current_orch=_current_orchestrator)
            self._send(code, json.dumps(payload, ensure_ascii=False, default=str))
            return
        if self.path == "/api/releases/switch":
            # release 切換（DESIGN-release-deploy §7）：兩段式——沒帶 confirm_token 只回計畫與一次性確認碼，
            # 帶了才在背景跑 chill_release.py switch（argv 陣列、不經 shell）。本機層（LOCAL_ONLY_POSTS）、每分鐘一次。
            code, payload = panel_release.request_switch(body)
            self._send(code, json.dumps(payload, ensure_ascii=False, default=str))
            return
        if self.path == "/api/open-items/ack":
            # 「別人留言、你還沒回」那一列的「已處理」：只寫事件匯流的一則 panel ack，不碰 ClickUp。
            ok, msg = tracking_bus.ack(body.get("entity"), body.get("seq"))
            self._send(200 if ok else 400, json.dumps({"ok": ok, "message": msg}, ensure_ascii=False))
            return
        if _MAIL_STATE_RE.match(self.path):
            # 報告生命週期：Leon 在面板上把報告標成 待看／已轉述／已結束（attached 只由決策引用產生）。只寫倉庫的狀態檔。
            code, payload = panel_mail.set_state(self.path.split("/")[3], body)
            self._send(code, json.dumps(payload, ensure_ascii=False))
            return
        if self.path.startswith("/api/decisions/"):
            # 決策收件匣的回覆／撤回。**只有這兩條**（_DECISION_POST_RE），其餘 404。
            # 只寫 inbox 與決策檔、不開行程 → 遠端層（同 /api/tell）。
            # 參數不經下面那行共用的 strip／截斷：超限要拒絕，不是靜靜截掉 Leon 寫的字。
            code, payload = _decision_post(self.path, body)
            self._send(code, json.dumps(payload, ensure_ascii=False))
            return
        if self.path == "/api/orch/tell":
            # orchestrator 的「跟牠說話」。**只寫 inbox，不開任何行程**，所以是遠端層。
            # 刻意是獨立端點而不是共用 `/api/tell`：這一條**要求 id 在登記檔裡**
            # （反向的白名單），所以這條路在伺服器端是可稽核的一個點，
            # 而且不會因為哪天 `/api/tell` 放寬了什麼而跟著變。
            #
            # ⚠️ **2026-09-16 右欄頂部那塊 UI 移除時，這一條刻意留著。**
            # 本機層有嵌入式終端可以直接打字，那塊 UI 確實是重複的；但
            # `TERM_LIVE=false` 時（遠端層，或 `PANEL_TERMINAL=0`）右欄根本沒有 iframe，
            # 而一般的 `POST /api/tell` 對 orchestrator 的 id 是**硬擋**的（見下面的
            # `_refuse_orchestrator(sid, "說話（請走 /api/orch/tell）")`）。
            # 所以這條路一拿掉，沒有終端的面板就**完全沒有**通道可以對 orchestrator 說話。
            # 前端只在 `!TERM_LIVE` 時畫那個說話框（panel.html 的 `#rt-remote`），
            # 而且**只對常駐那一支**（`primary`）——2026-09-16 裁示，理由見 ORCH-ENTRY.md
            # 開頭的「跟牠說話」的範圍。**這個端點本身對登記檔裡每一支都開放**，
            # 反向白名單沒有跟著縮；縮的只是前端畫幾個框。
            if not ORCH_ENTRY_ENABLED:
                self._send(404, json.dumps({"ok": False,
                                            "message": "orchestrator 入口已關閉（PANEL_ORCH_ENTRY=0）"},
                                           ensure_ascii=False))
                return
            ok, msg = _orch_tell(body)
            self._send(200 if ok else 400, json.dumps({"ok": ok, "message": msg},
                                                      ensure_ascii=False))
            return
        if self.path == "/api/respawn":
            # 固定 argv 呼叫 orch.sh --respawn；四道檢查在它那邊，這裡不重寫。
            # 回應帶 rc／stdout／stderr 原文，前端照原文顯示，不改寫成「失敗」。
            #
            # orchestrator 不叫回。`orch.sh --respawn` 自己也有這一道，但那是**別的 repo**
            # 的行為，面板驗不到；這裡再擋一次，理由同 `_refuse_orchestrator` 的 docstring。
            refusal = _refuse_orchestrator(body.get("id"), "叫回（respawn）")
            if refusal:
                self._send(400, json.dumps({"ok": False, "message": refusal}, ensure_ascii=False))
                return
            ok, msg, extra = panel_respawn.respawn(body.get("id"), body.get("dry_run", False))
            if ok and not extra.get("dry_run"):
                _cache["at"] = 0          # 叫回了就立刻反映，不等 3 秒快取
            self._send(200 if ok else 400, json.dumps(
                dict(extra, ok=ok, message=msg), ensure_ascii=False))
            return
        if self.path == "/api/restore/run":
            # 全部復原的執行：只接受「伺服器存過的預覽」裡的 respawn／wake，而且重新分類後仍成立的。
            code, payload = _restore_run(body)
            self._send(code, json.dumps(payload, ensure_ascii=False))
            return
        if self.path == "/api/rm":
            # claude rm：不可逆，所以守門全在伺服器端（panel_remove.py）——未提交／未推就拒、
            # confirm 要逐字等於 id、不刪 orchestrator、不刪還有行程的。永遠不帶 --discard-unpushed。
            ok, msg, extra = _remove_session(body)
            if ok and not extra.get("dry_run"):
                _cache["at"] = 0
            self._send(200 if ok else 400, json.dumps(
                dict(extra, ok=ok, message=msg), ensure_ascii=False))
            return
        if self.path == "/api/close-sweep/close":
            # 結案盤點的批次結案：只寫結案帳本（同 /api/close），逐支驗證，見 panel_close_sweep_close.py。
            code, payload = panel_close_sweep_close.close_batch(
                body, agents=_instance_agents, closed=lambda: inbox.closed(),
                orch_ids=_orchestrator_ids, mark_closed=lambda sid, why: inbox.mark_closed(sid, why))
            if payload.get("closed"):
                _cache["at"] = 0
            self._send(code, json.dumps(payload, ensure_ascii=False))
            return
        sid = str(body.get("id", ""))
        text = str(body.get("text", ""))[:MAX_TEXT].strip()
        if self.path == "/api/attach":
            ok, msg = attach(sid)
        elif self.path.startswith("/api/tracking/"):
            # 追蹤的動作集合（enable/disable/interval/read/poll/token/selfcheck）封閉在
            # tracking.handle_post，只寫 ~/.cat-cafe-panel/ 底下，不碰任何 session。
            # 多驗一道 Origin（Leon 2026-09-11：面板能做的事越多，所有 POST 都要逐步補上）
            origin = (self.headers.get("Origin") or "").strip()
            if origin and origin.split("://", 1)[-1] not in ALLOWED_HOSTS:
                ok, msg = False, "bad origin"
            else:
                ok, msg = tracking.handle_post(self.path[len("/api/tracking/"):], body,
                                               local=_is_loopback(self.client_address[0]))
        elif self.path.startswith("/api/slack/"):
            # Slack 的動作集合（watch/read/token/poll）封閉在 slack_actions.py，
            # 只寫 ~/.cat-cafe-panel/ 底下（白名單、游標、token 檔），**不對 Slack 寫入**。
            # 遠端層可以做（比照 /api/tracking/*：只寫本機檔、不開行程）。
            # Origin 在 do_POST 開頭已經驗過一次，這裡比照 tracking 再驗一次。
            origin = (self.headers.get("Origin") or "").strip()
            action = self.path[len("/api/slack/"):]
            if origin and origin.split("://", 1)[-1] not in ALLOWED_HOSTS:
                ok, msg = False, "bad origin"
            elif action not in SLACK_ACTIONS:
                # 封閉集合：不在名單上的連 handle_post 都不叫（少一層要信任的東西）
                ok, msg = False, "不支援的動作"
            else:
                ok, msg = slack_source.handle_post(action, body,
                                                   local=_is_loopback(self.client_address[0]))
        elif self.path == "/api/board/refresh":
            ok, msg = board_refresh()
        elif self.path == "/api/close":
            # 「標記結案」——**只動我們自己的清單，不碰 session**。
            # 可逆，所以面板上只放這個。
            #
            # 這個動作在 2026-09-08 之前的可見結果是**那隻貓消失**，
            # 跟不按、跟它自己 done 掉的結果長得一模一樣——一個按了沒有任何
            # 看得見的事發生的按鈕。接上 archive 場景之後，結案＝牠走到另一個
            # 場景去，而且看得見、回得來。**動作沒變，變的是它有沒有去處。**
            if not _valid_id(sid):
                ok, msg = False, "id 格式不符"
            else:
                inbox.mark_closed(sid, "從面板標記結案")
                _cache["at"] = 0          # 立刻反映，不等 3 秒快取
                ok, msg = True, ("已結案，牠會走到「已結案・午後日光」那個場景"
                                 "（header 的 🏠 切過去看；dispatch.sh --reopen 復原）")
        elif self.path == "/api/stop":
            # `claude stop`：終止 session，但 worktree 與 job state 都保留。
            # 要連 worktree 一起刪的是 `/api/rm`（2026-09-11 起提供）——它會連 worktree
            # 一起刪、未推 commit 就沒了，所以那一條有強認證守門，見 panel_remove.py。
            refusal = _refuse_orchestrator(sid, "停止") if _valid_id(sid) else ""
            if not _valid_id(sid):
                ok, msg = False, "id 格式不符"
            elif refusal:
                ok, msg = False, refusal
            else:
                r = subprocess.run(["claude", "stop", sid], capture_output=True,
                                   text=True, timeout=60)
                _cache["at"] = 0
                ok = r.returncode == 0
                msg = ("已停止（worktree 與 job state 都保留；"
                       "要繼續用 --wake，要回 agent view 用 claude attach）"
                       if ok else (r.stderr or r.stdout or "停止失敗")[:120])
        elif self.path == "/api/tell":
            # orchestrator 走 `/api/orch/tell`，不走這一條。**這不是重複的守門，
            # 是把門收成一個**：入口的開關（ORCH_ENTRY_ENABLED）只管得住它自己的端點，
            # 這裡不擋的話，開關關掉之後照樣有一條路可以寫進 orchestrator 的 inbox。
            refusal = _refuse_orchestrator(sid, "說話（請走 /api/orch/tell）") if _valid_id(sid) else ""
            if not _valid_id(sid) or not text:
                ok, msg = False, "id 格式不符或訊息是空的"
            elif refusal:
                ok, msg = False, refusal
            else:
                ok, msg = do_tell(sid, text)
        elif self.path == "/api/wake":
            if not _valid_id(sid) or not text:
                self._send(400, json.dumps({"ok": False, "message": "id 格式不符或訊息是空的"},
                                           ensure_ascii=False))
                return
            # ⚠️ **wake 對 orchestrator 等於「停止」**：`dispatch.sh --wake` 的第一步是
            # 停下那一支，再 --resume 接回來。所以這一條跟 stop 同一個等級，不是「送訊息」。
            # 入口之前沒人碰得到 orchestrator 的 id，所以這個漏洞一直沒被觸發；
            # 現在 `GET /api/orch` 會把 id 交給瀏覽器，就必須擋。
            # 要對 orchestrator 說話請走 `/api/orch/tell`（只寫 inbox，不動行程）。
            refusal = _refuse_orchestrator(sid, "喚醒（--wake 會先停下它）")
            if refusal:
                self._send(400, json.dumps(
                    {"ok": False, "message": refusal + "要對它說話請用入口的「跟牠說話」（只寫 inbox）。"},
                    ensure_ascii=False))
                return
            jid = secrets.token_urlsafe(8)
            _job_set(jid, state="running", text="", at=time.time())
            threading.Thread(target=_wake_worker, args=(jid, sid, text), daemon=True).start()
            self._send(200, json.dumps({"ok": True, "job": jid}, ensure_ascii=False))
            return
        else:
            self._send(404, json.dumps({"error": "not found"}))
            return
        self._send(200 if ok else 400,
                   json.dumps({"ok": ok, "message": msg}, ensure_ascii=False))


HERE = os.path.dirname(os.path.realpath(__file__))          # 同上（R4）：畫面與 API 同一版
HTML_PATH = os.path.join(HERE, "panel.html")

# ── 前端的四層（見 PANEL-REFACTOR.md）────────────────────
# **精確路徑白名單，不是目錄映射。** 少一個路徑處理面就少一類漏洞，
# 而這裡的檔案是固定的幾支，本來就不需要目錄映射。
DEV_PAGES = {
    "/dev-preview.html": "dev-preview.html",
    "/dev-actors.html": "dev-actors.html",
}

# 桌面寵物（PROPOSAL-desktop-pets-v2）：給 macOS 殼的透明頁＋它的對應表。唯讀、不帶 token、不吃 query。
PETS_FILES = {
    "/pets.html": ("pets.html", "text/html; charset=utf-8"),
    "/pets.json": ("pets.json", "application/json; charset=utf-8"),
}

JS_FILES = {
    "/js/escape.js": "escape.js",        # HTML 跳脫的唯一一份實作，其餘各檔都從這裡拿
    "/js/confirm.js": "confirm.js",      # 頁內確認框，取代 confirm()（Tauri 的 WKWebView 沒實作）
    "/js/external.js": "external.js",    # 外部連結的唯一出口
    "/js/actions.js": "actions.js",
    "/js/actors-vector.js": "actors-vector.js",
    "/js/appearance.js": "appearance.js",
    "/js/props-vector.js": "props-vector.js",
    "/js/world.js": "world.js",
    "/js/stage.js": "stage.js",
    "/js/notes.js": "notes.js",          # 便條的前端，自成一檔（見 panel_notes.py）
    "/js/orch.js": "orch.js",            # 右欄第一格常駐誰：問 /api/orch/primary（見 panel_orch.py）
    "/js/prefs.js": "prefs.js",          # 字級倍率與配色（淺／深／跟隨系統）的唯一擁有者
    "/js/splitter.js": "splitter.js",    # 舞台／右欄之間可拖曳的分隔線
    "/js/right-term.js": "right-term.js",  # 右欄常駐終端：連線對象列、iframe 切換與淘汰
    "/js/session-remove.js": "session-remove.js",   # claude rm 的前端（見 panel_remove.py）
    "/js/restore.js": "restore.js",                 # 全部復原的前端（見 panel_restore.py）
    "/js/close-sweep.js": "close-sweep.js",         # 結案盤點的前端（見 panel_close_sweep.py）
    "/js/tracking.js": "tracking.js",
    "/js/slack.js": "slack.js",          # 訊息檢視（Slack 唯讀；見 PANEL-SLACK-P1.md）
    "/js/progress.js": "progress.js",
    "/js/change-flow.js": "change-flow.js",   # 變更流向（以 PR 為主體的漏網清單；只讀，見 progress_flow.py）
    "/js/decisions.js": "decisions.js",       # 決策收件匣（見 panel_decisions.py、ADR-0021）
    "/js/open-items.js": "open-items.js",     # 未結案清單（A-2；GET /api/open-items，見 open_items.py）
    "/js/pets.js": "pets.js",                 # 桌面寵物頁的邏輯（pets.html；殼見 pets/ChillPets）
    "/js/mail.js": "mail.js",                 # 報告檢視＋段落評論（見 panel_mail.py）
    "/js/release.js": "release.js",           # 新版切換：計畫→確認（見 panel_release.py、DESIGN-release-deploy §7）
}

# ── 角色／擺設／場景的素材 ───────────────────────────────
# 這是整份程式**唯一**的目錄型路由，所以路徑處理寫死：
#   1. 正規表達式先擋掉一切不長這個樣子的（含 `..`、絕對路徑、query）；
#   2. realpath 之後再確認它仍在 worlds/ 底下——擋符號連結指到外面。
# 第 2 步不是多餘的：第 1 步只看字串，看不出 `worlds/actors/x/evil.png`
# 其實是一條指向 `~/.ssh/id_rsa` 的 symlink。
WORLDS_DIR = os.path.join(HERE, "worlds")
WORLD_KINDS = ("actors", "props", "scenes", "relations")
_WORLD_RE = re.compile(
    r"^/worlds/(actors|props|scenes)/[A-Za-z0-9_-]{1,32}/[A-Za-z0-9_.-]{1,64}"
    r"\.(svg|gif|png|webp|apng|jpg|jpeg|json)$"
)
_WORLD_CTYPE = {
    ".svg": "image/svg+xml", ".gif": "image/gif", ".png": "image/png",
    ".webp": "image/webp", ".apng": "image/apng", ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg", ".json": "application/json",
}


# 使用者匯入的素材是第二個根。路徑處理、寫入規則、回應標頭全部在 panel_import.py，
# 因為那是**另一個信任層級**——內建素材是 repo 檔案，匯入素材是使用者剛丟進來的東西。
_imported_file = panel_import.imported_file
_IMPORT_HEADERS = panel_import.IMPORT_HEADERS
MAX_IMPORT_BYTES = panel_import.MAX_IMPORT_BYTES
ImportError_ = panel_import.ImportError_
import_actor = panel_import.import_actor
import_prop = panel_import.import_prop
import_scene = panel_import.import_scene

# 非匯入的 POST body 上限。原本沒有上限——`int(Content-Length)` 直接拿去 read()，
# 等於讓對方決定要配置多少記憶體。
MAX_BODY_BYTES = 64 * 1024


def _worlds_file(path):
    """把請求路徑解成 worlds/ 底下的真實檔案；不合法一律回 None。"""
    if not _WORLD_RE.match(path):
        return None
    target = os.path.realpath(os.path.join(HERE, path.lstrip("/")))
    root = os.path.realpath(WORLDS_DIR)
    # os.path.commonpath 而不是 startswith：`/worlds-evil` 也會通過 startswith
    try:
        if os.path.commonpath([target, root]) != root:
            return None
    except ValueError:                      # 不同磁碟機／無法比較
        return None
    return target if os.path.isfile(target) else None


def _scan_root(root, url_prefix, source, out, errors):
    """掃一個根目錄，把 manifest 解出來塞進 out。

    **在伺服器這邊就把 JSON 解出來**，壞掉的檔案在這裡就變成一句錯誤訊息，
    而不是讓前端拿到一坨字串再猜。前端還會再驗一次結構（js/world.js）——
    這裡驗的是「讀不讀得到、是不是合法 JSON」，那裡驗的是「欄位對不對」。
    """
    for kind in WORLD_KINDS:
        base = os.path.join(root, kind)
        if not os.path.isdir(base):
            continue
        for name in sorted(os.listdir(base)):
            if name.startswith("."):
                continue
            if kind == "relations":
                if not name.endswith(".json"):
                    continue
                fid, path = name[:-5], os.path.join(base, name)
                web_base = ""
            else:
                sub = os.path.join(base, name)
                if not os.path.isdir(sub):
                    continue
                fname = {"actors": "actor.json", "props": "props.json",
                         "scenes": "scene.json"}[kind]
                fid, path = name, os.path.join(sub, fname)
                web_base = f"{url_prefix}{kind}/{name}/"
            if fid in out[kind]:
                # 匯入端點已經擋掉撞名了，走到這裡代表有人手動放了一份同 id 的。
                # **內建的贏**——不然 `?actor=soft-cat` 這種連結會靜默指到別的東西。
                errors.append(f"{kind}/{fid}：與內建的同名，已忽略匯入的那一份")
                continue
            try:
                with open(path) as fh:
                    data = json.load(fh)
            except (OSError, ValueError) as exc:
                errors.append(f"{kind}/{name}：{exc}")
                continue
            data["__base"] = web_base
            data["__source"] = source
            out[kind][fid] = data


def world_catalog():
    """列出可選的角色／擺設／場景／關係。**兩個根**：內建的 `worlds/`（唯讀）
    與使用者匯入的 `~/.cat-cafe-panel/worlds/`。內建的先掃，所以撞名時內建的贏。"""
    out = {k: {} for k in WORLD_KINDS}
    errors = []
    _scan_root(WORLDS_DIR, "/worlds/", "builtin", out, errors)
    _scan_root(panel_import.USER_WORLDS_DIR, "/imported/", "imported", out, errors)
    return {"catalog": out, "errors": errors}


GRAPH_PATH = os.path.join(HERE, "graph.html")


def graph_page():
    try:
        return open(GRAPH_PATH).read()
    except OSError as exc:
        return f"<h1>讀不到 graph.html</h1><pre>{html.escape(str(exc))}</pre>"


def page(layer="remote"):
    """**每次請求重讀**，不在 import 時固化。

    2026-09-07 踩到：第一版把 HTML 讀進模組常數，於是改完檔案、重整瀏覽器，
    伺服器吐的還是舊版——與 shell 快照／hook 註冊「在啟動時固化」同一個形狀
    （RETRACTIONS R13 補述）。這裡每次重讀的成本是幾微秒，
    換到的是「改完重整就看得到」，調外觀時差別很大。

    `layer`：`"local"` 才給終端的 port（右欄才畫得出 iframe）；其他任何值都當遠端層。
    預設是遠端——忘了傳的呼叫端拿到的是比較少的那一份。
    """
    local = layer == "local"
    try:
        return (open(HTML_PATH).read()
                .replace("__TERM_PORT__", str(TERM_PORT) if (TERM_ENABLED and local) else "")
                # 同時終端上限：前端的 worker 分頁數由這個算（orchestrator 1＋其餘 worker），
                # 跟 term_pty 擋 429 的是**同一個值**，不是兩邊各寫死一份（RIGHT-TERM.md §2 #13）。
                .replace("__TERM_MAX__", str(term.term_pty.MAX_TERMS))
                # shell 分頁上限（PANEL_SHELL_MAX）：與上面那條分開算，同樣是 term_pty 擋 429 的那個值
                .replace("__SHELL_MAX__", str(term.term_pty.SHELL_MAX))
                .replace("__LAYER__", "local" if local else "remote")
                # Slack 唯讀有沒有開，而且**這個層看不看得到**（GET /api/slack/* 是本機層）。
                # 走 <body data-slack>（不是塞進內嵌 script）有兩個理由：
                #   1. js/slack.js 才知道要不要打 /api/slack/conversations。沒有這個旗標的話
                #      它每次載入都會打一個 404 —— 而 tests/right-term-browser.cjs 的
                #      「面板頁全程沒有 JS 錯誤」會因此變紅（2026-09-16 實測撞到）。
                #   2. data-* 是 CSP 第二步要的形狀（PANEL-SLACK-CHAT.md §10.7）：
                #      伺服器替換進 <script> 的值全部要搬成 <meta>／data-*，這條一開始就寫對。
                .replace("__SLACK__", "1" if (slack_source.enabled() and local) else "")
                .replace("__ORCH_ENTRY__", "1" if ORCH_ENTRY_ENABLED else "")
                # 伺服端預設角色組合（多實例共用，見 panel_default_pick.py）。走 <meta>，值已驗證＋escape
                .replace("__DEFAULT_PICK__", panel_default_pick.meta_value()))
    except OSError as exc:
        return f"<h1>讀不到 panel.html</h1><pre>{html.escape(str(exc))}</pre>"


def _term_allowed_ids():
    """嵌入式終端准 attach 的 id：**板上未結案的，或 orchestrator 登記檔裡的。**

    ⚠️ **第二類是 2026-09-12 加的放寬授權。** 在它之前這裡只有第一類，而
    orchestrator 已被 `_snap()` 排掉，所以那一條同時（順帶地）保證了
    「面板開不了 orchestrator 的終端」。Leon 要的正是這件事要能做，
    所以那個順帶的保證必須換成**明白列出來的例外**——不是把 orchestrator 畫回板上
    （那會讓貓數跟容量數字打架，見 panel_orch.py 開頭）。

    放寬的代價與為什麼可以接受，寫在 TERMINAL.md §2.5（威脅模型增補）。
    這裡只講兩個實作上的硬點：

      1. 用 `panel_orch.attachable_ids()` 的**嚴格**集合，不是 `_orchestrator_ids()`。
         後者做 `[:8]` 截斷，`355af22cWHATEVER` 會變成合法的 `355af22c`——
         用在排除上無害，用在**放行 PTY** 上就是一行寫壞的登記檔開出一條不該開的終端。
      2. 這兩類之外的 id 一律拒絕。板上結案的、登記檔沒有的、格式對但不存在的，
         全部落在 `term.py` 的 `sid not in allowed` → 403。
    """
    on_board = {str(c["id"]) for c in (state().get("cats") or [])
                if c.get("group") != GROUP_CLOSED}
    if not ORCH_ENTRY_ENABLED:
        return on_board
    # 桌面 app 的 orchestrator 不是 bg job：`claude attach` 接不上，而且會從 transcript 另起一支複本。
    return on_board | (set(panel_orch.attachable_ids()) - panel_orch.interactive_ids())


def _term_orchestrator_ids():
    """終端准**自動連線**的 id：只有 orchestrator 登記檔（嚴格解析），入口關掉時一個都沒有。

    右欄常駐的 orchestrator 在面板載入時連一次（Leon 2026-09-14 裁示）。准不准由 term.py 的
    `_page` 看這個集合決定，**不看網址**——worker 的網址帶 `autoconnect=1` 也不會自動連線，
    否則面板 origin 被 XSS 就能在你不知情時 attach 任何一支 worker（TERMINAL.md §2.6）。"""
    if not ORCH_ENTRY_ENABLED:
        return frozenset()
    return frozenset(panel_orch.attachable_ids()) - panel_orch.interactive_ids()


def _term_session_ended(sid):
    """orchestrator 的 session 是不是**確定**已結束。回理由，或 ""（活著或不知道）。

    右欄常駐的那條會自動重連（js/term.js）；session 已經被刪、被停下，重連只會一直開出
    馬上結束的 attach 行程（或把 stopped 的叫回背景）。所以 term.py 在開 orchestrator 的 PTY 前問這一句，
    確定結束就回 410，前端看到 410 停止重連並顯示理由。**讀不到回 ""**：不知道不是證據。"""
    if sid not in _term_orchestrator_ids():
        return ""
    verdict, why = panel_orch.liveness(sid, _OrchSources.agents())
    return why if verdict == "ended" else ""


def _term_session_wakeable(sid):
    """「已結束」的 orchestrator 是不是**只是這一輪做完（done）**——人在頂列點了它時，准 attach（會叫醒它）。

    只給 `_term_orchestrator_ids()`（嚴格）裡的 id；stopped、jobs 不在、agents 查無、讀不到一律 False
    （term.py 照舊回 410）。自動重連不帶「同意」，所以這一條不會讓右欄自己叫醒它（ENDED_STATES 的理由不變）。"""
    if sid not in _term_orchestrator_ids():
        return False
    return panel_orch.wakeable(sid, _OrchSources.agents())


def _term_pending_tool(sid):
    """終端頁上「它在等核可什麼」。**伺服器自己讀 transcript**，不收父頁傳進來的文字——
    被 XSS 的面板若能把「它想跑 ls」塞進高權限 origin 的頁面，就是在你核可前騙你。
    只給放行清單裡的 id，別的 id 連 transcript 都不讀。"""
    if sid not in _term_allowed_ids():
        return ""
    return _pending_tool(sid)


class _TermAutoSources:
    """`panel_term_auto.process_live` 要的證據。每次現查（不用 3 秒的 state 快取）：
    要替人開 attach 行程的那一刻，看到的必須是現在的值。lambda 在呼叫時才查名字，測試 mock 才會生效。"""
    registry = staticmethod(lambda: panel_resources.read_registry(panel_resources.SESSIONS_DIR)[0])
    job = staticmethod(lambda sid: panel_resources.read_job(panel_resources.JOBS_DIR, sid))
    ps = staticmethod(lambda: panel_resources.run_ps())


def _term_process_live(sid):
    """worker 分頁「第一次打開就自動連線」准不准（term.py `_page` 問這一句）。只有 True 才准。

    放行清單以外、orchestrator（它有自己的常駐那條）一律 False，而且不去讀行程表。
    判定本身在 panel_term_auto.py；讀不到（None）＝不自動連線、要人按。"""
    if sid in _term_orchestrator_ids() or sid not in _term_allowed_ids():
        return False
    verdict, why = panel_term_auto.process_live(sid, _TermAutoSources)
    if verdict is not True:
        sys.stderr.write(f"[term] {sid} 不自動連線：{why}\n")
    return verdict is True


def _bind_mail_store():
    """這個面板讀寫的指標倉＝本實例的倉（2026-10-14：共用一個倉時 personal 的報告出現在 work 的收件匣）。
    ORCH_MAIL_DIR 明示了就照用；沒有實例設定（name() 回 None）就維持舊的單一倉。回 (目錄, 說明)。"""
    if os.environ.get("ORCH_MAIL_DIR"):
        return os.environ["ORCH_MAIL_DIR"], "ORCH_MAIL_DIR"
    current = panel_instance.name()
    if current is None:
        return None, "沒有實例設定，用舊的單一倉"
    try:
        path = panel_instance._module().mail_dir(current)
    except Exception as exc:  # noqa: BLE001 — 設定壞了不擋開機，但要說
        return None, f"讀不到實例 {current} 的 mail_dir（{type(exc).__name__}: {exc}），用舊的單一倉"
    os.environ["ORCH_MAIL_DIR"] = path
    if not os.environ.get("EVENT_BUS_DB"):                 # 事件匯流同理（tracking 的「回覆 X」、task 事件）
        try:
            os.environ["EVENT_BUS_DB"] = panel_instance._module().get(current)["bus_path"]
        except Exception:  # noqa: BLE001
            pass
    return path, f"實例 {current}"


def main():
    port = PORT
    mail_store, why = _bind_mail_store()
    # 只綁 127.0.0.1。綁 0.0.0.0 等於把同網段的人都放進來。
    # 但**只綁 127.0.0.1 擋不住 DNS rebinding**——那要靠 Handler._local_ok() 驗 Host。
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    if TERM_ENABLED:
        # panel_port：終端只准**這個**面板的 origin 把它框進右欄（term.py 第 7 道）
        term.start(TERM_PORT, _term_allowed_ids, panel_port=PORT,
                   orchestrator_ids=_term_orchestrator_ids, pending_tool=_term_pending_tool,
                   session_ended=_term_session_ended, process_live=_term_process_live,
                   session_wakeable=_term_session_wakeable)
    url = f"http://127.0.0.1:{port}/"
    print(f"面板：{url}")
    print(f"  封閉動作集合 + 自訂匯入（寫進 {panel_import.USER_DIR}，不碰 repo 的 worlds/）。")
    print(f"  token 已嵌在頁面裡，別把網址貼給別人。")
    print(f"  指標倉：{mail_store or '（舊的單一倉）'}（{why}）")
    print(f"  Ctrl-C 結束。")
    # PANEL_HEADLESS=1：不開瀏覽器、也不預算任務圖。
    # 給截圖驗證用——那條路本來就自己開瀏覽器，而 board.build() 會逐 worktree 打 gh
    # 打四分鐘（見 _board_worker 上方註解），驗個外觀不需要付那個代價。
    # 任務自動追蹤：執行緒一定起，但**預設關**——關閉時只睡覺，零對外呼叫
    tracking.start(cats=lambda: state()["cats"], board=board_snapshot, agents=inbox._agents_all,
                   decisions=lambda: panel_decisions.listing(),   # 未回覆決策的 ClickUp 單也追（tracking_bus）
                   notify=_notify_orchestrator_line,              # 只在 config notify_orchestrator 打開時用（預設關）
                   feed_mail=_feed_mail)                          # 變更 feed（config feed.enabled／PANEL_TRACKING_FEED=1；預設關）
    # Slack 唯讀：**`PANEL_SLACK=1` 才起執行緒**（預設關，跟 tracking 的「執行緒一定起、
    # 但預設關」刻意不同）。沒開的時候這支面板連 slack 的排程都不存在，
    # 所以「關閉時零對外連線」是結構保證，不是靠一個 if 擋在呼叫前面。
    # release 自動更新（只有 shared/release.json 的 auto_ui=true 且新版純 UI 才會動；預設什麼都不做）
    panel_release.start_auto_ui()
    v = panel_release.version()
    print(f"  版本：{v['release'] or ('checkout ' + v['sha'][:12])}")
    if slack_source.start():
        print(f"  Slack 唯讀：開啟（每 {slack_source.DEFAULT_INTERVAL_S} 秒一輪，"
              f"最多 {slack_source.WATCH_MAX} 個對話；訊息只放記憶體）。")
    if os.environ.get("PANEL_HEADLESS") != "1":
        board_refresh()      # 開機就先算一份，免得第一次開圖是空的
        subprocess.run(["open", url], capture_output=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")


if __name__ == "__main__":
    main()
