#!/usr/bin/env python3
"""spawn-requests：把「派工請求」與「派工執行」拆開（研究 §④、§⑤階段 4）。

## 為什麼

munder-difflin 的原文理由，一句話：

    every worker you start spends tokens nobody approved

它的作法不是「執行前跳出確認框」，是**目錄**：請求寫成 `<dir>/<id>.json`，
`auto_execute` 預設 OFF；關著的時候請求**留在目錄裡，不失敗也不刪除**。

## 為什麼這比現在的作法好

今天的等法是「派出去的 worker 卡在權限提示等 Leon 按」。那個等法有一個隱藏成本：
**卡住的 worker 不算進 `capacity.py` 的 `busy_count`**（它只數 state ∈ working/busy），
所以從容量看起來像「它不在了」——一個佔著記憶體、佔著 worktree、佔著一個 slug、
從閘門看卻不存在的東西。

請求排在目錄裡就沒有這個問題：它還沒開始花任何 token，也不佔容量。
**等待的位置從 worker 內部移到了派工之前。**

## 執行的那一刻仍然要過 ACTIVE 與入場管制

`execute()` 不繞過任何既有閘門——它只是把「決定派」與「真的派」在時間上分開。
"""
import json
import os
import subprocess
import sys
import time
import uuid

import config
import active

HERE = os.path.dirname(os.path.abspath(__file__))


def _dir():
    path = os.path.expanduser(config.get("spawn_requests.dir",
                                         "~/.claude/orchestrator-spawn-requests"))
    os.makedirs(path, exist_ok=True)
    return path


def auto_execute():
    return bool(config.get("spawn_requests.auto_execute", False))


def submit(slug, name, prompt_file, *, project=None, why="", ticket="",
           expect=(), require=(), add_dirs=()):
    """登記一筆派工請求。**不啟動任何東西。**

    prompt 一律讀進來存檔，不存路徑——路徑會在請求排隊期間被改掉或刪掉，
    而那會讓「請求」與「實際派出去的東西」不是同一個。
    """
    spec = config.project(project)      # 查無此專案就在這裡爆，不要排隊之後才發現
    if not os.path.isfile(prompt_file):
        raise FileNotFoundError(f"prompt 檔不存在：{prompt_file}")
    with open(prompt_file) as handle:
        body = handle.read()
    rid = f"{time.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:6]}"
    payload = {
        "id": rid, "slug": slug, "name": name,
        "project": spec["name"], "cwd": spec["root"],
        "why": why, "ticket": ticket,
        "expect": list(expect), "require": list(require), "add_dirs": list(add_dirs),
        "prompt": body,
        "submitted_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "state": "pending",
    }
    path = os.path.join(_dir(), f"{rid}.json")
    with open(path, "w") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    return path, payload


def pending():
    out = []
    for fname in sorted(os.listdir(_dir())):
        if not fname.endswith(".json"):
            continue
        try:
            with open(os.path.join(_dir(), fname)) as handle:
                item = json.load(handle)
        except (OSError, ValueError):
            continue
        if item.get("state") == "pending":
            out.append(item)
    return out


def execute(rid):
    """真的派出去。回 (ok, 訊息)。

    走 orch.sh 的正規派工路徑——不繞過 ACTIVE、不繞過入場管制、不繞過契約附加。
    """
    if not active.is_mine():
        return False, f"不當班（目前 {active.current()}），不執行派工請求"
    path = os.path.join(_dir(), f"{rid}.json")
    if not os.path.isfile(path):
        return False, f"查無此請求：{rid}"
    with open(path) as handle:
        item = json.load(handle)
    if item.get("state") != "pending":
        return False, f"{rid} 狀態是 {item.get('state')}，不是 pending"

    tmp = os.path.join(_dir(), f"{rid}.prompt.md")
    with open(tmp, "w") as handle:
        handle.write(item["prompt"])
    args = ["bash", os.path.join(HERE, "orch.sh"), item["slug"], item["name"], tmp,
            "--project", item["project"]]
    for d in item.get("add_dirs") or []:
        args += ["--add-dir", d]
    for e in item.get("expect") or []:
        args += ["--expect", e]
    if item.get("require"):
        args += ["--require", ",".join(item["require"])]
    if item.get("why"):
        args += ["--why", item["why"]]
    if item.get("ticket"):
        args += ["--ticket", item["ticket"]]
    proc = subprocess.run(args, capture_output=True, text=True)
    item["state"] = "executed" if proc.returncode == 0 else "failed"
    item["executed_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    item["exit_code"] = proc.returncode
    item["output"] = (proc.stdout or "") + (proc.stderr or "")
    with open(path, "w") as handle:
        json.dump(item, handle, ensure_ascii=False, indent=2)
    os.remove(tmp)
    return proc.returncode == 0, item["output"].strip()


def print_list():
    items = pending()
    print("=== 派工請求（spawn-requests）===")
    print(f"  目錄        {_dir()}")
    print(f"  auto_execute {'ON' if auto_execute() else 'OFF（預設）'}")
    print(f"  當班者       {active.current()}")
    if not auto_execute():
        print("\n  ※ 關著的時候請求**留在目錄裡，不失敗也不刪除**。")
        print("    這是刻意的：還沒開始花 token，也不佔容量——")
        print("    比「派出去然後卡在權限提示」好，因為卡住的 worker 不算進 busy_count。")
    print(f"\n  待處理 {len(items)} 筆")
    for item in items:
        print(f"    {item['id']}  {item['slug']:28} project={item['project']:26} {item['name'][:40]}")
        if item.get("why"):
            print(f"        why: {item['why'][:100]}")
    if items:
        print(f"\n  執行一筆：orch.sh --requests --execute <id>")


if __name__ == "__main__":
    if "--execute" in sys.argv:
        idx = sys.argv.index("--execute")
        ok, msg = execute(sys.argv[idx + 1])
        print(msg)
        sys.exit(0 if ok else 1)
    print_list()
