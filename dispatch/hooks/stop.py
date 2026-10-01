#!/usr/bin/env python3
"""Stop hook —— 每次回完話寫回 board，並補抓「使用者做的選擇」。

只寫「事實」：最後一句、單號。不寫判斷——state:"done" 不代表工作完成
（實測 probe 顯示 done 但檔案完全沒變），驗收一律看實際產物。

**為什麼要在這裡補抓選擇**（2026-08-31 實測發現的漏洞）：
UserPromptSubmit 只在使用者**打字送出 prompt** 時觸發。回答 AskUserQuestion
的選項是對話框回應，不是 prompt submission，hook 完全沒感覺——而在這個
工作流裡「做選擇」才是主要的互動方式，intent-drift 偵測因此對它失效。

Notification 與 PermissionRequest 都只在「問之前」觸發，答案不在 payload 裡。
Stop 是唯一能拿到答案的時機：那時 transcript 已經寫進了 tool_result。
"""
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _common

TICKET = re.compile(r"\b(?:CU-)?(86[a-z0-9]{7})\b")
# AskUserQuestion 的 tool_result 長這樣：
#   Your questions have been answered: "問題"="選項", "問題2"="選項2". You can now…
# 引號可能是裸的，也可能因為經過 json 序列化而變成 \" ——兩種都要吃。
# （2026-08-31 第一版只認裸引號，對真實 transcript 完全比對不到。）
ANSWER = re.compile(r'\\?"(?P<q>[^"\\]{4,200})\\?"\s*=\s*\\?"(?P<a>[^"\\]{1,200})\\?"')


def _read_tail(path, limit=400):
    try:
        with open(path, errors="replace") as handle:
            return handle.readlines()[-limit:]
    except OSError:
        return []


def choices_from(transcript_path):
    """從 transcript 尾端挖出最近一次 AskUserQuestion 的答案。

    只認 AskUserQuestion 的 tool_result——直接抓字串會把 assistant 引述
    問題的文字也當成答案。
    """
    if not transcript_path:
        return []
    asked = set()
    picks = []
    for line in _read_tail(transcript_path):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        message = event.get("message")
        if not isinstance(message, dict):
            continue
        for block in message.get("content") or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use" and block.get("name") == "AskUserQuestion":
                asked.add(block.get("id"))
            elif block.get("type") == "tool_result" and block.get("tool_use_id") in asked:
                content = block.get("content")
                # content 可能是字串，也可能是 [{"type":"text","text":…}]
                if isinstance(content, list):
                    text = " ".join(x.get("text", "") for x in content
                                    if isinstance(x, dict))
                else:
                    text = str(content)
                picks = [{"question": m.group("q")[:160], "answer": m.group("a")[:160]}
                         for m in ANSWER.finditer(text)]
    return picks


payload = _common.read_payload()
last = (payload.get("last_assistant_message") or "")[:400]
choices = choices_from(payload.get("transcript_path"))

_common.emit("stop", payload,
             last_output=last,
             tickets=sorted(set(TICKET.findall(last))),
             # 使用者這回合做的選擇——UserPromptSubmit 抓不到的那部分
             user_choices=choices)
sys.exit(0)
