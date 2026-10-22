#!/usr/bin/env python3
"""askguard：orchestrator 在對話裡向 Leon 提問、卻沒附決策 id 時，Stop hook 擋下要它先 add。

為什麼（memory `decisions-in-orchestrator-window`）：需要 Leon 決定的事一律進面板決策收件匣，
**拿到 `panel_decisions.py add` 回傳的 id 才能在回覆裡引用**。09-24 一整天在聊天裡問，
Leon 在面板看不到；還出過編造 id 的事。這支把那條規則從「記得」變成「回合結束時檢查」。

判定（`evaluate`，純函式）：
1. 只對 `~/.claude/dispatch-orchestrators` 最後一支（非註解）orchestrator 生效；其餘 session 放行。
2. 取本回合（最後一則真正的使用者訊息之後）**最後一則 assistant 文字**，先剝掉程式碼區塊、
   行內 code、引用行（`>`）與引號內文字（「」『』“”"…"，通常是轉述使用者原話），
   再比對 `RULES` 的提問句型。沒命中 → 放行。
3. 命中時，在本回合所有 assistant 文字裡找 12 碼 hex；任一個在 `panel_decisions.py list`
   裡存在 → 放行。否則回 block 訊息（id 不存在的也列出來——那多半是編的或打錯）。

fail-open：讀不到 stdin／transcript／登記檔、面板 list 失敗或逾時 → 放行並寫 log。
這支是提醒，不是安全邊界；卡死 orchestrator 的代價比漏擋一次高。
`stop_hook_active=true`（上一輪已被 Stop hook 擋過、這是續跑）也放行，避免無限迴圈。

規則表可用 `ASKGUARD_RULES`（JSON 檔：`[{"label":…, "pattern":…}]`）整份換掉。
其他環境變數：`ASKGUARD_ORCH_FILE`、`ASKGUARD_LOG`、`ASKGUARD_PANEL_CMD`（JSON 陣列）、
`ASKGUARD_PANEL_DIR`（預設＝本檔 realpath 的 sibling `../panel`；用 realpath 是因為
cutover 方案 A 讓 `~/orchestrator` 成為指向 chill-work 的 symlink，abspath 會解成 `~/panel`）。

`python3 askguard.py --print-hook` 印出要放進 settings.json `hooks.Stop` 的那一段（指令用本檔
realpath，不寫死 home）；`install.sh` 用它渲染 `orchestrator/askguard.hook.json`。
"""
import datetime
import json
import os
import re
import subprocess
import sys

DEFAULT_ORCH_FILE = os.path.expanduser("~/.claude/dispatch-orchestrators")
ORCH_FILE = os.path.expanduser(os.environ.get("ASKGUARD_ORCH_FILE") or DEFAULT_ORCH_FILE)
LOG_PATH = os.path.expanduser(os.environ.get("ASKGUARD_LOG") or "~/.claude/logs/askguard.log")
SCRIPT = os.path.realpath(__file__)
PANEL_DIR = os.path.expanduser(os.environ.get("ASKGUARD_PANEL_DIR") or os.path.normpath(
    os.path.join(os.path.dirname(SCRIPT), os.pardir, "panel")))
PANEL_DECISIONS = os.path.join(PANEL_DIR, "panel_decisions.py")
DEFAULT_PANEL_CMD = ["python3", PANEL_DECISIONS, "list"]
PANEL_TIMEOUT_S = 5
HOOK_TIMEOUT_S = 15
TAIL_BYTES = 4 * 1024 * 1024

