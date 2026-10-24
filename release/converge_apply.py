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

動手前把會被改到的東西備份到 ~/.chill-work/backups/<ts>/：plist 原檔、symlink 原目標（links.tsv）、actions.json。
--instance X 只做那個實例的列；全機的列（hwmon、hooks、skills/dispatch、settings）只在不帶 --instance 時做，
帶了會列出來提醒。有些修法要等前一個修好才看得出來（例如先換 skills/dispatch 才找得到 hook 的來源），
所以 apply 最多跑兩輪；第二輪之後還有 drift 就照實回報。
誰能跑：Leon 10/24（DESIGN-stage-dag §5.5 第 11 項）「Auto, only ask human if confidence not reach to 50%」——
agent 與人都可以直接跑 apply，不用每次問；每個動作帶一個信心值（CONFIDENCE，fix 可以自己覆寫），
低於 THRESHOLD 的不做，改成 ✋ 要人決定。manual（私有值、實體目錄…）本來就是 0。
exit：--dry-run 有任何動作（含 manual 與沒有修法的 drift）＝1；apply 之後 check 還有 drift＝1；動作失敗＝2。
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

ORDER = {"link": 0, "marketplace": 1, "plugin_install": 2, "plugin_enable": 2, "plugin": 2, "plist": 3, "load": 4,
         "manual": 5}
BOOTSTRAP_TRIES = 3
BOOTOUT_WAIT_SECONDS = 10
PASSES = 2
NO_FIX = {"op": "manual", "hint": "check 回報 drift，但沒有自動修法：看 detail"}
THRESHOLD = 0.5
# 依據：修法確定、動手前有備份、可以重跑；plist 稍低（會重啟服務）。數字是 10/24 的判斷 🟡，之後用實際失敗率校準。
# marketplace／plugin：10/24 在拋棄式 HOME 用真的 claude CLI 跑過（手改 known_marketplaces 的路徑 → marketplace update
# → plugin update 換到新版；disable→enable；uninstall→install），都成功而且不用互動；比 link 低是因為 CLI 行為會隨版本變。
CONFIDENCE = {"link": 0.9, "plist": 0.85, "load": 0.9, "marketplace": 0.8, "plugin": 0.8, "plugin_install": 0.7,
              "plugin_enable": 0.7, "manual": 0.0}


def confidence(fix):
    return fix.get("confidence", CONFIDENCE.get(fix["op"], 0.0))


def _gate(fix):
    """信心不到門檻的動作不做，改成要人決定（保留原本要做的事，讓人看得到）。"""
    if fix["op"] == "manual" or confidence(fix) >= THRESHOLD:
        return fix
    return {"op": "manual", "confidence": confidence(fix),
            "hint": f"信心 {confidence(fix):.2f} 不到 {THRESHOLD}，要人決定是否：{describe(fix)}"}


def _rows(instance):
    """--instance 給了就只留那個實例的列（全機的列另外由 global_drift 提醒）；實例名打錯直接報錯。"""
    if instance and instance not in rel_layout.instance_names():
        raise ValueError(f"沒有這個實例：{instance}（有 {', '.join(rel_layout.instance_names())}）")
    rows = [r for r in converge.check() if r["status"] == "drift"]
    return [r for r in rows if r["instance"] == instance] if instance else rows


def global_drift(instance):
    """帶 --instance 時被略過的全機 drift 列數。"""
    return sum(1 for r in converge.check() if r["status"] == "drift" and r["instance"] is None) if instance else 0


def plan(instance=None):
    """[(row, fix)]：drift 列的動作，按 link → plist → load → manual 排；同一個 label 有 plist 就不再 load。
    沒帶 fix 的 drift 列也列成 manual：dry-run 不能因為「沒有修法」就回 0。"""
    fixes = ((r, _gate(r.get("fix") or NO_FIX)) for r in _rows(instance))
    steps = sorted(fixes, key=lambda step: ORDER[step[1]["op"]])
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
    if op == "plugin_install":
        return f"plugin claude plugin install {fix['plugin']} --scope user"
    if op == "plugin_enable":
        return f"plugin claude plugin enable {fix['plugin']}"
    return f"✋ 要人決定 {fix['hint']}"


def _launchctl(*args):
    launchctl = os.environ.get("CHILL_LAUNCHCTL") or "launchctl"
    return subprocess.run([launchctl, *args], capture_output=True, text=True, timeout=30)


