#!/usr/bin/env python3
"""每個 session 的 token 用量，從 transcript 增量讀取。**唯讀、不回傳路徑或內容。**

## 語意：沿用 `~/.claude/skills/dispatch/token_audit.py`

逐條對應 `token_audit.collect()`（2026-09-15 讀過的版本），`tests/test_panel_resources.py`
的 `TokenAuditParity` 在同一份 fixture 上逐欄比對兩邊結果：

| 規則 | token_audit | 這裡 |
|---|---|---|
| 依 `message.id` 去重（usage 在同一回應的每筆記錄完整複製，直接加總膨脹約 2×） | ✓ | ✓ |
| 沒有 `message` dict／`usage` dict／`id` 的記錄略過 | ✓ | ✓ |
| `model == "<synthetic>"` 略過，也不進去重集合 | ✓ | ✓ |
| `cache_creation` = `ephemeral_1h + ephemeral_5m`（不讀 `cache_creation_input_tokens`） | ✓ | ✓ |
| 壞行略過 | ✓（靜默） | ✓（**計數**，寫進 `skipped_lines`） |
| subagent（`<session>/subagents/*.jsonl`） | 各自是獨立的 sid | **不計入**，只算 session 本檔 |
| 去重範圍 | **全語料**共用一個 seen | **單檔** |
| 時間視窗 | 依記錄 timestamp 過濾 | 不過濾（session 全期） |

**兩處刻意的差異**與理由：

1. **去重範圍是單檔**。token_audit 一次掃全部檔案，面板只看一支。代價：分岔（fork）出來的
   session 會**完整複製母 session 的歷史**（memory `token_usage_measurement_traps` 第 5 條），
   那段繼承來的 message id 在 token_audit 裡算給先排序到的檔案，在這裡會再算一次。
   測試 `test_fork_copy_is_the_documented_difference` 釘住這個差異，不讓它悄悄變成別的樣子。
2. **subagent 不計入**，同 token_audit 的 per-session bucket（`sessions[sid]` 以檔名為 key）。
   要併進來就得跨檔去重（父訊息會回顯進子 transcript），那是另一個設計，不在這次範圍。

`claude agents --json` 的 `tokens` 欄位**不當主要來源**：它的去重／cache 口徑沒有文件、
本 session 無權限執行 `claude` 無法對照（🔴），而且 agents registry 只保留約 3 天
（token_audit.py 註解）。transcript 是這台機器上唯一可重算、可對照 token_audit 的來源。

## 增量讀取

每個檔案記住 (st_dev, st_ino, 讀到的 byte offset, 開頭 64 bytes, 最後一整行的雜湊)。
下次只讀 offset 之後的**完整行**（半行留到下次——正在寫入的 transcript 一定有半行，不能算壞行）。
檔案變小、inode 變了、開頭 bytes 變了、或 offset 前那一行變了（截短後重寫得更大）→ 整檔重算。
已知盲點：同 inode、只改寫**中段**而頭尾不變的檔案偵測不到——transcript 是 append-only，不處理。
"""
import datetime
import hashlib
import json
import os
import threading

HEAD_BYTES = 64
MAX_FILES = 256


def _num(value):
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else 0


class _FileState:
    __slots__ = ("dev", "ino", "offset", "head", "tail_len", "tail_hash", "seen", "input", "output",
                 "cache_read", "cache_creation", "last_ts", "lines", "objects", "bad")

    def __init__(self, dev, ino, head):
        self.dev, self.ino, self.head = dev, ino, head
        self.offset = self.tail_len = 0
        self.tail_hash = b""
        self.seen = set()
        self.input = self.output = self.cache_read = self.cache_creation = 0
        self.last_ts = ""
        self.lines = self.objects = self.bad = 0

    def apply(self, event):
        """一筆 transcript 記錄。規則見檔頭表格，順序同 token_audit.collect()。"""
        message = event.get("message")
        if not isinstance(message, dict):
            return
        usage, mid = message.get("usage"), message.get("id")
        if not isinstance(usage, dict) or not isinstance(mid, str) or not mid:
            return
        if (message.get("model") or "?") == "<synthetic>":
            return
        if mid in self.seen:
            return
        self.seen.add(mid)
        cache = usage.get("cache_creation") if isinstance(usage.get("cache_creation"), dict) else {}
        self.input += _num(usage.get("input_tokens"))
        self.output += _num(usage.get("output_tokens"))
        self.cache_read += _num(usage.get("cache_read_input_tokens"))
        self.cache_creation += (_num(cache.get("ephemeral_1h_input_tokens"))
                                + _num(cache.get("ephemeral_5m_input_tokens")))
        stamp = event.get("timestamp")
        if isinstance(stamp, str) and stamp > self.last_ts:
            self.last_ts = stamp


