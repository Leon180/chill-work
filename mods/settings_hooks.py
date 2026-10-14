#!/usr/bin/env python3
"""settings.json 裡 askguard／ctxguard 的 command Stop hook：退場（mod 接手）或復原。冪等。

為什麼不用 patch：2026-10-14 兩次教訓——patch 重跑會被反向套回；hook 指向不存在的檔會 rc=2 擋所有 session。
這支依「內容」判斷，不依行號：

  python3 settings_hooks.py status   [--settings PATH]   列出現有的 askguard／ctxguard 條目
  python3 settings_hooks.py retire   [--settings PATH]   移除它們（mod 生效後用，避免重複觸發）
  python3 settings_hooks.py restore  [--settings PATH] --script ABS_PATH_TO_askguard.py
                                                         加回 askguard（包成 test -f … ; exit 0），已存在就不動

改檔前先寫 `<settings>.bak-chill-guards-<UTC>`，原子替換；沒有變更就不寫、不備份。JSON 讀不懂就拒絕（rc=2），不動檔。
"""
import argparse
import datetime
import json
import os
import shutil
import sys

DEFAULT_SETTINGS = os.path.expanduser("~/.claude/settings.json")
GUARDS = ("askguard.py", "ctxguard.py")


def guarded_command(script):
    return f"test -f {script} && python3 {script}; exit 0"


def _is_guard(hook):
    return isinstance(hook, dict) and any(g in str(hook.get("command") or "") for g in GUARDS)


def find(settings):
    """[(group_index, command)]：Stop 裡含 askguard／ctxguard 的 command hook。"""
    out = []
    for i, group in enumerate(((settings.get("hooks") or {}).get("Stop")) or []):
        for hook in (group or {}).get("hooks") or []:
            if _is_guard(hook):
                out.append((i, hook.get("command")))
    return out


def retire(settings):
    """回 (新 settings, 移除的指令清單)。只拿掉 guard 那幾個 hook；group 空了才整個拿掉。"""
    hooks = dict(settings.get("hooks") or {})
    removed, kept_groups = [], []
    for group in hooks.get("Stop") or []:
        inner = (group or {}).get("hooks") or []
        keep = [h for h in inner if not _is_guard(h)]
        removed += [h.get("command") for h in inner if _is_guard(h)]
        if keep:
            kept_groups.append({**group, "hooks": keep})
        elif not inner:
            kept_groups.append(group)
    if not removed:
        return settings, []
    hooks["Stop"] = kept_groups
    return {**settings, "hooks": hooks}, removed


def restore(settings, script):
    """回 (新 settings, 是否新增)。已有任何 askguard 條目就不動。"""
    if any("askguard.py" in str(cmd) for _, cmd in find(settings)):
        return settings, False
    hooks = dict(settings.get("hooks") or {})
    entry = {"hooks": [{"type": "command", "command": guarded_command(script), "timeout": 15}]}
    hooks["Stop"] = [*(hooks.get("Stop") or []), entry]
    return {**settings, "hooks": hooks}, True


def load(path):
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict):
        raise ValueError("settings.json 頂層不是物件")
    return data


def save(path, data):
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup, n = f"{path}.bak-chill-guards-{stamp}", 1
    while os.path.exists(backup):   # 同一秒內兩次變更（retire 後馬上 restore）不得覆寫前一份備份
        backup, n = f"{path}.bak-chill-guards-{stamp}-{n}", n + 1
    shutil.copy2(path, backup)
    tmp = f"{path}.tmp-chill-guards-{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    load(tmp)   # 寫出去的要讀得回來才替換
    os.replace(tmp, path)
    return backup


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("action", choices=["status", "retire", "restore"])
    ap.add_argument("--settings", default=DEFAULT_SETTINGS)
    ap.add_argument("--script", help="restore：askguard.py 的絕對路徑")
    args = ap.parse_args(argv)
    try:
        settings = load(args.settings)
    except (OSError, ValueError) as exc:
        print(f"❌ 讀不懂 {args.settings}：{exc}（未變更）", file=sys.stderr)
        return 2
    if args.action == "status":
        found = find(settings)
        print("\n".join(f"Stop[{i}]: {cmd}" for i, cmd in found) or "（沒有 askguard／ctxguard 的 settings hook）")
        return 0
    if args.action == "retire":
        new, removed = retire(settings)
        if not removed:
            print("· settings.json 沒有 askguard／ctxguard 條目，未變更")
            return 0
        print(f"✓ 移除 {len(removed)} 個：{removed}；備份 {save(args.settings, new)}")
        return 0
    if not args.script or not os.path.isabs(args.script):
        print("❌ restore 需要 --script 的絕對路徑", file=sys.stderr)
        return 2
    new, added = restore(settings, args.script)
    if not added:
        print("· 已有 askguard 條目，未變更")
        return 0
    print(f"✓ 加回 askguard：{guarded_command(args.script)}；備份 {save(args.settings, new)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
