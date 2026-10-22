#!/usr/bin/env python3
"""任務自動追蹤：有綁定的貓，替牠盯著對應的 ClickUp 單／GitHub issue／PR。

## 三條硬規則

**① 預設關，關閉時零對外呼叫。** 輪詢執行緒在關閉狀態下只睡覺，
連綁定都不算（算綁定要跑 `claude agents`）。開關存在本機檔，重啟後維持。

**② 只在面板上提示，完全不碰 Claude。** 沒有 `--tell`、沒有 `--wake`、
不寫任何 session 的 inbox、不寫 `~/.claude/jobs/`。產出只有兩個地方：
`<USER_DIR>/tracking/` 底下的檔案，與 `GET /api/tracking` 的回應。

**③ 錯的訊號與靜默失敗比沒有訊號更糟。** 每個來源都報「最後一次成功的時間」與
「最後一次的錯誤原文」；缺 ClickUp token 時明說「未設定 ClickUp token」，
不是安靜地少一半資料。第一次看到一個目標只建立基準線，**不把舊留言當新動態**。

## 偵測方式：快照＋比對

每輪把每個目標正規化成一棵固定形狀的樹、算 Merkle 根雜湊；根沒變就結束，
變了才沿著不同的分支找出變動節點、轉成事件，並把新的一版存進快照庫（最近 10 版）。
**不看 `date_updated`**。淺抓每輪做；深抓（翻完所有留言頁、抓每一個串）每 30 分鐘最多一次。

檔案分工：綁定 tracking_bind.py／抓取 tracking_sources.py／樹與 diff tracking_tree.py／
單一目標 tracking_poll.py／快照庫 tracking_store.py／面板動作 tracking_actions.py。取捨見 TRACKING.md。
"""
import json
import os
import re
import stat
import subprocess
import sys
import threading
import time

import tracking_bind
import tracking_pace
import tracking_poll
import tracking_sources as src
import tracking_tree
from tracking_actions import Actions
from tracking_lock import StoreLock
from tracking_pins import PinStore
from tracking_store import SnapshotStore
from tracking_watch import WatchMixin

DEFAULT_INTERVAL_S = 600         # 保守：10 分鐘一輪
DEEP_EVERY_S = 1800              # 深抓的最短間隔（依據見 TRACKING.md「深抓間隔」）
CLICKUP_ROUND_CAP = 80           # ClickUp 限 100 次／分鐘；一輪最多用 80，其餘留給別人
SEEN_KEEP, HISTORY_KEEP = 20000, 10
# 事件保留：未讀全留（上限 300）＋已讀保留 7 天且最多 200 則，截斷先丟最舊的已讀。
# 以前是「合計 300」——新的已讀會把舊的未讀擠掉，錯的方向（PANEL-NEXT.md §2.2）
UNREAD_KEEP, READ_KEEP, READ_KEEP_S = 300, 200, 7 * 86400
ESCALATE_STREAK = 2              # 暫時性錯誤：同一目標連續幾輪失敗才上頂端紅字
ERRORS_KEEP = 50                 # 一輪的失敗訊息最多留幾則（全部目標失敗時也不會無上限長）
TOKEN_ENV = "CLICKUP_API_TOKEN"


def _now():
    return time.time()


def _iso(ts):
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts)) if ts else ""


def user_dir():
    return os.path.expanduser(os.environ.get("PANEL_USER_DIR", "~/.cat-cafe-panel"))


def default_dir():
    return os.path.expanduser(os.environ.get("PANEL_TRACKING_DIR", os.path.join(user_dir(), "tracking")))


def resolve_token(token_dir):
    """回 (token, 來源說明, 警告)。**只看兩個地方**：環境變數與 `<token_dir>/clickup-token`
    （預設 `~/.cat-cafe-panel/clickup-token`）。不去找任何其他地方的憑證。"""
    token = (os.environ.get(TOKEN_ENV) or "").strip()
    if token:
        return token, f"環境變數 {TOKEN_ENV}", ""
    path = os.path.join(token_dir, "clickup-token")
    try:
        with open(path) as fh:
            token = fh.readline().strip()
        mode = os.stat(path).st_mode
    except OSError:
        return "", "", ""
    warn = ("檔案權限可被其他使用者讀取，建議 chmod 600"
            if mode & (stat.S_IRGRP | stat.S_IROTH) else "")
    return token, path.replace(os.path.expanduser("~"), "~"), warn


