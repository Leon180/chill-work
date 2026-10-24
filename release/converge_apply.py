#!/usr/bin/env python3
"""converge apply：只做 converge check 的 drift 列附帶的 fix，做完再 check 一次。

  converge.py apply [--instance <實例>] [--dry-run] [--json]

動作（每個都能重跑，重跑結果一樣；第二次 apply 應該是 0 個動作）：
  link    原子換 symlink（tmp + os.replace）；目的地是實體檔案或目錄就拒絕，不覆蓋
  marketplace  chill-guards 的 marketplace 改指 ~/.chill-work/current/mods（converge_plugins.py）
  plugin  claude plugin update chill-guards@chill-work（cache 跟 release 同版）
  plist   用 plistlib 寫 tmp 再 os.replace，接著 launchctl bootout + bootstrap
  load    launchctl bootstrap（plist 已經對，只是沒載入）
  manual  只列出提示，不做（私有值、settings 的 hooks 清單、實體目錄）

動手前把會被改到的東西備份到 ~/.chill-work/backups/<ts>/：plist 與 settings／plugins 的 json 原檔、symlink 原目標（links.tsv）、actions.json。
exit：--dry-run 有任何動作（含 manual）＝1；apply 之後 check 還有 drift＝1；動作失敗＝2。
"""
import json
import os
import plistlib
import shutil
import subprocess
import sys
import time

import converge
import converge_plugins
import rel_layout

ORDER = {"link": 0, "marketplace": 1, "plugin": 2, "plist": 3, "load": 4, "manual": 5}
BOOTSTRAP_TRIES = 3


def plan(instance=None):
    """[(row, fix)]：drift 列的動作，按 link → plist → load → manual 排；同一個 label 有 plist 就不再 load。"""
    rows = [r for r in converge.check(instance) if r["status"] == "drift" and r.get("fix")]
    steps = sorted(((r, r["fix"]) for r in rows), key=lambda step: ORDER[step[1]["op"]])
    rewritten = {fix["label"] for _, fix in steps if fix["op"] == "plist"}
    seen, out = set(), []
    for row, fix in steps:
        key = json.dumps({k: v for k, v in fix.items() if k != "plist"}, sort_keys=True)
        if key in seen or (fix["op"] == "load" and fix["label"] in rewritten):
            continue
        seen.add(key)
        out.append((row, fix))
    return out


def describe(fix):
    op = fix["op"]
    if op == "link":
        return f"link   {fix['path']} → {fix['target']}"
    if op == "plist":
        return f"plist  重寫 {fix['path']} 並重新載入 {fix['label']}"
    if op == "load":
        return f"load   launchctl bootstrap {fix['label']}"
    if op == "marketplace":
        return f"marketplace  {converge_plugins.MARKET} 改指 {fix['path']}（settings.json、known_marketplaces.json）"
    if op == "plugin":
        return f"plugin claude plugin update {fix['plugin']}"
    return f"manual {fix['hint']}"


def _launchctl(*args):
    launchctl = os.environ.get("CHILL_LAUNCHCTL") or "launchctl"
    return subprocess.run([launchctl, *args], capture_output=True, text=True, timeout=30)


def _bootstrap(path, label):
    domain = f"gui/{os.getuid()}"
    for attempt in range(BOOTSTRAP_TRIES):
        done = _launchctl("bootstrap", domain, path)
        if done.returncode == 0 or converge._loaded(label):
            return
        time.sleep(1 + attempt)                      # bootout 是非同步的，剛卸下時 bootstrap 會回 5
    raise RuntimeError(f"launchctl bootstrap {label} 失敗：{(done.stderr or done.stdout).strip()}")


class Backup:
    """這次 apply 的備份目錄；第一次真的要改東西時才建。"""

    def __init__(self):
        self.dir = os.path.join(rel_layout.home(), "backups", time.strftime("%Y%m%dT%H%M%S"))

    def _ensure(self):
        os.makedirs(self.dir, exist_ok=True)
        return self.dir

    def link(self, path):
        old = os.readlink(path) if os.path.islink(path) else "（不存在）"
        with open(os.path.join(self._ensure(), "links.tsv"), "a", encoding="utf-8") as handle:
            handle.write(f"{path}\t{old}\n")

    def file(self, path):
        if os.path.isfile(path):
            dest = os.path.join(self._ensure(), "files", path.lstrip(os.sep))
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            shutil.copy2(path, dest)

    def record(self, steps):
        with open(os.path.join(self._ensure(), "actions.json"), "w", encoding="utf-8") as handle:
            json.dump([{k: v for k, v in fix.items() if k != "plist"} for _, fix in steps], handle,
                      ensure_ascii=False, indent=1)


def _do_link(fix, backup):
    path, target = fix["path"], fix["target"]
    if os.path.lexists(path) and not os.path.islink(path):
        raise RuntimeError(f"{path} 不是 symlink，不覆蓋")
    backup.link(path)
    parent = os.path.dirname(path)
    os.makedirs(parent, exist_ok=True)
    tmp = os.path.join(parent, f".{os.path.basename(path)}.tmp.{os.getpid()}")
    if os.path.lexists(tmp):
        os.unlink(tmp)
    os.symlink(target, tmp)
    os.replace(tmp, path)


def _do_plist(fix, backup):
    path, label = fix["path"], fix["label"]
    backup.file(path)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.tmp.{os.getpid()}"
    with open(tmp, "wb") as handle:
        plistlib.dump(fix["plist"], handle)
    os.replace(tmp, path)
    _launchctl("bootout", f"gui/{os.getuid()}/{label}")   # 沒載入時會失敗，沒關係
    _bootstrap(path, label)


def execute(steps):
    """做 link/plist/load；回 [(fix, 錯誤或 None)]。一個失敗不擋後面的（彼此獨立），但會回報。"""
    backup, results = Backup(), []
    actionable = [(row, fix) for row, fix in steps if fix["op"] != "manual"]
    if actionable:
        backup.record(actionable)
    for _, fix in actionable:
        try:
            if fix["op"] == "link":
                _do_link(fix, backup)
            elif fix["op"] == "plist":
                _do_plist(fix, backup)
            elif fix["op"] == "marketplace":
                converge_plugins.fix_marketplace(fix, backup)
            elif fix["op"] == "plugin":
                converge_plugins.fix_plugin(fix, backup)
            else:
                _bootstrap(fix["path"], fix["label"])
            results.append((fix, None))
        except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
            results.append((fix, str(exc)))
    return results, backup.dir if actionable else None


def _print_plan(steps):
    if not steps:
        print("沒有要做的動作")
    for row, fix in steps:
        where = f"[{row['instance']}] " if row["instance"] else ""
        print(f"  {where}{describe(fix)}")


def main(args):
    try:
        steps = plan(args.instance)
    except (ValueError, KeyError) as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 2
    if args.dry_run:
        if args.json:
            print(json.dumps([{**row, "fix": {k: v for k, v in fix.items() if k != "plist"}} for row, fix in steps],
                             ensure_ascii=False, indent=1))
        else:
            _print_plan(steps)
        return 1 if steps else 0
    results, backup_dir = execute(steps)
    for fix, error in results:
        print(("❌ " if error else "✅ ") + describe(fix) + (f"：{error}" if error else ""))
    for _, fix in steps:
        if fix["op"] == "manual":
            print("✋ " + describe(fix))
    if backup_dir:
        print(f"備份：{backup_dir}")
    if any(error for _, error in results):
        return 2
    remaining = [r for r in converge.check(args.instance) if r["status"] == "drift"]
    print(f"apply 之後 check：{len(remaining)} 個 drift")
    return 1 if remaining else 0
