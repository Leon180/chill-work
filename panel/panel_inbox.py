#!/usr/bin/env python3
"""「訊息還在等牠讀」與「看起來在工作、其實停了」。**唯讀。**

## 為什麼要有

Leon 2026-09-15：「在任務的『跟牠說話』那邊輸入後有時候會沒有反應」。兩種形狀：

1. 牠真的在忙一個長回合。`tell` 寫進 `~/.claude/jobs/<id>/inbox`，Stop hook
   （`dispatch/hooks/deliver-inbox.sh`）要等**回合結束**才遞送。面板送出後只閃一行「已投遞」，
   抽屜一重開就沒了——之後沒有任何地方說「訊息還在等」。
2. state 說 working，行程其實停了（c1e8d1fd 09:22 失敗後 state 仍寫 working）。
   沒有回合結束可以觸發 hook，訊息**永遠不會送達**。

## 兩個欄位

- `inbox`：`{known, pending, oldest_at, oldest_age_s, from_panel, from_orchestrator}`。
  只算 hook 會遞送的那些（頂層、非點開頭的 `*.md`／`*.txt`；遞送後被搬進 `.done/`）。
  **不回訊息內容、不回檔名、不回路徑。**
  jobs/<id> 目錄不存在或讀不到＝`{known: False}`，不是 0。
  jobs/<id> 在、inbox 還沒建（從來沒人送過；`do_tell` 送第一則時才建）＝已知的 0。
- `alive`：`{transcript_known, transcript_idle_s, likely_stopped, why}`。
  活體訊號只信 transcript（orchestrator memory `bg_session_liveness_signal.md`：
  state.json／agents／面板都會說謊）。transcript 只會 append，所以它的 mtime 就是「最後一次成長」。
  子代理寫的是 `<uuid>/subagents/*.jsonl`，主 transcript 在長的 Agent 呼叫期間不動——一併算進去，
  不然「牠派了一個跑十分鐘的子代理」會被判成停了。

`likely_stopped` 三條件：pose 是 working（`typing`）**且** transcript 超過 `STUCK_IDLE_S` 沒成長
**且** 有 pending 訊息。任一條**確定不成立**＝False；都沒被否定但有資料缺＝None（不猜）。

## 成本

`/api/state` 每 4 秒輪詢。這裡只做 listdir／stat（加上 state.json 取 linkScanPath，
沿用 `panel_resources.read_job`／`transcript_path`），整批結果快取 `TTL_S` 秒；
計算期間持鎖＝同時進來的請求共用同一次取樣。送出訊息後 `invalidate()` 讓下一輪立刻看到。
"""
import datetime
import os
import threading
import time

import panel_resources

JOBS_DIR = os.path.expanduser(os.environ.get("PANEL_JOBS_DIR") or "~/.claude/jobs")
# 桌面 app 的 orchestrator（kind=interactive，orchestrators.py register）沒有 jobs 目錄，信箱是 chill-inbox/<id>/ 本身。
CHILL_INBOX_DIR = os.path.expanduser(os.environ.get("CHILL_INBOX_DIR") or "~/.claude/chill-inbox")
PROJECTS_DIR = os.path.expanduser(os.environ.get("PANEL_PROJECTS_DIR") or "~/.claude/projects")
STUCK_IDLE_S = float(os.environ.get("PANEL_STUCK_IDLE_S") or 600)
TTL_S = float(os.environ.get("PANEL_INBOX_TTL_S") or 2.5)

DONE_DIR = ".done"
DELIVERABLE = (".md", ".txt")        # deliver-inbox.sh：FILES=("$BOX"/*.md "$BOX"/*.txt)
WORKING_POSE = "typing"
UNKNOWN = {"known": False}


def _iso(epoch):
    return datetime.datetime.fromtimestamp(epoch, tz=datetime.timezone.utc).isoformat(timespec="seconds")


def _top_level(box):
    """box 底下**這一層**的 (名稱, mtime)，只收 hook 會遞送的檔。讀不到目錄就丟 OSError。"""
    out = []
    with os.scandir(box) as it:
        for entry in it:
            # 點開頭（含 .done/）不收：bash 的 glob 預設不匹配點開頭
            if entry.name.startswith(".") or not entry.name.endswith(DELIVERABLE):
                continue
            try:
                if entry.is_file():
                    out.append((entry.name, entry.stat().st_mtime))
            except OSError:
                continue          # 剛好被 hook 搬走：它已經不在等了
    return out


def interactive_box(sid, jobs_dir=None):
    """桌面 app 的 orchestrator 的信箱：沒有 `jobs/<id>/`、但有 `chill-inbox/<id>/`（orchestrators.py register 替
    kind=interactive 建的）→ 那個目錄；否則 None。與 orchestrators.inbox_dir、delivery.py、deliver-inbox.sh 等價。"""
    sid = str(sid or "")
    if not sid or os.sep in sid or sid.startswith(".") or os.path.isdir(os.path.join(jobs_dir or JOBS_DIR, sid)):
        return None
    box = os.path.join(CHILL_INBOX_DIR, sid)
    return box if os.path.isdir(box) else None


