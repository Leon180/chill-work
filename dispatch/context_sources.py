"""單一 session 的 context 內容來源分類（`token_audit.py --session <id>`）。純讀 transcript。

為什麼：token_audit 回答「花了多少」，這支回答「context 被什麼塞滿」——2026-10-14 orchestrator
82221177 手寫分類腳本才看出 /context 輸出、貼上內容、subagent 回報各佔多少；做成常設工具。

方法：逐筆讀 transcript jsonl，把 `message.content` 逐 block 歸類，量**字元數**（不是 token；
中英比例不同，占比只能跨類別比，不能直接換算成 token）。
- tool_result 依配對的 tool_use 名稱歸類（Bash→bash_result、Agent/Task→subagent_report）。
- inbox 投遞（deliver-inbox Stop hook）依 `───── <檔名> ─────` 切段：`hwmon-*` → hwmon，其他 → inbox。
- attachment（系統附加，例如 skill 清單、deferred tools）另列 `attachment:<type>`，
  其中 `prompt_snapshot` 是 system prompt 快照紀錄，預設不計（`--with-snapshots` 才算）。
- 預設只看最後一次 compact 之後（`system` 且 subtype=`compact_boundary`；名稱是推論，
  沒有實測樣本——現有長 transcript 都沒 compact 過），`--whole` 看整份。
"""
import collections
import glob
import json
import os
import re

CATEGORY_LABELS = {
    "bash_result": "Bash 結果", "bash_command": "Bash 指令", "assistant_text": "助理回覆",
    "assistant_thinking": "助理 thinking", "context_output": "/context 輸出", "pasted": "貼上內容",
    "subagent_report": "subagent 回報", "hwmon": "hwmon", "inbox": "inbox／決策投遞",
    "task_notification": "task 通知", "write_content": "Write／Edit 內容", "user_input": "使用者輸入",
    "user_shell": "使用者 ! 指令", "hook_feedback": "其他 hook 回饋", "meta_other": "其他系統訊息",
}
SUBAGENT_TOOLS = {"Agent", "Task"}
_SECTION = re.compile(r"^─+ (\S+) ─+$", re.M)


def find_transcript(projects_dir, session):
    """頂層 transcript（不含 subagents/）。session 可給前綴；0 或多於 1 個都丟 ValueError。"""
    hits = [p for p in glob.glob(os.path.join(projects_dir, "*", f"{session}*.jsonl"))]
    if len(hits) != 1:
        raise ValueError(f"session {session!r} 找到 {len(hits)} 份 transcript：{hits[:5]}")
    return hits[0]


