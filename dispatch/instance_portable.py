#!/usr/bin/env python3
"""實例匯出／匯入（DESIGN-instance-root §4、§5；Leon：「每個 chill-work 換個電腦還是可以繼續用」）。

  python3 instance_portable.py export <name> <out.tar.gz>        # 只收 instance.json、config/、data/
  python3 instance_portable.py import <in.tar.gz> [--name NEW]   # 驗 manifest → 解開 → 改寫路徑 → 印手動清單
  python3 instance_portable.py verify <in.tar.gz>                # 只驗 manifest

匯出：
- state/（jobs、佇列、log、鎖、面板狀態）不帶：那是這台機器的。manifest 列出「沒帶走的」。
- 事件匯流用 SQLite 線上 backup 做快照，不直接收 live 檔。
- 掃描明文秘密（token、私鑰等樣式），找到就**拒絕匯出**並列出位置。秘密只能存參照（op://、Keychain 名稱）。
- manifest：schema_version、實例名、來源 HOME、release（current 連結指的版本）、每個檔的 sha256、沒帶走的清單、手動清單。
- 在來源的 state/ 寫 exported.json：同一時間只有一台在跑（決策 790601746197 第 6 點）。這台繼續用之前要先確認新機器沒在跑。

匯入：
- 驗 manifest（每個檔的 sha256），目的地的實例根目錄已存在就拒絕（不覆蓋）。
- 文字檔（.json／.jsonl／.md／registry）裡的來源 HOME 改寫成這台的 HOME，列出改了哪些檔。
- 寫 instance.json 的 active_host＝這台；印手動清單（Claude 登入、gh auth、ssh、kubectl、op、MCP OAuth、信任目錄、launchd、
  面板 token），這些**不能**也**不會**被匯出。
- WIP（worktree 未 commit 的改動）收斂還沒做：manifest 標成手動項目。
"""
import argparse
import datetime
import hashlib
import io
import json
import os
import re
import socket
import sqlite3
import sys
import tarfile
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import instances  # noqa: E402

