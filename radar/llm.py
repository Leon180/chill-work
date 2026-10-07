"""LLM 判讀後端。模型的輸出在 screen.py 一律重新驗證，這裡只負責「問」與「拿回 JSON」。

後端：
- anthropic：Messages API，金鑰讀 ANTHROPIC_API_KEY（建構時驗存在，缺就失敗）。
- file：讀預先寫好的判讀 JSON（測試與試跑用）。格式 {"screen": {key: {...}}, "deep": {key: {...}}}
- none：不呼叫模型。呼叫即丟 LLMNotConfigured——上層據此 fail-closed（不產生候選）。
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

API_URL = "https://api.anthropic.com/v1/messages"
API_VERSION = "2023-06-01"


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
    if kind == "file":
        if not judgments:
            raise LLMNotConfigured("--llm file 需要 --judgments <path>")
        return FileBackend(judgments)
    if kind == "none":
        return NoneBackend()
    raise LLMNotConfigured(f"未知的 --llm：{kind}")
