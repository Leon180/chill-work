#!/usr/bin/env python3
"""ctxguard：orchestrator 的 context 水位 Stop hook（50%／60% 提醒、≥70% 每 5 點擋一次要求先寫交接）。

為什麼：原本只做在 chill-guards mod（`~/.claude/dev-mods/261c2659-…/chill-guards/hooks/watermark.ts`），
mod 只對熱載入它的那支 session 生效；261c2659 結束後沒有任何 orchestrator 有水位提醒。
這支改成一般的 command Stop hook，裝在 settings.json 就對**每個實例的現任 orchestrator** 生效。

判定規則照搬 mod（`plan`，純函式）：
- 水位＝最後一則 assistant 的 usage（input＋cache_read＋cache_creation）÷ context window，取整。
- 50、60：各提醒一次（`systemMessage`，不擋）；一次跳過兩級只提醒一次。
- ≥70：每 5 點一個段（70、75…95），每段擋一次（`decision: block`），要求寫好交接文件。
  今天的交接文件 2 小時內更新過 → 該段只提醒、不擋。
- 掉回 50 以下（compact／clear）→ 記號歸零。
- `stop_hook_active`（被擋後續跑）一律放行。

window：`CTXGUARD_WINDOW` 覆寫；否則 opus-5／fable-5 或已觀測到 >200k 時視為 1M（2026-10-14 實查
82221177 單則 input 522,781），其餘 200k。
fail-open：任何讀取失敗都放行並寫 `~/.claude/logs/ctxguard.log`（同 askguard：提醒，不是安全邊界）。

  python3 ctxguard.py               Stop hook（stdin＝hook payload）
  python3 ctxguard.py --print-hook  印出 settings.json `hooks.Stop` 要加的那一段（本檔 realpath）
"""
import datetime
import json
import os
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
SCRIPT = os.path.join(HERE, os.path.basename(__file__))
# instances.py：chill-work 是 sibling ../dispatch；live（裝在 ~/orchestrator）是 ~/.claude/skills/dispatch。
DISPATCH_DIRS = (os.path.normpath(os.path.join(HERE, os.pardir, "dispatch")),
                 os.path.expanduser("~/.claude/skills/dispatch"))
sys.path.insert(0, HERE)
import askguard  # noqa: E402  共用 current_orchestrator 與 read_transcript

HOME = os.path.expanduser("~")
STATE_PATH = os.path.expanduser(os.environ.get("CTXGUARD_STATE") or "~/.claude/logs/ctxguard-state.json")
LOG_PATH = os.path.expanduser(os.environ.get("CTXGUARD_LOG") or "~/.claude/logs/ctxguard.log")
TOAST_LEVELS = (50, 60)
BLOCK_BANDS = (70, 75, 80, 85, 90, 95)
HANDOVER_FRESH_S = 2 * 60 * 60
BIG_WINDOW, SMALL_WINDOW = 1_000_000, 200_000
EMPTY = {"toasted": [], "blocked": []}


