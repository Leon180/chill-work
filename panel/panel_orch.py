#!/usr/bin/env python3
"""orchestrator 登記檔：解析，與「右欄第一格要常駐誰」。

## 為什麼 orchestrator 不畫回板上

面板刻意**不把 orchestrator 畫成貓**（`panel.py` 的 `_snap()` 把登記檔裡的 id 一律排掉，
2026-09-08 Leon 指出「它把自己畫成一隻貓」之後加的）。那個排除要保留，理由不是美觀：
**板上的貓數要跟容量數字（`capacity.admit()` 的 busy／load）對得起來**，
而 orchestrator 不佔 worker 容量。把它畫回去就等於讓兩個數字永久打架。

## 2026-09-16：右欄頂部那塊 orchestrator 專屬面板已移除

在它之前，這個檔案還組裝一份給那塊 UI 看的完整狀態（`status()`：每一支的 state、
transcript 有沒有在長、inbox 等幾則、能做不能做哪些動作）。
**右欄第一格從 `b4a20de` 起預設就是 orchestrator 的嵌入式終端**，那塊卡片只是把
終端裡看得到的東西再講一次，所以整塊拿掉了（原委見 `ORCH-ENTRY.md` 開頭的移除註記）。

留下來的是**沒有那塊 UI 也照樣有人用**的部分：

| 出口 | 誰在用 | 為什麼不能拿掉 |
|---|---|---|
| `ids()` | `panel.py._orchestrator_ids()`（板上排除、拒絕 stop／wake／respawn／rm／復原）、`panel_close_sweep` 拒絕結案 | 拿掉＝orchestrator 變成板上一隻可以被停掉的貓 |
| `attachable_ids()` | `panel.py._term_allowed_ids()`／`_term_orchestrator_ids()`、`/api/orch/tell` 的反向白名單 | 拿掉＝嵌入式終端連不上 orchestrator |
| `liveness()` | `panel.py._term_session_ended()`（term.py 開 PTY 前問這句） | 拿掉＝面板會一直重連一支已經被 kill 的 session |
| `pick_primary()`／`primary()` | `GET /api/orch/primary` → `js/orch.js` → `right-term.setOrchestrator` | 拿掉＝**右欄第一格沒有 id 可用，預設終端消失** |
| `interactive_ids()`／`interactive()` | `panel.py._term_allowed_ids()`／`_term_orchestrator_ids()` 排除、`liveness()`／`primary()` | 拿掉＝面板對桌面 app 的 orchestrator 開 `claude attach`，或把它判成已結束 |

## 桌面 app 的 orchestrator（2026-10-24，desktop 實例）

orchestrator 是**註冊**的（`dispatch/orchestrators.py`）：紀錄的 kind 決定面板怎麼對它。
kind=`interactive`（桌面 app 的 session）沒有 `~/.claude/jobs/<id>/`、不在 `claude agents` 的 background 名單，
信箱是 `~/.claude/chill-inbox/<id>/`。判定它在不在看 `~/.claude/sessions/<pid>.json`（`kind: interactive`，
pid 加啟動時間驗身分，同 `panel_proctree`）。**右欄不開終端**（attach 接不上、還會另起一支複本）：
`primary()` 回 `primary: None`、`kind: "interactive"` 與 `app_link`（`claude://claude.ai/epitaxy/<hostSessionId>`），
頂列那一格點了改開 Claude app。

## 面板對 orchestrator 不提供、而且在伺服器端硬擋的（不是把按鈕藏起來）

| 不提供 | 擋在哪 |
|---|---|
| `claude stop` | `panel.py` 的 `/api/stop`（`_refuse_orchestrator`） |
| `claude rm` | `panel_remove.refusals()` |
| 叫回 respawn | `panel.py` 的 `/api/respawn`（`_refuse_orchestrator`） |
| 喚醒 wake | `panel.py` 的 `/api/wake`——**它會先 `claude stop`**，所以等於停止 |
| 進「全部復原」批次 | `panel_restore.current_items()` 用 `protected()` 跳過 |
| 結案 | `panel_close_sweep` 用 `ids()` 排除 |

⚠️ **`wake` 這一條**：`dispatch.sh --wake` 的第一步是停下那一支，
於是「送訊息」這個看起來無害的按鈕在 orchestrator 身上等於「停止」。

## 兩種 id 集合，差別是**寬鬆給保護用、嚴格給授權用**

`ids()` 沿用寬鬆解析（`.strip()[:8]`，壞行也算一個 id）——它的用途是
**排除與拒絕**，多認一個的後果是「少畫一隻貓、多拒一次刪除」，方向是安全的。

`attachable_ids()` 要求整個 token 剛好是 8 碼十六進位——它的用途是
**放行嵌入式終端**，多認一個的後果是「開得了一條不該開的 PTY」，方向是危險的。
同一份檔案、同一個解析器，但兩個出口的寬嚴刻意相反。
"""
import io
import json
import os
import re
import subprocess
import time