def _read_json(path, default):
    try:
        with open(path) as fh:
            data = json.load(fh)
        return data if isinstance(data, type(default)) else default
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as exc:
        print(f"[tracking] 讀不到 {path}：{exc}", file=sys.stderr)
        return default


def _write_json(path, data):
    """原子寫入（tmp + rename），權限 600——裡面有留言內文。"""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh, ensure_ascii=False)
    os.replace(tmp, path)


def trim_events(events, now):
    """保留策略。`events` 新的在前，所以依序收＝截斷時先丟最舊的。
    已讀的 7 天從「標為已讀的時間」算（沒有就用偵測到的時間）：剛標已讀的舊動態不該立刻消失。"""
    kept, unread, read = [], 0, 0
    for e in events:
        if not e.get("read"):
            if unread < UNREAD_KEEP:
                kept.append(e)
                unread += 1
        elif read < READ_KEEP and now - float(e.get("read_at") or e.get("at") or 0) <= READ_KEEP_S:
            kept.append(e)
            read += 1
    return kept


def urgent(err):
    """頂端紅字的條件：需要人處理的立刻紅；暫時性的要同一目標連續 ESCALATE_STREAK 輪。"""
    return err.get("kind") != src.TRANSIENT or int(err.get("streak") or 0) >= ESCALATE_STREAK


def source_view(v):
    """快照裡的一個來源。`last_error` 不清（錯誤不能被藏起來），但標出它現在算不算數：
    recovered＝之後有一輪這個來源完全沒錯；top＝要上頂端紅字（urgent 且沒恢復）。"""
    le = v.get("last_error")
    view = {**v, "last_ok_at": _iso(v.get("last_ok_at")), "last_error": None}
    view.pop("last_clean_at", None)
    if not le:
        return view
    at = le.get("at") or 0
    recovered = max(v.get("last_ok_at") or 0, v.get("last_clean_at") or 0) > at
    is_urgent = bool(le.get("urgent", True))           # 舊版 state.json 沒這欄：寧可紅
    view["last_error"] = {**le, "at": _iso(at), "messages": le.get("messages") or [le.get("message", "")],
                          "count": int(le.get("count") or 1), "urgent": is_urgent,
                          "recovered": recovered, "top": is_urgent and not recovered}
    return view