SCHEMA_VERSION = 1
INCLUDE = ("instance.json", "config", "data")
TEXT_EXT = (".json", ".jsonl", ".md", ".txt", ".toml")
SECRET_PATTERNS = (
    ("GitHub token", re.compile(r"\b(?:ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{20,}")),
    ("Slack token", re.compile(r"\bxox[abpr]-[A-Za-z0-9-]{10,}")),
    ("API key", re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{20,}")),
    ("AWS key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("ClickUp token", re.compile(r"\bpk_\d+_[A-Z0-9]{20,}")),
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
)
CHECKLIST = ("Claude 登入（/status 的 Login；Keychain，不能匯出）", "gh auth（工作與個人兩個帳號）", "git 的 ssh key 與 known_hosts",
             "kubectl context", "1Password CLI（op）登入", "MCP／connector 的 OAuth", "信任工作目錄（Claude Code 首次開啟會問）",
             "launchd：用 orch_instance.py plist 重產再載入（plist 不匯出）", "面板 token：面板啟動時重產",
             "WIP：worktree 裡未 commit 的改動要先 commit／push 到 wip/<實例>/<任務>（工具還沒自動做）")
NOT_INCLUDED = ("state/（jobs、佇列、意向書、log、鎖、面板狀態——這台機器的）", "~/.claude/jobs 與 transcript（Claude Code 管的）",
                "worktree（從專案 repo 重新 clone／checkout）", "plist、port 綁定、pid", "cache 與可重建的東西")


class PortableError(Exception):
    pass


SPEC_REL = "config/instance-spec.json"
# 這些由實例根目錄推出來（instances.root_defaults），不帶到別台機器
MACHINE_KEYS = ("registry", "decisions_path", "mail_dir", "bus_path", "user_dir", "root_cwd", "worlds_dir", "root",
                "memory_dir", "state_dir", "config_dir")


def _raw_entries():
    try:
        with open(instances.config_path(), encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {"instances": []}
    if not isinstance(data, dict) or not isinstance(data.get("instances"), list):
        raise PortableError(f"{instances.config_path()} 需要 {{\"instances\": [...]}}")
    return data


def portable_spec(name):
    """orch-instances.json 裡這個實例的那一筆，拿掉機器路徑（port、配額、label 留著）。"""
    entry = next((e for e in _raw_entries()["instances"] if isinstance(e, dict) and e.get("name") == name), {"name": name})
    return {k: v for k, v in entry.items() if k not in MACHINE_KEYS}


def register(spec):
    """把匯入的實例加進這台的 orch-instances.json。同名已登記 → 拒絕（不覆蓋）。回設定檔路徑。"""
    data = _raw_entries()
    if any(isinstance(e, dict) and e.get("name") == spec["name"] for e in data["instances"]):
        raise PortableError(f"{instances.config_path()} 已經有 {spec['name']}：不覆蓋")
    instances._validate_one(spec)                    # 先驗：壞的不寫進去
    data = {**data, "instances": data["instances"] + [spec]}
    path = instances.config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return path


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _iter_files(root):
    for top in INCLUDE:
        path = os.path.join(root, top)
        if os.path.isfile(path):
            yield top, path
        for dirpath, dirs, files in os.walk(path):
            dirs.sort()
            for name in sorted(files):
                full = os.path.join(dirpath, name)
                if not os.path.islink(full) and not name.endswith(("-wal", "-shm")):
                    yield os.path.relpath(full, root), full


def _read(rel, full):
    if rel.endswith(".sqlite3"):                      # 線上 backup 成快照，不收 live 檔
        with tempfile.TemporaryDirectory() as tmp:
            snap = os.path.join(tmp, "snap.sqlite3")
            src, dst = sqlite3.connect(f"file:{full}?mode=ro", uri=True), sqlite3.connect(snap)
            try:
                src.backup(dst)
            finally:
                src.close()
                dst.close()
            with open(snap, "rb") as handle:
                return handle.read()
    with open(full, "rb") as handle:
        return handle.read()


def scan_secrets(rel, data):
    """每個檔都掃（SQLite 快照也掃：匯流裡有 ClickUp 留言摘要）。"""
    text = data.decode("utf-8", "replace")
    return [f"{rel}：{label}" for label, pat in SECRET_PATTERNS if pat.search(text)]


def export(name, out_path, specs=None):
    """回 manifest。實例根目錄沒建（還沒 migrate）→ PortableError。"""
    if not instances.has_root(name):
        raise PortableError(f"{name} 還沒有實例根目錄：先跑 instance_migrate.py {name} --apply")
    root = instances.instance_root(name)
    payload, files, leaks = {}, {}, []
    spec_bytes = json.dumps(portable_spec(name), ensure_ascii=False, indent=1).encode()
    payload[SPEC_REL], files[SPEC_REL] = spec_bytes, _sha(spec_bytes)
    for rel, full in _iter_files(root):
        if rel == SPEC_REL:
            continue
        data = _read(rel, full)
        leaks += scan_secrets(rel, data)
        payload[rel] = data
        files[rel] = _sha(data)
    if leaks:
        raise PortableError("找到明文秘密，拒絕匯出（改成只存參照再匯出）：" + "；".join(leaks[:10]))
    release = ""
    current = os.path.join(instances.chill_home(), "current")
    if os.path.islink(current):
        release = os.path.basename(os.readlink(current))
    manifest = {"schema_version": SCHEMA_VERSION, "name": name, "home": os.path.expanduser("~"),
                "host": socket.gethostname(), "exported_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                "release": release, "files": files, "not_included": list(NOT_INCLUDED), "checklist": list(CHECKLIST)}
    with tarfile.open(out_path, "w:gz") as tar:
        for rel, data in [("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=1).encode())] + sorted(payload.items()):
            info = tarfile.TarInfo(rel)
            info.size = len(data)
            info.mode = 0o600
            tar.addfile(info, io.BytesIO(data))
    state = os.path.join(root, "state")
    os.makedirs(state, exist_ok=True)
    with open(os.path.join(state, "exported.json"), "w", encoding="utf-8") as handle:
        json.dump({"to": out_path, "at": manifest["exported_at"],
                   "note": "同一時間只有一台在跑：新機器接手後，這台不要再派工"}, handle, ensure_ascii=False, indent=1)
    return manifest


def _load(in_path):
    with tarfile.open(in_path, "r:gz") as tar:
        members = {m.name: m for m in tar.getmembers() if m.isfile()}
        if "manifest.json" not in members:
            raise PortableError("沒有 manifest.json")
        manifest = json.loads(tar.extractfile(members["manifest.json"]).read())
        payload = {}
        for rel in manifest.get("files", {}):
            if rel.startswith("/") or ".." in rel.split("/") or rel.split("/")[0] not in INCLUDE:
                raise PortableError(f"manifest 裡有不合法的路徑：{rel}")
            if rel not in members:
                raise PortableError(f"manifest 列了但 tar 裡沒有：{rel}")
            payload[rel] = tar.extractfile(members[rel]).read()
    return manifest, payload


def verify(in_path):
    manifest, payload = _load(in_path)
    if manifest.get("schema_version") != SCHEMA_VERSION:
        raise PortableError(f"schema_version 不支援：{manifest.get('schema_version')}")
    bad = [rel for rel, digest in manifest["files"].items() if _sha(payload[rel]) != digest]
    if bad:
        raise PortableError(f"sha256 對不上：{bad[:10]}")
    return manifest, payload


def import_(in_path, name=None):
    """回 (instance root, 改寫過的檔, 手動清單)。"""
    manifest, payload = verify(in_path)
    name = name or manifest["name"]
    if not instances._NAME.match(name):
        raise PortableError(f"實例名不合法：{name!r}")
    root = instances.instance_root(name)
    if os.path.exists(root):
        raise PortableError(f"{root} 已存在：不覆蓋（換 --name 或先移走）")
    if any(isinstance(e, dict) and e.get("name") == name for e in _raw_entries()["instances"]):
        raise PortableError(f"{instances.config_path()} 已經有 {name}：不覆蓋（換 --name）")
    old_home, new_home = manifest["home"].rstrip("/"), os.path.expanduser("~").rstrip("/")
    rewritten = []
    for rel, data in payload.items():
        if old_home != new_home and (rel.endswith(TEXT_EXT) or rel.endswith("registry")):
            text = data.decode("utf-8")
            if old_home in text:
                data = text.replace(old_home, new_home).encode("utf-8")
                rewritten.append(rel)
        dest = os.path.join(root, rel)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as handle:
            handle.write(data)
    marker = os.path.join(root, instances.ROOT_MARKER)
    meta = {}
    if os.path.exists(marker):
        with open(marker, encoding="utf-8") as handle:
            meta = json.load(handle)
    meta.update(name=name, active_host=socket.gethostname(), imported_from=manifest["host"],
                imported_at=datetime.datetime.now().astimezone().isoformat(timespec="seconds"), release=manifest["release"])
    with open(marker, "w", encoding="utf-8") as handle:
        json.dump(meta, handle, ensure_ascii=False, indent=1)
    os.makedirs(os.path.join(root, "state"), exist_ok=True)
    spec = json.loads(payload.get(SPEC_REL, b"{}") or b"{}") or {}
    spec["name"] = name
    register(spec)                                   # port、配額、label 跟著實例走；路徑由實例根目錄推出
    return root, rewritten, manifest["checklist"]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("export")
    e.add_argument("name")
    e.add_argument("out")
    i = sub.add_parser("import")
    i.add_argument("tar")
    i.add_argument("--name")
    v = sub.add_parser("verify")
    v.add_argument("tar")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "export":
            m = export(a.name, a.out)
            print(f"匯出 {len(m['files'])} 檔 → {a.out}（release {m['release'] or '—'}）")
            print("沒帶走：" + "；".join(m["not_included"]))
        elif a.cmd == "verify":
            m, _ = verify(a.tar)
            print(f"manifest OK：{m['name']}、{len(m['files'])} 檔、來自 {m['host']}（{m['exported_at']}）")
        else:
            root, rewritten, checklist = import_(a.tar, a.name)
            print(f"匯入到 {root}；改寫路徑的檔 {len(rewritten)} 個：{rewritten[:20]}")
            print("手動清單（不能、也不會被匯出）：")
            for item in checklist:
                print(f"  [ ] {item}")
            print("接著：裝 release、用 orch_instance.py plist 重產 plist、跑 release/selftest.py")
    except (PortableError, OSError, ValueError, tarfile.TarError, sqlite3.Error) as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
