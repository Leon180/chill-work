"""把「GitHub 通知」與「手動釘選」接進追蹤引擎。混進 tracking.Tracker 用。

目標從三個來源合併成同一份清單，每個目標記下 `origins`（可以同時有好幾個）：

| origin | 來源 | 關閉後 |
|---|---|---|
| `session` | 既有的綁定（tracking_bind.py） | 照舊（綁定層只綁 OPEN 的 PR） |
| `pinned` | Leon 在面板上貼的網址（tracking_pins.py） | **不自動停**，清單標「已關閉」 |
| `notification` | Leon 的 GitHub 通知（tracking_notify.py） | 收尾一輪後停追——**只有**這一個 origin 時才停 |

同一個目標只追一次：id 相同（不分大小寫）就合併 origins，不會抓兩次、不會出兩份動態。

每輪保護（目標數量成長時）：GitHub 目標每輪最多抓 60 個、新目標（還沒有基準線的）每輪最多建 10 個基準線，
其餘標「排隊中」下一輪再抓——排隊不是錯誤，不上紅字。優先序：session ＞ pinned ＞ notification，
同級裡最久沒抓成功的先。
"""
import os

import tracking_bus as tbus
import tracking_feed as feed
import tracking_notify as notify
import tracking_pins as pins_mod
import tracking_sources as src

GH_ROUND_TARGET_CAP = 60
GH_NEW_PER_ROUND = 10
ORIGIN_RANK = {"session": 0, "pinned": 1, "decision": 1, "assigned": 1, "notification": 2, "feed": 2}
STOPPED_FORGET_S = 30 * 86400      # 停追超過 30 天的通知串從狀態裡丟掉（快照另由 14 天規則清）