def box_for(sid, jobs_dir=None):
    """(信箱路徑, 它的上層存不存在才算「已知」的目錄)。bg job：jobs/<id>/inbox；桌面 orchestrator：chill-inbox/<id>/。"""
    chill = interactive_box(sid, jobs_dir)
    if chill:
        return chill, chill
    job_dir = os.path.join(jobs_dir or JOBS_DIR, sid)
    return os.path.join(job_dir, "inbox"), job_dir


def pending(sid, now=None, jobs_dir=None):
    """單一 session 的 inbox 計數。見檔頭。"""
    now = time.time() if now is None else now
    box, job_dir = box_for(sid, jobs_dir)
    try:
        entries = _top_level(box)
    except FileNotFoundError:
        if not os.path.isdir(job_dir):
            return dict(UNKNOWN)
        entries = []
    except OSError:
        return dict(UNKNOWN)
    if not entries:
        return {"known": True, "pending": 0, "oldest_at": None, "oldest_age_s": None,
                "from_panel": 0, "from_orchestrator": 0}
    oldest = min(m for _, m in entries)
    return {"known": True, "pending": len(entries), "oldest_at": _iso(oldest),
            "oldest_age_s": max(0, round(now - oldest)),
            "from_panel": sum(1 for n, _ in entries if n.endswith("-panel.md")),
            "from_orchestrator": sum(1 for n, _ in entries if n.endswith("-orchestrator.md"))}


def _newest_mtime(path):
    """主 transcript 與它的 subagents/*.jsonl 裡最新的 mtime。主檔讀不到回 None。"""
    try:
        newest = os.stat(path).st_mtime
    except OSError:
        return None
    try:
        with os.scandir(path[:-len(".jsonl")] + os.sep + "subagents") as it:
            for entry in it:
                if entry.name.endswith(".jsonl"):
                    try:
                        newest = max(newest, entry.stat().st_mtime)
                    except OSError:
                        continue
    except OSError:
        pass                  # 沒有子代理目錄是常態
    return newest


def transcript_idle_s(sid, now=None, jobs_dir=None, projects_dir=None):
    """距離 transcript 上次成長幾秒；找不到 transcript 回 None。"""
    now = time.time() if now is None else now
    job = panel_resources.read_job(jobs_dir or JOBS_DIR, sid)
    path = panel_resources.transcript_path(job, job.get("sessionId") or "", projects_dir or PROJECTS_DIR)
    newest = _newest_mtime(path) if path else None
    return None if newest is None else max(0, round(now - newest))


def judge(working, box, idle_s, threshold=None):
    """純函式。回 (True | False | None, 理由)。理由是固定句型，不含路徑。"""
    threshold = STUCK_IDLE_S if threshold is None else threshold
    if not working:
        return False, "不在工作中"
    if box.get("known") and box.get("pending", 0) == 0:
        return False, "沒有等著的訊息"
    if idle_s is not None and idle_s < threshold:
        return False, "transcript 最近還在長"
    if idle_s is None:
        return None, "找不到 transcript，無法判斷牠有沒有在動"
    if not box.get("known"):
        return None, "讀不到 inbox，無法判斷有沒有訊息在等"
    return True, f"transcript {idle_s} 秒沒有成長，而且有 {box['pending']} 則訊息在等"


def _one(row, now, jobs_dir, projects_dir):
    sid = str(row.get("id") or "")
    working = row.get("pose") == WORKING_POSE
    box = pending(sid, now, jobs_dir)
    # 工作中的一律量 transcript 多久沒長（2026-10-14 A-1）：以前只在「有訊息在等」時量，
    # 於是「在跑但其實沒動」的 worker 在未結案清單裡沒有停滯時間。likely_stopped 的判定不變（judge 仍要有訊息在等）。
    idle = transcript_idle_s(sid, now, jobs_dir, projects_dir) if working else None
    verdict, why = judge(working, box, idle)
    return {"inbox": box, "alive": {"transcript_known": idle is not None, "transcript_idle_s": idle,
                                    "likely_stopped": verdict, "why": why}}


class _Cache:
    def __init__(self):
        self._lock = threading.Lock()
        self._at = 0.0
        self._key = None
        self._value = None

    def get(self, key, build):
        with self._lock:          # 持鎖計算＝同時到的請求共用同一次取樣
            if self._value is None or self._key != key or time.monotonic() - self._at >= TTL_S:
                self._value = build()
                self._key = key
                self._at = time.monotonic()
            return self._value

    def clear(self):
        with self._lock:
            self._value, self._key, self._at = None, None, 0.0


CACHE = _Cache()


def annotate(rows, jobs_dir=None, projects_dir=None):
    """回**新的** rows，每列多 `inbox` 與 `alive`。不改動傳進來的 rows。"""
    key = tuple((str(r.get("id") or ""), r.get("pose")) for r in rows)

    def build():
        now = time.time()
        return {sid: _one({"id": sid, "pose": pose}, now, jobs_dir, projects_dir) for sid, pose in key}

    value = CACHE.get(key, build)
    return [dict(r, **value[str(r.get("id") or "")]) for r in rows]


def invalidate():
    """送出訊息後呼叫：下一輪 /api/state 立刻反映新的 pending。"""
    CACHE.clear()
