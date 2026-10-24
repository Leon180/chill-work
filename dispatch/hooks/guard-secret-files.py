#!/usr/bin/env python3
"""機密檔守門（PreToolUse：Bash、Read、Edit、Write、MultiEdit、NotebookEdit、Grep）。DESIGN-stage-dag §5.2、§5.5 第 7 項。

從 content-farm 的 .env guard（Leon 決策 f4ee7d7eadf0）一般化：chill-work 提供 hook，要保護哪些檔由設定列出。
設定在 dispatch 的私有設定 guards.secret_files（release 裡是 ~/.chill-work/shared/dispatch/config.json；
CHILL_SECRET_GUARD_CONFIG 可指到別的 JSON，測試用）：

  "guards": {"secret_files": [
    {"root": "~/project/content-farm", "names": [".env"], "append_only": true}
  ]}

  root         保護範圍（含底下的 worktree）；names 是檔名（basename 完全相同才算，.env.example 不算）
  append_only  true：允許 `>> 檔` 追加非機密的 NAME=value（名稱不像密鑰、檔內還沒有）

**判斷對象是「會被當成檔案的參數」，不是整條指令的文字**（舊版只要字串裡有 .env 就擋，10/24 誤擋了在文件裡搜尋
「.env guard」字樣的 grep）。Bash 指令先切成一段段簡單指令，再看：
  - 路徑參數（相對路徑對 cwd 解析）是不是受保護的檔；grep／rg／sed／awk 的第一個位置參數是樣式或程式，不算路徑
  - 重導向的目標（< > >>）
  - 直譯器的行內程式（python -c、node -e、bash -c、eval…）：看不懂程式，只要提到受保護的檔名就擋
  - grep -r 掃到受保護範圍：會把檔內的值印出來，要加 --exclude=<檔名>
允許：--env-file <檔>（交給程式讀）、只看名稱的 grep（grep -c '^NAME=' 檔、grep -oE '^[A-Z_][A-Z0-9_]*=' 檔）。
誤擋的成本是一行訊息；漏放的成本是密鑰進 transcript，無法收回。設定讀不到就不擋任何東西（沒有規則＝沒有保護範圍）。
"""
from __future__ import annotations

import json
import os
import re
import shlex
import sys

SECRET_NAME = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|PRIVATE|COOKIE|SESSION|AUTH)", re.I)
ASSIGNED_NAME = re.compile(r"(?m)(?:^|\\n|\n|['\"\s])([A-Z][A-Z0-9_]{2,})=")
NAME_ONLY_PATTERN = re.compile(r"^\^(?:[A-Z_][A-Z0-9_]*|\[A-Z_\]\[A-Z0-9_\]\*)=$")
OPERATORS = {";", "&&", "||", "|", "&", "|&", "(", ")"}
REDIRECTS = {">", ">>", "<", "&>", ">|", "2>", "2>>", "1>", "1>>"}
PATTERN_FIRST = {"grep", "egrep", "fgrep", "rg", "ag", "sed", "awk", "gawk", "jq"}
INLINE_CODE = {"python": {"-c"}, "python3": {"-c"}, "node": {"-e", "--eval", "-p"}, "ruby": {"-e"}, "perl": {"-e", "-E"},
               "bash": {"-c"}, "sh": {"-c"}, "zsh": {"-c"}, "osascript": {"-e"}}
ENV_FILE_FLAGS = {"--env-file"}
NOT_PATH_OPTIONS = {"--exclude", "--include", "--exclude-dir", "--glob", "--iglob", "--type", "--regexp"}
HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")

MESSAGE = (
    "BLOCKED: 這個檔受機密檔守門保護（guards.secret_files）：不能讀出或覆寫。\n"
    "可以用：\n"
    "  grep -c '^NAME=' <檔>              # 查某個名稱在不在\n"
    "  grep -oE '^[A-Z_][A-Z0-9_]*=' <檔> # 只列名稱\n"
    "  printf '\\nNAME=value\\n' >> <檔>   # 追加非機密設定（只限 append_only 的檔；名稱不能重複、不能像密鑰）\n"
    "  <程式> --env-file <檔>             # 交給程式讀\n"
    "密鑰（KEY/TOKEN/SECRET…）由 Leon 自己填。"
)


class Blocked(Exception):
    pass


def _config_path():
    explicit = os.environ.get("CHILL_SECRET_GUARD_CONFIG")
    if explicit:
        return explicit
    here = os.path.dirname(os.path.realpath(__file__))
    chill = os.path.expanduser(os.environ.get("CHILL_HOME") or "~/.chill-work")
    if here.startswith(os.path.realpath(os.path.join(chill, "releases")) + os.sep):
        return os.path.join(chill, "shared", "dispatch", "config.json")
    # checkout：hooks/ 的上一層是 repo 根；dispatch/hooks/ 這份的上一層就是 dispatch/
    for candidate in (os.path.join(here, os.pardir, "dispatch", "config.json"), os.path.join(here, os.pardir, "config.json")):
        if os.path.exists(candidate):
            return candidate
    return os.path.join(here, os.pardir, "dispatch", "config.json")


