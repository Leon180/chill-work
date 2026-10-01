"""任務自動追蹤的面板動作（封閉集合）。混進 tracking.Tracker 用。

    enable / disable / interval / read / unread / poll / token / selfcheck / pin / unpin

pin／unpin 只收本機層（`local=True`）：加一條釘選＝面板之後每一輪都會對 GitHub 開 `gh` 行程，
依 README「本機層 vs 遠端層」的判準（會開出新行程）放本機層；遠端層只能看清單。
panel.py 另把這兩條列進 LOCAL_ONLY_POSTS，這裡是第二道。

Leon 2026-09-11：「work panel 的最終目的是在這個單一畫面上可以做完所有動作」。
所以放 token、驗證「連抓兩次樹要一樣」這兩件原本要開終端機的事，也都做成這裡的動作——
但每一個都是**明確、驗參數的動作**，沒有「傳指令字串進來執行」的入口。
"""
import os
import re
import threading
import time

import tracking_bind
import tracking_pins
import tracking_poll

MIN_INTERVAL_S, MAX_INTERVAL_S = 120, 3600
MANUAL_POLL_GAP_S = 60           # 「立即輪詢」的冷卻
SELFCHECK_GAP_S = 300            # 「穩定性自檢」的冷卻：它會把每個目標深抓兩次
LOCAL_ONLY_ACTIONS = frozenset({"pin", "unpin"})
KEY_RE = re.compile(r"^(cu|gh):[A-Za-z0-9_.:/#@>+-]{1,300}$")
# ClickUp personal token 的形狀：pk_<使用者 id>_<英數>。只驗形狀，不驗真假——真假下一輪就知道。
TOKEN_RE = re.compile(r"^pk_[0-9]{1,15}_[A-Za-z0-9]{20,80}$")


def _now():
    return time.time()


