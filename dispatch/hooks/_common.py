#!/usr/bin/env python3
"""Hook 共用工具。

設計原則：hook 絕不能弄壞 session。任何例外都吞掉並 exit 0；
只有 pre_push 在偵測到爭用時才輸出警告（仍然放行）。

寫入用 append-only jsonl 而非改寫 json——多個 session 的 hook 會並行寫入，
append 模式下 O_APPEND 的單行寫入不需要鎖。board.py 讀取時再摺疊。
"""
import json
import os
import sys
import time

EVENTS = os.path.expanduser("~/.claude/example-board-events.jsonl")

# hook 註冊在全域 settings.json，會在每個 session 觸發（Stop 更是每輪都發）。
# 只記錄與這份工作相關的 session，否則個人專案的雜訊會淹沒事件檔。
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config

WATCHED_ROOTS = config.WATCHED_ROOTS


def in_scope(payload):
    cwd = payload.get("cwd") or ""
    return any(cwd.startswith(root) for root in WATCHED_ROOTS)


def read_payload():
    """讀 stdin 的 hook JSON。壞掉就回空 dict，不讓 session 出錯。"""
    try:
        raw = sys.stdin.read()
        return json.loads(raw) if raw.strip() else {}
    except (ValueError, OSError):
        return {}


def emit(kind, payload, **fields):
    """把事件 append 進 jsonl。失敗也不吭聲——hook 不該打斷工作。"""
    if not in_scope(payload):
        return
    record = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "kind": kind,
        "session_id": payload.get("session_id"),
        "cwd": payload.get("cwd"),
        **fields,
    }
    try:
        with open(EVENTS, "a") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def load_events(limit=2000):
    """讀回事件，供 board 摺疊。"""
    if not os.path.exists(EVENTS):
        return []
    rows = []
    try:
        with open(EVENTS, errors="replace") as handle:
            for line in handle.readlines()[-limit:]:
                try:
                    rows.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        return []
    return rows
