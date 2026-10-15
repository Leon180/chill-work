"""零非預期差異比對（DESIGN-release-deploy §8 第 2 步 (ii)、(iv)）。唯讀：兩邊都只讀。

  release 這一側先套 scrub 對照表（--map：[[從, 到], …]，例如 ["/Users/me", "/Users/lileon"]），
  再跟對照目錄（live）逐檔比。每一段差異有一個穩定的 key：`<路徑>#<這段內容的 sha1 前 12 碼>`。
  --expected 檔每行一個 key（`#` 之後空白開頭的是註解）：Leon 審過的差異。清單外的每一段都算非預期。
  只在一邊有的檔：垃圾（.bak、.orig、__pycache__ …）略過；其他列出來（也要審）。
"""
import difflib
import fnmatch
import hashlib
import json
import os

IGNORE = (".git", "__pycache__", "*.pyc", "*.bak*", "*.orig", "*.pre-*", "*.rej", ".DS_Store", "BUILD.json",
          "MANIFEST.sha256", "worker-settings.json", "config.json", "*.local.json", "state", "backups", "graft",
          ".claude", "node_modules")


def _ignored(rel):
    return any(fnmatch.fnmatchcase(part, pat) for part in rel.split(os.sep) for pat in IGNORE)


def _files(root):
    out = set()
    for dirpath, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if not _ignored(d)]
        for name in files:
            rel = os.path.relpath(os.path.join(dirpath, name), root)
            if not _ignored(rel):
                out.add(rel)
    return out


def _read(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except (OSError, UnicodeDecodeError):
        with open(path, "rb") as handle:
            return "binary:" + hashlib.sha256(handle.read()).hexdigest()


def load_map(path):
    if not path:
        return []
    with open(path, encoding="utf-8") as handle:
        pairs = json.load(handle)
    if not all(isinstance(p, list) and len(p) == 2 and all(isinstance(x, str) for x in p) for p in pairs):
        raise ValueError(f"{path}：要是 [[從, 到], …]")
    return pairs


def load_expected(path):
    if not path:
        return set()
    with open(path, encoding="utf-8") as handle:
        return {line.split()[0] for line in handle if line.strip() and not line.lstrip().startswith("#")}


def _hunks(rel, a, b):
    lines = list(difflib.unified_diff(a.splitlines(), b.splitlines(), f"release/{rel}", f"other/{rel}", n=1, lineterm=""))
    hunks, cur = [], []
    for line in lines[2:]:
        if line.startswith("@@") and cur:
            hunks.append(cur)
            cur = []
        cur.append(line)
    if cur:
        hunks.append(cur)
    out = []
    for h in hunks:
        body = "\n".join(l for l in h if not l.startswith("@@"))
        out.append((f"{rel}#{hashlib.sha1(body.encode()).hexdigest()[:12]}", h))
    return out


def compare(release_dir, other_dir, map_path=None, expected_path=None):
    pairs, expected = load_map(map_path), load_expected(expected_path)
    rel_files, other_files = _files(release_dir), _files(other_dir)
    unexpected, n_expected = [], 0
    for rel in sorted(rel_files & other_files):
        a = _read(os.path.join(release_dir, rel))
        for old, new in pairs:
            a = a.replace(old, new)
        b = _read(os.path.join(other_dir, rel))
        if a == b:
            continue
        for key, hunk in _hunks(rel, a, b):
            if key in expected:
                n_expected += 1
                continue
            unexpected.append(key)
            unexpected.extend("    " + l for l in hunk[:20])
    keys = [l for l in unexpected if not l.startswith("    ")]
    return {"unexpected": unexpected, "unexpected_keys": keys, "expected": n_expected,
            "only_release": sorted(rel_files - other_files), "only_other": sorted(other_files - rel_files)}
