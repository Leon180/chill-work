#!/usr/bin/env python3
"""ClickUp 取數走 REST，不走 MCP。

2026-08-31 實測：同一個問題（哪些單在等我），REST 回 54 張已過濾的結果 27KB，
MCP 回 100 張且 has_more、內容大量是 2024 年的單、include_closed:false 未生效。
要用 MCP 湊出同樣答案需翻頁 + 逐張抓留言，約 5–10 倍 token。
MCP 只保留給單張深查，且 include 要克制（帶 custom_fields 會回 ~45KB，
九成是選項定義而非該單的值）。
"""
import json
import os
import urllib.error
import urllib.request

import config

TOKEN_FILE = os.path.expanduser(config.get("clickup.token_file", "~/.claude/.clickup_token"))
TEAM_ID = config.get("clickup.workspace_id", "")
API = "https://api.clickup.com/api/v2"


def _token():
    try:
        with open(TOKEN_FILE) as handle:
            return handle.read().strip()
    except OSError:
        return None


def _get(path):
    token = _token()
    if not token:
        return None
    request = urllib.request.Request(f"{API}{path}", headers={"Authorization": token})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, ValueError, TimeoutError):
        return None


def statuses_for(ticket_ids):
    """{ticket_id: {status, list_id, space_id, name, url}}。取不到的略過，不臆測。"""
    out = {}
    for ticket in ticket_ids:
        data = _get(f"/task/{ticket}")
        if not data:
            continue
        out[ticket] = {
            "status": ((data.get("status") or {}).get("status") or "").lower(),
            "list_id": (data.get("list") or {}).get("id"),
            "space_id": (data.get("space") or {}).get("id"),
            "name": data.get("name"),
            "url": data.get("url"),
        }
    return out


def last_comment(ticket):
    """該單最後一則留言的文字。刻意只在真的要問那一題時才呼叫——
    fetch_unanswered.sh 只給時間戳，抓全部留言太貴。"""
    data = _get(f"/task/{ticket}/comment")
    if not data:
        return ""
    comments = data.get("comments") or []
    return (comments[0].get("comment_text") or "")[:400] if comments else ""


if __name__ == "__main__":
    import sys
    ids = sys.argv[1:] or [case["ticket"] for case in (config.get("regression") or {}).values()
                           if isinstance(case, dict) and case.get("ticket")]
    print(json.dumps(statuses_for(ids), ensure_ascii=False, indent=2))
