#!/usr/bin/env python3
"""任務自動追蹤的成本實測。**只讀**：對面板打 GET、對 ClickUp 打 GET、對 GitHub 走 `gh api`。

用法（面板要在跑，預設 8787）：

    python3 tracking_measure.py                 # 3 輪：基準線（深抓）→ 淺抓 → 強制深抓
    python3 tracking_measure.py --stability     # 再加對照組：每個目標連抓兩次，正規化後根雜湊必須相同
    python3 tracking_measure.py --panel http://127.0.0.1:8787 --gap 10

綁定來源與面板完全相同（/api/state 的貓、/api/board 的快照、dispatch-intent.json），
基準線存在一個暫存目錄、跑完就刪——**不會**動到面板自己的追蹤狀態或已讀紀錄。
ClickUp token 照面板的規則找（$CLICKUP_API_TOKEN 或 ~/.cat-cafe-panel/clickup-token）。
"""
import argparse
import collections
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import tracking            # noqa: E402
import tracking_bind       # noqa: E402
import tracking_poll       # noqa: E402
import tracking_sources as src  # noqa: E402

# 與 panel.py 的 DISPATCH 同一個預設：repo 裡相鄰的 dispatch/（不是已安裝的 ~/.claude/skills/dispatch）
DISPATCH = os.environ.get("DISPATCH_DIR") or os.path.normpath(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "dispatch"))


def _get(panel, path):
    with urllib.request.urlopen(panel.rstrip("/") + path, timeout=60) as resp:
        return json.loads(resp.read())


def _agents():
    raw = subprocess.run(["claude", "agents", "--json", "--all"], capture_output=True,
                         text=True, timeout=60).stdout
    try:
        return [r for r in json.loads(raw or "[]") if r.get("kind") == "background"]
    except ValueError:
        return []


def _repo():
    sys.path.insert(0, DISPATCH)
    try:
        import config
        return tracking.repo_slug_from_git(getattr(config, "REPO", ""))
    except ImportError:
        return ""


def _endpoint(path):
    """把路徑收成端點類別，數字與 id 換成佔位。"""
    p = path.split("?", 1)[0]
    p = re.sub(r"/commits/[0-9a-f]{40}/", "/commits/<sha>/", p)
    p = re.sub(r"/(task|comment)/[^/]+", r"/\1/<id>", p)
    p = re.sub(r"/(pulls|issues)/\d+", r"/\1/<n>", p)
    return re.sub(r"^repos/[^/]+/[^/]+/", "repos/<r>/", p)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--panel", default="http://127.0.0.1:8787")
    ap.add_argument("--gap", type=float, default=5.0, help="兩輪之間等幾秒")
    ap.add_argument("--stability", action="store_true", help="另跑對照組：同一目標連抓兩次比根雜湊")
    args = ap.parse_args()

    state, board = _get(args.panel, "/api/state"), _get(args.panel, "/api/board")
    made = collections.defaultdict(list)

    def clickup(token):
        c = src.ClickUpREST(token)
        made["clickup"].append(c)
        return c

    def github():
        c = src.GitHubGh()
        made["github"].append(c)
        return c

    providers = {"cats": lambda: state.get("cats") or [], "board": lambda: board,
                 "agents": _agents, "intents": tracking_bind.read_intents, "repo": _repo}
    store = tempfile.mkdtemp(prefix="trk-measure-")
    try:
        t = tracking.Tracker(store, providers, {"clickup": clickup, "github": github},
                             sleeper=lambda s: None)
        t.config["enabled"] = True
        kinds = ["建基準線（深抓）", "淺抓", "強制深抓"]
        for n, kind in enumerate(kinds, 1):
            if n == 3:
                for meta in t.targets.values():
                    meta["last_deep"] = 0              # 讓這一輪每個目標都深抓
            before = {k: len(v) for k, v in made.items()}
            started = time.time()
            fresh = t.run_round()
            took = time.time() - started
            b = t.bindings
            print(f"\n=== 第 {n} 輪（{kind}）{took:.1f} 秒、新動態 {fresh} 則 ===")
            if n == 1:
                print(f"board 快照 {round((b.get('board_age_s') or 0) / 60)} 分鐘前；repo={b.get('repo')}")
                for note in b["notes"]:
                    print("  ⚠️", note)
                print(f"有綁定的貓 {len(b['by_cat'])} 隻 ／ 貓總數 {len(state.get('cats') or [])}；"
                      f"目標 {collections.Counter(x['source'] + ':' + x['kind'] for x in b['targets'].values())}")
            for name in ("clickup", "github"):
                s = t.sources.get(name) or {}
                meters = [m for c in made[name][before.get(name, 0):] for m in c.meter]
                by_ep = collections.Counter(_endpoint(m["path"]) + f" [{m['status']}]" for m in meters)
                print(f"- {name}: 目標 {s.get('targets', 0)}、呼叫 {len(meters)}、"
                      f"304 {sum(1 for m in meters if m['status'] == 304)}、"
                      f"{sum(m['bytes'] for m in meters) / 1024:.1f} KB、"
                      f"{sum(m['ms'] for m in meters) / 1000:.1f} 秒")
                for ep, k in sorted(by_ep.items()):
                    print(f"    {k:3d} × {ep}")
                if s.get("last_error"):
                    print(f"    錯誤：{s['last_error']['message']}")
            if n < len(kinds):
                time.sleep(args.gap)
        if args.stability:
            print("\n=== 對照組：每個目標連抓兩次（深抓、不帶 ETag），正規化後的根雜湊必須相同 ===")
            for tid, tgt in sorted(t.bindings["targets"].items()):
                if tgt["source"] == "clickup" and not t._clients()[0]:
                    print(f"  {tid}: 略過（未設定 ClickUp token）")
                    continue
                try:
                    r = tracking_poll.stability(tgt, lambda: t._clients()[:2], t.bindings.get("repo", ""))
                    print(f"  {tid}: {'穩定' if r['stable'] else '不穩定'} root={r['root']} 呼叫 {r['calls']}"
                          + ("" if r["stable"] else f" 差在 {r['diffs']}"))
                except src.SourceError as exc:
                    print(f"  {tid}: 錯誤 {exc}")
        print("\n版本（三輪都沒有真的變動時應該都停在 v1——304 從快取重建的樹要跟第一輪一模一樣）：")
        for tid, v in sorted(t.targets.items()):
            if v.get("version"):
                print(f"  {tid}: v{v['version']} root={v.get('root')}")
        errs = {tid: v["error"] for tid, v in t.targets.items() if v.get("error")}
        if errs:
            print("\n目標層級的錯誤：")
            for tid, e in sorted(errs.items()):
                print(f"  {tid}: {e}")
    finally:
        shutil.rmtree(store, ignore_errors=True)


if __name__ == "__main__":
    main()