# 提問句型（label, regex）。中英都列；要調整就改這裡或用 ASKGUARD_RULES 覆寫。
RULES = [
    ("要嗎", r"要嗎\s*[？?]"),
    ("要我…嗎", r"要我[^。！!\n]{0,40}?嗎"),
    ("要不要", r"要不要"),
    ("你決定", r"(你|您|Leon)\s*(來)?決定"),
    ("等你", r"等(你|您|Leon)(的)?(回覆|決定|確認|裁示|答覆|回)?"),
    ("哪一個", r"哪一(個|種|條|支|項|案)"),
    ("選哪", r"選哪"),
    ("可以嗎／好嗎", r"(可以|好|行|OK|ok)嗎\s*[？?]"),
    ("是否要", r"是否(要|需要|同意|可以)[^。\n]{0,40}[？?]"),
    ("請確認／請決定", r"請(你|您)?(確認|決定|選擇|裁示|回覆|指示)"),
    ("你覺得", r"(你|您)(覺得|認為|傾向|偏好)[^。\n]{0,40}[？?]"),
    ("en: should I", r"(?i)\bshould\s+I\b"),
    ("en: want me to", r"(?i)\b(do\s+you\s+)?want\s+me\s+to\b"),
    ("en: would you like", r"(?i)\bwould\s+you\s+(like|prefer)\b"),
    ("en: which one", r"(?i)\bwhich\s+(one|option|approach|of\s+(these|the))\b"),
    ("en: your call", r"(?i)\b(your\s+call|up\s+to\s+you|let\s+me\s+know)\b"),
    ("en: waiting for you", r"(?i)\bwaiting\s+(for|on)\s+(you|your)\b"),
    ("en: shall I", r"(?i)\bshall\s+I\b"),
]

DECISION_ID_RE = re.compile(r"(?<![0-9a-fA-F])[0-9a-f]{12}(?![0-9a-fA-F])")
_FENCE_RE = re.compile(r"```.*?(```|\Z)", re.S)
_INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
_QUOTE_RE = re.compile(r"「[^」]*」|『[^』]*』|“[^”]*”|\"[^\"\n]*\"")
_BLOCKQUOTE_RE = re.compile(r"^\s*[>|].*$", re.M)   # 引用行與表格列（表頭「要不要先問你」不是提問）


# ── 純函式 ─────────────────────────────────────────────────
def compile_rules(rules):
    return [(label, re.compile(pattern)) for label, pattern in rules]


def strip_non_prose(text):
    """剝掉不算「我在問 Leon」的部分：程式碼區塊、行內 code、引用行、表格列、引號內文字。"""
    text = _FENCE_RE.sub(" ", text)
    text = _INLINE_CODE_RE.sub(" ", text)
    text = _BLOCKQUOTE_RE.sub(" ", text)
    return _QUOTE_RE.sub(" ", text)


def find_questions(text, compiled):
    """回命中的 label 清單（依規則表順序，不重複）。"""
    prose = strip_non_prose(text)
    return [label for label, rx in compiled if rx.search(prose)]


def find_ids(texts):
    """在多段文字裡找 12 碼小寫 hex（決策 id 的格式）。保留出現順序、去重。"""
    seen = []
    for text in texts:
        for did in DECISION_ID_RE.findall(text):
            if did not in seen:
                seen.append(did)
    return seen


def current_orchestrator(registry_text):
    """登記檔最後一支非註解行的第一個 token 前 8 碼；沒有就回 ""。"""
    current = ""
    for raw in registry_text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        current = line.split()[0][:8]
    return current


def _is_real_user(entry):
    """真正的使用者訊息（回合邊界）：type=user、非 isMeta、內容不是 tool_result。"""
    if entry.get("type") != "user" or entry.get("isMeta"):
        return False
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return True
    if isinstance(content, list):
        return any(isinstance(b, dict) and b.get("type") == "text" for b in content)
    return False


def _assistant_texts(entry):
    if entry.get("type") != "assistant":
        return []
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return [content]
    if not isinstance(content, list):
        return []
    return [b.get("text") or "" for b in content if isinstance(b, dict) and b.get("type") == "text"]


def turn_texts(entries):
    """本回合（最後一則真正使用者訊息之後）的 assistant 文字，依出現順序。"""
    start = 0
    for idx, entry in enumerate(entries):
        if _is_real_user(entry):
            start = idx + 1
    texts = []
    for entry in entries[start:]:
        texts.extend(t for t in _assistant_texts(entry) if t.strip())
    return texts


