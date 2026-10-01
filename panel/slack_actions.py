#!/usr/bin/env python3
"""面板對 Slack 讀取功能的動作：**封閉集合，其餘一律 400**。混進 `slack_source.Source` 用。

    watch / read / token / poll

比照 `tracking_actions.py`：每一個都是**明確、逐一驗過參數的動作**，
沒有「傳一個字串進來執行」的入口。`panel.py` 的 `do_POST` 已經先過
Host → Sec-Fetch-Site → Origin → token 四道；這裡是第五道，驗的是**內容**。

## 為什麼動作這麼少

P1 是唯讀的。畫面上能按的每一顆，最後都落在這四條的其中一條：

| 按鈕 | 動作 | 改到什麼 |
|---|---|---|
| 勾選／取消追蹤一個對話、靜音 | `watch` | `slack/config.json` 的白名單與靜音清單 |
| 標為已讀（僅面板）、全部標為已讀 | `read` | `slack/cursors.json` 的游標 |
| 貼上／清除 token | `token` | `~/.cat-cafe-panel/slack-token`（600） |
| 立即輪詢、改間隔 | `poll` | 記憶體的排程、`config.json` 的間隔 |

**沒有** `mark`（在 Slack 標已讀）、**沒有** `send`、**沒有** `react`——
那些都要寫入 scope，而 P1 的 token 根本沒有那些 scope（§6.1-3）。
就算有人在這裡加一條，`slack_source.assert_read_only()` 會在送出前再擋一次。

## token 的處理

`_set_token` 把值寫進檔案就結束：**不回印、不記 log、不放進回傳訊息**，
連前幾碼都不給。回應只說「存好了／形狀不對」。
比照 TRACKING.md 的 ClickUp token，但多一條：寫完立刻 `chmod 600` 並驗回來。
"""
import os
import time

from slack_norm import (CHANNEL_RE, MAX_INTERVAL_S, MIN_INTERVAL_S, TOKEN_RE,
                        TS_RE, WATCH_MAX, _list, _s)

MANUAL_POLL_GAP_S = 20           # 「立即輪詢」的冷卻
MUTE_MAX = 200                   # 靜音清單不追蹤流量，但仍要有上限，免得設定檔無限長