def _local_iso(stamp):
    if not stamp:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return parsed.astimezone().isoformat(timespec="seconds")


def unavailable(reason):
    return {"available": False, "reason": reason}


def _result(state):
    if state.lines and not state.objects:
        return unavailable("transcript format not recognised")
    total = state.input + state.output + state.cache_read + state.cache_creation
    return {"available": True, "input": state.input, "output": state.output,
            "cache_read": state.cache_read, "cache_creation": state.cache_creation,
            "total": total, "last_turn_at": _local_iso(state.last_ts),
            "skipped_lines": state.bad, "source": "transcript"}


class Tracker:
    """路徑 → 增量狀態。執行緒安全；同一時間只有一個讀者在推進某個檔案。"""

    def __init__(self, max_files=MAX_FILES):
        self._states = {}
        self._lock = threading.Lock()
        self._max = max_files
        self.bytes_read = 0          # 測試用：驗證增量讀取真的只讀新增部分

    def usage(self, path):
        if not path:
            return unavailable("transcript not found")
        with self._lock:
            try:
                return self._advance(path)
            except OSError as exc:
                self._states.pop(path, None)
                return unavailable(f"transcript not readable ({exc.strerror or type(exc).__name__})")

    @staticmethod
    def _unchanged(fh, st, head, state):
        """同一個檔、只被 append 過？inode、大小、開頭 bytes、**上次最後一整行**都要對得上。
        只看開頭不夠：transcript 每行開頭都是 `{"type": "assistant", "timestamp": …`，
        截短後重寫成更大的檔（同 inode）開頭 64 bytes 會一模一樣——測試實際撞到過。"""
        if (state.dev, state.ino) != (st.st_dev, st.st_ino) or st.st_size < state.offset:
            return False
        if head[:len(state.head)] != state.head:
            return False
        if state.tail_len:
            fh.seek(state.offset - state.tail_len)
            if hashlib.blake2b(fh.read(state.tail_len)).digest() != state.tail_hash:
                return False
        return True

    def _advance(self, path):
        with open(path, "rb") as fh:
            st = os.fstat(fh.fileno())
            head = fh.read(HEAD_BYTES)
            state = self._states.get(path)
            if state is not None and not self._unchanged(fh, st, head, state):
                state = None
            state = state or _FileState(st.st_dev, st.st_ino, head)
            fh.seek(state.offset)
            data = fh.read()
        self.bytes_read += len(data)
        state.head = head if len(head) > len(state.head) else state.head
        cut = data.rfind(b"\n")
        if cut >= 0:
            chunk = data[:cut + 1]
            self._consume(state, chunk)
            state.offset += cut + 1
            last = chunk[chunk.rfind(b"\n", 0, len(chunk) - 1) + 1:]
            state.tail_len, state.tail_hash = len(last), hashlib.blake2b(last).digest()
        if path not in self._states and len(self._states) >= self._max:
            self._states.clear()
        self._states[path] = state
        return _result(state)

    @staticmethod
    def _consume(state, chunk):
        for raw in chunk.split(b"\n"):
            if not raw.strip():
                continue
            state.lines += 1
            try:
                event = json.loads(raw.decode("utf-8", errors="replace"))
            except ValueError:
                state.bad += 1
                continue
            if not isinstance(event, dict):
                state.bad += 1
                continue
            state.objects += 1
            state.apply(event)