def block_reason(labels, missing_ids):
    hint = (f"文中的 id {', '.join(missing_ids)} 不在決策收件匣裡（編的或打錯？）。" if missing_ids else "")
    return ("askguard：這則回覆向 Leon 提問（命中：" + "、".join(labels) + "），但本回合沒有附上"
            "決策收件匣裡存在的決策 id。" + hint +
            f"請先 `python3 {PANEL_DECISIONS} add …`，拿到回傳的 12 碼 id 後，"
            "在回覆裡附上 id 再結束（規則見 memory decisions-in-orchestrator-window）。"
            "若這則其實不是在問 Leon，改寫成陳述句即可。")


def evaluate(session_id, entries, registry_text, list_ids, compiled):
    """回 (decision, 說明)。decision ∈ {"allow", "block"}。

    list_ids() → set[str]，失敗丟例外（呼叫端轉成 fail-open）。
    """
    orch = current_orchestrator(registry_text)
    if not orch or session_id[:8] != orch:
        return "allow", f"非現任 orchestrator（session={session_id[:8]} orch={orch or '無'}）"
    texts = turn_texts(entries)
    if not texts:
        return "allow", "本回合沒有 assistant 文字"
    labels = find_questions(texts[-1], compiled)
    if not labels:
        return "allow", "最後一則不是提問"
    ids = find_ids(texts)
    if not ids:
        return "block", block_reason(labels, [])
    known = list_ids()
    if any(did in known for did in ids):
        return "allow", "已附存在的決策 id"
    return "block", block_reason(labels, ids)


# ── I/O（fail-open）─────────────────────────────────────────
def log(message):
    try:
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        stamp = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
        with open(LOG_PATH, "a", encoding="utf-8") as fh:
            fh.write(f"{stamp} {message}\n")
    except OSError:
        pass   # log 寫不進去不該影響 hook 結果；stderr 仍看得到
    print(f"[askguard] {message}", file=sys.stderr)


def read_transcript(path):
    """讀 transcript 尾端（最多 TAIL_BYTES），回 entry list。壞行略過。"""
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        fh.seek(max(0, size - TAIL_BYTES))
        raw = fh.read()
    lines = raw.decode("utf-8", errors="replace").splitlines()
    if size > TAIL_BYTES and lines:
        lines = lines[1:]   # 第一行可能被切半
    entries = []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            entries.append(entry)
    return entries


def panel_cmd():
    raw = os.environ.get("ASKGUARD_PANEL_CMD")
    if not raw:
        return DEFAULT_PANEL_CMD
    cmd = json.loads(raw)
    if not isinstance(cmd, list) or not all(isinstance(c, str) for c in cmd):
        raise ValueError("ASKGUARD_PANEL_CMD 必須是字串的 JSON 陣列")
    return cmd


def list_panel_ids(decisions_path=None):
    """面板決策 id。decisions_path＝這支 orchestrator 所屬實例的決策檔（隔離稽核 #5）；None＝panel_decisions 自己的預設。"""
    env = {**os.environ, "PANEL_DECISIONS_PATH": decisions_path} if decisions_path else None
    proc = subprocess.run(panel_cmd(), capture_output=True, text=True, timeout=PANEL_TIMEOUT_S, check=False, env=env)
    if proc.returncode != 0:
        raise RuntimeError(f"panel list rc={proc.returncode}: {proc.stderr.strip()[:200]}")
    data = json.loads(proc.stdout)
    if not isinstance(data, list):
        raise RuntimeError("panel list 輸出不是 JSON 陣列")
    return {str(d.get("id")) for d in data if isinstance(d, dict)}


def _instances():
    here = os.path.dirname(os.path.realpath(__file__))
    for cand in (os.environ.get("ORCH_INSTANCES_LIB"), os.path.join(here, os.pardir, "dispatch"),
                 os.path.expanduser("~/.claude/skills/dispatch")):
        if cand and os.path.exists(os.path.join(cand, "instances.py")):
            if cand not in sys.path:
                sys.path.append(cand)
            import instances
            return instances
    return None


