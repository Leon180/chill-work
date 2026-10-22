#!/usr/bin/env python3
"""把一個實例今天散落各處的資料搬進實例根目錄（DESIGN-instance-root §6；Leon 決策 790601746197）。**預設 dry-run**。

  python3 instance_migrate.py personal                    # 列出：每一項從哪到哪、大小、sha256
  python3 instance_migrate.py personal --apply            # 照做（面板還在跑就拒絕，除非 --allow-running）
  python3 instance_migrate.py --rollback LOG              # 依 log 復原

搬的（data/，要跟著實例走）：登記檔、決策檔、指標倉、事件匯流、Claude memory。
**不搬**：jobs（Claude Code 自己管的位置）、worktree、面板素材、共用帳本（意向書／已結案／佇列，之後依 owner 拆）。

做法（每一項）：
  1. 複製到 instances/<name>/data/…（SQLite 用線上 backup，不直接複製 live 檔）
  2. 驗證：檔案與目錄逐檔 sha256 相同；SQLite 跑 integrity_check 且每張表筆數相同
  3. 舊路徑改名成 `<原名>.pre-instance-root`，原位置放一個指向新位置的 symlink——還沒換新版的程式讀舊路徑也讀得到
  Claude memory **只複製、不動舊的**：舊目錄 Claude 還在用，下一次 orchestrator 換班（spawn 帶 autoMemoryDirectory）才切過去。
  全部成功才寫 instances/<name>/instance.json——有了它，instances.py 的預設路徑才改用實例根目錄。
任何一步失敗：停下來，log 已記錄做過的步驟，用 --rollback 回到原樣。
"""
import argparse
import hashlib
import json
import os
import shutil
import socket
import sqlite3
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import instances  # noqa: E402
import lineage  # noqa: E402

SUFFIX = ".pre-instance-root"
SCHEMA_VERSION = 1


def encode_cwd(path):
    """Claude Code 的 projects 目錄名：路徑裡非英數字元換成 `-`（sessions 文件）。"""
    return "".join(c if c.isalnum() else "-" for c in os.path.realpath(os.path.expanduser(path)))


def memory_source(spec):
    return os.path.join(lineage.projects_dir(), encode_cwd(spec["root_cwd"]), "memory")


def items(spec):
    """回 [{key, kind, src, dst}]。kind：file／dir／sqlite／memory。"""
    dst = instances.root_defaults(spec["name"])
    out = [{"key": "registry", "kind": "file", "src": spec["registry"], "dst": dst["registry"]},
           {"key": "decisions", "kind": "file", "src": spec["decisions_path"], "dst": dst["decisions_path"]},
           {"key": "orch-mail", "kind": "dir", "src": spec["mail_dir"], "dst": dst["mail_dir"]},
           {"key": "event-bus", "kind": "sqlite", "src": spec["bus_path"], "dst": dst["bus_path"]},
           {"key": "memory", "kind": "memory", "src": memory_source(spec), "dst": dst["memory_dir"]}]
    return [i for i in out if os.path.realpath(i["src"]) != os.path.realpath(i["dst"])]


def _sha_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def tree_digest(path):
    """{相對路徑: sha256}；檔案就是 {"": sha}。"""
    if os.path.isfile(path):
        return {"": _sha_file(path)}
    out = {}
    for dirpath, dirs, files in os.walk(path):
        dirs.sort()
        for name in sorted(files):
            full = os.path.join(dirpath, name)
            if not os.path.islink(full):
                out[os.path.relpath(full, path)] = _sha_file(full)
    return out


def _size(path):
    if os.path.isfile(path):
        return os.path.getsize(path)
    return sum(os.path.getsize(os.path.join(d, f)) for d, _x, fs in os.walk(path) for f in fs
               if not os.path.islink(os.path.join(d, f)))


def _table_counts(path):
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")]
        return {t: con.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0] for t in sorted(tables)}
    finally:
        con.close()


def plan(name, specs=None):
    spec = instances.get(name, specs)
    rows = []
    for item in items(spec):
        src = item["src"]
        state = ("missing" if not os.path.lexists(src) else "already-linked" if os.path.islink(src)
                 else "exists-at-dst" if os.path.exists(item["dst"]) else "copy")
        rows.append({**item, "state": state, "bytes": _size(src) if state == "copy" else 0,
                     "files": len(tree_digest(src)) if state == "copy" and item["kind"] != "sqlite" else None})
    return spec, rows


def _copy(item):
    os.makedirs(os.path.dirname(item["dst"]), exist_ok=True)
    if item["kind"] == "sqlite":
        src = sqlite3.connect(f"file:{item['src']}?mode=ro", uri=True)
        dst = sqlite3.connect(item["dst"])
        try:
            src.backup(dst)
        finally:
            src.close()
            dst.close()
        return
    if os.path.isdir(item["src"]):
        shutil.copytree(item["src"], item["dst"], symlinks=True)
    else:
        shutil.copy2(item["src"], item["dst"])