def read_entries(path):
    entries = []
    with open(path, encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                entry = json.loads(line)
            except ValueError:
                continue
            if isinstance(entry, dict):
                entries.append(entry)
    return entries


def after_last_compact(entries):
    marks = [i for i, e in enumerate(entries) if e.get("type") == "system" and e.get("subtype") == "compact_boundary"]
    return entries[marks[-1] + 1:] if marks else entries


def _text_of(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(b.get("text") or "" for b in content if isinstance(b, dict))
    return ""


def classify_user_text(text, is_meta):
    """回 [(category, chars)]；inbox 投遞可能同時含 hwmon 與其他訊息，所以是清單。"""
    head = text.lstrip()[:200]
    if head.startswith("## Context Usage"):
        return [("context_output", len(text))]
    if "<pasted_content" in head:
        return [("pasted", len(text))]
    if head.startswith("<task-notification>"):
        return [("task_notification", len(text))]
    if head.startswith(("<bash-input>", "<bash-stdout>")):
        return [("user_shell", len(text))]
    if head.startswith("Another Claude session"):
        return [("subagent_report" if "<agent-message" in text else "inbox", len(text))]
    if head.startswith("[Cross-session"):
        return [("inbox", len(text))]
    if head.startswith("Stop hook feedback"):
        return _split_inbox(text) if "deliver-inbox" in head else [("hook_feedback", len(text))]
    return [("meta_other" if is_meta else "user_input", len(text))]


def _split_inbox(text):
    out, cuts = [], list(_SECTION.finditer(text))
    if not cuts:
        return [("inbox", len(text))]
    out.append(("inbox", cuts[0].start()))
    for i, cut in enumerate(cuts):
        end = cuts[i + 1].start() if i + 1 < len(cuts) else len(text)
        out.append(("hwmon" if cut.group(1).startswith("hwmon-") else "inbox", end - cut.start()))
    return out


def _tool_input_chars(name, data):
    if name == "Bash":
        return "bash_command", len(str(data.get("command") or ""))
    if name == "Write":
        return "write_content", len(str(data.get("content") or ""))
    if name == "Edit":
        return "write_content", len(str(data.get("old_string") or "")) + len(str(data.get("new_string") or ""))
    return f"tool_input:{name}", len(json.dumps(data, ensure_ascii=False))


class Tally:
    def __init__(self):
        self.chars = collections.Counter()
        self.tool_names = {}
        self.bash = []          # (chars, command)

    def add(self, category, chars):
        if chars > 0:
            self.chars[category] += chars

    def assistant(self, content):
        for block in content if isinstance(content, list) else [{"type": "text", "text": content or ""}]:
            kind = block.get("type") if isinstance(block, dict) else None
            if kind == "text":
                self.add("assistant_text", len(block.get("text") or ""))
            elif kind == "thinking":
                self.add("assistant_thinking", len(block.get("thinking") or ""))
            elif kind == "tool_use":
                name, data = block.get("name") or "?", block.get("input") or {}
                self.tool_names[block.get("id")] = (name, data)
                self.add(*_tool_input_chars(name, data))

    def user(self, entry):
        content = (entry.get("message") or {}).get("content")
        if isinstance(content, str):
            content = [{"type": "text", "text": content}]
        for block in content or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_result":
                self._tool_result(block)
            elif block.get("type") == "text":
                for category, chars in classify_user_text(block.get("text") or "", bool(entry.get("isMeta"))):
                    self.add(category, chars)

    def _tool_result(self, block):
        name, data = self.tool_names.get(block.get("tool_use_id"), ("?", {}))
        chars = len(_text_of(block.get("content")))
        if name == "Bash":
            self.add("bash_result", chars)
            self.bash.append((chars, str(data.get("command") or "")))
        elif name in SUBAGENT_TOOLS:
            self.add("subagent_report", chars)
        else:
            self.add(f"tool_result:{name}", chars)

    def attachment(self, entry, with_snapshots):
        att = entry.get("attachment") or {}
        kind = att.get("type") or "?"
        if kind == "prompt_snapshot" and not with_snapshots:
            return
        prompt = str(att.get("prompt") or "")
        if kind == "queued_command" and prompt.lstrip().startswith("<task-notification>"):
            self.add("task_notification", len(prompt))
            return
        self.add(f"attachment:{kind}", len(json.dumps(att, ensure_ascii=False)))


def tally(entries, with_snapshots=False):
    result = Tally()
    for entry in entries:
        kind = entry.get("type")
        if kind == "assistant":
            result.assistant((entry.get("message") or {}).get("content"))
        elif kind == "user":
            result.user(entry)
        elif kind == "attachment":
            result.attachment(entry, with_snapshots)
    return result


def render(result, path, top, scope):
    total = sum(result.chars.values()) or 1
    lines = [f"context 內容來源（{scope}）：{path}", f"總字元 {total:,}（字元，不是 token）", "",
             f"{'字元':>10} {'占比':>6}  類別"]   # 數字放前面：CJK 標籤寬度不一，放後面才對得齊
    for category, chars in result.chars.most_common():
        label = CATEGORY_LABELS.get(category, category)
        lines.append(f"{chars:>12,} {chars * 100 / total:>5.1f}%  {label}")
    lines += ["", f"最大的 {top} 筆 Bash 結果："]
    for chars, command in sorted(result.bash, key=lambda pair: -pair[0])[:top]:
        lines.append(f"{chars:>10,}  {command.replace(chr(10), ' ')[:140]}")
    return "\n".join(lines)


def report(projects_dir, session, top=10, whole=False, with_snapshots=False):
    path = find_transcript(projects_dir, session)
    entries = read_entries(path)
    scoped = entries if whole else after_last_compact(entries)
    scope = "整份" if whole or scoped is entries else "最後一次 compact 之後"
    return render(tally(scoped, with_snapshots), path, top, scope)
