#!/usr/bin/env python3
"""ACTIVE 標記——兩個 orchestrator 並存時的當班守門。

## 為什麼需要機制而不是自律

`~/lab/ORCHESTRATION.md` R-2：控制平面只有一個讀者、一個來源。
v1 與 v2 並存時，**`capacity.py` 只數 worker 不數 orchestrator**——它回答的是
「現在有幾支 worker 在跑」，不是「有幾個東西有權派工」。所以沒有任何既有機制
擋得住兩邊對同一件事各派一支。那會浪費 token，而且兩支 worker 會在同一個
worktree 名稱上撞車。

## 規則

* 檔案：`~/.claude/dispatch-active`，內容是 `v1` 或 `v2`（單行，忽略空白）。
* **檔案不存在 = v1 當班。** 預設值刻意偏向現況：v2 是新東西，它應該要 Leon
  明示才拿得到派工權，而不是裝好就默默接管。
* **唯讀指令不受限制**（`--inbox` / `--handoff` / `--report` / `--verify`
  / `--projects` / `--status` / `--doctor`）。兩邊都能看——那正是要比較的東西。
* **只有派工類動作受限**。被擋時印出誰在當班、怎麼切換，不是只回一個非零碼。

## ⚠️ 這道閘門是**單邊**的，必須講清楚

v1 不讀這個檔（我不能改 v1，那是正在服役的控制平面）。所以：

    ACTIVE=v1 → v2 拒絕派工，v1 照派。          ✅ 這是有效的保護
    ACTIVE=v2 → v2 可以派，**v1 也還是可以派**。 ⚠️ 這一側只靠人

換句話說，這個機制擋得住「v2 在 Leon 沒注意時偷跑」，擋不住「Leon 自己切到 v2
之後又用 v1 派了一支」。後者只能靠 `--active` 印出來的那句提醒。
把它寫成一句話：**這道閘門保護的是 v1 的當班權，不是 v2 的。**
"""
import os
import sys

import config

DEFAULT = "v1"
ME = "v2"

# 唯讀動作：兩邊都能跑，不受當班限制。這是刻意的——比較需要兩邊都看得到同一個 fleet。
READ_ONLY_ACTIONS = frozenset({
    "--inbox", "--handoff", "--report", "--verify", "--projects", "--status",
    "--doctor", "--links", "--sync", "--active", "--control", "--requests",
})


def marker_path():
    return config.shared_path("active_marker", "~/.claude/dispatch-active")


def current():
    """回目前當班者。讀不到／空檔一律回 DEFAULT，不臆測。"""
    try:
        with open(marker_path()) as handle:
            value = handle.read().strip()
    except OSError:
        return DEFAULT
    return value or DEFAULT


def switch(target):
    """切換當班者。回 (舊值, 新值)。切換是一個指令，不是改設定檔。"""
    target = (target or "").strip()
    if target not in ("v1", "v2"):
        raise ValueError(f"當班者只能是 v1 或 v2，收到：{target!r}")
    before = current()
    path = marker_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(target + "\n")
    return before, target


def is_mine():
    return current() == ME


def require(action):
    """派工前的守門。當班就回 True；不當班就印說明並回 False。

    **不 raise、不 sys.exit**——呼叫端（orch.sh）決定退出碼，這樣單元測試
    才驗得到「它拒絕了」而不是「它把行程殺了」。
    """
    if action in READ_ONLY_ACTIONS:
        return True
    who = current()
    if who == ME:
        return True
    print(f"❌ 拒絕派工：目前當班的是 **{who}**，我是 {ME}。", file=sys.stderr)
    print(f"   標記檔：{marker_path()}（不存在 = {DEFAULT} 當班）", file=sys.stderr)
    print(f"   當班者的派工入口：", file=sys.stderr)
    print(f"     v1  bash ~/.claude/skills/dispatch/dispatch.sh ...", file=sys.stderr)
    print(f"     v2  bash ~/orchestrator/orch.sh ...", file=sys.stderr)
    print(f"   要切到 v2：bash ~/orchestrator/orch.sh --active v2", file=sys.stderr)
    print(f"   唯讀指令不受限制（--inbox / --handoff / --report / --verify "
          f"/ --projects），兩邊都跑得動。", file=sys.stderr)
    return False


def describe():
    who = current()
    exists = os.path.exists(marker_path())
    print("=== 當班標記 ===")
    print(f"  檔案      {marker_path()}{'' if exists else '　（不存在 → 預設 ' + DEFAULT + '）'}")
    print(f"  當班者    {who}")
    print(f"  我是      {ME}　→　{'✅ 我可以派工' if who == ME else '⛔ 我只能跑唯讀指令'}")
    print()
    print("  切換：orch.sh --active v1  ／  orch.sh --active v2")
    print()
    print("  ⚠️ 這道閘門是單邊的：v1 不讀這個檔，所以 ACTIVE=v2 時 v1 仍然派得動。")
    print("     它保護的是 v1 的當班權（擋住 v2 偷跑），不是 v2 的。")
    print("     切到 v2 之後請不要再用 v1 派工——這一側沒有機制，只有這句話。")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        old, new = switch(sys.argv[1])
        print(f"當班者：{old} → {new}")
        if new == "v2":
            print("⚠️ v1 不讀這個標記，它仍然派得動。切到 v2 期間請不要用 v1 派工。")
    else:
        describe()