def load_rules(path=None):
    """[{root, names, append_only}]（root 已展開成絕對路徑）。讀不到或格式不對＝[]。"""
    try:
        with open(path or _config_path(), encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return []
    raw = ((data.get("guards") or {}).get("secret_files") or []) if isinstance(data, dict) else []
    rules = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("root"), str):
            continue
        names = [n for n in item.get("names") or [] if isinstance(n, str) and n and "/" not in n]
        if names:
            rules.append({"root": os.path.realpath(os.path.expanduser(item["root"])), "names": names,
                          "append_only": item.get("append_only") is True})
    return rules


def _resolve(path, cwd):
    path = os.path.expanduser(path.replace("$HOME", os.path.expanduser("~")).replace("${HOME}", os.path.expanduser("~")))
    full = path if os.path.isabs(path) else os.path.join(cwd or "/", path)
    return os.path.realpath(full)


def _inside(path, root):
    return path == root or path.startswith(root + os.sep)


def protected(path, cwd, rules):
    """這個路徑是受保護的檔嗎？回那條規則或 None。"""
    if not path or path.startswith("-"):
        return None
    full = _resolve(path, cwd)
    for rule in rules:
        if _inside(full, rule["root"]) and os.path.basename(full) in rule["names"]:
            return rule
    return None


def _names_in(text, rules):
    return [n for rule in rules for n in rule["names"]
            if re.search(r"(?<![\w.-])" + re.escape(n) + r"(?![\w.-])", text)]


def _split_commands(command):
    """切成 [[token…], …]，每段一個簡單指令；重導向保留成 (">>", 目標)。切不開（引號沒關）＝Blocked。"""
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()<>")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError as exc:
        raise Blocked(f"指令解析不了（{exc}），為了安全先擋下") from exc
    commands, current, pending = [], [], None
    for token in tokens:
        if token in REDIRECTS or (token.endswith((">", ">>")) and token.rstrip(">").isdigit()):
            pending = ">>" if token.endswith(">>") else token
            continue
        if pending:
            current.append((pending, token))
            pending = None
            continue
        if token in OPERATORS:
            if current:
                commands.append(current)
            current = []
            continue
        current.append(token)
    if current:
        commands.append(current)
    return commands


