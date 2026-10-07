#!/usr/bin/env python3
"""worker-settings 的私有疊加層：`worker-settings.local.json`（gitignore）。

樣板（worker-settings.template.json）是引擎層、進 repo；各專案特有的放行規則
（某個 repo 的 make target、整合測試的環境變數前綴…）屬私有設定層，不進 repo。
沒有這一層的話，cutover 只能二選一：把專案指令寫回公開樣板，或讓 worker 卡權限提示。

**只能加 allow，不能動 deny 或其他鍵**：deny 是唯一在每個權限模式都生效的防線，
疊加層若能刪 deny，一個本機檔就能把防線拆掉。格式不對 → ValueError（呼叫端不寫檔）。

    {"permissions": {"allow": ["Bash(make wire)", "..."]}}
"""
import json
import os

LOCAL_NAME = "worker-settings.local.json"


def _load_local(path):
    with open(path, encoding="utf-8") as handle:
        data = json.load(handle)
    if not isinstance(data, dict) or set(data) - {"permissions", "_comment"}:
        raise ValueError(f"{path}：只接受 permissions（與 _comment）")
    perms = data.get("permissions") or {}
    if not isinstance(perms, dict) or set(perms) - {"allow"}:
        raise ValueError(f"{path}：permissions 只接受 allow（deny 不可由疊加層改）")
    allow = perms.get("allow") or []
    if not isinstance(allow, list) or not all(isinstance(x, str) and x.strip() for x in allow):
        raise ValueError(f"{path}：permissions.allow 必須是非空字串的陣列")
    return allow


def apply(rendered_text, here, home):
    """回疊加後的 JSON 文字（新字串，不改入參）。沒有疊加檔就原樣回傳。"""
    path = os.path.join(here, LOCAL_NAME)
    if not os.path.exists(path):
        return rendered_text
    extra = [rule.replace("{home}", home) for rule in _load_local(path)]
    settings = json.loads(rendered_text)
    perms = settings.get("permissions") or {}
    current = list(perms.get("allow") or [])
    merged = current + [rule for rule in extra if rule not in current]
    return json.dumps({**settings, "permissions": {**perms, "allow": merged}}, ensure_ascii=False, indent=2) + "\n"