def _verify(item):
    """回 "" 或不一致的原因。"""
    if item["kind"] == "sqlite":
        con = sqlite3.connect(f"file:{item['dst']}?mode=ro", uri=True)
        try:
            ok = con.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            con.close()
        if ok != "ok":
            return f"integrity_check：{ok}"
        a, b = _table_counts(item["src"]), _table_counts(item["dst"])
        return "" if a == b else f"筆數不同：{a} ≠ {b}"
    a, b = tree_digest(item["src"]), tree_digest(item["dst"])
    if a == b:
        return ""
    diff = sorted(set(a.items()) ^ set(b.items()))[:5]
    return f"內容不同（{len(set(a) ^ set(b))} 個檔只在一邊）：{diff}"


def panel_running(spec):
    try:
        with socket.create_connection(("127.0.0.1", spec["panel_port"]), timeout=0.5):
            return True
    except OSError:
        return False


def _write_log(path, log):
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(log, handle, ensure_ascii=False, indent=1)


def apply(name, log_path, specs=None, allow_running=False):
    """回 (ok, 訊息)。每一步都先寫 log 再做，失敗就停。"""
    spec, rows = plan(name, specs)
    if panel_running(spec) and not allow_running:
        return False, f"{name} 的面板（port {spec['panel_port']}）還在跑：先停面板（決策檔、匯流正在被寫）再搬"
    root = instances.instance_root(name)
    log = {"name": name, "at": time.strftime("%FT%T"), "root": root, "steps": []}
    for sub in ("data", "state", "config"):
        os.makedirs(os.path.join(root, sub), exist_ok=True)
    for item in rows:
        if item["state"] != "copy":
            log["steps"].append({**item, "done": "skip"})
            _write_log(log_path, log)
            continue
        step = {**item, "done": "copying"}
        log["steps"].append(step)
        _write_log(log_path, log)
        _copy(item)
        why = _verify(item)
        if why:
            step["done"] = f"verify-failed: {why}"
            _write_log(log_path, log)
            return False, f"{item['key']} 驗證失敗，停下來（舊資料沒動）：{why}；回退：--rollback {log_path}"
        step["done"] = "copied"
        if item["kind"] != "memory":
            os.rename(item["src"], item["src"] + SUFFIX)
            step["done"] = "renamed"
            _write_log(log_path, log)
            os.symlink(item["dst"], item["src"])
            step["done"] = "linked"
        _write_log(log_path, log)
    marker = os.path.join(root, instances.ROOT_MARKER)
    with open(marker, "w", encoding="utf-8") as handle:
        json.dump({"name": name, "schema_version": SCHEMA_VERSION, "migrated_at": log["at"], "log": log_path}, handle,
                  ensure_ascii=False, indent=1)
    log["marker"] = marker
    _write_log(log_path, log)
    return True, f"完成：{root}；log：{log_path}（回退：--rollback {log_path}）"


def rollback(log_path):
    """依 log 復原：拿掉 marker、symlink 換回原檔。複製出去的新資料留著（改名 .rolled-back），不刪。回訊息清單。"""
    with open(log_path, encoding="utf-8") as handle:
        log = json.load(handle)
    out = []
    marker = log.get("marker") or os.path.join(log["root"], instances.ROOT_MARKER)
    if os.path.exists(marker):
        os.remove(marker)
        out.append(f"拿掉 {marker}")
    for step in reversed(log["steps"]):
        src, done = step["src"], step.get("done")
        if done in ("linked", "renamed"):
            if os.path.islink(src):
                os.unlink(src)
            if os.path.lexists(src + SUFFIX) and not os.path.lexists(src):
                os.rename(src + SUFFIX, src)
                out.append(f"復原 {src}")
        if done in ("linked", "renamed", "copied", "copying") or str(done).startswith("verify-failed"):
            if os.path.lexists(step["dst"]):
                os.rename(step["dst"], step["dst"] + ".rolled-back." + time.strftime("%Y%m%dT%H%M%S"))
                out.append(f"新位置的複本改名留存：{step['dst']}")
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("name", nargs="?")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--allow-running", action="store_true")
    ap.add_argument("--rollback")
    args = ap.parse_args(argv)
    if args.rollback:
        for line in rollback(args.rollback):
            print(line)
        return 0
    if not args.name:
        ap.error("要給實例名")
    spec, rows = plan(args.name)
    print(f"實例 {args.name} → {instances.instance_root(args.name)}")
    for r in rows:
        extra = f"{r['bytes']} bytes" + (f"、{r['files']} 檔" if r["files"] is not None else "") if r["state"] == "copy" else ""
        print(f"  {r['key']:<10} {r['state']:<14} {r['src']} → {r['dst']}  {extra}")
    print("  memory 只複製：下一次 orchestrator 換班（orch-instance spawn）才改用新位置；舊目錄不動。")
    if not args.apply:
        print("（dry-run：什麼都沒動。照做加 --apply；面板要先停）")
        return 0
    log = os.path.expanduser(f"~/.claude/instance-migrate-{args.name}-{time.strftime('%Y%m%dT%H%M%S')}.json")
    ok, msg = apply(args.name, log, allow_running=args.allow_running)
    print(("✅ " if ok else "❌ ") + msg)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
