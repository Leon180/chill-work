#!/usr/bin/env python3
"""Orchestrator 的收件匣：現在有哪些 session 卡著、卡在什麼、手上有什麼會遺失。

為什麼要這支：`ORCHESTRATION.md` 的 R-3 寫著「worker 卡在權限提示，下一次輪詢就升級
給 Leon」。2026-09-05 實測那條規則失效過至少兩次——不是規則錯，是**沒有人輪詢**。
規則寫了不等於有人執行；把它變成一個指令，才有機會每輪都跑。

資料來源刻意分兩處，因為兩邊各自缺一半：
  - `claude agents --json --all`：**唯一可信的 state**（SKILL.md 實測：檔案會說 working
    而 CLI 說 blocked）。但它沒有「卡在什麼問題上」。
  - `~/.claude/jobs/<id>/state.json`：有 `needs`（卡住的問題原文）與 `updatedAt`，
    但 `state` 不可信。

⚠️ `pid` 欄位不是 session 自己的行程，是共用的 `claude bg-spare`（2026-09-05 實測：
`pid 17048` → `claude bg-spare --bg-spare /tmp/cc-daemon-501/…`）。
所以 `pid=None` 只能讀成「目前沒有 spare 掛在它上面」，**不能讀成「它死了」**。本工具不用 pid 判死。
"""
import concurrent.futures
import datetime
import glob
import json
import os
import re
import subprocess
import sys
import threading
import time

import config

JOBS = os.path.expanduser("~/.claude/jobs")
AGENTS_TIMEOUT_S = 5
_UNSET = object()
_RISK_CACHE_TTL_S = 30
_risk_lock = threading.Lock()
_risk_cache = {}
_risk_pending = set()
# 背景掃描的並行上限。以前每個 worktree 各起一條 thread、各跑 2 個 git 子程序，
# 板子 160+ 個 worktree 時快取一過期就同時湧出 ~330 個 git 行程（實測 2026-10-22），
# 把 `/api/state` 與整台機器一起拖慢。
RISK_WORKERS = 4
_risk_pool = None


def _sh(*args, timeout=15):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _agents():
    """只信 CLI。數不到就回 None，不要假裝知道。"""
    raw = _sh("claude", "agents", "--json", "--all", timeout=AGENTS_TIMEOUT_S)
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return [r for r in data if r.get("kind") == "background"]