import panel_inbox
import panel_proctree

REGISTRY = os.path.expanduser(
    os.environ.get("PANEL_ORCH_REGISTRY") or "~/.claude/dispatch-orchestrators")

JOBS_DIR = os.path.expanduser(os.environ.get("PANEL_JOBS_DIR") or "~/.claude/jobs")
SESSIONS_DIR = os.path.expanduser(os.environ.get("PANEL_SESSIONS_DIR") or "~/.claude/sessions")
APP_LINK_PREFIX = "claude://claude.ai/epitaxy/"
_HOST_RE = re.compile(r"^local_[0-9a-f-]{36}$")
_PID_FILE_RE = re.compile(r"^(\d+)\.json$")
MAX_SESSION_BYTES = 64 * 1024

_ID_RE = re.compile(r"^[0-9a-f]{8}$")
MAX_LINES = 200          # 登記檔是人手維護的幾行；超過就是檔案不對，不要無上限地讀
MAX_NOTE = 120
# agents 的 state 裡「這一支已經結束」的那幾個。`attach` 一支 stopped／done 的 session 會把它
# **叫回背景**（inbox.py `stopped()` 的實測），所以右欄常駐不能自動連它們——那等於面板替你復活
# 一支被停下的 orchestrator（而面板對 orchestrator 的 stop／wake 是伺服器端硬擋的）。
ENDED_STATES = frozenset({"done", "stopped"})


def _parse_line(line):
    """一行 → None（空行／純註解）或 {"raw", "id", "note", "strict"}。

    格式是 `<8碼id>  # 註解`。`#` 之後全部是註解；`#` 之前空白就是純註解行。
    """
    left, _, note = line.partition("#")
    token = left.strip()
    if not token:
        return None
    return {"raw": token, "id": token[:8], "note": note.strip()[:MAX_NOTE],
            "strict": bool(_ID_RE.match(token))}


def entries(path=None):
    """登記檔的每一筆，順序照檔案。回 (tuple of entry, 錯誤訊息)。

    讀不到檔案**不是錯誤**：檔案不存在＝沒有登記任何 orchestrator，回空清單。
    這跟 `_orchestrator_ids()` 原本的行為一致（見 panel.py 的 ORCH_REGISTRY 註解）。
    讀得到但壞掉（權限、是目錄）才回錯誤訊息——那要講出來，不能當成「沒有」。
    """
    target = path or REGISTRY
    try:
        with io.open(target, encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()[:MAX_LINES]
    except FileNotFoundError:
        return (), ""
    except OSError as exc:
        return (), f"讀不到 orchestrator 登記檔 {target}：{exc.strerror or exc}"
    out, seen = [], set()
    for line in lines:
        rec = _parse_line(line)
        if rec is None or rec["id"] in seen:
            continue
        seen.add(rec["id"])
        out.append(rec)
    return tuple(out), ""


def ids(path=None):
    """**寬鬆**：給排除與拒絕用（畫板、claude rm、全部復原）。多認一個是安全方向。"""
    return frozenset(e["id"] for e in entries(path)[0])


def attachable_ids(path=None):
    """**嚴格**：給嵌入式終端的放行清單用。整個 token 必須剛好 8 碼十六進位。

    為什麼不能沿用 `ids()`：那邊做 `[:8]` 截斷，所以 `355af22cWHATEVER` 會被截成
    合法的 `355af22c`。用在排除上無害，用在**授權**上等於讓一行寫壞的登記檔
    放行一條不該放行的 PTY。
    """
    return frozenset(e["id"] for e in entries(path)[0] if e["strict"])


def kind_of(sid, jobs_dir=None):
    """註冊紀錄的 kind（`orchestrators.kind_of`；沒有紀錄＝bg）。讀不到註冊檔或 lib 時退回檔案系統：
    沒有 jobs 目錄、有 chill-inbox（register 替 interactive 建的）＝interactive——寧可少開一條終端。"""
    try:
        import orchestrators                 # panel.py 已把 dispatch 放進 sys.path
        return orchestrators.kind_of(sid)
    except (ImportError, ValueError, OSError):
        return "interactive" if panel_inbox.interactive_box(sid, jobs_dir) else "bg"


def interactive_ids(path=None, jobs_dir=None):
    """登記檔（嚴格）裡 kind=interactive 的 orchestrator（桌面 app 的 session）。面板不對它們開終端。"""
    return frozenset(i for i in attachable_ids(path) if kind_of(i, jobs_dir) == "interactive")


def _ps_one(pid):
    """單一 pid 的 ps 列（格式同 panel_proctree.PS_ARGS）。回 (stdout, 錯誤訊息)。"""
    argv = ["ps", "-o", panel_proctree.PS_ARGS[2], "-p", str(int(pid))]
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=5,
                           env={**os.environ, **panel_proctree.PS_ENV})
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        return "", f"ps failed ({type(exc).__name__})"
    if r.returncode not in (0, 1):           # 1＝沒有這個 pid（不是錯誤，是「不在」）
        return "", f"ps exited with rc={r.returncode}"
    return r.stdout, ""