class Actions:
    def handle_post(self, action, body, local=False):
        """回 (ok, message)。不認得的動作一律拒絕。`local`：請求是否來自本機（panel.py 依對方 IP 給）。"""
        body = body if isinstance(body, dict) else {}
        if action in LOCAL_ONLY_ACTIONS and local is not True:
            return False, "釘選與停止追蹤只接受本機面板；遠端層只能看清單"
        if not self.lock.claim():
            return False, self.lock.message()
        fn = {"enable": self._enable, "disable": self._disable, "interval": self._interval,
              "read": self._mark_read, "unread": self._mark_unread, "poll": self._poll_now, "token": self._set_token,
              "selfcheck": self._selfcheck, "pin": self._pin, "unpin": self._unpin}.get(action)
        return fn(body) if fn else (False, "不支援的動作")

    def _enable(self, body):
        with self._lock:
            self.config["enabled"] = True
            self.next_at = 0
            self._save_config()
        self._wake.set()
        return True, "已開啟。第一輪只建立基準線，不會把既有留言當成新動態。"

    def _disable(self, body):
        with self._lock:
            self.config["enabled"] = False
            self._save_config()
        return True, "已關閉，不再對 ClickUp／GitHub 發任何呼叫。"

    def _interval(self, body):
        n = body.get("interval_s")
        if not isinstance(n, int) or isinstance(n, bool) or not MIN_INTERVAL_S <= n <= MAX_INTERVAL_S:
            return False, f"interval_s 要是 {MIN_INTERVAL_S}–{MAX_INTERVAL_S} 的整數（秒）"
        with self._lock:
            self.config["interval_s"] = n
            self.next_at = min(self.next_at, _now() + n) if self.next_at else 0
            self._save_config()
        return True, f"輪詢間隔改為 {n // 60} 分鐘"

    def _pin(self, body):
        """貼網址加入追蹤。驗證、org 白名單、上限、壞檔不覆寫都在 tracking_pins.PinStore。"""
        with self._lock:
            return self.pins.add(body.get("url"), tracking_pins.normalize_orgs(self.config.get("github_orgs")), _now())

    def _unpin(self, body):
        with self._lock:
            return self.pins.remove(body.get("id"))

    def _poll_now(self, body):
        if not self.config.get("enabled"):
            return False, "追蹤是關的，先開啟"
        if self._round_lock.locked():
            return False, "正在跑一輪了，跑完會自己更新"
        if _now() - self._manual_at < MANUAL_POLL_GAP_S:
            return False, f"{MANUAL_POLL_GAP_S} 秒內按過了，稍等"
        self._manual_at = _now()
        with self._lock:
            self.next_at = 0
        self._wake.set()
        return True, "已排入，馬上跑一輪"

    def _mark_read(self, body):
        keys, cat = body.get("keys"), body.get("cat")
        if body.get("all") is True:
            pick = lambda e: True                                   # noqa: E731
        elif isinstance(cat, str) and tracking_bind.CAT_RE.match(cat):
            pick = lambda e: cat in (e.get("cats") or [])           # noqa: E731
        elif isinstance(keys, list) and 0 < len(keys) <= 500 and \
                all(isinstance(k, str) and KEY_RE.match(k) for k in keys):
            want = set(keys)
            pick = lambda e: e.get("key") in want                   # noqa: E731
        else:
            return False, "要給 keys（事件鍵清單）、cat（8 碼 id）或 all:true"
        now = _now()
        with self._lock:
            n = sum(1 for e in self.events if not e.get("read") and pick(e))
            # read_at 是已讀保留 7 天的起點；已經是已讀的不動它
            self.events = [{**e, "read": True, "read_at": now} if pick(e) and not e.get("read") else e
                           for e in self.events]
            try:
                self._save_events()
            except OSError as exc:
                return False, f"寫不進 {self.dir}：{exc}"
        return True, f"已標記 {n} 則為已讀"

    def _mark_unread(self, body):
        """「已讀 · 復原」：只收事件鍵清單（沒有 all／cat——復原是針對剛點的那幾則）。"""
        keys = body.get("keys")
        if not (isinstance(keys, list) and 0 < len(keys) <= 500
                and all(isinstance(k, str) and KEY_RE.match(k) for k in keys)):
            return False, "要給 keys（事件鍵清單）"
        want = set(keys)
        with self._lock:
            n = sum(1 for e in self.events if e.get("read") and e.get("key") in want)
            self.events = [{k: v for k, v in e.items() if k != "read_at"} | {"read": False}
                           if e.get("key") in want and e.get("read") else e for e in self.events]
            try:
                self._save_events()
            except OSError as exc:
                return False, f"寫不進 {self.dir}：{exc}"
        return True, f"已復原 {n} 則為未讀"

    def _set_token(self, body):
        """把 ClickUp token 存到 `<USER_DIR>/clickup-token`（權限 600），或清掉。**回應與錯誤都不含 token**。"""
        path = os.path.join(self.token_dir, "clickup-token")
        if body.get("clear") is True:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            except OSError as exc:
                return False, f"刪不掉 token 檔：{type(exc).__name__}"
            self.selfids.pop("clickup", None)
            return True, "已清除面板的 ClickUp token 檔" + (
                "（但環境變數 CLICKUP_API_TOKEN 仍有設定，它優先）" if os.environ.get("CLICKUP_API_TOKEN") else "")
        token = body.get("token")
        if not isinstance(token, str) or not TOKEN_RE.match(token.strip()):
            return False, "格式不符：ClickUp personal token 長得像 pk_12345678_XXXX…（ClickUp → Settings → Apps）"
        try:
            os.makedirs(self.token_dir, exist_ok=True)
            tmp = f"{path}.tmp{os.getpid()}"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as fh:
                fh.write(token.strip() + "\n")
            os.replace(tmp, path)
        except OSError as exc:
            return False, f"寫不進 token 檔：{type(exc).__name__}"
        self.selfids.pop("clickup", None)
        note = "（注意：環境變數 CLICKUP_API_TOKEN 有設定，它優先於這個檔）" if os.environ.get("CLICKUP_API_TOKEN") else ""
        return True, "已存好 ClickUp token（權限 600）。下一輪就會用它；按「立即輪詢」可馬上驗證。" + note

    def _selfcheck(self, body):
        """對照組：每個有綁定的目標連抓兩次，正規化後的根雜湊必須相同。背景跑，結果放在 snapshot。"""
        if not self.config.get("enabled"):
            return False, "追蹤是關的，先開啟（自檢會對 ClickUp／GitHub 發唯讀呼叫）"
        if self.selfcheck.get("running"):
            return False, "自檢正在跑"
        if _now() - (self.selfcheck.get("started_at") or 0) < SELFCHECK_GAP_S:
            return False, f"{SELFCHECK_GAP_S // 60} 分鐘內跑過了，稍等"
        targets = dict(self.bindings.get("targets") or {})
        if not targets:
            return False, "目前沒有綁定的目標（先等第一輪算出綁定）"
        with self._lock:
            self.selfcheck = {"running": True, "started_at": _now(), "results": []}
        threading.Thread(target=self._run_selfcheck, args=(targets,), daemon=True).start()
        return True, f"開始自檢 {len(targets)} 個目標（每個深抓兩次），跑完會列在下面"

    def _run_selfcheck(self, targets):
        results = []
        repo = self.bindings.get("repo", "")
        for tid, t in sorted(targets.items()):
            try:
                if t["source"] == "clickup" and not self._clients()[0]:
                    results.append({"id": tid, "label": t["label"], "stable": None, "error": "未設定 ClickUp token"})
                    continue
                r = tracking_poll.stability(t, lambda: self._clients()[:2], repo)
                results.append({**r, "id": tid})
            except Exception as exc:                      # noqa: BLE001 背景執行緒，錯誤要進畫面
                results.append({"id": tid, "label": t["label"], "stable": None,
                                "error": f"{type(exc).__name__}: {exc}"[:300]})
        with self._lock:
            self.selfcheck = {"running": False, "started_at": self.selfcheck.get("started_at"),
                              "finished_at": _now(), "results": results}
            try:
                self._save_state()
            except OSError:
                pass
