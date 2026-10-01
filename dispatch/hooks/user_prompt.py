#!/usr/bin/env python3
"""UserPromptSubmit hook —— 記錄 Leon 對某個 session 的直接輸入。

欄位是 `user_message`，不是 `prompt`（很多舊教學寫錯）。

用途是偵測 intent-drift：orchestrator 不會自動感知你繞過它直接對 worker
下的指令；這支讓輸入即時進 board，下次讀就看得到。
**不把輸入升格成決策**——「先看一下這個」不是決策，只記錄事實。
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common

payload = _common.read_payload()
_common.emit("user_prompt", payload,
             user_message=(payload.get("user_message") or "")[:400])
sys.exit(0)