def _session_record(sid, sessions_dir):
    """`~/.claude/sessions/<pid>.json` 裡 sessionId 前 8 碼＝sid、kind＝interactive 的那一筆。沒有回 None。"""
    try:
        names = sorted(os.listdir(sessions_dir))
    except OSError:
        return None
    for name in names:
        m = _PID_FILE_RE.match(name)
        path = os.path.join(sessions_dir, name)
        try:
            if not m or os.path.getsize(path) > MAX_SESSION_BYTES:
                continue
            with io.open(path, encoding="utf-8") as fh:
                rec = json.load(fh)
        except (OSError, ValueError):
            continue
        if (isinstance(rec, dict) and rec.get("kind") == "interactive" and rec.get("pid") == int(m.group(1))
                and str(rec.get("sessionId") or "")[:8] == sid):
            return rec
    return None


def interactive(sid, sessions_dir=None, ps=None):
    """桌面 app 的互動 session 還在嗎？回 (verdict, 資料)：verdict＝alive｜ended｜unknown；
    資料＝{name, status, app_link}（只在找得到登記時有）。pid 加 procStart 驗身分，PID 重用不算活著。"""
    rec = _session_record(sid, sessions_dir or SESSIONS_DIR)
    if rec is None:
        return "ended", {}
    host = str(rec.get("hostSessionId") or "")
    status = str(rec.get("status") or "")
    info = {"name": str(rec.get("name") or "")[:MAX_NOTE],
            "status": status if status in ("busy", "idle") else "",
            "app_link": APP_LINK_PREFIX + host if _HOST_RE.match(host) else ""}
    text, err = (ps or _ps_one)(rec["pid"])
    if err:
        return "unknown", info
    proc = panel_proctree.parse_ps(text)[0].get(rec["pid"])
    if proc is None or proc["start"] != panel_proctree.normalize_start(rec.get("procStart")):
        return "ended", {}
    return "alive", info


# ── 右欄常駐誰 ────────────────────────────────────────────
# 2026-09-14 Leon 試用抓到：右欄常駐的是「登記檔第一支語法合法的 id」，不看它還在不在。
# 登記檔第一行 355af22c 已在 09-12 被 kill（jobs 目錄都沒了），右欄 attach 它 →「已斷開：attach 行程已結束」。
# 登記檔的用途就是交接時舊的留著、新的加在後面，所以**第一支是最舊的那支**，要取最後一支還活著的。
def liveness(sid, agents, jobs_dir=None, sessions_dir=None, ps=None):
    """回 ("alive" | "ended" | "unknown", 理由)。

    **讀不到是「不知道」，不是「不存在」**（同 `status()` 的 agents_error）：
      - agents 是 None（`claude agents` 讀不到）→ 不拿 agents 下結論
      - jobs 目錄 stat 失敗但不是「不存在」（權限等）→ 不拿 jobs 下結論
    只有**讀得到而且說它不在／已結束**才判 ended：jobs 目錄不存在、agents 名單裡沒有它、
    或 state 是 done／stopped。
    """
    try:
        os.stat(os.path.join(jobs_dir or JOBS_DIR, sid))
        jobs_known, jobs_there = True, True
    except FileNotFoundError:
        jobs_known, jobs_there = True, False
    except OSError:
        jobs_known, jobs_there = False, False
    if jobs_known and not jobs_there:
        if kind_of(sid, jobs_dir) == "interactive":            # 桌面 app 的 orchestrator：看 sessions 登記
            verdict, _ = interactive(sid, sessions_dir, ps)
            if verdict == "ended":
                return "ended", "桌面 app 的 session 已結束（~/.claude/sessions 沒有它的行程）"
            return verdict, ("" if verdict == "alive" else "讀不到行程表，不知道桌面 app 的 session 還在不在")
        return "ended", f"~/.claude/jobs/{sid} 不存在（session 已被刪除）"
    if agents is None:
        return "unknown", "claude agents --all 讀不到，不知道它還在不在"
    agent = next((a for a in agents if str(a.get("id") or "") == sid), None)
    if agent is None:
        return "ended", "claude agents --all 查無這個 id"
    state = str(agent.get("state") or "")
    if state in ENDED_STATES:
        return "ended", f"agents 記 {state}（右欄不自動連：attach 會把它叫回背景）"
    if not jobs_known:
        return "unknown", "讀不到 jobs 目錄，不知道它還在不在"
    return "alive", ""