def registry_for(session_id):
    """回 (登記檔內容, 決策檔路徑或 None)。

    隔離稽核 #5（2026-10-15）：以前只讀 work 的登記檔，personal 的 orchestrator 不受保護。
    現在：session 是哪個實例的**現任** orchestrator（登記檔最後一行），就用那個實例的登記檔與決策檔。
    ASKGUARD_ORCH_FILE 明示時照舊只看那一份（測試、單一實例）。讀不到實例設定 → 退回 ORCH_FILE。"""
    if not os.environ.get("ASKGUARD_ORCH_FILE") and ORCH_FILE == DEFAULT_ORCH_FILE:
        try:
            inst = _instances()
            if inst is not None and os.path.exists(inst.config_path()):
                for spec in inst.load():
                    with open(spec["registry"], encoding="utf-8") as fh:
                        text = fh.read()
                    if session_id and session_id[:8] == current_orchestrator(text):
                        return text, spec["decisions_path"]
        except (OSError, ValueError, KeyError, ImportError) as exc:
            log(f"實例設定讀不到，退回 {ORCH_FILE}：{type(exc).__name__}: {exc}")
    with open(ORCH_FILE, encoding="utf-8") as fh:
        return fh.read(), None


def load_rules():
    path = os.environ.get("ASKGUARD_RULES")
    if not path:
        return compile_rules(RULES)
    with open(os.path.expanduser(path), encoding="utf-8") as fh:
        data = json.load(fh)
    return compile_rules([(r["label"], r["pattern"]) for r in data])


def run(stdin_text):
    """回要印到 stdout 的字串（"" = 放行）。任何讀取失敗都放行並記 log。"""
    try:
        payload = json.loads(stdin_text or "{}")
        session_id = str(payload.get("session_id") or "")
        if payload.get("stop_hook_active"):
            log(f"allow session={session_id[:8]}：stop_hook_active（續跑中，不再擋）")
            return ""
        registry, decisions_path = registry_for(session_id)
        if not session_id or session_id[:8] != current_orchestrator(registry):
            return ""   # worker／其他 session：不讀 transcript、不記 log
        entries = read_transcript(payload["transcript_path"])
        compiled = load_rules()
    except (OSError, ValueError, KeyError, TypeError, re.error) as exc:
        log(f"fail-open：讀取失敗 {type(exc).__name__}: {exc}")
        return ""
    try:
        lister = (lambda: list_panel_ids(decisions_path)) if decisions_path else list_panel_ids
        decision, why = evaluate(session_id, entries, registry, lister, compiled)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        log(f"fail-open session={session_id[:8]}：面板 list 失敗 {type(exc).__name__}: {exc}")
        return ""
    log(f"{decision} session={session_id[:8]}：{why[:200]}")
    if decision == "block":
        return json.dumps({"decision": "block", "reason": why}, ensure_ascii=False)
    return ""


def stable_path(path):
    """寫進 settings.json 的路徑不能釘在某一版 release（DESIGN-release-deploy R2）：
    `~/.chill-work/releases/<ver>/x` → `~/.chill-work/current/x`，切換版本後 hook 自動跟著走。其他路徑原樣。"""
    chill = os.path.expanduser(os.environ.get("CHILL_HOME") or "~/.chill-work")
    releases = os.path.realpath(os.path.join(chill, "releases"))
    real = os.path.realpath(path)
    if not real.startswith(releases + os.sep):
        return path
    rest = os.path.relpath(real, releases).split(os.sep, 1)
    return os.path.join(chill, "current", rest[1]) if len(rest) == 2 else path


def hook_entry(script=None):
    """settings.json `hooks.Stop` 陣列裡的一個元素（指向這支檔案；在 release 裡就指 current 連結，見 stable_path）。

    包成「檔案不在就跳過、結束碼一律 0」：python 找不到檔是 rc=2，而 Stop hook rc=2 會擋下每一支 session
    （2026-10-14 ctxguard 的 live patch 指向不存在的路徑，實際發生過）。"""
    script = script or stable_path(SCRIPT)
    command = f"test -f {script} && python3 {script}; exit 0"
    return {"hooks": [{"type": "command", "command": command, "timeout": HOOK_TIMEOUT_S}]}


def main():
    if sys.argv[1:] == ["--print-hook"]:
        print(json.dumps(hook_entry(), ensure_ascii=False, indent=2))
        return 0
    out = run(sys.stdin.read())
    if out:
        print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