def repo_slug_from_git(repo_root):
    """從 `git remote get-url origin` 推 owner/repo。本機指令，不打 API。"""
    if not repo_root:
        return ""
    try:
        url = subprocess.run(["git", "-C", repo_root, "remote", "get-url", "origin"],
                             capture_output=True, text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""
    return slug_from_url(url)


def slug_from_url(url):
    """remote URL → owner/repo。**不比對主機名**：實測 example-repo 的 origin 是 SSH 別名
    `ssh://git@github.com/example-org/example-repo.git`，寫死 github.com 會推不出來。"""
    m = re.search(r"[:/]([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?$", str(url or "").strip())
    return m.group(1) if m else ""


class Tracker(Actions, WatchMixin):
    """引擎。所有外部依賴都由建構子注入，測試可以整組換掉。

    providers: cats() → 面板的貓；board() → board_snapshot()；agents() → claude agents --all；
               intents() → (dict, err)；repo() → "owner/repo"
    clients:   clickup(token) → ClickUpREST；github() → GitHubGh
    """

    _urgent = staticmethod(urgent)

    def __init__(self, store_dir, providers, clients=None, sleeper=None, token_dir=None, clock=None, bus_path=None):
        self.dir = store_dir
        self.bus_path = bus_path              # 事件匯流（tracking_bus.py）；None＝不寫（單元測試直接建 Tracker 時）
        self.token_dir = token_dir or user_dir()
        self.p = providers
        self.c = clients or {"clickup": src.ClickUpREST, "github": src.GitHubGh}
        self.now = clock or _now
        self._lock = threading.RLock()
        self._round_lock = threading.Lock()
        self._wake = threading.Event()
        self._sleep = sleeper or self._wake.wait
        self.snaps = SnapshotStore(store_dir, keep=HISTORY_KEEP)
        self.lock = StoreLock(store_dir)      # 單一寫者（見 tracking_lock.py）
        self.pins = PinStore(store_dir)       # 手動釘選（見 tracking_pins.py）
        self.config = {"enabled": False, "interval_s": DEFAULT_INTERVAL_S, "deep_every_s": DEEP_EVERY_S,
                       **_read_json(self._path("config.json"), {})}
        st = _read_json(self._path("state.json"), {})
        pick = lambda k: st.get(k) if isinstance(st.get(k), dict) else {}     # noqa: E731
        self.targets, self.sources = pick("targets"), pick("sources")
        self.last_round, self.selfids, self.selfcheck = pick("last_round"), pick("self"), pick("selfcheck")
        self.selfcheck.pop("running", None)          # 重啟前沒跑完的自檢不會再回來
        self.notif = pick("notifications")            # GitHub 通知來源的狀態（見 tracking_notify.py）
        pace = pick("pace")                           # 適應式間隔與 429 的狀態（見 tracking_pace.py）
        self.effective_s = pace.get("effective_s") or None
        self.blocked_until = pace.get("blocked_until") or 0
        self.assigned = pick("assigned")              # 指派給 Leon 的 ClickUp 單（見 tracking_bus.py「追蹤集補洞」）
        self.feed = pick("feed")                      # 變更 feed 的 list 快照與深抓集（見 tracking_feed.py）
        self._bus_batch = []
        self._polled_ok = []
        ev = _read_json(self._path("events.json"), {})
        self.events = [e for e in ev.get("events", []) if isinstance(e, dict)]
        self.seen = [k for k in ev.get("seen", []) if isinstance(k, str)]
        self._seen_set = set(self.seen)
        self.bindings = {"by_cat": {}, "targets": {}, "at": 0, "notes": []}
        self.next_at = 0.0
        self._manual_at = 0.0
        self._learn_streak = {}

    def _path(self, name):
        return os.path.join(self.dir, name)

    # ── 持久化 ──────────────────────────────────────────
    def _save_state(self):
        _write_json(self._path("state.json"), {
            "targets": self.targets, "sources": self.sources, "last_round": self.last_round,
            "self": self.selfids, "selfcheck": self.selfcheck, "notifications": self.notif, "assigned": self.assigned,
            "feed": self.feed,
            "pace": {"effective_s": self.effective_s, "blocked_until": self.blocked_until}})

    def _save_events(self):
        _write_json(self._path("events.json"), {"events": self.events, "seen": self.seen})

    def _save_config(self):
        _write_json(self._path("config.json"), self.config)

    # ── 一輪 ────────────────────────────────────────────
    def compute_bindings(self):
        notes = []
        board = self.p["board"]() or {}
        data = board.get("data")
        if not data:
            notes.append("關係圖資料（/api/board）還沒算好或算失敗，這一輪只用 dispatch-intent 的單號"
                         + (f"：{board.get('error')}" if board.get("error") else ""))
        elif board.get("age_s") and board["age_s"] > 6 * 3600:
            notes.append(f"關係圖資料是 {round(board['age_s'] / 3600)} 小時前算的；"
                         "worktree／PR 的綁定以那時為準（到 /graph 按重算可更新）")
        intents, err = self.p["intents"]()
        if err:
            notes.append(err)
        repo = self.p["repo"]()
        if not repo:
            notes.append("推不出 GitHub repo（remote get-url origin），這一輪不追 GitHub")
        by_cat, targets = tracking_bind.compute(self.p["cats"](), data, intents,
                                                self.p["agents"]() or [], repo)
        return {"by_cat": by_cat, "targets": targets, "at": self.now(), "notes": notes,
                "board_age_s": board.get("age_s"), "repo": repo}

    def run_round(self):
        """跑一輪。回本輪新提示的事件數。不在鎖內打網路。"""
        if not self.config.get("enabled"):
            return 0
        if not self.lock.claim():             # 別的面板在追這份資料：這裡不輪詢、不寫檔
            return 0
        if not self._round_lock.acquire(blocking=False):
            return 0
        started = self.now()
        try:
            try:
                b = self.compute_bindings()
            except Exception as exc:                  # noqa: BLE001 背景執行緒不能靜默死掉
                self._finish_round(started, 0, f"綁定來源讀取失敗：{type(exc).__name__}: {exc}")
                return 0
            clients = self._clients()
            self._bus_batch = []
            fresh = self._notify_round()              # 先找出通知帶進來的新目標，再跟綁定、釘選合併
            self._assigned_round(clients[0])          # 指派給你的 ClickUp 單（30 分鐘更新一次清單）
            self._feed_lists_round(clients[0])        # 變更 feed：CS list 等（預設關，見 tracking_feed.py）
            b = self._merge_watch(b)
            with self._lock:
                self.bindings = b
            fresh += self._poll_targets(b, clients)
            self._apply_lifecycle(b["targets"], set(self._polled_ok))
            self._link_tasks()                        # 動態 ↔ 任務：新舊事件都補掛（只改關聯欄位）
            self._publish_bus()
            self._notify_orchestrator()
            self._feed_notify()                       # 變更 feed：這一輪的異動 → 一封 orch-mail
            self._finish_round(started, fresh, "")
            return fresh
        finally:
            self._round_lock.release()

    def _clients(self):
        token, where, warn = resolve_token(self.token_dir)
        cu = self.c["clickup"](token) if token else None
        return cu, self.c["github"](), {"token_from": where, "token_warn": warn}

    def _poll_targets(self, b, clients=None):
        cu, gh, info = clients or self._clients()
        if cu is not None:
            cu.cap = CLICKUP_ROUND_CAP                # 重試也算一次呼叫；到上限就不重試
        stats = {"clickup": {"n": 0, "errs": [], "configured": bool(cu), "deep": 0, **info},
                 "github": {"n": 0, "errs": [], "configured": True, "deep": 0, "queued": 0}}
        # 「你是誰」只在那個來源真的有目標時才問——沒有目標的來源一次都不打
        has = {t["source"] for t in b["targets"].values()}
        if cu and "clickup" in has and "clickup" not in self.selfids:
            self._learn_self("clickup", cu, gh, stats)
        if "github" in has and "github" not in self.selfids:
            self._learn_self("github", cu, gh, stats)
        self._fresh = 0                               # _emit() 累加；目標中途失敗也不會少算已落檔的
        # 「補綁」才補列：追蹤已經在跑（手上有別的基準線）時新綁上的目標，把 session 開始後的留言列出來。
        # 第一次開啟追蹤（一條基準線都沒有）不補列——那時所有目標都是新的，會把幾天份的舊留言一次灌進來
        warm = any(v.get("baseline_at") for v in self.targets.values())
        queued, self._polled_ok = self._plan_github(b["targets"]), []
        for tid, t in sorted(b["targets"].items()):
            s = stats[t["source"]]
            s["n"] += 1
            if tid in queued:                         # 排隊不是錯誤：不記 error、不上紅字
                self._queue_target(tid, queued[tid])
                s["queued"] += 1
                continue
            if t["source"] == "clickup" and not cu:
                self._mark_target(tid, "未設定 ClickUp token", src.NEEDS_HUMAN)
                continue
            if t["source"] == "clickup" and len(cu.meter) >= CLICKUP_ROUND_CAP:
                msg = f"本輪 ClickUp 呼叫已達 {CLICKUP_ROUND_CAP} 次上限，其餘下一輪再抓"
                self._mark_target(tid, msg, src.NEEDS_HUMAN)
                if not any(e["message"] == msg for e in s["errs"]):     # 一輪只列一次，不是每張單一次
                    s["errs"].append({"message": msg, "kind": src.NEEDS_HUMAN, "streak": 1})
                continue
            try:
                since = self._since_for(b, tid, t, warm)
                s["deep"] += int(self._poll_one(tid, t, cu, gh, b.get("repo", ""), since))
                self._polled_ok.append(tid)
            except src.SourceError as exc:
                self._fail(s, tid, f"{t['label']}：{exc}", str(exc), exc.kind)
            except OSError as exc:                    # 快照／事件寫不進去：這個目標這輪算失敗，下一輪重比
                self._fail(s, tid, f"{t['label']}：寫不進 {self.dir}：{exc}", f"寫不進快照：{exc}", src.NEEDS_HUMAN)
        if not cu and stats["clickup"]["n"]:
            stats["clickup"]["errs"] = [{"message": f"未設定 ClickUp token：{stats['clickup']['n']} 張有綁定的單沒有追"
                                         "（在這個側欄的「ClickUp token」欄位貼上即可）",
                                         "kind": src.NEEDS_HUMAN, "streak": 1}]
        self._record_sources(stats, cu, gh)
        self.blocked_until = max(getattr(cu, "blocked_until", 0) or 0, 0) if cu is not None else 0
        return self._fresh

    def _fail(self, s, tid, message, target_error, kind):
        """一個目標這輪失敗：記在目標上（連續輪數＋1），並**加進**來源的失敗清單（以前只留最後一個）。"""
        streak = self._mark_target(tid, target_error, kind)
        s["errs"].append({"message": message, "kind": kind, "streak": streak})

    def _learn_self(self, source, cu, gh, stats):
        """認得「你自己」，好讓自己（或用你的帳號在跑的 worker）留的言不吵你。"""
        try:
            if source == "clickup":
                user = (cu.get("/user") or {}).get("user") or {}
                self.selfids["clickup"] = str(user.get("username") or "")
            else:
                status, data, _, _ = gh.get("user")
                self.selfids["github"] = str((data or {}).get("login") or "") if status == 200 else ""
        except src.SourceError as exc:
            # 沒有目標可掛連續輪數，記在 selfids 旁邊（不存檔：重啟後從 1 算起，寧可晚一輪紅也不誤紅）
            streak = self._learn_streak.get(source, 0) + 1
            self._learn_streak[source] = streak
            stats[source]["errs"].append({"message": f"認不出自己的帳號：{exc}", "kind": exc.kind, "streak": streak})
            return
        self._learn_streak.pop(source, None)

    @staticmethod
    def _session_start(b, t):
        """綁著這個目標的貓裡，最早開始的那支的開始時間（epoch 秒）；都不知道就回 None（不補列）。"""
        starts = [(b["by_cat"].get(c) or {}).get("started") for c in t["cats"]]
        starts = [x for x in starts if x]
        return min(starts) if starts else None

    def _poll_one(self, tid, t, cu, gh, repo, since=None):
        """抓一個目標、跟最新一版比。回「這一輪是否深抓」；新提示數累加在 self._fresh。"""
        meta = self.targets.get(tid) or {}
        latest = self.snaps.latest(tid)
        prev_tree = latest.get("tree") if latest else None
        now = self.now()
        deep = prev_tree is None or now - (meta.get("last_deep") or 0) >= int(self.config.get("deep_every_s") or DEEP_EVERY_S)
        tree, extra = tracking_poll.fetch_tree(t, cu, gh, repo, prev_tree, meta, deep)
        root = tracking_tree.root_hash(tree)
        version = int((latest or {}).get("v") or 0)
        changed = latest is None or root != latest.get("root")
        if changed:
            version += 1
        names = [self.selfids.get("clickup", ""), self.selfids.get("github", "")]
        summary, evs = tracking_poll.compare(tid, t, repo, prev_tree, tree, version, names,
                                             since=since if prev_tree is None else None) \
            if changed else ([], [])
        # 順序是刻意的：**先把事件落檔，再存新版快照**。中間斷掉的話，下一輪會拿舊版重比、
        # 得到同一個版本號＝同一組去重鍵，被「看過的鍵」擋掉——不會漏，也不會重複。
        # 反過來（先存快照）的話，斷在中間的那批事件就永遠不見了。
        with self._lock:
            self._emit(evs, t["cats"], t.get("origins"))
            if evs:
                self._save_events()
        if changed:
            self.snaps.append(tid, {"v": version, "at": now, "root": root, "deep": deep, "tree": tree,
                                    "changes": summary or (["建立基準線"] if prev_tree is None else ["（沒有可描述的變更）"])})
        with self._lock:
            hist = list(meta.get("history") or [])
            if changed:
                hist = (hist + [{"v": version, "at": now, "root": root[:12], "deep": deep,
                                 "changes": summary or (["建立基準線"] if prev_tree is None else [])}])[-HISTORY_KEEP:]
            self.targets[tid] = {**meta, **extra, "label": t["label"], "last_ok": now, "error": "", "queued": "",
                                 "status": str((tree.get("task") or {}).get("status") or ""),
                                 "error_kind": "", "fail_streak": 0,
                                 "baseline_at": meta.get("baseline_at") or now, "version": version,
                                 "root": root[:12], "history": hist,
                                 "last_deep": now if deep else meta.get("last_deep")}
            return deep

    def _task_context(self):
        """單號從哪裡認得、名稱與綁定的 session 從哪裡來：綁定層的 ClickUp 目標（名稱取最新快照的標題）＋任務進度的清單與 PR 索引。"""
        ctx = {"known": set(), "names": {}, "cats": {}, "heads": {}}
        for tid, t in (self.bindings.get("targets") or {}).items():
            if t.get("source") != "clickup":
                continue
            ref = str(t.get("ref") or "")
            ctx["known"].add(ref)
            ctx["cats"][ref] = list(t.get("cats") or [])
            title = (((self.snaps.latest(tid) or {}).get("tree") or {}).get("task") or {}).get("title")
            if title:
                ctx["names"][ref] = title
        for tid, st in self.targets.items():
            for path, body in ((st or {}).get("cache") or {}).items():
                if re.search(r"/pulls/[0-9]+$", path) and isinstance(body, dict):
                    ctx["heads"][tid.lower()] = str((body.get("head") or {}).get("ref") or "")
        prog = getattr(self, "progress", None)
        if prog is not None:
            prog.task_context(ctx)
        return ctx

    def _link_tasks(self):
        """回補掛了幾則。呼叫端負責存檔（run_round 由 _finish_round 存）。"""
        import tracking_tasks
        ctx = self._task_context()
        with self._lock:
            self.events, changed = tracking_tasks.apply(self.events, ctx)
        return changed

    def _emit(self, evs, cats, via=None):
        """只提示沒看過的鍵。自己帳號的照樣列出、但直接標已讀。"""
        fresh = 0
        for e in evs:
            key = e["key"]
            if key in self._seen_set:
                continue
            self._seen_set.add(key)
            self.seen.append(key)
            self._bus_batch.append(e)                 # 自己的也送：投影要知道「你回過了」
            is_self = bool(e.get("self"))
            self.events.insert(0, {**e, "cats": list(cats), "at": self.now(), "read": is_self,
                                   **({"via": list(via)} if via else {}),
                                   **({"read_at": self.now()} if is_self else {})})
            fresh += 0 if e.get("self") else 1
        self._fresh = getattr(self, "_fresh", 0) + fresh
        return fresh

    def _mark_target(self, tid, err, kind=src.NEEDS_HUMAN):
        """回這個目標連續失敗的輪數（成功時 _poll_one 歸零）。"""
        with self._lock:
            prev = self.targets.get(tid) or {}
            streak = int(prev.get("fail_streak") or 0) + 1
            self.targets[tid] = {**prev, "error": err[:300], "error_at": self.now(),
                                 "error_kind": kind, "fail_streak": streak}
            return streak

    def _record_sources(self, stats, cu, gh):
        now = self.now()
        for name, client in (("clickup", cu), ("github", gh)):
            s, old = stats[name], self.sources.get(name) or {}
            meter = client.meter if client else []
            row = {**old, "configured": s["configured"], "targets": s["n"], "deep": s["deep"],
                   "calls": len(meter), "bytes": sum(m["bytes"] for m in meter),
                   "ms": sum(m["ms"] for m in meter),
                   "not_modified": sum(1 for m in meter if m["status"] == 304), "queued": s.get("queued", 0)}
            if name == "clickup":
                row.update(token_from=s["token_from"], token_warn=s["token_warn"])
            if s["errs"]:
                # 要紅的排前面：頂端只顯示「N 個目標失敗」＋第一則，第一則要是最該看的那則
                errs = sorted(s["errs"], key=lambda e: not urgent(e))
                row["last_error"] = {"at": now, "message": errs[0]["message"][:400],
                                     "messages": [e["message"][:400] for e in errs[:ERRORS_KEEP]],
                                     "count": len(errs), "urgent": any(urgent(e) for e in errs),
                                     "kinds": sorted({e["kind"] for e in errs})}
            else:
                # 不清 last_error（成功就清＝斷斷續續的失敗永遠看不到）；記下「之後有一輪乾淨」讓快照判斷已恢復。
                # 沒有目標的輪也算乾淨——否則解除綁定的目標留下的錯會永遠掛在頂端
                row["last_clean_at"] = now
                if s["n"] and s["configured"]:
                    row["last_ok_at"] = now
            self.sources[name] = row

    def _finish_round(self, started, fresh, err):
        now = self.now()
        with self._lock:
            live = set(self.bindings.get("targets") or {})
            # 解除綁定 14 天才丟：綁定來源會抖（board 重算），太早丟會讓重新綁上時整串重建基準線
            gone = [k for k, v in self.targets.items()
                    if k not in live and now - (v.get("last_ok") or 0) >= 14 * 86400]
            for k in gone:
                self.targets.pop(k, None)
                self.snaps.drop(k)
            self.events = trim_events(self.events, now)
            self.seen = self.seen[-SEEN_KEEP:]
            self._seen_set = set(self.seen)
            self.last_round = {"started_at": started, "finished_at": now,
                               "duration_s": round(now - started, 1), "new_events": fresh, "error": err}
            base = int(self.config.get("interval_s") or DEFAULT_INTERVAL_S)
            self.effective_s = tracking_pace.next_interval(self.effective_s, base, fresh,
                                                           self.config.get("adaptive", True) is not False)
            self.next_at = tracking_pace.next_at(now, self.effective_s, self.blocked_until)
            try:
                self._save_state()
                self._save_events()
            except OSError as exc:
                self.last_round["error"] = f"寫不進 {self.dir}：{exc}"

    # ── 執行緒 ──────────────────────────────────────────
    def loop(self):
        while True:
            self._wake.clear()
            if self.config.get("enabled") and self.now() >= self.next_at:
                try:
                    self.run_round()
                except Exception as exc:              # noqa: BLE001
                    self._finish_round(self.now(), 0, f"{type(exc).__name__}: {exc}")
            wait = max(1.0, min(30.0, self.next_at - self.now())) if self.config.get("enabled") else 30.0
            self._sleep(wait)

    # ── 面板 API ────────────────────────────────────────
    def release(self):
        self.lock.release()

    def snapshot(self):
        if not self.lock.claim():
            return {"enabled": False, "passive": True, "error": self.lock.message()}
        with self._lock:
            b = self.bindings
            unread_by_cat, unread, read = {}, 0, 0
            for e in self.events:
                if e.get("read"):
                    read += 1
                    continue
                unread += 1
                for c in e.get("cats") or []:
                    unread_by_cat[c] = unread_by_cat.get(c, 0) + 1
            targets = []
            for tid, t in sorted(b["targets"].items()):
                st = self.targets.get(tid) or {}
                targets.append({"id": tid, "source": t["source"], "kind": t["kind"], "label": t["label"],
                                "repo": t.get("repo", ""), "origins": t.get("origins", ["session"]),
                                "queued": st.get("queued", ""), "status": st.get("status", ""),
                                "url": t["url"], "cats": t["cats"], "why": t["why"], "via": t.get("via", {}),
                                "baseline_at": _iso(st.get("baseline_at")), "last_ok": _iso(st.get("last_ok")),
                                "last_deep": _iso(st.get("last_deep")), "version": st.get("version", 0),
                                "root": st.get("root", ""), "error": st.get("error", ""),
                                "error_kind": st.get("error_kind", ""), "fail_streak": st.get("fail_streak", 0),
                                "history": [{**h, "at": _iso(h.get("at"))} for h in (st.get("history") or [])][::-1]})
            token, where, warn = resolve_token(self.token_dir)
            sources = {k: source_view(v) for k, v in self.sources.items()}
            sources.setdefault("clickup", {})
            sources["clickup"].update(configured=bool(token), token_from=where, token_warn=warn)
            alerts = [{"source": k, "count": v["last_error"]["count"], "message": v["last_error"]["message"],
                       "at": v["last_error"]["at"]}
                      for k, v in sorted(sources.items()) if (v.get("last_error") or {}).get("top")]
            sc = self.selfcheck or {}
            interval = int(self.config.get("interval_s") or DEFAULT_INTERVAL_S)
            deep_s = int(self.config.get("deep_every_s") or DEEP_EVERY_S)
            return {
                "enabled": bool(self.config.get("enabled")), "interval_s": interval,
                "adaptive": self.config.get("adaptive", True) is not False,
                "effective_interval_s": self.effective_s or interval,
                "rate_limited_until": _iso(self.blocked_until) if self.blocked_until > self.now() else "",
                "deep_every_s": deep_s, "deep_every_rounds": max(1, -(-deep_s // interval)),
                "next_at": _iso(self.next_at) if self.config.get("enabled") else "",
                "last_round": {**self.last_round, "started_at": _iso(self.last_round.get("started_at")),
                               "finished_at": _iso(self.last_round.get("finished_at"))},
                "sources": sources, "alerts": alerts, "watch": self._watch_view(),
                "feed": {"enabled": self.feed_settings()["enabled"], "lists": sorted((self.feed.get("lists") or {})),
                         "watch": len(self.feed.get("watch") or {}), "mailed": int(self.feed.get("mailed") or 0),
                         "error": self.feed.get("error") or "", "mail_error": self.feed.get("mail_error") or ""},
                "bindings": {"at": _iso(b.get("at")), "notes": b.get("notes", []),
                             "board_age_s": b.get("board_age_s"), "cats": b["by_cat"], "targets": targets},
                "selfcheck": {"running": bool(sc.get("running")), "started_at": _iso(sc.get("started_at")),
                              "finished_at": _iso(sc.get("finished_at")), "results": sc.get("results") or []},
                # 全部送：已讀 tab 的數字與清單要對得上。量已由 trim_events 封頂（300＋200）
                "unread": unread, "read_count": read, "unread_by_cat": unread_by_cat, "events": self.events,
            }


# ── 模組層：給 panel.py 用 ──────────────────────────────
_tracker = None


def start(cats, board, agents, repo_root="", decisions=None, notify=None, feed_mail=None):
    """panel.py 啟動時呼叫一次。回 Tracker（也存在模組層給 snapshot／handle_post 用）。"""
    global _tracker
    if not repo_root:
        try:
            import config                      # dispatch 的 config（panel.py 已把 DISPATCH 放進 sys.path）
            repo_root = getattr(config, "REPO", "")
        except ImportError:
            repo_root = ""
    slug = {"v": None}

    def repo():
        if slug["v"] is None:
            slug["v"] = repo_slug_from_git(repo_root)
        return slug["v"]

    providers = {"cats": cats, "board": board, "agents": agents,
                 "intents": tracking_bind.read_intents, "repo": repo, "decisions": decisions, "notify": notify,
                 "feed_mail": feed_mail}
    import tracking_bus                        # 事件匯流（第一期：ClickUp／GitHub 事件寫進 ~/.claude/event-bus.sqlite3）
    bus_path = tracking_bus.bus.db_path() if tracking_bus.bus else None
    _tracker = Tracker(default_dir(), providers, bus_path=bus_path)
    threading.Thread(target=_tracker.loop, daemon=True, name="tracking").start()
    import progress                            # 任務進度：同一個開關與單一寫者鎖（見 progress.py）
    progress.start(_tracker, repo_root)
    return _tracker


def snapshot():
    return _tracker.snapshot() if _tracker else {"enabled": False, "error": "追蹤模組沒有啟動"}


def handle_post(action, body, local=False):
    if not _tracker:
        return False, "追蹤模組沒有啟動"
    return _tracker.handle_post(action, body, local=local)
