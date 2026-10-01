#!/usr/bin/env python3
"""Notification hook —— 卡住偵測的第 1 層。

matcher 用 permission_prompt / idle_prompt / agent_needs_input（三個在本機
binary 2.1.232 與官方文件都存在）。權限對話框一 render 就發，且以 dialogId
去重；idle_prompt 另有門檻延遲（messageIdleNotifThresholdMs）。

interactive session 沒有任何狀態欄位可查，這個 hook 是唯一的偵測路徑。
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common

WATCHED = {"permission_prompt", "agent_needs_input", "idle_prompt"}

payload = _common.read_payload()
kind = payload.get("notification_type")
if kind in WATCHED:
    _common.emit("notification", payload,
                 notification_type=kind,
                 data=payload.get("notification_data"),
                 blocked=(kind != "idle_prompt"))
sys.exit(0)