def _bootstrap(path, label, already_ok=False):
    """already_ok：只是沒載入（load）時，別人先載好了也算數；重寫 plist 之後一定要自己 bootstrap 成功（rc 0），
    否則跑的可能還是舊的那份設定。"""
    domain = f"gui/{os.getuid()}"
    for attempt in range(BOOTSTRAP_TRIES):
        done = _launchctl("bootstrap", domain, path)
        if done.returncode == 0 or (already_ok and converge._loaded(label)):
            return
        time.sleep(1 + attempt)                      # bootout 是非同步的，剛卸下時 bootstrap 會回 5
    raise RuntimeError(f"launchctl bootstrap {label} 失敗：{(done.stderr or done.stdout).strip()}")


def _bootout(label):
    """卸下並等到真的不在了；等不到就報錯，不在舊的還載著時硬塞新的。"""
    _launchctl("bootout", f"gui/{os.getuid()}/{label}")   # 本來就沒載入時會失敗，沒關係：下面看結果
    deadline = time.monotonic() + BOOTOUT_WAIT_SECONDS
    while converge._loaded(label):
        if time.monotonic() > deadline:
            raise RuntimeError(f"launchctl bootout {label} 之後 {BOOTOUT_WAIT_SECONDS} 秒還在載入：沒有重新載入")
        time.sleep(0.5)


class Backup:
    """這次 apply 的備份目錄；第一次真的要改東西時才建。"""

    def __init__(self):
        self.dir = os.path.join(rel_layout.home(), "backups", time.strftime("%Y%m%dT%H%M%S") + "-converge")
        self._made = False

    def _ensure(self):
        """同一秒跑兩次也不能共用目錄（第二次會拿改過的檔蓋掉第一次的備份）：撞名就加序號。"""
        if not self._made:
            base, n = self.dir, 1
            while True:
                try:
                    os.makedirs(self.dir)
                    break
                except FileExistsError:
                    n += 1
                    self.dir = f"{base}-{n}"
            self._made = True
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
    try:
        with open(tmp, "wb") as handle:
            plistlib.dump(fix["plist"], handle)
        os.replace(tmp, path)
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)
    _bootout(label)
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
            elif fix["op"] in ("plugin_install", "plugin_enable"):
                converge_plugins.fix_plugin_state(fix, backup)
            else:
                _bootstrap(fix["path"], fix["label"], already_ok=True)
            results.append((fix, None))
        except Exception as exc:              # noqa: BLE001 — 每個動作的失敗都要回報，不能讓前面做完的 ✅ 跟著消失
            results.append((fix, f"{type(exc).__name__}: {exc}"))
    return results, backup.dir if actionable else None


def _print_plan(steps):
    if not steps:
        print("沒有要做的動作")
    for row, fix in steps:
        where = f"[{row['instance']}] " if row["instance"] else ""
        level = "" if fix["op"] == "manual" else f"（信心 {confidence(fix):.2f}）"
        print(f"  {where}{describe(fix)}{level}")


def main(args):
    try:
        steps = plan(args.instance)
    except (ValueError, KeyError) as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 2
    if args.dry_run:
        skipped = global_drift(args.instance)
        if skipped and not args.json:
            print(f"另有 {skipped} 個全機的 drift：不帶 --instance 才會列出與處理")
        if args.json:
            print(json.dumps([{**row, "fix": {k: v for k, v in fix.items() if k != "plist"}} for row, fix in steps],
                             ensure_ascii=False, indent=1))
        else:
            _print_plan(steps)
        return 1 if steps or skipped else 0
    for n in range(PASSES):
        if n:
            steps = plan(args.instance)
            if not any(fix["op"] != "manual" for _, fix in steps):
                break
            print(f"── 第 {n + 1} 輪（前一輪修好之後才看得出來的）")
        results, backup_dir = execute(steps)
        for fix, error in results:
            print(("❌ " if error else "✅ ") + describe(fix) + (f"：{error}" if error else ""))
        if backup_dir:
            print(f"備份：{backup_dir}")
        if any(error for _, error in results):
            return 2
    for _, fix in plan(args.instance):
        if fix["op"] == "manual":
            print(describe(fix))
    skipped = global_drift(args.instance)
    if skipped:
        print(f"另有 {skipped} 個全機的 drift（hwmon／hooks／settings…）：不帶 --instance 跑才會處理")
    remaining = _rows(args.instance)
    print(f"apply 之後 check：{len(remaining)} 個 drift")
    return 1 if remaining or skipped else 0
