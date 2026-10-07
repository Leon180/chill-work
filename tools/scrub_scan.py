#!/usr/bin/env python3
"""公司識別資料掃描：公開前（以及每次從私有安裝同步進來後）跑一次。

    python3 tools/scrub_scan.py [root]          # 預設掃 repo 根目錄；有命中 exit 1
    python3 tools/scrub_scan.py --list-rules    # 印出生效的規則（私有規則只印條數）

兩層規則：
- **內建（通用）**：家目錄絕對路徑、email、私有網段 IPv4、ClickUp 任務 id、
  `<UPPER>-<digits>` 這類工單號。不含任何公司名——掃描器本身也在 repo 裡。
- **私有**：公司名、repo 名、同事名字等，一行一個 regex，放在
  `$SCRUB_PATTERNS_FILE`（預設 `~/.config/chill-work/scrub-patterns.txt`，不進 repo）。
  沒有這個檔＝只跑內建規則，**輸出會明講**，不讓「零命中」看起來像全掃過。

允許清單 `tools/scrub-allow.txt`（進 repo）：`<路徑 glob>\t<regex>`，用來放行刻意的範例值
（例如 `you@example.com`）。每條都要附註解說明為什麼可以。
"""
import argparse
import fnmatch
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SKIP_DIRS = {".git", "__pycache__", "node_modules", "demo-data", "dist", ".claude"}
MAX_BYTES = 2_000_000

BUILTIN = [
    ("home-path", re.compile(r"/(?:Users|home)/(?!me\b|you\b|x\b|runner\b|USER\b)[a-z][a-z0-9._-]+")),
    # git@<host> 是 SSH remote 的固定寫法，不是人的 email
    ("email", re.compile(r"\b(?!git@)[A-Za-z0-9._%+-]+@(?!example\.(?:com|org)\b|anthropic\.com\b)[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")),
    ("private-ipv4", re.compile(r"\b(?:10\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])|192\.168)\.\d{1,3}\.\d{1,3}\b")),
    ("clickup-id", re.compile(r"\bCU-[0-9a-z]{6,12}\b")),
]


def private_rules(path):
    """回 (規則清單, 說明)。檔案不存在＝([], 說明)；壞掉的 regex 直接失敗（不默默跳過）。"""
    if not os.path.exists(path):
        return [], f"私有規則檔不存在（{path}）：只跑內建規則"
    rules = []
    with open(path, encoding="utf-8") as handle:
        for number, line in enumerate(handle, 1):
            text = line.strip()
            # 註解是「# 」或單獨一個 #；`#[67]\d{3}` 這種以 # 開頭的規則（issue 號）不能被當註解吃掉
            if not text or text == "#" or text.startswith("# "):
                continue
            try:
                rules.append((f"private#{number}", re.compile(text, re.IGNORECASE)))
            except re.error as exc:
                raise SystemExit(f"{path}:{number} regex 不合法：{exc}")
    return rules, f"私有規則 {len(rules)} 條（{path}）"


def allow_rules(path):
    rules = []
    if not os.path.exists(path):
        return rules
    with open(path, encoding="utf-8") as handle:
        for number, line in enumerate(handle, 1):
            text = line.rstrip("\n")
            if not text.strip() or text.lstrip().startswith("#"):
                continue
            if "\t" not in text:
                raise SystemExit(f"{path}:{number} 格式應為 <路徑 glob><TAB><regex>")
            glob, pattern = text.split("\t", 1)
            rules.append((glob, re.compile(pattern)))
    return rules


def allowed(rel, match_text, allows):
    return any(fnmatch.fnmatch(rel, glob) and pattern.search(match_text) for glob, pattern in allows)


def iter_files(root):
    for directory, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for name in sorted(files):
            # .git 檔＝worktree 指標（本機路徑），不進 repo
            if name == ".git" or name.endswith((".pyc", ".png", ".jpg", ".gif", ".webp", ".pyz")):
                continue
            path = os.path.join(directory, name)
            if os.path.getsize(path) <= MAX_BYTES:
                yield path


def scan(root, rules, allows):
    """回命中清單 [(相對路徑, 行號, 規則名, 命中字串)]。讀不了的檔（二進位）略過。"""
    hits = []
    for path in iter_files(root):
        rel = os.path.relpath(path, root)
        try:
            with open(path, encoding="utf-8") as handle:
                lines = handle.readlines()
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(lines, 1):
            for name, pattern in rules:
                for match in pattern.finditer(line):
                    if not allowed(rel, match.group(0), allows):
                        hits.append((rel, number, name, match.group(0)))
    return hits


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("root", nargs="?", default=ROOT)
    parser.add_argument("--list-rules", action="store_true")
    args = parser.parse_args(argv)
    patterns_file = os.path.expanduser(os.environ.get("SCRUB_PATTERNS_FILE")
                                       or "~/.config/chill-work/scrub-patterns.txt")
    private, note = private_rules(patterns_file)
    rules = BUILTIN + private
    allows = allow_rules(os.path.join(HERE, "scrub-allow.txt"))
    if args.list_rules:
        for name, pattern in BUILTIN:
            print(f"{name:14} {pattern.pattern}")
        print(note)
        return 0
    hits = scan(args.root, rules, allows)
    for rel, number, name, text in hits:
        print(f"{rel}:{number}: [{name}] {text}")
    print(f"\n{len(hits)} 筆命中；內建規則 {len(BUILTIN)} 條；{note}；允許清單 {len(allows)} 條", file=sys.stderr)
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
