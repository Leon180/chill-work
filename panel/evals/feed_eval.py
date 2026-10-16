#!/usr/bin/env python3
"""變更 feed 的 eval（AI 工具要有 eval：docs/DESIGN-clickup-feed.md「驗證」）。

真的追蹤引擎（tracking.Tracker）＋真的事件匯流（暫存 SQLite），只有 ClickUp／gh 換成假的、照劇本一輪一輪變。
每一輪記下寄給 orchestrator 的信，跟劇本的「應該報什麼」比：
  - 召回：該報的單與變更種類都有出現在那一輪的 TL;DR
  - 精準：TL;DR 裡沒有不該報的單／種類（Leon 自己、bot、沒變的單）
  - 每輪最多一封
  - 投遞失敗那一輪不算丟：下一輪要補送
沒有網路、沒有 MCP、不碰真的 HOME。

    python3 evals/feed_eval.py            # 印出逐輪結果與分數；全對 exit 0
"""
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
PANEL = os.path.dirname(HERE)
sys.path.insert(0, PANEL)
sys.path.insert(0, os.path.join(PANEL, "tests"))
import tracking  # noqa: E402
import tracking_notify  # noqa: E402
import tracking_sources as src  # noqa: E402
from test_tracking import FakeGhServer  # noqa: E402

LIST = "900902239198"
LIST_PATH = f"/list/{LIST}/task?include_closed=true&subtasks=true&order_by=updated&page=0"
NOW_MS = 1_792_000_000_000
PM = {"id": 7, "username": "pm"}
LEON = {"id": 1, "username": "leon"}
BOT = {"id": 107583653, "username": "Claude Bot"}


class World:
    """劇本的狀態：list 上的單、每張單的頂層留言與串。"""

    def __init__(self):
        self.tasks = {}
        self.comments = {}
        self.replies = {}

    def task(self, tid, name, status="open", stype="open", updated=NOW_MS):
        self.tasks[tid] = {"id": tid, "name": name, "status": {"status": status, "type": stype},
                           "date_updated": str(updated), "date_created": str(NOW_MS - 86400_000),
                           "url": f"https://app.clickup.com/t/{tid}", "assignees": [], "text_content": "描述"}
        self.comments.setdefault(tid, [])

    def comment(self, tid, cid, text, user, date):
        self.comments[tid].insert(0, {"id": cid, "comment_text": text, "date": str(date), "reply_count": 0, "user": user})

    def reply(self, tid, cid, rid, text, user, date):
        self.replies.setdefault(cid, []).append({"id": rid, "comment_text": text, "date": str(date), "user": user})
        for c in self.comments[tid]:
            if c["id"] == cid:
                c["reply_count"] = len(self.replies[cid])


def client_for(world):
    class FakeCU:
        def __init__(self, token):
            if not token:
                raise src.SourceError("未設定 ClickUp token")
            self.meter = []

        def get(self, path):
            self.meter.append({"path": path, "status": 200, "bytes": 10, "ms": 1})
            if path == "/user":
                return {"user": LEON}
            if path == LIST_PATH:
                return {"tasks": [json.loads(json.dumps(t)) for t in world.tasks.values()]}
            key = path.split("?")[0]
            parts = key.strip("/").split("/")
            if parts[0] == "task" and len(parts) == 2 and parts[1] in world.tasks:
                return json.loads(json.dumps(world.tasks[parts[1]]))
            if parts[0] == "task" and len(parts) == 3 and parts[2] == "comment":
                if "start=" in path:
                    return {"comments": []}
                return {"comments": json.loads(json.dumps(world.comments.get(parts[1], [])))}
            if parts[0] == "comment" and len(parts) == 3 and parts[2] == "reply":
                return {"comments": json.loads(json.dumps(world.replies.get(parts[1], [])))}
            raise src.SourceError(f"ClickUp HTTP 404 {path}")
    return FakeCU