# ── 現任是誰（2026-09-21）────────────────────────────────
# Leon 兩次在面板上找不到 orchestrator。機制：orchestrator 每做完一輪，agents 的 state 就是 `done`
# （d92c8abd 的 timeline 裡有 12 次），而 `liveness()` 把 done 判成 ended——那是對的**授權**判斷
# （attach 一支 done 的會把它叫醒），卻被拿來回答「現在是哪一支」。結果右欄那一格隨著每一輪
# 出現又消失，或是**跳回登記檔裡的前一任**（前一任若還掛著 blocked 就被當成活著的挑中）。
# 所以拆成兩個問題：
#   - 現任是誰（`presence`）：只有**確定消失**（jobs 目錄不在、agents 查無、stopped）才讓位。
#     done 不是消失，是「這一輪做完、在等你」。
#   - 右欄要不要自動 attach（`liveness`）：語意不變，done 照舊不 attach。
PRESENCE_ALIVE, PRESENCE_IDLE, PRESENCE_UNKNOWN, PRESENCE_GONE = "alive", "idle", "unknown", "gone"
IDLE_STATES = frozenset({"done"})


def presence(sid, agents, jobs_dir=None, sessions_dir=None, ps=None):
    """回 alive | idle | unknown | gone。只拿來決定「現任是誰」，不拿來授權 attach。"""
    verdict, _ = liveness(sid, agents, jobs_dir, sessions_dir, ps)
    if verdict != "ended":
        return PRESENCE_ALIVE if verdict == "alive" else PRESENCE_UNKNOWN
    agent = next((a for a in (agents or []) if str(a.get("id") or "") == sid), None)
    if agent is not None and str(agent.get("state") or "") in IDLE_STATES:
        return PRESENCE_IDLE
    return PRESENCE_GONE


def wakeable(sid, agents, jobs_dir=None):
    """人明確要求 attach 時准不准（2026-09-22，頂列那一格）：只有**這一輪做完（idle）**才准。

    stopped、jobs 不在、agents 查無（gone）不准——那是復活不是叫醒；alive／unknown 本來就不會被 410 擋，
    這裡回 False 只表示「不需要例外」。

    ⚠️ 另外要求 jobs 目錄**確定在**：`presence()` 只要 agents 記 done 就回 idle，
    不管 jobs 目錄是不是已經不在（被刪的 session）——那對「現任是誰」影響不大，對授權不行。"""
    if presence(sid, agents, jobs_dir) != PRESENCE_IDLE:
        return False
    try:
        os.stat(os.path.join(jobs_dir or JOBS_DIR, sid))
    except OSError:
        return False
    return True


def pick_current(recs, presences):
    """現任：嚴格解析的行裡，登記檔**最後**一支沒有確定消失的。回 (id 或 None, presence 或 "")。"""
    for rec in reversed([r for r in recs if r["strict"]]):
        pres = presences.get(rec["id"], PRESENCE_UNKNOWN)
        if pres != PRESENCE_GONE:
            return rec["id"], pres
    return None, ""


def pick_primary(recs, verdicts, presences=None):
    """右欄常駐的那一支。回 (id 或 None, 沒有時的理由)。

    規則：先找現任（`pick_current`），現任能 attach（活著或不知道）就是它；
    現任這一輪做完了（done）就**不常駐任何人**——**不退回前一任**。
    沒給 `presences` 時用 `verdicts` 推：ended 當成消失、其餘照原樣。

    2026-09-21 以前的規則是「確定活著的優先於不知道的」，理由是怕讀不到的那一輪跳來跳去；
    但 agents 讀不到時**每一支**都是不知道，那條規則擋不到它要擋的，反而讓前一任有機會搶走右欄。
    """
    strict = [r for r in recs if r["strict"]]
    if presences is None:
        by_verdict = {"ended": PRESENCE_GONE, "alive": PRESENCE_ALIVE}
        presences = {r["id"]: by_verdict.get(verdicts.get(r["id"], ("unknown",))[0], PRESENCE_UNKNOWN)
                     for r in strict}
    cur, pres = pick_current(recs, presences)
    if cur is None:
        return None, ("登記的 orchestrator 都已結束" if strict
                      else "登記檔裡沒有可以常駐的 orchestrator")
    if pres == PRESENCE_IDLE:
        return None, f"orchestrator {cur} 這一輪做完了、在等你（done）；右欄不自動連，attach 會叫醒它"
    return cur, ""


