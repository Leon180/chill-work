"""LLM 判讀後端。模型的輸出在 screen.py 一律重新驗證，這裡只負責「問」與「拿回 JSON」。

後端：
- claude-cli：`claude -p` headless，沿用 Claude Code 登入（2026-10-14 起排程預設；決策 2272db91073a）。
- anthropic：Messages API，金鑰讀 ANTHROPIC_API_KEY（建構時驗存在，缺就失敗）。
- file：讀預先寫好的判讀 JSON（測試與試跑用）。格式 {"screen": {key: {...}}, "deep": {key: {...}}}
- none：不呼叫模型。呼叫即丟 LLMNotConfigured——上層據此 fail-closed（不產生候選）。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

API_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2023-06-01"
# claude -p 的隔離旗標（code.claude.com cli-reference，2026-10-14 查）：
# --tools "" 關掉內建工具；--disallowedTools mcp__* 擋 MCP 工具（--tools 不管 MCP）；--strict-mcp-config 不讀其他 MCP 設定；
# --setting-sources 不含 user → 不載入 ~/.claude/settings.json 的 hooks（文件沒明寫，推論）；在空暫存目錄跑所以 project/local 也是空的。
# 不用 --bare：它不讀 OAuth／keychain，等於又要 API key。
CLI_ISOLATION_FLAGS = ["--tools", "", "--disallowedTools", "mcp__*", "--strict-mcp-config",
                       "--setting-sources", "project,local", "--max-turns", "1", "--no-session-persistence"]
# -p 模式下環境有 ANTHROPIC_API_KEY 時一律優先用 key（會改走 API 計費），所以子行程拿掉它。
CLI_STRIPPED_ENV = ("ANTHROPIC_API_KEY",)


class LLMError(Exception):
    pass


class LLMNotConfigured(LLMError):
    pass


def extract_json(text: str) -> dict:
    """模型回覆裡取第一個 JSON 物件。取不到就丟 LLMError（不猜）。"""
    match = re.search(r"\{.*\}", text, flags=re.S)
    if not match:
        raise LLMError(f"回覆裡沒有 JSON：{text[:300]}")
    try:
        value = json.loads(match.group(0))
    except json.JSONDecodeError as error:
        raise LLMError(f"JSON 解析失敗：{error}：{match.group(0)[:300]}") from error
    if not isinstance(value, dict):
        raise LLMError("回覆的 JSON 不是物件")
    return value


class AnthropicBackend:
    name = "anthropic"

    def __init__(self, timeout: float = 120.0) -> None:
        key = os.environ.get("ANTHROPIC_API_KEY", "")
        if not key:
            raise LLMNotConfigured("ANTHROPIC_API_KEY 未設定")
        self._key = key
        self._timeout = timeout
        self.usage: list[dict] = []

    def ask(self, stage: str, model: str, system: str, user: str, max_tokens: int, item_key: str) -> dict:
        body = {
            "model": model,
            "max_tokens": max_tokens,
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": [{"role": "user", "content": user}],
        }
        response = self._post(body)
        text = "".join(block.get("text", "") for block in response.get("content", []) if block.get("type") == "text")
        self.usage.append({"stage": stage, "model": model, "item": item_key, **response.get("usage", {})})
        return extract_json(text)

    def _post(self, body: dict) -> dict:
        data = json.dumps(body).encode("utf-8")
        headers = {"x-api-key": self._key, "anthropic-version": API_VERSION, "content-type": "application/json"}
        last_error = ""
        for attempt in range(2):  # 429／5xx 重試一次，其餘直接失敗
            request = urllib.request.Request(API_URL, data=data, headers=headers, method="POST")
            try:
                with urllib.request.urlopen(request, timeout=self._timeout) as response:
                    return json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as error:
                detail = error.read().decode("utf-8", "replace")[:500]
                last_error = f"HTTP {error.code}: {detail}"
                if error.code != 429 and error.code < 500:
                    break
            except (urllib.error.URLError, TimeoutError, OSError, json.JSONDecodeError) as error:
                last_error = f"{type(error).__name__}: {error}"
            time.sleep(5 * (attempt + 1))
        raise LLMError(last_error)


def find_claude() -> str:
    """claude CLI 路徑：RADAR_CLAUDE_BIN → PATH → ~/.local/bin/claude（launchd 的 PATH 沒有 ~/.local/bin）。"""
    explicit = os.environ.get("RADAR_CLAUDE_BIN", "")
    candidates = [explicit] if explicit else [shutil.which("claude") or "", os.path.expanduser("~/.local/bin/claude")]
    for path in candidates:
        if path and os.path.isfile(path) and os.access(path, os.X_OK):
            return path
    raise LLMNotConfigured("找不到 claude CLI（設 RADAR_CLAUDE_BIN 或裝到 PATH／~/.local/bin）")


class ClaudeCLIBackend:
    """用 `claude -p` headless 呼叫（沿用使用者的 Claude Code 登入，不需要 ANTHROPIC_API_KEY）。

    純文字進、JSON 出：不給工具、只跑一輪、不載入使用者的 hooks／MCP／設定、不留 session。
    在暫存目錄裡跑，避免把 repo 的 CLAUDE.md 帶進來。"""
    name = "claude-cli"

    def __init__(self, timeout: float = 300.0, runner=None, binary: str = "") -> None:
        self._bin = binary or find_claude()
        self._timeout = timeout
        self._run = runner or subprocess.run
        self.usage: list[dict] = []

    def argv(self, model: str, system: str) -> list[str]:
        return [self._bin, "-p", "--output-format", "json", "--model", model, "--system-prompt", system,
                *CLI_ISOLATION_FLAGS]

    def ask(self, stage: str, model: str, system: str, user: str, max_tokens: int, item_key: str) -> dict:
        with tempfile.TemporaryDirectory(prefix="radar-claude-") as cwd:
            try:
                env = {k: v for k, v in os.environ.items() if k not in CLI_STRIPPED_ENV}
                proc = self._run(self.argv(model, system), input=user, capture_output=True, text=True,
                                 timeout=self._timeout, cwd=cwd, env=env, check=False)
            except (OSError, subprocess.TimeoutExpired) as error:
                raise LLMError(f"claude CLI 執行失敗：{type(error).__name__}: {error}") from error
        envelope = self._envelope(proc)
        self.usage.append({"stage": stage, "model": model, "item": item_key, "backend": self.name,
                           **(envelope.get("usage") or {}), "total_cost_usd": envelope.get("total_cost_usd")})
        return extract_json(str(envelope.get("result") or ""))

    @staticmethod
    def _envelope(proc) -> dict:
        if proc.returncode != 0:
            raise LLMError(f"claude CLI rc={proc.returncode}: {(proc.stderr or proc.stdout or '')[:500]}")
        try:
            envelope = json.loads(proc.stdout)
        except json.JSONDecodeError as error:
            raise LLMError(f"claude CLI 輸出不是 JSON：{proc.stdout[:300]}") from error
        if not isinstance(envelope, dict) or envelope.get("is_error"):
            raise LLMError(f"claude CLI 回報錯誤：{str(envelope)[:500]}")
        return envelope


class FileBackend:
    name = "file"

    def __init__(self, path: str) -> None:
        try:
            self._data = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise LLMNotConfigured(f"判讀檔讀不了：{path}：{error}") from error
        self.usage: list[dict] = []

    def ask(self, stage: str, model: str, system: str, user: str, max_tokens: int, item_key: str) -> dict:
        answer = self._data.get(stage, {}).get(item_key)
        if answer is None:
            raise LLMError(f"判讀檔沒有 {stage}/{item_key}")
        self.usage.append({"stage": stage, "model": f"file:{model}", "item": item_key})
        return answer


class NoneBackend:
    name = "none"
    usage: list = []

    def ask(self, stage: str, model: str, system: str, user: str, max_tokens: int, item_key: str) -> dict:
        raise LLMNotConfigured("--llm none：不呼叫模型")


def make_backend(kind: str, judgments: str = ""):
    if kind == "anthropic":
        return AnthropicBackend()
    if kind == "claude-cli":
        return ClaudeCLIBackend()
    if kind == "file":
        if not judgments:
            raise LLMNotConfigured("--llm file 需要 --judgments <path>")
        return FileBackend(judgments)
    if kind == "none":
        return NoneBackend()
    raise LLMNotConfigured(f"未知的 --llm：{kind}")