class WatchMixin:
    def _orgs(self):
        return pins_mod.normalize_orgs(self.config.get("github_orgs"))

    # ── 通知來源 ────────────────────────────────────────
    def _notify_round(self):
        """輪詢一次通知（照 X-Poll-Interval／If-Modified-Since）。回新提示數（首次發現的「有人要你做事」通知）。"""
        gh, now = self.c["github"](), self.now()
        old = self.sources.get("notifications") or {}
        try:
            state, report = notify.poll(gh, self.notif, self._orgs(), now)
        except src.SourceError as exc:
            streak = int(old.get("fail_streak") or 0) + 1
            err = {"message": f"GitHub 通知：{exc}"[:400], "kind": exc.kind, "streak": streak}
            self.sources["notifications"] = {**old, **self._meter_row(gh.meter), "configured": True, "fail_streak": streak,
                                             "last_error": {"at": now, "message": err["message"], "messages": [err["message"]],
                                                           "count": 1, "urgent": self._urgent(err), "kinds": [exc.kind]}}
            return 0
        row = {**old, **self._meter_row(gh.meter), "configured": True, "fail_streak": 0, "last_clean_at": now,
               "polled": report["polled"], "poll_interval_s": state.get("poll_interval_s"),
               "next_poll_at": state.get("poll_after"), "added": len(report["added"]),
               "skipped": report["skipped"], "over_cap": report["over_cap"]}
        if report["polled"]:
            row["last_ok_at"] = now
        if report["over_cap"]:
            msg = f"GitHub 通知：還沒停追的目標已達 {notify.ACTIVE_CAP} 個，{report['over_cap']} 串沒有加入（先停掉一些或等它們關閉）"
            row["last_error"] = {"at": now, "message": msg, "messages": [msg], "count": 1, "urgent": True,
                                 "kinds": [src.NEEDS_HUMAN]}
        self.sources["notifications"] = row
        fresh = sum(self._announce(tid, state["threads"][tid]) for tid in report["added"]
                    if state["threads"][tid].get("announce"))
        threads = {k: ({**v, "announce": False} if k in report["added"] else v) for k, v in state["threads"].items()}
        self.notif = {**state, "threads": threads}
        return fresh

    @staticmethod
    def _meter_row(meter):
        return {"calls": len(meter), "not_modified": sum(1 for m in meter if m["status"] == 304),
                "bytes": sum(m["bytes"] for m in meter), "ms": sum(m["ms"] for m in meter)}

    def _announce(self, tid, th):
        """「有人要你做事」的通知（mention／review_requested／assign…）：即使沒有新留言也列一則。"""
        spec = pins_mod.target_spec(th["repo"], th["kind"], th["number"])
        reason = th["reason"]
        ev = {"kind": "notification", "head": f"GitHub 通知：{notify.REASONS.get(reason, reason)}",
              "text": th.get("title") or "", "author": "", "path": f"notification/{reason}",
              "key": f"{tid}:n{int(th['updated_at'])}:notification/{reason}:notification",
              "label": spec["label"], "url": spec["url"], "title": th.get("title") or "", "source": "github",
              "link": spec["url"], "backfill": False, "self": False}
        with self._lock:
            n = self._emit([ev], [], ["notification"])
            self._save_events()
        return n

    # ── 合併 ────────────────────────────────────────────
    def _merge_watch(self, b):
        targets = {tid: {**t, "origins": ["session"]} for tid, t in b["targets"].items()}
        lower = {tid.lower(): tid for tid in targets}

        def add(tid, spec, origin, extra):
            key = lower.get(tid.lower())
            if key is None:
                targets[tid] = {**spec, "cats": [], "why": {}, "via": {}, "origins": [origin], **extra}
                lower[tid.lower()] = tid
                return
            t = targets[key]
            targets[key] = {**t, **extra, "origins": t["origins"] + ([origin] if origin not in t["origins"] else [])}

        pins, err = self.pins.load()
        for p in pins:
            add(p["id"], pins_mod.target_spec(p["repo"], p["kind"], p["number"]), "pinned", {"pinned_at": p.get("at")})
        for tid, th in sorted((self.notif.get("threads") or {}).items()):
            if th.get("status") in ("active", "closing"):
                add(tid, pins_mod.target_spec(th["repo"], th["kind"], th["number"]), "notification",
                    {"notif_reason": th.get("reason"), "notif_status": th.get("status")})
        # 追蹤集補洞（2026-10-14 86eyuzf78：綁定的 session 結案後，單還在進行、PM 還在留言，面板就不抓了）
        for ticket in sorted((self.assigned.get("tickets") or {})):
            add(f"cu:{ticket}", tbus.cu_spec(ticket), "assigned", {})
        decisions = self.p.get("decisions")
        try:
            open_refs = tbus.decision_tickets(decisions() if callable(decisions) else [])
        except Exception as exc:  # noqa: BLE001 — 決策檔讀不到不擋追蹤
            open_refs, err = {}, (err or f"決策收件匣讀不到：{exc}")
        for ticket, did in sorted(open_refs.items()):
            add(f"cu:{ticket}", tbus.cu_spec(ticket), "decision", {"decision": did})
        for ticket in sorted((self.feed.get("watch") or {})):              # CS list 等：最近動過、未結案（tracking_feed）
            add(f"cu:{ticket}", tbus.cu_spec(ticket), "feed", {})
        notes = list(b.get("notes") or []) + ([f"釘選清單讀不到，這一輪沒有追釘選的目標：{err}"] if err else [])
        return {**b, "targets": targets, "notes": notes}

    def _plan_github(self, targets):
        """回 {tid: 排隊原因}。見檔頭「每輪保護」。"""
        def rank(tid):
            origins = targets[tid].get("origins") or ["session"]
            return (min(ORIGIN_RANK.get(o, 3) for o in origins),
                    float((self.targets.get(tid) or {}).get("last_ok") or 0), tid)
        queued, polled, new = {}, 0, 0
        for tid in sorted((k for k, t in targets.items() if t["source"] == "github"), key=rank):
            is_new = "session" not in (targets[tid].get("origins") or ["session"]) \
                and not (self.targets.get(tid) or {}).get("version")
            if polled >= GH_ROUND_TARGET_CAP:
                queued[tid] = f"排隊中：本輪 GitHub 目標已抓 {GH_ROUND_TARGET_CAP} 個，下一輪再抓"
            elif is_new and new >= GH_NEW_PER_ROUND:
                queued[tid] = f"排隊中：本輪已建 {GH_NEW_PER_ROUND} 個新目標的基準線，下一輪再建"
            else:
                polled += 1
                new += int(is_new)
        return queued

    def _queue_target(self, tid, msg):
        with self._lock:
            self.targets[tid] = {**(self.targets.get(tid) or {}), "queued": msg}

    def _since_for(self, b, tid, t, warm):
        """新目標建基準線時從哪個時間點補列。通知新發現的：通知時間往前 BACKFILL_S；其餘照舊（session 開始時間）。"""
        th = (self.notif.get("threads") or {}).get(tid) or {}
        if th.get("backfill_since"):
            return th["backfill_since"]
        return self._session_start(b, t) if warm else None

    def _assigned_round(self, cu):
        """指派清單 30 分鐘抓一次；抓不到保留上一份（fail-open），錯誤記在 sources["assigned"]。"""
        now = self.now()
        if cu is None or now - float(self.assigned.get("at") or 0) < tbus.ASSIGNED_REFRESH_S:
            return
        tickets, err = tbus.fetch_assigned(cu)
        self.assigned = {**self.assigned, "at": now, "error": err,
                         **({"tickets": tickets} if tickets is not None else {})}

    def _publish_bus(self):
        """這一輪的新事件寫進匯流（fail-open：錯誤記在 sources["bus"]，下一輪不重送——dedup 保證重送也無害，
        但 seen 已經記下，這裡寫不進去的那幾則會缺；缺口靠 tracking 的快照補查，見設計文件〈reconcile〉）。"""
        batch, self._bus_batch = self._bus_batch, []
        if not self.bus_path or not batch:
            return
        written, err = tbus.publish(batch, self.now(), path=self.bus_path)
        old = self.sources.get("bus") or {}
        self.sources["bus"] = {**old, "path": self.bus_path, "at": self.now(),           # 保留 notify 的欄位（notify_init 等）
                               "written": int(old.get("written") or 0) + written,
                               "error": err, **({"error_at": self.now()} if err else {"error_at": None})}

    def notify_enabled(self):
        """config 的 notify_orchestrator，或行程環境變數 PANEL_TRACKING_NOTIFY=1（只對這一個面板行程生效，
        不寫共用的 config.json——預覽面板 8799 試用時不影響 live 8787；Leon 決策 1b27a910f1c3）。"""
        return bool(self.config.get("notify_orchestrator")) or os.environ.get("PANEL_TRACKING_NOTIFY") == "1"

    def _notify_orchestrator(self):
        """config notify_orchestrator（預設關）：事件匯流的新留言 → 現任 orchestrator 一行指標。
        預設關是因為 tracking 的硬規則 ②「完全不碰 Claude」是 Leon 定的；打開要他同意。
        feed 開著時改由 _feed_notify 寄一封批次，這裡不再送（同一件事不送兩次）。"""
        deliver = self.p.get("notify")
        if not self.notify_enabled() or not self.bus_path or not callable(deliver) or self.feed_settings()["enabled"]:
            return
        old = self.sources.get("bus") or {}
        sent, err = tbus.notify_round(deliver, path=self.bus_path, initialized=bool(old.get("notify_init")))
        self.sources["bus"] = {**old, "notified": int(old.get("notified") or 0) + sent,
                               "notify_init": bool(old.get("notify_init")) or not err,
                               **({"notify_error": err, "notify_error_at": self.now()} if err else {"notify_error": ""})}

    # ── 變更 feed（docs/DESIGN-clickup-feed.md）────────────────
    def feed_settings(self):
        return feed.settings(self.config)

    def _feed_lists_round(self, cu):
        """每輪：各 list 一個呼叫 → 新單／狀態變更事件；更新深抓集（origin feed）。feed 關著就什麼都不做（零呼叫）。"""
        cfg = self.feed_settings()
        if not cfg["enabled"] or cu is None:
            return
        snaps, errs = dict(self.feed.get("lists") or {}), []
        for list_id in cfg["lists"]:
            try:
                cur = feed.fetch_list(cu, list_id)
            except src.SourceError as exc:
                errs.append(f"list {list_id}：{exc}")
                continue
            evs = feed.diff_list(snaps.get(list_id), cur, list_id)
            with self._lock:
                self._emit(evs, [], ["feed"])
            snaps[list_id] = cur
        watch = feed.watch_tickets(snaps.values(), int(self.now() * 1000), int(cfg["watch_days"]), int(cfg["watch_cap"]))
        self.feed = {**self.feed, "lists": snaps, "watch": watch, "at": self.now(),
                     "error": "；".join(errs)[:400], **({"error_at": self.now()} if errs else {})}

    def _feed_titles(self):
        titles = {}
        for snap in (self.feed.get("lists") or {}).values():
            titles.update({t: r.get("name", "") for t, r in snap.items()})
        titles.update({t: n for t, n in (self.assigned.get("tickets") or {}).items() if n})
        for tid, t in (self.bindings.get("targets") or {}).items():
            if tid.startswith("cu:") and t.get("title"):
                titles.setdefault(tid[3:], t["title"])
        return titles

    def _feed_notify(self):
        """這一輪的 ClickUp 異動 → 一封 orch-mail（provider feed_mail(summary, tldr, body) → (ok, 訊息)）。"""
        deliver = self.p.get("feed_mail")
        if not self.feed_settings()["enabled"] or not self.bus_path or not callable(deliver):
            return
        sent, err = feed.feed_round(tbus.bus, deliver, self._feed_titles(), path=self.bus_path, ignore=tbus.IGNORE_ACTORS,
                                    initialized=bool(self.feed.get("cursor_init")))
        self.feed = {**self.feed, "cursor_init": self.feed.get("cursor_init") or not err,
                     "mailed": int(self.feed.get("mailed") or 0) + sent,
                     "mail_error": err, **({"mail_error_at": self.now()} if err else {})}

    def _apply_lifecycle(self, targets, polled):
        """只由通知帶進來的目標：關閉後收尾一輪再停追（tracking_notify.lifecycle）。"""
        now = self.now()
        threads = {}
        for tid, th in (self.notif.get("threads") or {}).items():
            if th.get("status") == "stopped" and now - float(th.get("stopped_at") or now) > STOPPED_FORGET_S:
                continue
            if tid in polled and (targets.get(tid) or {}).get("origins") == ["notification"]:
                th = notify.lifecycle(th, (self.targets.get(tid) or {}).get("status", ""), now)
            threads[tid] = th
        self.notif = {**self.notif, "threads": threads}

    # ── 給面板看 ────────────────────────────────────────
    def _watch_view(self):
        by_lower = {k.lower(): v for k, v in self.targets.items()}
        bound = {tid.lower(): t.get("origins") or ["session"] for tid, t in (self.bindings.get("targets") or {}).items()}

        def row(tid, repo, kind, number):
            st, spec = by_lower.get(tid.lower()) or {}, pins_mod.target_spec(repo, kind, number)
            return {"id": tid, "label": spec["label"], "url": spec["url"], "repo": repo, "kind": kind,
                    "status": st.get("status", ""), "closed": st.get("status") in notify.CLOSED,
                    "version": st.get("version", 0), "error": st.get("error", ""), "queued": st.get("queued", ""),
                    "origins": bound.get(tid.lower(), [])}
        pins, err = self.pins.load()
        threads = sorted((self.notif.get("threads") or {}).items(), key=lambda kv: -float(kv[1].get("updated_at") or 0))
        return {"orgs": list(self._orgs()), "pin_cap": pins_mod.PIN_CAP, "pins_error": err,
                "pins": [row(p["id"], p["repo"], p["kind"], p["number"]) for p in pins],
                "threads": [{**row(tid, th["repo"], th["kind"], th["number"]), "reason": th.get("reason", ""),
                             "reason_label": notify.REASONS.get(th.get("reason"), th.get("reason", "")),
                             "title": th.get("title", ""), "watch": th.get("status", "")}
                            for tid, th in threads[:100]]}