def primary(agents, path=None, jobs_dir=None, now=None, sessions_dir=None, ps=None):
    """右欄第一格要常駐誰。`agents` 是 `claude agents --json --all` 的清單，或 None（讀不到）。

    **`agents` 讀不到（None）不是「查無此 orchestrator」，是「不知道」**：分開報成
    `agents_error`，而 `pick_primary()` 不拿「不知道」當「已結束」——讀不到不是證據。

    回傳刻意只有一支：這個端點的唯一消費者是 `js/orch.js` → `right-term.setOrchestrator()`。
    多回的每一欄都會變成「面板 origin 上的 JS 拿得到的 orchestrator 資料」，
    而那個 origin 就是被 XSS 之後最值錢的那一個（見 PANEL-XSS-AUDIT.md）。

    `inbox` 只有計數與秒數、不回內容與路徑，給**沒有終端時**的說話框顯示
    （`panel.html` 的 `#rt-remote`：遠端層或 `PANEL_TERMINAL=0`）。
    登記檔路徑也不回給瀏覽器；讀取失敗只回不含路徑的通用訊息。
    """
    now = time.time() if now is None else now
    recs, err = entries(path)
    agents_error = ("claude agents --all 讀不到，state 這一欄是「不知道」不是「不存在」"
                    if agents is None else "")
    verdicts = {rec["id"]: liveness(rec["id"], agents, jobs_dir, sessions_dir, ps) for rec in recs if rec["strict"]}
    presences = {rec["id"]: presence(rec["id"], agents, jobs_dir, sessions_dir, ps) for rec in recs if rec["strict"]}
    pid, why = pick_primary(recs, verdicts, presences)
    cur, pres = pick_current(recs, presences)
    if cur and kind_of(cur, jobs_dir) == "interactive":
        return _interactive_primary(cur, pres, err, agents_error, now, jobs_dir, sessions_dir, ps)
    agent = next((a for a in (agents or []) if str(a.get("id") or "") == cur), None) if cur else None
    return {
        "error": "讀不到 orchestrator 登記檔" if err else "",
        "agents_error": agents_error,
        # 右欄常駐誰**由伺服器決定**（前端照畫）：前端各自挑一次的話，挑法會跟這裡漂移。
        "primary": pid,
        # 現任是誰、它在不在（頂列那一格畫的）。`primary` 是 None 時它仍可能有值：現任這一輪做完了。
        "current": cur,
        "presence": pres,
        # 頂列那一格能不能點（點了＝attach 現任）。終端的放行照舊由 `attachable_ids()` 在伺服器端擋，
        # 這一欄只是讓前端別畫一個點了必被拒的按鈕。
        "attachable": bool(cur) and cur in attachable_ids(path),
        "label": (agent or {}).get("name") or cur or "",
        "state": str((agent or {}).get("state") or "") if agents is not None else "",
        "why": why,
        "inbox": (panel_inbox.pending(pid, now, jobs_dir) if pid else dict(panel_inbox.UNKNOWN)),
        "kind": "bg",
        "app_link": "",
    }


def _interactive_primary(cur, pres, err, agents_error, now, jobs_dir, sessions_dir, ps):
    """現任是桌面 app 的互動 session：右欄**不常駐終端**（primary＝None），頂列講名稱、busy／idle，點了開 Claude app。"""
    _, info = interactive(cur, sessions_dir, ps)
    return {
        "error": "讀不到 orchestrator 登記檔" if err else "",
        "agents_error": agents_error,
        "primary": None,
        "current": cur,
        "presence": pres,
        "attachable": False,
        "label": info.get("name") or cur,
        "state": info.get("status", ""),
        "why": "orchestrator 是桌面 app 的 session：在 Claude app 裡跟它說話（訊息在它下一輪結束時遞送）",
        "inbox": panel_inbox.pending(cur, now, jobs_dir),
        "kind": "interactive",
        "app_link": info.get("app_link", ""),
    }