def _job(jid):
    try:
        with open(os.path.join(JOBS, jid, "state.json")) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def _stale_hours(iso):
    if not iso:
        return None
    try:
        then = datetime.datetime.fromisoformat(iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    return (datetime.datetime.now(datetime.timezone.utc) - then).total_seconds() / 3600


def _at_risk(worktree):
    """回 (未提交檔數, 未 push 的 commit 數)。查不到就回 None，不猜。"""
    if not worktree or not os.path.isdir(worktree):
        return None
    dirty = _sh("/usr/bin/git", "-C", worktree, "status", "--short")
    # 「只存在本機」的正確算法是「不在任何遠端 ref 上」。
    #
    # 2026-09-05 踩過：先用 `origin/<branch>..HEAD` 回報 `2aec8937` 有 **73 個未推 commit**，
    # 改用 `origin/main..HEAD` 得到 3 個，而實際只存在本機的是 **1 個，且是 merge commit**
    # （內容兩邊都已在遠端）。前兩種算法都會在 rebase／merge 之後嚴重高估，
    # 而高估的方向是「叫人去備份其實已經備份過的東西」。
    ahead = _sh("/usr/bin/git", "-C", worktree, "log", "--oneline", "HEAD", "--not", "--remotes")
    return len(dirty.splitlines()), len(ahead.splitlines())


def _at_risk_background(worktree):
    """Return the last risk result immediately and refresh it off the request path.

    A stuck filesystem or Git lock must not hold `/api/state`, because that endpoint drives
    the main board and the desktop worker pets.  `None` means the risk scan is still pending
    or unavailable; callers already render that as unknown.
    """
    if not worktree or not os.path.isdir(worktree):
        return None
    key = os.path.realpath(worktree)
    now = time.time()
    with _risk_lock:
        hit = _risk_cache.get(key)
        value = hit[1] if hit else None
        if hit and now - hit[0] < _RISK_CACHE_TTL_S:
            return value
        if key in _risk_pending:
            return value
        _risk_pending.add(key)

    def refresh():
        try:
            value = _at_risk(key)
            with _risk_lock:
                _risk_cache[key] = (time.time(), value)
        finally:
            with _risk_lock:
                _risk_pending.discard(key)

    _risk_executor().submit(refresh)
    return value


def _risk_executor():
    global _risk_pool
    with _risk_lock:
        if _risk_pool is None:
            _risk_pool = concurrent.futures.ThreadPoolExecutor(
                max_workers=RISK_WORKERS, thread_name_prefix="panel-risk-scan")
        return _risk_pool


ERR = re.compile(r"API Error|Connection lost|went to sleep|unavailable|Try again|timed out", re.I)


def errors(since_iso):
    """從 timeline.jsonl 撈失敗事件。

    為什麼不讀 state.json：**它只有最新狀態，失敗一旦恢復就被覆蓋。**
    2026-09-05 實測 `90fe53e1` —— state.json 的 detail 是 `continue`，
    而 timeline 裡明明白白留著 `API Error: Connection lost mid-response`。
    Leon 問「失敗為什麼沒回報」的答案就是這個：訊號在，但沒有人讀那個檔。

    同一支 session 失敗後可能自己恢復並正常完成（`01c50ec8` 失敗兩次仍交付 91K tokens 的工作），
    所以要分「最後一個事件就是錯誤」與「錯誤之後還有進展」——與 R12 的 blocked/dead 同一種鑑別。
    """
    out = []
    for path in glob.glob(os.path.join(JOBS, "*", "timeline.jsonl")):
        jid = os.path.basename(os.path.dirname(path))
        events, last_at = [], ""
        try:
            with open(path) as handle:
                for line in handle:
                    if '"at"' not in line:
                        continue
                    try:
                        row = json.loads(line)
                    except ValueError:
                        continue
                    at = row.get("at") or ""
                    if at:
                        last_at = at
                    if at >= since_iso and ERR.search(line):
                        events.append((at, (row.get("detail") or "")[:80]))
        except OSError:
            continue
        if events:
            recovered = last_at > events[-1][0]
            out.append({"id": jid, "name": _job(jid).get("name") or "",
                        "n": len(events), "last": events[-1], "recovered": recovered})
    out.sort(key=lambda r: (r["recovered"], r["last"][0]))
    return out


SESSIONS_DIR = os.path.expanduser("~/.claude/sessions")


def _live_session_ids():
    """`~/.claude/sessions/*.json` 裡登記的 sessionId 集合 —— 有行程掛著的那一集。"""
    out = set()
    for path in glob.glob(os.path.join(SESSIONS_DIR, "*.json")):
        try:
            with open(path) as handle:
                sid = json.load(handle).get("sessionId") or ""
        except (OSError, ValueError):
            continue
        if sid:
            out.add(sid[:8])
    return out


def no_live_process(row, live=None):
    """沒有行程掛在它上面。**這與 `blocked` 是兩件事，而外觀一模一樣。**

    ⚠️ **判準不是 `pid`。** 本檔開頭那條警語仍然成立：`pid` 是共用的 `claude bg-spare`，
    `pid=None` 只能讀成「目前沒有 spare 掛著」。這裡改用另一個訊號：
    **`~/.claude/sessions/` 裡有沒有它的登記檔**。

    2026-09-07 實測：`claude agents` 回 15 列、`sessions/` 只有 13 個檔，少的三支
    （`3b3c5ce3` / `e3576bbc` / `90fe53e1`）**全部 state=blocked、全部沒有 pid**。
    兩個獨立訊號同向，但只用後者當判準。

    為什麼要分出來：這幾支在 inbox 被列成「等你回答」，於是人以為有人在等他，
    **而送訊息過去不會有任何東西收到** —— `--tell` 寫進 inbox 目錄但沒有行程會讀它，
    要 `--wake` 才會從 transcript 重新起一個。Claude Code 的 agent view 也看不到它們
    （UI 顯示的是有行程的那一集），所以「我在 UI 找不到這支」與這件事是同一個原因。
    """
    live = _live_session_ids() if live is None else live
    return str(row.get("id") or "")[:8] not in live


def collect(agents=_UNSET, risk_reader=_at_risk):
    """Blocked worker rows.  A caller with one fresh agent snapshot can pass it in.

    The panel builds working, waiting, stopped, and settled sections together.  Reusing
    that one snapshot prevents four serial `claude agents` invocations from freezing the
    UI when the CLI is slow or unavailable.
    """
    rows = _agents() if agents is _UNSET else agents
    if rows is None:
        return None
    out = []
    for row in rows:
        if row.get("state") != "blocked":
            continue
        jid = row.get("id") or ""
        job = _job(jid)
        out.append({
            "id": jid,
            "name": row.get("name") or job.get("name") or "",
            "needs": (job.get("needs") or "").strip(),
            "stale_h": _stale_hours(job.get("updatedAt")),
            "tokens": job.get("tokens") or 0,
            "risk": risk_reader(job.get("worktreePath") or ""),
            # `waitingFor` 是唯一分得出「權限提示」與「提問」的欄位（2026-09-05 實測）。
            # 差別很實際：提問可以在 agent view 按 Space 用 peek panel 打字回；
            # **權限提示 peek 接不了**，只能 Enter 進去那支答，或用手機
            # （官方：「Approve tool calls from your phone」）。
            "waiting_for": (row.get("waitingFor") or "").strip(),
        })
    # 有問過問題的排前面；其次照停滯時間，越久越前面。
    out.sort(key=lambda r: (r["needs"] == "", -(r["stale_h"] or 0)))
    return out


# 全機並行度基準（2026-09-06 實測：1.274、多工具訊息 22.4%）。
# 低於它不必然是壞事，但看不見就不會有人管。重量請用 token_audit.py。
FLEET_PARALLELISM = 1.274

SNAPSHOT = "/tmp/dispatch-inbox-seen.json"


def _last_event(jid):
    """timeline 最後一筆事件的時間（秒前）。這是唯一客觀的「還在動嗎」。"""
    path = os.path.join(JOBS, jid, "timeline.jsonl")
    last = ""
    try:
        with open(path) as handle:
            for line in handle:
                if '"at"' in line:
                    try:
                        last = json.loads(line).get("at") or last
                    except ValueError:
                        pass
    except OSError:
        return None
    age = _stale_hours(last)
    return None if age is None else age * 3600


def working(agents=_UNSET):
    """正在跑的 session 與它們的進度訊號。

    ⚠️ **`fan` 裡的 todo 不是進度分母。** 2026-09-05 實測：全機 63 個 todo 項，
    `doneAt` 與 `startedAt` **全部是 0** —— 完成的會被移出 `fan`，留下的都是未完成。
    顯示成 `0/9` 會被讀成「0% 完成」，實際是「還剩 9 項」。

    真正客觀的訊號只有兩個：**token 增量**（單調遞增，騙不了）與 **timeline 心跳**。
    `detail` 是自報，參考用——今天已經證明過自報會錯（`state:done` 但零產出）。
    """
    rows = _agents() if agents is _UNSET else agents
    if rows is None:
        return None
    out = []
    for row in rows:
        if row.get("state") != "working":
            continue
        jid = row.get("id") or ""
        job = _job(jid)
        fan = job.get("fan") or []
        todos = [f for f in fan if f.get("kind") == "todo"]
        out.append({
            "id": jid,
            "name": row.get("name") or job.get("name") or "",
            "tokens": job.get("tokens") or 0,
            "detail": (job.get("detail") or "").strip(),
            "todo_left": len(todos),
            "todo_first": (todos[0].get("label") or "")[:44] if todos else "",
            "heartbeat_s": _last_event(jid),
        })
    out.sort(key=lambda r: -(r["tokens"] or 0))
    return out


def stopped(agents=_UNSET, risk_reader=_at_risk):
    """被 `--wake` 停下的 session。**它們在任何預設檢視裡都看不到。**

    2026-09-07 踩到：`--wake` 用 `claude stop` 換取「可以帶脈絡送訊息進去」，
    代價是該 session 轉成 `stopped`，而 **agent view 預設不顯示 stopped**——
    Leon 的畫面上它就消失了。實測 `claude --resume` 不管帶不帶旗標都回不去背景：
      - 帶 `-n` / `--bg` → CLI 明講「keeps its own saved options，
        所以你帶的旗標開了一份 copy」，那是分岔不是續談
      - 不帶旗標 → 續談成功（暗號對得上），但在前景跑完又回到 stopped

    **🚨 2026-09-07 當日更正：不是單向門。** 上面兩條只證明 `--resume` 回不去，
    而我沒測 `claude attach` 就下了「回不去」的結論。實測：

        claude attach 0598012f   →   印「Waking session 0598012f…」
                                     state: stopped → working，**回到預設檢視**

    所以正確的說法是：**`--resume` 續談但留在 stopped；`attach` 會把它叫回背景。**
    這一段仍然要留——`--wake` 之後到 `attach` 之前，它在 agent view 就是看不到，
    而那段時間可能很長（目前最久的一支 62 小時）。
    """
    rows = _agents_all() if agents is _UNSET else agents
    if rows is None:
        return None
    out = []
    for row in rows:
        if str(row.get("state")) != "stopped":
            continue
        jid = row.get("id") or ""
        job = _job(jid)
        out.append({
            "id": jid,
            "name": row.get("name") or job.get("name") or "",
            "tokens": job.get("tokens") or 0,
            "detail": (job.get("detail") or "").strip(),
            "stale_h": _stale_hours(job.get("updatedAt")),
            "risk": risk_reader(job.get("worktreePath") or ""),
        })
    out.sort(key=lambda r: (r["stale_h"] or 0))
    return out


def _agents_all():
    """含已停止／已完成的完整清單。`_agents()` 只給 active，看不到 stopped。"""
    raw = _sh("claude", "agents", "--json", "--all", timeout=AGENTS_TIMEOUT_S)
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return [r for r in data if r.get("kind") == "background"]


def _mark_new(rows, errs, work=None):
    """標出「上次看之後才出現／才改變」的項目。

    給 --watch 用：一個持續刷新的畫面若不標新項，等於還是要每次重讀全表。
    比對的是 (needs 文字) 與 (最後一次錯誤時間)，不是整列——因為停滯時數每次都在變。
    """
    try:
        with open(SNAPSHOT) as handle:
            seen = json.load(handle)
    except (OSError, ValueError):
        seen = {}
    now = {}
    for r in rows:
        now["q:" + r["id"]] = r["needs"][:200]
        r["is_new"] = seen.get("q:" + r["id"]) != r["needs"][:200]
    for e in errs:
        now["e:" + e["id"]] = e["last"][0]
        e["is_new"] = seen.get("e:" + e["id"]) != e["last"][0]
    for w in (work or []):
        now["t:" + w["id"]] = w["tokens"]
        prev = seen.get("t:" + w["id"])
        w["delta"] = None if prev is None else w["tokens"] - prev
    try:
        with open(SNAPSHOT, "w") as handle:
            json.dump(now, handle)
    except OSError:
        pass


CLOSED = os.path.expanduser("~/.claude/dispatch-closed.json")


def closed():
    """已被人工標記結案的 session。純本地帳，不需要碰到那支 session。"""
    try:
        with open(CLOSED) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def mark_closed(jid, reason=""):
    """結案的共同出口（dispatch.sh／orch.sh --close、--watch、--wake 改派、面板結案與結案盤點都經過這裡）。
    帳本寫好之後補紀錄（PLAN-P1 PR-3）：eval close 事件；有 task id 而且還沒終態就寫 task.closed。紀錄 fail-open。"""
    book = closed()
    book[jid] = {"at": datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"), "reason": reason}
    with open(CLOSED, "w") as handle:
        json.dump(book, handle, ensure_ascii=False, indent=2)
    _record_close(jid, "close", reason)
    return book[jid]


def unmark_closed(jid):
    book = closed()
    hit = book.pop(jid, None)
    with open(CLOSED, "w") as handle:
        json.dump(book, handle, ensure_ascii=False, indent=2)
    if hit is not None:
        _record_close(jid, "reopen")
    return hit


def _eval_events():
    """同一個 release（或 checkout）裡的 eval/events.py。用檔案路徑載入：eval 不在 sys.path 上。"""
    import importlib.util
    path = os.path.join(os.path.dirname(os.path.realpath(__file__)), os.pardir, "eval", "events.py")
    spec = importlib.util.spec_from_file_location("chill_eval_events", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _record_close(jid, phase, reason=""):
    """eval 的 close／reopen 事件（帶 attempt id 與理由），close 時再收掉對應的 task。任何一步失敗只出聲，不擋結案。"""
    key = _intent_key(jid)[:8]
    try:
        import attempts
        attempt = attempts.of_job(key)
    except Exception:  # noqa: BLE001
        attempt = ""
    detail = {k: v for k, v in (("attempt", attempt), ("reason", str(reason or "")[:300])) if v}
    try:
        _eval_events().log(key, phase, actor="orchestrator", detail=detail or None)
    except Exception as exc:  # noqa: BLE001
        print(f"⚠️ eval {phase} 事件沒寫成（{key}）：{type(exc).__name__}: {exc}", file=sys.stderr)
    if phase == "close":
        _close_task(key, reason)


def _close_task(key, reason):
    """intent 帶 task id、而且任務還沒終態 → task.closed：verify 已經 pass 的算 done，其他算 abandoned。"""
    task_id = str((intents().get(key) or {}).get("task") or "")
    if not task_id:
        return
    try:
        import auto_verify
        import task as tk
        row = tk.show(task_id)
        if not row or row["end_state"]:
            return
        passed = (auto_verify.read_record(key) or {}).get("status") == "pass"
        tk.close(task_id, "done" if passed else "abandoned", report=f"結案：{reason}"[:500], writer="inbox.close")
    except Exception as exc:  # noqa: BLE001
        print(f"⚠️ task.closed 沒寫成（{task_id}／{key}）：{type(exc).__name__}: {exc}", file=sys.stderr)


def tool_parallelism(jid):
    """回 (每則訊息的平均工具數, 多工具訊息%)，數不到回 (None, None)。

    為什麼放進 inbox：**這是我們唯一完全控制得了的 token 槓桿**。
    2026-09-06 實測，消耗量 ≈ 平均前綴 × 呼叫次數，而 cache read 佔原始 token 的
    97.8%、output 只有 0.3%。每一次呼叫不論做多少事，都要重讀 ~259K 的前綴——
    所以「一則訊息發幾個工具」直接決定要付幾次那個 259K。

    全機基準 1.274／多工具 22.4%。低於這個不必然是壞事（有些工作天生是串行的），
    但**看不見就不會有人管**，所以印出來。詳見 `~/lab/OBJECTIVE-token.md`。

    只掃該 session 自己的 transcript **尾端 2MB**，不呼叫 token_audit.collect()
    ——後者要掃全語料約 5 秒，放在每次 --inbox 裡太貴。

    ⚠️ 因此這個數字是**近況不是全程**。對照 token_audit 的全程算法（2026-09-06，
    11 支 live session）：10 支落在 ±0.15 內，1 支差 −0.345（`3fa47697`，
    高並行度的前半段落在 2MB 之外）。**要引用精確值用 token_audit，
    這裡的用途是「看得見、能當場調整」。**
    """
    path = _job(jid).get("linkScanPath") or ""
    if not path or not os.path.exists(path):
        return None, None
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as handle:
            handle.seek(max(0, size - 2 * 1024 * 1024))
            chunk = handle.read().decode("utf-8", "ignore")
    except OSError:
        return None, None
    # ⚠️ 必須依 message.id 聚合，不能逐行數。
    # 同一次 API 回應的每個 content block 是**各自獨立的一行**——那正是
    # token_audit.py 第 1 個量測陷阱（usage 被複製、逐筆加總膨脹 1.98×）的成因。
    # 逐行數的話每行只看得到一個 tool_use，六支不同 session 會全部得到剛好 1.000。
    # 2026-09-06 第一版就是這樣錯的，六個 1.000 太整齊才被抓到。
    per_msg = {}
    for line in chunk.splitlines():
        if '"tool_use"' not in line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue          # 尾端截斷的第一行必然壞掉，跳過即可
        message = event.get("message") or {}
        mid = message.get("id")
        content = message.get("content")
        if not mid or not isinstance(content, list):
            continue
        n = sum(1 for b in content if isinstance(b, dict) and b.get("type") == "tool_use")
        if n:
            per_msg[mid] = max(per_msg.get(mid, 0), n) if n > 1 else per_msg.get(mid, 0) + n
    if not per_msg:
        return None, None
    counts = list(per_msg.values())
    multi = sum(1 for c in counts if c > 1)
    return sum(counts) / len(counts), multi * 100.0 / len(counts)


def last_messages(jid, n=1):
    """transcript 裡最後 n 則 assistant 文字。

    這是「最新輸出訊息」的真來源——`state.json` 的 `detail` 是自報，
    今天已經證明自報會錯（`ccea6efd` 顯示 done、34,398 tokens、零產出）。
    transcript 動輒 18MB，所以只讀尾端 512KB，不整檔載入。
    """
    path = _job(jid).get("linkScanPath") or ""
    if not path or not os.path.exists(path):
        return []
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as handle:
            handle.seek(max(0, size - 512 * 1024))
            chunk = handle.read().decode("utf-8", "ignore")
    except OSError:
        return []
    out = []
    for line in chunk.splitlines():
        if '"assistant"' not in line:
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if row.get("isSidechain"):
            continue
        msg = row.get("message") or {}
        if msg.get("role") != "assistant":
            continue
        content = msg.get("content")
        if not isinstance(content, list):
            continue
        text = " ".join(b.get("text", "") for b in content
                        if isinstance(b, dict) and b.get("type") == "text").strip()
        if text:
            out.append(text)
    return out[-n:]


NEXT_ACTION_FILE = "NEXT_ACTION.json"


def _print_next_action(jid, worktree):
    """worker 留了結構化完工出口時，顯示一行摘要與 `next_action.py check` 的總結。只顯示，不執行。

    接在 report 而不是 verify.py：next_action.py 自己會跑 verify.py，反向接會遞迴。
    驗證器炸掉要印成「驗證器出錯」，不能看起來像 blocked（memory worker_claim_verification ③）。
    """
    if not os.path.exists(os.path.join(worktree, NEXT_ACTION_FILE)):
        return
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "next_action.py")
    try:
        proc = subprocess.run([sys.executable, script, "check", jid],
                              capture_output=True, text=True, timeout=900)
        result = json.loads(proc.stdout)
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        print(f"  完工出口: {NEXT_ACTION_FILE} 在，但驗證器出錯：{type(exc).__name__}: {str(exc)[:120]}")
        return
    names = ", ".join(str(a.get("action")) for a in result.get("actions") or []) or "（schema 未過）"
    print(f"  完工出口: {names} → {result.get('summary')}  {result.get('counts')}")
    first = next((r for r in result.get("rules") or [] if r.get("ok") is not True), None)
    if first:
        print(f"    {first.get('rule')}: {str(first.get('evidence'))[:140]}")
    print(f"    詳細：python3 {script} check {jid} --human")


def report(jid):
    """單一 session 的 brief report——不用切視窗就看得到全貌。"""
    job = _job(jid)
    if not job:
        print(f"找不到 {jid}")
        return 1
    print(f"=== {jid}  {job.get('name','')} ===")
    print(f"  state={job.get('state')}  tokens={job.get('tokens')}  更新於 {job.get('updatedAt')}")
    if job.get("worktreePath"):
        print(f"  worktree: {job['worktreePath']}")
        risk = _at_risk(job["worktreePath"])
        if risk:
            print(f"  產物: 未提交 {risk[0]} / 未推 {risk[1]}")
        _print_next_action(jid, job["worktreePath"])
    if job.get("needs"):
        print(f"\n  【在等什麼】\n  {job['needs'][:600]}")
    if job.get("output"):
        print(f"\n  【交付】\n  {json.dumps(job['output'], ensure_ascii=False)[:600]}")
    msgs = last_messages(jid, 2)
    if msgs:
        print("\n  【最後的輸出】")
        for m in msgs:
            print(f"  {m[:700]}")
    mark = closed().get(jid)
    if mark:
        print(f"\n  【已標記結案】{mark['at']}  {mark.get('reason','')}")
    return 0


INTENT = os.path.expanduser("~/.claude/dispatch-intent.json")


def intents():
    """派工當下記下的意圖：為什麼派、預期產物、接續誰。

    這是 agent view **結構上不可能有**的資料——它不知道 session 為什麼存在。
    有了它才驗得了三件事：
      1. `done` 是不是真的完成（比對預期產物是否存在）——官方的 Completed 只代表
         「agent loop 正常結束」，不代表產出正確（實測 `ccea6efd`：done、34,398 tokens、零產物）
      2. 優先序（這支擋住幾支）——不是停滯時數
      3. 任務鏈（誰接續誰）
    """
    try:
        with open(INTENT) as handle:
            book = json.load(handle)
    except (OSError, ValueError):
        return {}
    if not isinstance(book, dict):
        return {}
    # K-2b：key 正規化（剝 ANSI 色碼）。2026-09-22 實測 199 筆裡 67 筆存成 `\x1b[36m<id>\x1b[39m`
    # （orch.sh 從 `claude --bg` 的彩色輸出取 id），用 8 碼 id 查一律查不到——verify 的
    # expect 必備項因此對 v2 派工全部失效。讀的時候正規化，舊資料不用搬；乾淨的 key 優先。
    out = {}
    for key, value in book.items():
        clean = _intent_key(key)
        if clean not in out or clean == key:
            out[clean] = value
    return out


_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def _intent_key(sid):
    return _ANSI.sub("", str(sid or "")).strip()


def _provenance():
    """派工當下的來源（2026-10-15）：哪個實例、哪支 session 派的。instances.attribute() 的第 2、4 步靠它，
    不必等 orch-instance 標記。讀不到實例設定就只記派工者——不猜實例。"""
    out = {}
    own = os.path.basename((os.environ.get("CLAUDE_JOB_DIR") or "").rstrip("/"))[:8]
    if re.match(r"^[0-9a-f]{8}$", own):
        out["dispatched_by_session"] = own
    try:
        import instances
        own = instances.caller_id()                     # 桌面 app 的互動 session 沒有 CLAUDE_JOB_DIR
        if own:
            out["dispatched_by_session"] = own
        owner = instances.owner_for_caller()
        out.update(instance=owner["instance"], owner=owner)
    except (ImportError, ValueError, KeyError, OSError):
        pass
    return out


def record_intent(sid, obj):
    book = intents()
    obj = {**_provenance(), **obj}                 # 呼叫端明示的值優先（例：--wake 改派沿用原 intent）
    book[_intent_key(sid)] = obj
    try:
        with open(INTENT, "w") as handle:
            json.dump(book, handle, ensure_ascii=False, indent=2)
    except OSError:
        pass
    return obj


def broken_promises():
    """已結束、但派工時聲明的產物不存在的 session。

    這是「Completed 判定太廣」的直接補救：官方看 loop 有沒有正常結束，
    我們看**當初說要產出的東西在不在**。
    """
    book = intents()
    rows = _agents()
    state_by_id = {r.get("id"): r.get("state") for r in (rows or [])}
    out = []
    for sid, obj in book.items():
        st = state_by_id.get(sid)
        if st not in ("done", "stopped"):
            continue
        job = _job(sid) or {}
        wt = job.get("worktreePath") or ""
        missing, removed = [], []
        for p in (obj.get("expect") or []):
            if _artifact_exists(p, wt):
                continue
            # 「不在」與「按規定移走」是兩件事。refactor 線的合約明寫「報告不進 main」，
            # 於是 f894184f 把三份報告 commit 後再刪、另存 ~/lab —— 完全照做，
            # 卻被這裡報成「宣稱完成但產物不存在」。**指控一個照做的 worker 比漏報更傷。**
            sha = _removed_by(p, wt)
            (removed if sha else missing).append(f"{p}（已由 {sha[:10]} 移除）" if sha else p)
        if missing:
            out.append({"id": sid, "state": st, "why": obj.get("why", ""),
                        "name": job.get("name") or obj.get("slug", ""),
                        "missing": missing, "removed": removed})
    return out


# 產物歸檔地。expect 用相對路徑時，除了 worktree 也要找這裡——
# 報告類產物的終點本來就不是 worktree。
def _archive_dirs():
    """設定的 paths.archive_dirs（預設 ~/lab）。用到才讀：v2 借用這支時 import 到的是 orchestrator 的 config。"""
    return config.path("paths.archive_dirs")


def _artifact_exists(p, worktree):
    """相對路徑要對著 **worktree** 解析，不是 orchestrator 的 cwd。

    2026-09-07：`eceade1d` 的 `APPORTION-GUARDS.md` 明明躺在它的 worktree 裡，
    卻因為 `os.path.exists("APPORTION-GUARDS.md")` 是對 orchestrator 的 cwd 求值
    而被報成不存在。當時兩則警報全是誤報——偵測器對當下母體的偽陽性是 100%，
    那已經不是雜訊，是把警報整個訓練成可以忽略。
    """
    p = _rel_to_worktree(os.path.expanduser(p), worktree)
    if os.path.isabs(p):
        return os.path.exists(p)
    if worktree and os.path.exists(os.path.join(worktree, p)):
        return True
    for root in _archive_dirs():
        rc = subprocess.run(["/usr/bin/find", root, "-name", os.path.basename(p)],
                            capture_output=True, text=True, timeout=30)
        if rc.stdout.strip():
            return True
    return False


def _rel_to_worktree(p, worktree):
    """worktree 底下的絕對路徑折回相對——`--expect` 兩種寫法都有人用，
    而只有折回去才問得出「是不是被 commit 刪掉的」。"""
    if worktree and os.path.isabs(p) and p.startswith(worktree.rstrip("/") + "/"):
        return p[len(worktree.rstrip("/")) + 1:]
    return p


def _removed_by(p, worktree):
    """回「把它刪掉的那個 commit」，沒有就回 ""。空手回空手，不猜。"""
    p = _rel_to_worktree(os.path.expanduser(p), worktree)
    if not worktree or os.path.isabs(p):
        return ""
    try:
        rc = subprocess.run(["/usr/bin/git", "-C", worktree, "log", "--oneline",
                             "--diff-filter=D", "-1", "--", p],
                            capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return ""
    return rc.stdout.split()[0] if rc.stdout.strip() else ""


def blocking_count(sid, book=None):
    """有幾支 session 的 `after` 指向它——即「它擋住幾支」。"""
    book = book if book is not None else intents()
    return sum(1 for o in book.values() if sid in (o.get("after") or []))


def tickets_for(sid, branch="", name=""):
    """解析一支 session 對應的 CU 單號，三層 fallback。

    1. 派工時明講的 `--ticket`（最準，intent sidecar）
    2. 分支名（`reconcile.TICKET_RE`，`CU-` 前綴可有可無）
    3. **session 名稱**——實測多數派工的 name 開頭就是單號（`86zz00011 OpenAPI批次查詢`）

    為什麼需要三層：實測 13 支在跑的 session **只有 1 支的分支名帶單號**，
    因為 `dispatch.sh` 用 slug 自動命名分支（`worktree-<slug>`）。
    只靠分支名，工作項脈絡的覆蓋率是 1/13。
    """
    import reconcile
    explicit = (intents().get(sid, {}) or {}).get("ticket")
    if explicit:
        return [explicit]
    for text in (branch, name):
        hit = sorted(set(reconcile.TICKET_RE.findall(text or "")))
        if hit:
            return hit
    return []


def links():
    """每支 session 的工作項脈絡：ClickUp 狀態 / issue / PR。

    刻意跟 `--inbox` 分開：這裡每支要打 1 次 `gh pr list` + 每張單 1 次 ClickUp REST，
    十幾支就要十幾秒。快速面板不該為此變慢。

    全部重用既有模組，不重寫：
      - `reconcile.branches()` 已經從分支名抽單號、查 PR
      - `clickup.statuses_for()` 批次取 ClickUp 狀態
      - `board.issues()` 取 GitHub issue
    查不到就標「查不到」，**不臆測**（`clickup.statuses_for` 的 docstring 就是這樣寫的）。
    """
    import reconcile, clickup, board

    rows = _agents()
    if rows is None:
        print("數不到 background session。")
        return 2
    live = [r for r in rows if r.get("state") in ("working", "blocked")]
    if not live:
        print("沒有在跑或卡住的 session。")
        return 0

    by_branch = {}
    for row in live:
        job = _job(row.get("id") or "")
        wt = job.get("worktreePath") or ""
        if not wt or not os.path.isdir(wt):
            continue
        branch = _sh("/usr/bin/git", "-C", wt, "branch", "--show-current")
        if branch:
            by_branch[row["id"]] = branch

    name_by_id = {r.get("id"): (r.get("name") or "") for r in live}
    tickets = {}
    for row in live:
        sid = row.get("id")
        tickets[sid] = tickets_for(sid, by_branch.get(sid, ""), name_by_id.get(sid, ""))

    all_tickets = sorted({t for ts in tickets.values() for t in ts})
    cu = clickup.statuses_for(all_tickets) if all_tickets else {}
    try:
        issue_rows = board.issues()
    except Exception:
        issue_rows = []
    issue_by_ticket = {}
    for issue in issue_rows:
        for t in issue.get("tickets") or []:
            issue_by_ticket.setdefault(t, []).append(issue.get("number"))

    print(f"=== 工作項脈絡：{len(live)} 支在跑／卡住 ===")
    for row in live:
        sid = row.get("id")
        job = _job(sid)
        branch = by_branch.get(sid, "")
        ts = tickets.get(sid) or []
        print(f"\n  {sid}  [{row.get('state')}]  {(row.get('name') or '')[:26]}")
        print(f"      分支：{branch or '（無 worktree）'}")
        if not ts:
            print("      單號：分支名與 session 名稱都沒有 CU 單號（派工時可用 --ticket 指定）")
        for t in ts:
            info = cu.get(t)
            st = info["status"] if info else "查不到"
            nm = (info or {}).get("name", "")
            print(f"      ClickUp {t}：{st}　{nm[:30]}")
            nums = issue_by_ticket.get(t)
            print(f"      issue：{', '.join('#' + str(n) for n in nums) if nums else '無對應 issue'}")
        pr = reconcile.pr_for_branch(branch) if branch else None
        if pr:
            print(f"      PR #{pr.get('number')}　{pr.get('state')}"
                  f"{'（draft）' if pr.get('draft') else ''}　base={pr.get('base')}")
        else:
            print("      PR：無")
    return 0


def sync_view():
    """階段①：對齊來源狀態。**純唯讀，不寫任何平台。**

    ⚠️ **這不是全量盤點。** 它只看「現在有 live session 的工作項」。

    為什麼分開（2026-09-05 實測）：`board.build()` 對**每一條 worktree 分支**打一次
    `gh pr list`，而 worktree 已經長到 **103 條**、單次 `gh` 約 **0.7 秒**
    → 光 PR 查詢就 **72 秒**，加上 ClickUp 與 issue 會超過 3 分鐘（實測 180 秒 timeout 被砍）。
    `SKILL.md` 記的「約 55 秒」是**當時的 worktree 數**量出來的，已過期——
    這是「用舊環境的資料訂常數」第二次咬人（第一次是 `max_active_workers=3`）。

    分工：
      - **本指令（面板）**：只查有 live session 的分支，約 10 秒，隨時可跑
      - **`run.sh`（排程 09:00）**：全量 103 條，約 2–3 分鐘，落檔 + 只在 P0／卡住時通知

    重用 `state.py` 的 canonical 對照與 `divergence()`，不重寫判定邏輯。
    """
    import reconcile, clickup, board, state

    started = datetime.datetime.now()
    rows = _agents()
    if rows is None:
        print("數不到 background session。")
        return 2
    live = [r for r in rows if r.get("state") in ("working", "blocked")]

    scoped = []
    for row in live:
        job = _job(row.get("id") or "")
        wt = job.get("worktreePath") or ""
        if not wt or not os.path.isdir(wt):
            continue
        branch = _sh("/usr/bin/git", "-C", wt, "branch", "--show-current")
        if not branch:
            continue
        scoped.append({"id": row["id"], "name": row.get("name") or "", "branch": branch,
                       "tickets": tickets_for(row["id"], branch, row.get("name") or "")})

    all_tickets = sorted({t for r in scoped for t in r["tickets"]})
    cu = clickup.statuses_for(all_tickets) if all_tickets else {}
    try:
        issue_rows = board.issues()
    except Exception:
        issue_rows = []
    issue_by_ticket = {}
    for issue in issue_rows:
        for t in issue.get("tickets") or []:
            issue_by_ticket.setdefault(t, []).append(issue.get("number"))

    pending = []
    for r in scoped:
        r["pr"] = reconcile.pr_for_branch(r["branch"])
        for t in r["tickets"]:
            info = cu.get(t)
            claim = state.from_clickup(info["status"], info.get("list_id"), info.get("space_id")) if info else None
            evidence = state.from_github_pr(r["pr"]) if r["pr"] else None
            # provable_envs 留空：本指令不查部署證據，所以任何「宣稱某環境」一律 UNKNOWN，
            # 不製造假警報（state.divergence 的 docstring 就是這樣規定的）。
            div = state.divergence(claim, evidence, provable_envs=())
            if div != state.NONE:
                pending.append({"ticket": t, "session": r["id"], "name": r["name"],
                                "claim": claim, "evidence": evidence, "div": div,
                                "issues": issue_by_ticket.get(t) or []})

    secs = (datetime.datetime.now() - started).total_seconds()
    print(f"=== 階段① 對齊（唯讀・{secs:.0f} 秒）===")
    print(f"  範圍：**只看有 live session 的分支** {len(scoped)} 條／單號 {len(all_tickets)} 張")
    print(f"  全量盤點（103 條 worktree）是 `run.sh` 排程 09:00 在做的，約 2–3 分鐘，不在這裡跑\n")

    if not pending:
        print("  這些工作項沒有可判定的落差（或證據不足，一律不宣告）。")
    else:
        print(f"--- 待你確認：{len(pending)} 筆 ---")
        for p in pending:
            iss = ", ".join(f"#{n}" for n in p["issues"]) or "無 issue"
            print(f"  {p['ticket']}　{p['div']}　票面={p['claim']}　證據={p['evidence']}　{iss}")
            print(f"      來自 session {p['session']}　{p['name'][:26]}")

    print("\n⚠️ 本指令不寫任何平台。要寫回去是 --confirm，且每一筆都要你明確說 yes。")
    return 0


def main():
    rows = collect()
    if rows is None:
        print("數不到 background session（claude agents 沒回）——不做任何判斷。")
        return 2
    if not rows:
        print("收件匣是空的：沒有 blocked 的 background session。")
        return 0

    asked = [r for r in rows if r["needs"]]
    risky = [r for r in rows if r["risk"] and (r["risk"][0] or r["risk"][1])]

    since = (datetime.datetime.now(datetime.timezone.utc)
             - datetime.timedelta(hours=48)).isoformat().replace("+00:00", "Z")
    errs = errors(since)
    work = working() or []
    # 結案要一次擋掉所有段落。先前只擋 ①，被標結案的殭屍照樣出現在 ③「進行中」，
    # 那比不擋更糟——人會以為自己標過的東西沒生效。
    work = [w for w in work if w["id"] not in closed()]
    _mark_new(rows, errs, work)

    book = closed()
    hidden = [r for r in rows if r["id"] in book]
    rows = [r for r in rows if r["id"] not in book]
    asked = [r for r in rows if r["needs"]]
    tail = f"（另有 {len(hidden)} 支已標記結案）" if hidden else ""
    broken = broken_promises()
    book = intents()
    for r in rows:
        r["blocking"] = blocking_count(r["id"], book)
        r["why"] = (book.get(r["id"], {}) or {}).get("why", "")
    # 優先序＝擋住幾支，不是等多久。等 100 小時但沒人等它，低於等 3 小時卻擋著三支的。
    rows.sort(key=lambda r: (-(r["blocking"]), r["needs"] == "", -(r["stale_h"] or 0)))
    asked = [r for r in rows if r["needs"]]

    if broken:
        print(f"🚨 宣稱完成但產物不存在：{len(broken)} 支")
        for b in broken:
            print(f"   {b['id']}  [{b['state']}]  {b['name'][:24]}")
            print(f"      缺：{', '.join(b['missing'])}")
            if b["why"]:
                print(f"      當初為了：{b['why'][:80]}")
        print()

    stuck_n = len([e for e in errs if not e["recovered"]])
    print(f"🟢 {len(work)} 在跑　🔴 {len(asked)} 等你　"
          f"⚠️ {len(errs)} 支近期出錯（{stuck_n} 支未恢復）\n")
    n_gate = len([r for r in rows if "permission" in (r.get("waiting_for") or "").lower()])
    print(f"=== ① 等你回答：{len(asked)} 支（共 {len(rows)} 支卡著）{tail} ===")
    print(f"    🔐 {n_gate} 支是權限提示（有對話框，要 attach 或用手機）"
          f"　💬 {len(rows) - n_gate} 支只是提問（**沒有對話框**，直接送訊息即可）")
    for r in rows:
        h = f"{r['stale_h']:.0f}h" if r["stale_h"] is not None else "?"
        risk = ""
        if r["risk"]:
            dirty, ahead = r["risk"]
            if dirty or ahead:
                risk = f"  [未提交 {dirty} / 未推 {ahead}]"
        new = "★ " if r.get("is_new") else "  "
        # 兩種「等你」長得很不一樣，混在一起會讓人去找不存在的對話框：
        #   🔐 權限提示 → 真的有對話框，peek 接不了，要 attach 或用手機
        #   💬 只是問題 → **沒有任何對話框**，它結束回合後閒置，直接送一則訊息即可
        is_gate = "permission" in r.get("waiting_for", "").lower()
        gate = "🔐 " if is_gate else "💬 "
        blk = f"  ⛓ 擋住 {r['blocking']} 支" if r.get("blocking") else ""
        print(f"{new}{gate}{r['id']}  停滯 {h:>5}  {r['tokens']:>7} tok  {r['name'][:22]}{risk}{blk}")
        if r.get("why"):
            print(f"      為了：{r['why'][:90]}")
        if r["needs"]:
            print(f"      → {r['needs'][:150]}")
        else:
            # CLI 說 blocked、卻沒留下問題＝多半是瞬時狀態，不是在等人。
            # 2026-09-05 實測：一支剛派的 session 在 CLI 顯示 blocked，同時 state.json
            # 是 working 且 tokens 正在增加。SKILL.md 的「只信 CLI」在這一格會誤報，
            # `needs` 是唯一分得出「等人」與「路過」的欄位。
            print("      → （沒留下問題；可能只是瞬時狀態，不是在等人）")

    if risky:
        print(f"\n=== 手上有東西會遺失：{len(risky)} 支 ===")
        for r in risky:
            dirty, ahead = r["risk"]
            print(f"  {r['id']}  未提交 {dirty} / 未推 {ahead}  {r['name'][:26]}")

    if errs:
        stuck = [e for e in errs if not e["recovered"]]
        print(f"\n=== ② 近 48 小時的失敗：{len(errs)} 支（其中 {len(stuck)} 支之後沒有進展）===")
        for e in errs:
            mark = "🔴 未恢復" if not e["recovered"] else "🟡 已恢復"
            new = "★ " if e.get("is_new") else "  "
            print(f"{new}{mark}  {e['id']}  {e['n']} 次  {e['name'][:20]}")
            print(f"      最後一次 {e['last'][0][11:19]}  {e['last'][1]}")
        print("  （來源是 timeline.jsonl；state.json 只有最新狀態，恢復後會把失敗覆蓋掉）")

    if work:
        print(f"\n=== ③ 進行中：{len(work)} 支 ===")
        for w in work:
            hb = f"{w['heartbeat_s']:.0f}s" if w["heartbeat_s"] is not None else "?"
            dl = f"+{w['delta']:,}" if w.get("delta") else ("—" if w.get("delta") == 0 else "首次")
            left = f"  剩 {w['todo_left']} 項" if w["todo_left"] else ""
            # 並行度：唯一我們完全控制得了的 token 槓桿。低於全機基準標記出來。
            par, _ = tool_parallelism(w["id"])
            pz = "  並行 ?" if par is None else (
                f"  並行 {par:.2f}" + ("⚠️" if par < FLEET_PARALLELISM else "  "))
            print(f"  {w['id']}  {w['tokens']:>7} tok ({dl})  心跳 {hb:>6}{pz}  "
                  f"{w['name'][:22]}{left}")
            if w["detail"]:
                print(f"      自報：{w['detail'][:100]}")
            msg = last_messages(w["id"], 1)
            if msg:
                print(f"      最後輸出：{msg[0][:160]}")
            if w["todo_first"]:
                print(f"      待辦：{w['todo_first']}")
        print("  （token 增量與心跳是客觀訊號；detail 是自報，剩餘項數不是完成率）")
        print(f"  ⚠️ = 並行度低於全機基準 {FLEET_PARALLELISM}。消耗量 ≈ 平均前綴 × 呼叫次數，"
              f"每次呼叫不論做多少事都要重讀 ~259K —— 見 ~/lab/OBJECTIVE-token.md。"
              f"\n     串行本身不是錯（有些工作天生如此）；它通常是「前提沒驗完，"
              f"只能一次問一件事」的表徵。")

    # ④ 被 --wake 停下的。**這一段沒有替代來源**：agent view 預設不顯示 stopped，
    #    所以少了這段，等於用 --wake 換來控制權卻把狀態藏起來。
    _closed = closed()
    stop_rows = [r for r in (stopped() or []) if r["id"] not in _closed]
    if stop_rows:
        print(f"\n=== ④ 已停下（`--wake` 過的，**agent view 看不到**）：{len(stop_rows)} 支 ===")
        for r in stop_rows:
            risk = r.get("risk") or (0, 0)
            warn = f"  [未提交 {risk[0]} / 未推 {risk[1]}]" if (risk[0] or risk[1]) else ""
            age = f"{r['stale_h']:.0f}h" if r["stale_h"] is not None else "?"
            print(f"  ⏸  {r['id']}  停滯 {age:>5}  {r['tokens']:>7} tok  {r['name'][:24]}{warn}")
            if r["detail"]:
                print(f"      自報：{r['detail'][:100]}")
        print("  （要繼續：`dispatch.sh --wake <id> <訊息檔>`；"
              "要**叫回 agent view 並自己打字**：`claude attach <id>`。"
              "⚠️ 只有 desktop agent view 看不到它們——**手機上仍然看得到**，2026-09-07 實測）")

    print("\n⚠️ 本表不判斷 session 是死是活——`pid` 指的是共用 bg-spare，不是它自己的行程。")
    return 0


if __name__ == "__main__":
    sys.exit(main())


def static_handoff():
    """HANDOFF-static.md 是私有檔（.gitignore），唯讀的 release 裡沒有：先找 config.private_dir()，再找程式碼旁邊。"""
    here = os.path.dirname(os.path.abspath(__file__))
    for base in (config.private_dir(), here):
        path = os.path.join(base, "HANDOFF-static.md")
        if os.path.isfile(path):
            return path
    return os.path.join(here, "HANDOFF-static.md")


# None＝用到時才找（import 時不碰 config，測試的替身 config 沒有 private_dir）；orchestrator/_run.py 會覆寫成 v2 那份。
STATIC_HANDOFF = None


def _pr_lines():
    """自己開的 open PR ＋ 每支的 CI 概況。取不到（含 config 沒設 repo.slug）就回空清單，不要讓交接因此失敗。"""
    slug = config.get("repo.slug", "")
    if not slug:
        return []
    raw = _sh("gh", "pr", "list", "--repo", slug,
              "--state", "open", "--author", "@me", "--json", "number,title,baseRefName",
              "-q", r'.[]|"\(.number)\t\(.baseRefName)\t\(.title)"', timeout=90)
    out = []
    for line in raw.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        out.append((parts[0], parts[1], parts[2][:52]))
    return out


def handoff():
    """靜態檔 ＋ 現算的板子。

    **為什麼不是一篇手寫的交接**：手寫的是快照，而快照一小時後就過期——
    在途 session 會變、PR 會被合、卡住的東西會解開。而**過期的快照看起來仍然有效**，
    那正是 2026-09-08 一整天在處理的形狀（issue 內文過期、`--inbox` 誤報、
    `#7181` 的內容早已被別人合掉卻還開著）。

    分工：不會變的（角色權責、硬規則、工具的坑、memory 索引）存檔；
    會變的（誰在跑、誰卡著、哪些 PR 開著）每次現算。
    """
    lines = []
    rows = collect()
    live = _live_session_ids()
    lines.append("## 一、板子（本節由 `--handoff` 現算，時間 " +
                 datetime.datetime.now().strftime("%Y-%m-%d %H:%M") + "）\n")

    work = working() or []
    if work:
        lines.append("### 進行中\n")
        for w in work:
            hb = w.get("heartbeat_s")
            lines.append(f"- **`{w['id']}`** {w['name'][:40]} — {w['tokens']:,} tok"
                         + (f"、心跳 {int(hb)}s" if hb else "")
                         + (f"\n  - 自報：{w['detail'][:90]}" if w.get("detail") else ""))
        lines.append("")

    if rows:
        lines.append("### 卡著等人\n")
        for r in rows:
            if r["id"] in closed():
                continue
            risk = ""
            if r.get("risk") and (r["risk"][0] or r["risk"][1]):
                risk = f"　⚠️ **未提交 {r['risk'][0]} / 未推 {r['risk'][1]}**"
            kind = "🔐 權限提示（只有人按得了）" if "permission" in (r.get("waiting_for") or "") else "💬 提問"
            dead = "" if r["id"] in live else "　❗**沒有行程 → `--tell` 送不進去，要 `--wake`**"
            lines.append(f"- **`{r['id']}`** {r['name'][:40]} — {kind}"
                         + (f"、停滯 {r['stale_h']:.0f}h" if r.get("stale_h") else "") + risk + dead)
            if r.get("needs"):
                lines.append(f"  - 在等：{r['needs'][:130]}")
        lines.append("")

    try:
        import capacity
        q = capacity.queued()
        if q:
            lines.append("### 佇列\n")
            for item in q:
                lines.append(f"- `{item['slug']}` — {item.get('name','')}（{item.get('queued_at','')}）")
            lines.append("")
    except Exception:
        pass

    prs = _pr_lines()
    if prs:
        lines.append(f"### 自己開的 open PR：{len(prs)} 支\n")
        for num, base, title in prs:
            lines.append(f"- [#{num}](https://github.com/{config.get('repo.slug', '')}/pull/{num}) →`{base}`　{title}")
        lines.append("")
    else:
        lines.append("### 自己開的 open PR：取不到（`gh` 沒回）——**不是零，是數不到**\n")

    ov = worker_overview()
    if ov:
        lines.append(f"### worker 全景（進行中 {len(ov['working'])} / 卡著 {len(ov['blocked'])} "
                     f"/ 已結束 {len(ov['done'])} / 已結案 {len(ov['closed'])}）\n")
        # 已結束但手上還有東西的，是最容易被下一任漏掉的一群 ——
        # `--inbox` 不列它們（它只答「誰卡著」），但它們的產出還沒有人處理。
        pending = [w for w in ov["done"] if w.get("risk") and (w["risk"][0] or w["risk"][1])]
        if pending:
            lines.append("**已結束、但手上有未提交／未推的東西（優先看這一群）**：\n")
            for w in pending:
                lines.append(f"- **`{w['id']}`** {w['name'][:38]} — 未提交 {w['risk'][0]} / 未推 {w['risk'][1]}"
                             + (f"\n  - 當初為了：{w['why']}" if w["why"] else "")
                             + (f"\n  - 預期產物：{', '.join(w['expect'])}" if w["expect"] else ""))
            lines.append("")
        other = [w for w in ov["done"] if w not in pending][:12]
        if other:
            lines.append("**其餘已結束（依 token 由多到少，只列前 12）**：\n")
            for w in other:
                lines.append(f"- `{w['id']}` {w['name'][:38]}　{w['tokens']:,} tok")
            lines.append(f"\n（完整清單：`claude agents --json --all`；單一支用 `--report <id>`）\n")

    asks, tpath = leon_asks(limit=80)
    if asks:
        lines.append(f"### Leon 在前一任 session 講過的話（最後 {len(asks)} 則，依序）\n")
        lines.append("> 這一份不可重建：它既不在 `jobs/` 也不在 memory 裡，只在 orchestrator 自己的 transcript。\n"
                     "> **漏掉它，接手的人會把已經定案的事重新問一次，或把否決過的方案再提一次。**\n")
        for a in asks:
            lines.append(f"- {a}")
        lines.append(f"\n完整 transcript（20MB 等級，需要時再挖）：`{tpath}`\n")
    else:
        lines.append("### ⚠️ 取不到前一任的對話紀錄\n\n"
                     "找不到 interactive session 的 transcript。**這是「數不到」不是「沒有」**——\n"
                     "手動找：`ls ~/.claude/projects/*/*.jsonl`，挑最近改動的那個。\n")

    bad = broken_promises()
    if bad:
        lines.append("### ⚠️ 宣稱完成但產物不存在\n")
        for b in bad:
            lines.append(f"- `{b['id']}` 缺 {', '.join(b['missing'])}")
        lines.append("  \n  ⚠️ 這個偵測器有偽陽性前科（worker 照 repo 慣例移了檔卻沒更新 claim）——**先查再信**。")
        lines.append("")

    try:
        with open(STATIC_HANDOFF or static_handoff()) as fh:
            tpl = fh.read()
    except OSError:
        return "\n".join(lines) + "\n\n（找不到 HANDOFF-static.md，只輸出板子）"
    return tpl.replace("{{BOARD}}", "\n".join(lines))


def _orchestrator_transcript():
    """找出**這台機器上最近活躍的 interactive session** 的 transcript 路徑。

    交接最缺的一塊是「前一任跟 Leon 講過什麼」。那些內容不在 jobs/ 也不在 memory 裡，
    只在 orchestrator 自己的 transcript。找不到就回 None —— 找不到與沒有要分得開。
    """
    raw = _sh("claude", "agents", "--json", "--all", timeout=30)
    try:
        rows = json.loads(raw)
    except ValueError:
        return None
    cand = [r for r in rows if r.get("kind") == "interactive" and r.get("sessionId")]
    if not cand:
        return None
    cand.sort(key=lambda r: r.get("startedAt") or 0, reverse=True)
    for r in cand:
        hits = glob.glob(os.path.expanduser(
            "~/.claude/projects/*/" + str(r["sessionId"]) + ".jsonl"))
        if hits:
            return hits[0]
    return None


def leon_asks(path=None, limit=None, width=110):
    """Leon 在 orchestrator session 裡講過的每一句，依序。

    **為什麼是這一份而不是完整 transcript**：完整的有 20MB／8000 行，貼不進去也讀不完。
    而真正不可重建的是「他要求過什麼、裁決過什麼」——那些既不在 jobs/ 也不在 memory，
    交接漏掉它，接手的人會把已經定案的事重新問一次，或把否決過的方案再提一次。

    只取 `type=user` 且非 sidechain、非工具結果、非系統注入的行。
    """
    path = path or _orchestrator_transcript()
    if not path or not os.path.exists(path):
        return None, None
    out = []
    for line in open(path):
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if obj.get("type") != "user" or obj.get("isSidechain"):
            continue
        content = (obj.get("message") or {}).get("content")
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            text = "".join(b.get("text", "") for b in content
                           if isinstance(b, dict) and b.get("type") == "text")
        else:
            continue
        text = text.strip()
        # 系統注入（<system-reminder>、<task-notification>、bridge 轉發）不是 Leon 說的
        if not text or text.startswith("<") or text.startswith("[SYSTEM"):
            continue
        one = " ".join(text.split())
        out.append(one[:width] + ("…" if len(one) > width else ""))
    if limit:
        out = out[-limit:]
    return out, path


def worker_overview():
    """**所有** worker 的概況，不只卡住的那幾支。

    `--inbox` 只回答「誰卡著」，那是每日輪詢要的；交接要的是另一個問題：
    「這一路派過什麼、產出在哪、哪些還沒被處理」。已交件但沒人看的那幾支，
    在 `--inbox` 裡是隱形的 —— 而它們正是最容易被下一任漏掉的東西。
    """
    rows = _agents()
    if rows is None:
        return None
    book = intents()
    done_closed = closed()
    buckets = {"working": [], "blocked": [], "done": [], "closed": []}
    for r in rows:
        jid = r.get("id") or ""
        job = _job(jid)
        risk = _at_risk(job.get("worktreePath") or "")
        it = book.get(jid) or {}
        item = {
            "id": jid,
            "name": r.get("name") or job.get("name") or "",
            "state": r.get("state"),
            "why": (it.get("why") or "")[:96],
            "expect": it.get("expect") or [],
            "tokens": job.get("tokens") or 0,
            "risk": risk,
        }
        if jid in done_closed:
            buckets["closed"].append(item)
        elif r.get("state") in ("working",):
            buckets["working"].append(item)
        elif r.get("state") in ("blocked",):
            buckets["blocked"].append(item)
        else:
            buckets["done"].append(item)
    for k in buckets:
        buckets[k].sort(key=lambda x: -(x["tokens"] or 0))
    return buckets