def scenario():
    """[(說明, 對 world 做什麼, 應該報的 {單號: {種類}}, 這一輪投遞會不會失敗)]。"""
    return [
        ("基準線（第一次啟用：不灌歷史）", lambda w: (w.task("aaaa001", "退款失敗"), w.task("bbbb002", "發票抬頭"),
                                            w.task("cccc003", "早就結案", "closed", "done", NOW_MS - 30 * 86400_000)), {}, False),
        ("什麼都沒變", lambda w: None, {}, False),
        ("新單", lambda w: w.task("dddd004", "登入卡住"), {"dddd004": {"new_task"}}, False),
        ("狀態變更（list 與深抓都看到 → 一行）",
         lambda w: w.task("aaaa001", "退款失敗", "in progress", "custom", NOW_MS + 60_000), {"aaaa001": {"status"}}, False),
        ("PM 頂層留言", lambda w: w.comment("bbbb002", "c1", "抬頭要改成公司全名", PM, NOW_MS + 120_000),
         {"bbbb002": {"comment"}}, False),
        ("只有串內回覆（date_updated 不動）", lambda w: w.reply("bbbb002", "c1", "r1", "統編也要", PM, NOW_MS + 130_000),
         {"bbbb002": {"reply"}}, False),
        ("Leon 自己留言＋bot 留言 → 不報",
         lambda w: (w.comment("aaaa001", "c2", "我看一下", LEON, NOW_MS + 140_000),
                    w.comment("bbbb002", "c3", "自動摘要", BOT, NOW_MS + 150_000)), {}, False),
        ("重複一輪（不重送）", lambda w: None, {}, False),
        ("新單但投遞失敗（這輪不算丟）", lambda w: w.task("eeee005", "匯款未入帳"), {}, True),
        ("下一輪補送上一輪的", lambda w: None, {"eeee005": {"new_task"}}, False),
        ("已結案的單重新打開（list 看得到）",
         lambda w: w.task("cccc003", "早就結案", "reopened", "custom", NOW_MS + 200_000), {"cccc003": {"status"}}, False),
    ]


KIND_WORDS = {"new_task": "新單", "status": "狀態 ", "comment": "新留言", "reply": "串內回覆"}


def parse_tldr(tldr):
    """TL;DR 行 → {單號: {種類}}。"""
    out = {}
    for line in tldr:
        ticket = line.split(" ", 1)[0].replace("CU-", "")
        out[ticket] = {k for k, word in KIND_WORDS.items() if word in line.split("：", 1)[-1]}
    return out


def run(verbose=True):
    t = tempfile.mkdtemp(prefix="feed-eval-")
    os.environ["PANEL_TRACKING_FEED"] = "1"
    world, mails, fail = World(), [], {"now": False}
    gh = FakeGhServer()
    gh.put(tracking_notify.LIST_PATH, [], {"Last-Modified": "Mon, 14 Sep 2026 00:00:00 GMT", "X-Poll-Interval": "60"})

    def feed_mail(summary, tldr, body):
        if fail["now"]:
            return False, "模擬投遞失敗"
        mails.append({"summary": summary, "tldr": tldr, "body": body})
        return True, "ok"

    clock = {"t": NOW_MS / 1000}
    providers = {"cats": lambda: [], "board": lambda: {"age_s": 1, "data": {"sessions": [], "items": []}},
                 "agents": lambda: [], "intents": lambda: ({}, ""), "repo": lambda: "o/r", "decisions": lambda: [],
                 "feed_mail": feed_mail}
    clients = {"clickup": client_for(world),
               "github": lambda: src.GitHubGh(runner=gh.run, sleeper=lambda s: None)}
    os.environ[tracking.TOKEN_ENV] = "tok"
    tr = tracking.Tracker(os.path.join(t, "store"), providers, clients, sleeper=lambda s: None, token_dir=t,
                          clock=lambda: clock["t"], bus_path=os.path.join(t, "bus.sqlite3"))
    tr.handle_post("enable", {})
    expected_total = found = reported = correct = 0
    rounds, ok_all = [], True
    for i, (desc, change, expect, fails) in enumerate(scenario()):
        change(world)
        fail["now"] = fails
        before = len(mails)
        clock["t"] += 600
        tr.next_at = 0
        tr.run_round()
        new = mails[before:]
        got = parse_tldr(new[0]["tldr"]) if new else {}
        exp_pairs = {(k, kind) for k, kinds in expect.items() for kind in kinds}
        got_pairs = {(k, kind) for k, kinds in got.items() for kind in kinds}
        expected_total += len(exp_pairs)
        found += len(exp_pairs & got_pairs)
        reported += len(got_pairs)
        correct += len(got_pairs & exp_pairs)
        good = got_pairs == exp_pairs and len(new) <= 1
        ok_all &= good
        rounds.append({"round": i, "desc": desc, "expect": sorted(exp_pairs), "got": sorted(got_pairs), "mails": len(new),
                       "ok": good})
        if verbose:
            print(f"{'✅' if good else '❌'} R{i} {desc}：應報 {sorted(exp_pairs)}，報了 {sorted(got_pairs)}，{len(new)} 封")
    recall = found / expected_total if expected_total else 1.0
    precision = correct / reported if reported else 1.0
    os.environ.pop("PANEL_TRACKING_FEED", None)
    result = {"recall": round(recall, 3), "precision": round(precision, 3), "rounds": rounds, "ok": ok_all,
              "max_mails_per_round": max(r["mails"] for r in rounds)}
    if verbose:
        print(f"\n召回 {result['recall']}、精準 {result['precision']}、每輪最多 {result['max_mails_per_round']} 封"
              f"、ClickUp 呼叫（最後一輪）{tr.sources.get('clickup', {}).get('calls')} 次")
    return result


if __name__ == "__main__":
    sys.exit(0 if run()["ok"] else 1)