def existing_names(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return {line.split("=", 1)[0].strip() for line in handle if re.match(r"^[A-Z_][A-Z0-9_]*=", line)}
    except OSError:
        return set()


def check_append(command, target, rule):
    if not rule["append_only"]:
        raise Blocked(f"{target} 不允許追加（規則沒有 append_only）")
    names = set(ASSIGNED_NAME.findall(command))
    if not names:
        raise Blocked("追加內容裡找不到 NAME=value")
    secret = sorted(n for n in names if SECRET_NAME.search(n))
    if secret:
        raise Blocked(f"看起來是密鑰，要由 Leon 自己填：{', '.join(secret)}")
    dup = sorted(names & existing_names(target))
    if dup:
        raise Blocked(f"名稱已存在（dotenv 會靜默用後面那個覆蓋）：{', '.join(dup)}")


def _mentions_root(text, root):
    home = os.path.expanduser("~")
    short = "~" + root[len(home):] if root.startswith(home + os.sep) else root
    return root in text or short in text or root.replace(home, "$HOME") in text


def _code_touches(code, cwd, rules):
    """行內程式看不懂，只看字面：提到受保護的檔名，而且人在保護範圍裡或程式寫出了那個範圍的路徑。"""
    here = _resolve(".", cwd)
    return any(_names_in(code, [rule]) and (_inside(here, rule["root"]) or _mentions_root(code, rule["root"]))
               for rule in rules)


def _program(words):
    """跳過 env 變數設定、sudo／command／exec／env 這類前綴，回 (程式名, 參數)。"""
    i = 0
    while i < len(words) and (re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", words[i]) or words[i] in ("sudo", "command", "exec", "env", "nice", "time")):
        i += 1
    if i >= len(words):
        return "", []
    return os.path.basename(words[i]), words[i + 1:]


def _name_only_grep(prog, args):
    if prog not in ("grep", "egrep"):
        return False
    flags = "".join(a.lstrip("-") for a in args if a.startswith("-") and not a.startswith("--"))
    patterns = [a for a in args if not a.startswith("-")][:1]
    return bool(patterns) and NAME_ONLY_PATTERN.match(patterns[0]) and ("c" in flags or "o" in flags)


def _holds(directory, rule, name):
    """這個目錄（遞迴）底下有沒有受保護的檔：看目錄本身、保護範圍的根、以及 .claude/worktrees/*/ 這一層（實際放的地方）。"""
    import glob
    candidates = [os.path.join(directory, name), os.path.join(rule["root"], name) if _inside(rule["root"], directory) else ""]
    candidates += glob.glob(os.path.join(directory, ".claude", "worktrees", "*", name))
    return any(c and os.path.exists(c) and _inside(os.path.realpath(c), rule["root"]) for c in candidates)


def _check_grep_recursive(prog, args, cwd, rules):
    if prog not in ("grep", "egrep", "fgrep"):
        return
    flags = set("".join(a.lstrip("-") for a in args if a.startswith("-") and not a.startswith("--")))
    if not ({"r", "R"} & flags or "--recursive" in args) or {"l", "L", "c", "q"} & flags:
        return                                       # 不遞迴，或只印檔名／數量，值不會出來
    excluded = {a.split("=", 1)[1] for a in args if a.startswith("--exclude=")}
    operands = [a for a in args if not a.startswith("-")][1:] or ["."]
    for operand in operands:
        full = _resolve(operand, cwd)
        for rule in (r for r in rules if _inside(full, r["root"]) or _inside(r["root"], full)):
            missing = [n for n in rule["names"] if n not in excluded and _holds(full, rule, n)]
            if missing:
                raise Blocked(f"grep -r 會掃到 {rule['root']} 裡的 {', '.join(missing)}：加 --exclude={missing[0]}")


def check_simple(words, command, cwd, rules):
    plain = [w for w in words if isinstance(w, str)]
    prog, args = _program(plain)
    for op, target in (w for w in words if isinstance(w, tuple)):
        rule = protected(target, cwd, rules)
        if rule and op == ">>":
            check_append(command, _resolve(target, cwd), rule)
        elif rule:
            raise Blocked(f"重導向 {op} {target} 會讀或覆寫受保護的檔")
    code_flags = INLINE_CODE.get(prog, set())
    for i, arg in enumerate(args):
        if (prog == "eval" or (i > 0 and args[i - 1] in code_flags)) and _code_touches(arg, cwd, rules):
            raise Blocked(f"{prog} 的行內程式提到受保護的檔")
    if _name_only_grep(prog, args):
        return
    _check_grep_recursive(prog, args, cwd, rules)
    positional = [a for a in args if not a.startswith("-")]
    skip = positional[:1] if prog in PATTERN_FIRST and not any(a in ("-e", "-f", "--regexp") for a in args) else []
    for i, arg in enumerate(args):
        if i > 0 and args[i - 1] in ENV_FILE_FLAGS or arg.startswith("--env-file="):
            continue
        if arg in skip:
            skip = []
            continue
        if arg.startswith("--") and "=" in arg and arg.split("=", 1)[0] in NOT_PATH_OPTIONS:
            continue
        value = arg.split("=", 1)[1] if arg.startswith("--") and "=" in arg else arg
        if protected(value, cwd, rules):
            raise Blocked(f"{prog or '指令'} 會讀或改受保護的檔 {value}")


def split_heredocs(command):
    """把 heredoc 的內文拿出來：回 (沒有內文的指令, [(吃內文的程式, 內文)])。內文是資料，不是 shell；
    只有吃它的是直譯器（bash <<X、python3 - <<X）時才當程式看。"""
    lines, kept, bodies, i = command.split("\n"), [], [], 0
    while i < len(lines):
        line = lines[i]
        kept.append(line)
        i += 1
        for match in HEREDOC.finditer(line):
            body = []
            while i < len(lines) and lines[i].strip() != match.group(2):
                body.append(lines[i])
                i += 1
            i += 1                                   # 跳過結尾的分隔行
            head = re.split(r"[;&|]", line[:match.start()])[-1].split()
            bodies.append((_program(head)[0] if head else "", "\n".join(body)))
    return "\n".join(kept), bodies


def check_bash(command, cwd, rules):
    command, bodies = split_heredocs(command)
    for prog, body in bodies:
        if prog in INLINE_CODE and _code_touches(body, cwd, rules):
            raise Blocked(f"餵給 {prog} 的 heredoc 提到受保護的檔")
    for words in _split_commands(command):
        check_simple(words, command, cwd, rules)


def check_tool(tool, params, cwd, rules):
    if tool == "Bash":
        check_bash(params.get("command", ""), cwd, rules)
    elif tool in ("Read", "Edit", "Write", "MultiEdit", "NotebookEdit"):
        target = params.get("file_path") or params.get("notebook_path") or ""
        if protected(target, cwd, rules):
            raise Blocked(f"{tool} 會整檔讀出或覆寫 {target}")
    elif tool == "Grep":
        target = params.get("path") or cwd
        if protected(target, cwd, rules):
            raise Blocked(f"Grep 會印出 {target} 的值")
        glob = (params.get("glob") or "").strip()
        full = _resolve(target, cwd)
        if any(_inside(full, r["root"]) and glob in r["names"] for r in rules):
            raise Blocked(f"Grep 的 glob {glob} 會印出受保護的檔")


def main():
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        print(f"{MESSAGE}\n原因：hook 讀不到工具輸入（為了安全先擋下）", file=sys.stderr)
        sys.exit(2)
    rules = load_rules()
    if not rules:
        sys.exit(0)
    try:
        check_tool(payload.get("tool_name", ""), payload.get("tool_input") or {}, payload.get("cwd", ""), rules)
    except Blocked as exc:
        print(f"{MESSAGE}\n原因：{exc}", file=sys.stderr)
        sys.exit(2)
    sys.exit(0)


if __name__ == "__main__":
    main()