class Actions:
    def handle_post(self, action, body, local=False):
        """回 (ok, message)。**不認得的動作一律拒絕**——這就是「封閉集合」的落點。"""
        body = body if isinstance(body, dict) else {}
        if not self.lock.claim():
            return False, self.lock.message()
        fn = {"watch": self._watch, "read": self._read,
              "token": self._set_token, "poll": self._poll}.get(action)
        return fn(body) if fn else (False, "不支援的動作")

    # ── watch：白名單與靜音 ─────────────────────────────
    def _watch(self, body):
        """`{"channel": "C…", "on": true|false, "mute": true|false}`。

        `on` 與 `mute` 至少要有一個，兩個都給就一起套用。
        **上限在這裡擋一次、引擎的 `watch()` 再擋一次**：設定檔是使用者手改得到的檔案，
        只擋在動作層等於「從 UI 走的擋住了、手改的沒擋」。
        """
        channel = _s(body.get("channel"), 32)
        if not CHANNEL_RE.match(channel):
            return False, "channel 要是 Slack 的對話 id（C／D／G 開頭）"
        on, mute = body.get("on"), body.get("mute")
        if on is None and mute is None:
            return False, "要指定 on（追蹤）或 mute（靜音）"
        if on is not None and not isinstance(on, bool):
            return False, "on 要是 true 或 false"
        if mute is not None and not isinstance(mute, bool):
            return False, "mute 要是 true 或 false"
        with self._lock:
            watch = self._clean(self.config.get("watch"), WATCH_MAX)
            muted = self._clean(self.config.get("muted"), MUTE_MAX)
            if on is True and channel not in watch:
                if len(watch) >= WATCH_MAX:
                    return False, f"最多只能追蹤 {WATCH_MAX} 個對話（先取消一個再加）"
                watch.append(channel)
            elif on is False and channel in watch:
                watch.remove(channel)
                self.msgs.pop(channel, None)          # 不追了就把快取丟掉，別留著公司對話
            if mute is True and channel not in muted:
                if len(muted) >= MUTE_MAX:
                    return False, f"靜音清單最多 {MUTE_MAX} 個"
                muted.append(channel)
            elif mute is False and channel in muted:
                muted.remove(channel)
            self.config["watch"], self.config["muted"] = watch, muted
            self._save_config()
            self.next_at = 0                          # 剛加的對話下一秒就抓
        self._wake.set()
        parts = []
        if on is not None:
            parts.append("已加入追蹤" if on else "已停止追蹤（記憶體裡的訊息也清掉了）")
        if mute is not None:
            parts.append("已靜音（不算未讀）" if mute else "已取消靜音")
        return True, "、".join(parts) + f"。目前追蹤 {len(self.watch())}／{WATCH_MAX} 個對話。"

    @staticmethod
    def _clean(raw, cap):
        seen, out = set(), []
        for cid in (_s(x, 32) for x in _list(raw)):
            if CHANNEL_RE.match(cid) and cid not in seen:
                seen.add(cid)
                out.append(cid)
        return out[:cap]

    # ── read：面板自己的已讀游標 ─────────────────────────
    def _read(self, body):
        """`{"channel": "C…", "ts": "…"}` 或 `{"all": true}`。

        ⚠️ 這**只改面板自己的游標**，不打 `conversations.mark`——Slack 用戶端上的
        未讀狀態一個字都不會變（§2.4）。前端的字必須寫「面板未讀」，
        不然就是在宣稱一件沒發生的事。
        """
        if body.get("all") is True:
            with self._lock:
                for cid in self.watch():
                    rows = self.msgs.get(cid) or []
                    if rows:
                        self.cursors[cid] = {"seen_ts": rows[-1]["ts"], "at": time.time()}
                self._save_cursors()
            return True, "全部標為已讀（**僅面板**；Slack 用戶端上的未讀沒有變）"
        channel = _s(body.get("channel"), 32)
        if not CHANNEL_RE.match(channel):
            return False, "channel 要是 Slack 的對話 id"
        if channel not in self.watch():
            return False, "這個對話不在白名單裡"
        ts = _s(body.get("ts"), 32)
        if ts and not TS_RE.match(ts):
            return False, "ts 要是 Slack 的 ts（10 位.6 位）"
        with self._lock:
            rows = self.msgs.get(channel) or []
            if not ts:
                ts = rows[-1]["ts"] if rows else ""
            if not ts:
                return False, "這個對話還沒有抓到任何訊息"
            self.cursors[channel] = {"seen_ts": ts, "at": time.time()}
            self._save_cursors()
        return True, "標為已讀（僅面板）"

    # ── token ──────────────────────────────────────────
    def _set_token(self, body):
        """放或清 token。**任何一條回傳路徑都不含 token 的值**。"""
        raw = body.get("token")
        if raw is None or (isinstance(raw, str) and not raw.strip()):
            return self._clear_token()
        if not isinstance(raw, str):
            return False, "token 要是字串"
        token = raw.strip()
        if not TOKEN_RE.match(token):
            # 只講形狀。**不回印任何一段**——錯誤訊息會進畫面，也可能被複製貼上。
            return False, "形狀不像 Slack user token（要 xoxp- 開頭、20–255 個英數或連字號）"
        path = os.path.join(self.token_dir, "slack-token")
        try:
            os.makedirs(self.token_dir, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as fh:
                fh.write(token + "\n")
            os.chmod(path, 0o600)                     # 檔案已存在時 O_CREAT 的 mode 不生效
        except OSError as exc:
            return False, f"寫不進 {path.replace(os.path.expanduser('~'), '~')}：{exc}"
        with self._lock:
            self._web, self._web_token = None, ""     # 換 token → 下一輪重建 client
            self.me = {"id": "", "name": "", "team": ""}
            self.next_at = 0
        self._wake.set()
        return True, "已存好（權限 600）。下一輪就會用它；面板不會回印 token。"

    def _clear_token(self):
        path = os.path.join(self.token_dir, "slack-token")
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
        except OSError as exc:
            return False, f"刪不掉 {path.replace(os.path.expanduser('~'), '~')}：{exc}"
        with self._lock:
            self._web, self._web_token = None, ""
            self.me = {"id": "", "name": "", "team": ""}
            self.msgs.clear()                         # 沒有 token 就不該留著抓回來的公司對話
            self.threads.clear()
        return True, ("已清除本機的 token 檔。**這不等於撤銷**——"
                      "要真的作廢請到 api.slack.com/apps 按 Revoke。")

    # ── poll：間隔與立即輪詢 ─────────────────────────────
    def _poll(self, body):
        n = body.get("interval_s")
        if n is not None:
            if not isinstance(n, int) or isinstance(n, bool) or not MIN_INTERVAL_S <= n <= MAX_INTERVAL_S:
                return False, f"interval_s 要是 {MIN_INTERVAL_S}–{MAX_INTERVAL_S} 的整數（秒）"
            with self._lock:
                self.config["interval_s"] = n
                self._save_config()
            return True, f"輪詢間隔改為 {n} 秒"
        if self._round_lock.locked():
            return False, "正在跑一輪了，跑完會自己更新"
        if self.now() - self._manual_at < MANUAL_POLL_GAP_S:
            return False, f"{MANUAL_POLL_GAP_S} 秒內按過了，稍等"
        self._manual_at = self.now()
        with self._lock:
            self.next_at = 0
        self._wake.set()
        return True, "已排入，馬上跑一輪"
