#!/usr/bin/env python3
"""PermissionRequest hook —— 記錄卡在什麼工具上，供面板呈現前後文。

注意：它在權限提示「之前」跑，auto/acceptEdits 模式下可能直接放行，
所以不代表真的停住。要判斷「真的停住」以 Notification 的 permission_prompt
為準，這支只補脈絡。
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common

payload = _common.read_payload()
_common.emit("permission_request", payload,
             tool_name=payload.get("tool_name"),
             tool_use_id=payload.get("tool_use_id"),
             tool_input=str(payload.get("tool_input"))[:400])
sys.exit(0)
