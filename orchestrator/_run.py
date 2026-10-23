#!/usr/bin/env python3
"""v2 的模組解析入口。**這支檔案是整個 v2「借用而不複製」策略的樞紐。**

## 策略

v2 只 fork 它真的要改的東西：

    config.py / config.json   projects 登記表取代單數 repo
    branch_rules.py           去單例化
    projects.py               登記表 + 漂移偵測
    active.py                 ACTIVE 當班守門
    control.py                controller/actuator（steer）
    spawn_requests.py         派工請求與執行解耦
    orch.sh                   CLI

其餘（`inbox.py` 50KB、`capacity.py`、`verify.py`、`relabel.py`、`board.py`…）
**以 sys.path 借用 v1 的檔案，唯讀，永不修改。**

## 為什麼借用而不整包複製

1. **整包複製的話，v1 vs v2 的輸出 diff 恆等於零**，證明不了任何事。借用之後，
   diff 隔離的變因剛好是 v2 真正改動的那一層（config → projects）。
   如果 `--inbox` 在兩邊輸出相同，那句「沒有退化」才有內容。
2. 50KB 的 `inbox.py` 一旦分岔，兩份都得維護，而 Leon 的決定是「並存比較」
   不是「fork 出去各走各的」。

## 代價（必須講白）

v1 的檔案改了，v2 的行為會跟著變，**而且不會有 v2 這邊的 commit 記錄它**。
所以 `--doctor` 存在：它印出每個模組**實際**解析到哪個檔案的絕對路徑，
讓「共用」是看得見的，不是藏起來的。

## 解析順序

    sys.path = [~/orchestrator, ~/.claude/skills/dispatch, ...標準路徑]

`import inbox` → v1 的（v2 沒有這個檔）
`import config` → **v2 的**（v2 有，先命中）

所以 v1 的 inbox.py 裡那句 `import config` 拿到的是 v2 的設定。這不是取巧，
就是 Python 的解析規則；但它足夠不明顯，值得寫在這裡。

⚠️ cwd 被從 sys.path 移除：否則呼叫者當下的目錄若剛好有 `config.py`
（例如任何一個 python 專案的根目錄）就會蓋掉 v2 的設定，而且是靜默的。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

# 先移除 cwd／空字串，再把 v2 放最前面。順序不能反。
sys.path[:] = [p for p in sys.path if p not in ("", ".", os.getcwd())]
sys.path.insert(0, HERE)

import config  # noqa: E402  （這一行之後 config 一定是 v2 的）

if config.V1_LIB and os.path.isdir(config.V1_LIB):
    if config.V1_LIB not in sys.path:
        sys.path.insert(1, config.V1_LIB)


def _handoff_path():
    """v2 自己的 HANDOFF-static.md。

    v1 的 `inbox.py` 裡 `STATIC_HANDOFF` 是用 `__file__` 算的，借用時它會指到
    **v1 的**那一份。不覆寫的話，`orch.sh --handoff` 會印出 v1 的交接文件，
    而那份沒有一個字提到 v2、也沒提到 memory namespace 是空的。
    release 唯讀、HANDOFF 是私有檔：先找 config.private_dir()（shared/orchestrator），再找程式碼旁邊。
    """
    for base in (config.private_dir(), HERE):
        path = os.path.join(base, "HANDOFF-static.md")
        if os.path.isfile(path):
            return path
    return os.path.join(HERE, "HANDOFF-static.md")


def load_inbox():
    import inbox
    v2_handoff = _handoff_path()
    if os.path.isfile(v2_handoff):
        inbox.STATIC_HANDOFF = v2_handoff
    return inbox


def doctor():
    """印出每個模組實際解析到哪個檔案。共用必須是看得見的。"""
    import importlib
    print("=== 模組解析（orchestrator v2）===")
    print(f"  v2 home   {HERE}")
    print(f"  v1 lib    {config.V1_LIB}"
          f"{'' if os.path.isdir(config.V1_LIB) else '   ⚠️ 不存在'}")
    print(f"  ORCH_V1_LIB 環境變數 {os.environ.get('ORCH_V1_LIB') or '（未設，用 config.json）'}")
    print()
    print(f"  {'模組':18} {'來源':8} 檔案")
    print("  " + "─" * 96)
    names = ["config", "projects", "branch_rules", "active", "control", "spawn_requests",
             "inbox", "capacity", "verify", "relabel", "clickup", "evidence", "record",
             "board", "pool", "reconcile", "state", "sync", "questions", "rules"]
    for name in names:
        try:
            mod = importlib.import_module(name)
            path = getattr(mod, "__file__", "?") or "?"
        except Exception as exc:
            print(f"  {name:18} {'錯誤':8} {type(exc).__name__}: {exc}")
            continue
        origin = "v2" if path.startswith(HERE) else ("v1" if path.startswith(config.V1_LIB) else "其他")
        print(f"  {name:18} {origin:8} {path}")
    print()
    print("  ⚠️ 標 v1 的模組是**借用**的：v1 那邊改了，v2 的行為會跟著變，")
    print("     而且不會有 v2 這邊的 commit 記錄它。這是刻意的取捨（見本檔 docstring）。")
    print()
    print("=== 共用狀態（刻意不分家）===")
    for key in ("intent", "closed", "queue", "active_marker"):
        path = config.shared_path(key)
        exists = os.path.exists(path)
        print(f"  {key:14} {path}{'' if exists else '   （尚未存在）'}")
    print("  意向書共用的理由：分家的話兩邊的 --inbox 都會看到對方派的 session")
    print("  卻沒有 why——那是資訊倒退，不是隔離。")
    print()
    print("=== 隔離不了的部分（runtime 擁有）===")
    print("  ~/.claude/jobs/       　bg session 一起來 runtime 就寫進去")
    print("  ~/.claude/sessions/   　同上")
    print("  claude agents --all   　全域，v1/v2 看到同一個 fleet")
    print("  → 「隔離環境」= 隔離程式碼與設定，**不是隔離 fleet**。")


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "--doctor"
    args = sys.argv[2:]
    if action == "--doctor":
        doctor()
    elif action == "--inbox":
        sys.exit(load_inbox().main())
    elif action == "--handoff":
        print(load_inbox().handoff())
    elif action == "--sync":
        sys.exit(load_inbox().sync_view())
    elif action == "--links":
        sys.exit(load_inbox().links())
    elif action == "--report":
        sys.exit(load_inbox().report(args[0]))
    elif action == "--close":
        print("已標記結案:", load_inbox().mark_closed(args[0], args[1] if len(args) > 1 else ""))
    elif action == "--reopen":
        print("已取消結案:", load_inbox().unmark_closed(args[0]))
    elif action == "--verify":
        # v1 的 verify.py 沒有 main()，公開函式就叫 verify()（與模組同名）。
        import verify as verify_mod
        rc = verify_mod.verify(args[0] if args else "")
        # K-2b：收工記錄是 awaiting_ci／ci_stale（CI 還在跑）時，這次 --verify 順便重判並寫回——
        # 「CI 有結果後由 orchestrator 的 --verify 再判」就是這一行。其他狀態不動。
        import auto_verify
        note = auto_verify.refresh(args[0]) if args else None
        if note:
            print(f"\n  {note}")
        sys.exit(rc)
    else:
        print(f"_run.py 不認得：{action}", file=sys.stderr)
        sys.exit(1)