# ── 純函式 ─────────────────────────────────────────────────
def context_tokens(entries):
    """(tokens, model)：最後一則帶 usage 的 assistant。沒有就 (None, "")。"""
    for entry in reversed(entries):
        msg = entry.get("message") if entry.get("type") == "assistant" else None
        usage = msg.get("usage") if isinstance(msg, dict) else None
        if isinstance(usage, dict):
            total = sum(int(usage.get(k) or 0) for k in
                        ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
            return total, str(msg.get("model") or "")
    return None, ""


def window_for(model, tokens, override=None):
    if override:
        return int(override)
    big = any(tag in model for tag in ("opus-5", "fable-5", "[1m]"))
    return BIG_WINDOW if big or (tokens or 0) > SMALL_WINDOW else SMALL_WINDOW


def percent(tokens, window):
    return None if tokens is None or window <= 0 else tokens * 100 // window


def _at_or_below(levels, pct):
    hits = [level for level in levels if level <= pct]
    return hits[-1] if hits else None


def plan(pct, mark, handover_fresh):
    """回 (action, level, new_mark)。action ∈ none／toast／block。"""
    if pct < TOAST_LEVELS[0]:
        return "none", None, dict(EMPTY)
    band = _at_or_below(BLOCK_BANDS, pct)
    if band is None:
        level = _at_or_below(TOAST_LEVELS, pct)
        if level in mark["toasted"]:
            return "none", None, mark
        toasted = sorted({*mark["toasted"], *(t for t in TOAST_LEVELS if t <= level)})
        return "toast", level, {**mark, "toasted": toasted}
    if band in mark["blocked"] or (handover_fresh and band in mark["toasted"]):
        return "none", None, mark
    if handover_fresh:
        return "toast", band, {**mark, "toasted": sorted({*mark["toasted"], band})}
    return "block", band, {**mark, "blocked": sorted({*mark["blocked"], band})}


def handover_path(instance, now):
    """work：`~/orchestrator-HANDOVER-YYYY-MM-DD.md`（既有慣例）；其他實例在日期前加實例名。"""
    tag = "" if instance == "work" else f"{instance}-"
    return os.path.join(HOME, f"orchestrator-HANDOVER-{tag}{now.strftime('%Y-%m-%d')}.md")


def message(action, pct, path):
    if action == "toast":
        return f"ctxguard：context {pct}%，該準備交接（交接文件 {path}）。"
    return (f"ctxguard：本 session（現任 orchestrator）context 已用 {pct}%。"
            f"請現在寫好或更新交接文件 {path}（進行中的派工、待決策 id、未完成事項、下一步），"
            "寫完後在回覆裡告訴 Leon：context 將滿，請開一支接班 orchestrator session 讀這份交接文件接手。"
            "本段（每 5 個百分點）只擋這一次。")


# ── I/O（fail-open）─────────────────────────────────────────
def log(text):
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        stamp = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
        with open(LOG_PATH, "a", encoding="utf-8") as handle:
            handle.write(f"{stamp} {text}\n")
    except OSError as exc:
        print(f"[ctxguard] log 寫不進去：{exc}", file=sys.stderr)
    print(f"[ctxguard] {text}", file=sys.stderr)


def registries():
    """[(實例名, 登記檔路徑)]。instances.py 載不到或設定壞 → 只回 work（並記 log）。"""
    fallback = [("work", os.path.join(HOME, ".claude", "dispatch-orchestrators"))]
    override = os.environ.get("CTXGUARD_REGISTRIES")
    if override:
        return [tuple(pair) for pair in json.loads(override)]
    found = next((d for d in DISPATCH_DIRS if os.path.isfile(os.path.join(d, "instances.py"))), None)
    if found and found not in sys.path:
        sys.path.append(found)
    try:
        import instances
        return [(spec["name"], spec["registry"]) for spec in instances.load(instances.config_path())]
    except (ImportError, ValueError, KeyError, OSError) as exc:
        log(f"instances 載入失敗，只看 work：{type(exc).__name__}: {exc}")
        return fallback


def instance_of(session_id):
    """session 是哪個實例的現任 orchestrator；都不是回 None。"""
    for name, path in registries():
        try:
            with open(path, encoding="utf-8") as handle:
                current = askguard.current_orchestrator(handle.read())
        except OSError:
            continue
        if current and session_id[:8] == current:
            return name
    return None


def load_marks():
    try:
        with open(STATE_PATH, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_marks(marks):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(marks, handle, ensure_ascii=False)
    os.replace(tmp, STATE_PATH)


def is_fresh(path, now_s):
    try:
        return now_s - os.stat(path).st_mtime <= HANDOVER_FRESH_S
    except FileNotFoundError:
        return False


def decide(payload, now):
    """回要印到 stdout 的字串（"" = 放行）。"""
    sid = str(payload.get("session_id") or "")
    if payload.get("stop_hook_active") or not sid:
        return ""
    instance = instance_of(sid)
    if instance is None:
        return ""
    tokens, model = context_tokens(askguard.read_transcript(payload["transcript_path"]))
    pct = percent(tokens, window_for(model, tokens, os.environ.get("CTXGUARD_WINDOW")))
    if pct is None:
        return ""
    path = handover_path(instance, now)
    marks = load_marks()
    action, level, new_mark = plan(pct, marks.get(sid[:8], dict(EMPTY)), is_fresh(path, now.timestamp()))
    if new_mark != marks.get(sid[:8]):
        save_marks({**marks, sid[:8]: new_mark})
    log(f"{action} session={sid[:8]} instance={instance} ctx={pct}% level={level}")
    if action == "block":
        return json.dumps({"decision": "block", "reason": message(action, pct, path)}, ensure_ascii=False)
    if action == "toast":
        return json.dumps({"systemMessage": message(action, pct, path)}, ensure_ascii=False)
    return ""


def run(stdin_text, now=None):
    try:
        return decide(json.loads(stdin_text or "{}"), now or datetime.datetime.now())
    except (OSError, ValueError, KeyError, TypeError) as exc:
        log(f"fail-open：{type(exc).__name__}: {exc}")
        return ""


def hook_command(script=None):
    """Stop hook 的 rc=2 會擋下每一支 session 的結束（python 找不到檔就是 rc=2）。
    所以指令一律包成：檔案不在就跳過，任何結束碼都改成 0。2026-10-14 實際踩過：指向不存在的路徑。
    路徑在 release 裡就改指 current 連結（askguard.stable_path；DESIGN-release-deploy R2）。"""
    script = script or askguard.stable_path(SCRIPT)
    return f"test -f {script} && python3 {script}; exit 0"


def hook_entry(script=None):
    return {"hooks": [{"type": "command", "command": hook_command(script), "timeout": 15}]}


def main():
    if sys.argv[1:] == ["--print-hook"]:
        print(json.dumps(hook_entry(), ensure_ascii=False, indent=2))
        return 0
    try:
        out = run(sys.stdin.read())
    except Exception as exc:  # noqa: BLE001  hook 絕不能因為 bug 擋住結束；記下來、放行
        log(f"fail-open：未預期的例外 {type(exc).__name__}: {exc}")
        return 0
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
