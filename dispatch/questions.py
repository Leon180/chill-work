#!/usr/bin/env python3
"""Stage 1 的問題佇列：把「等 Leon 回答」的事收成一條可在手機上處理的隊伍。

兩個來源：
  外部  ClickUp 上有人問了、Leon 還沒回（重用 ticket-triage/fetch_unanswered.sh）
  內部  板子自己的不確定：四項檢查回 needs_human、盲區提問

**一次只准一個問題在途。** 序列化讓「答案送錯 session／送錯單」的問題幾乎消失，
代價是慢——但你本來就不是即時在回。

手機介面三條硬規則（見 SKILL.md）：只給選項不要開放式問答、每輪最多 4 題、
問題本文要短而脈絡放進選項描述。
"""
import json
import os
import subprocess

import clickup
import config

import time

QUEUE = os.path.expanduser("~/.claude/example-question-queue.json")
_NOW_MS = int(time.time() * 1000)
FETCH = os.path.expanduser("~/.claude/skills/ticket-triage/fetch_unanswered.sh")

# 「從未討論（零留言）」不是問題，是沒人動過的單——不該進問答佇列。
_REAL_QUESTION = ("已留言", "之後又留言")


def _external():
    """ClickUp 上真的有人問了在等回覆的單。"""
    try:
        out = subprocess.run(["bash", FETCH], capture_output=True, text=True, timeout=180)
        rows = json.loads(out.stdout) if out.stdout.strip() else []
    except (subprocess.SubprocessError, ValueError, OSError):
        return []
    questions = []
    for row in rows:
        reason = row.get("reason") or ""
        if not any(marker in reason for marker in _REAL_QUESTION):
            continue
        # their_last_comment 是毫秒時間戳（不是文字），拿來算「等了幾天」
        waited_ms = _NOW_MS - (row.get("their_last_comment") or _NOW_MS)
        questions.append({
            "source": "clickup",
            "ticket": row.get("id"),
            "title": row.get("name"),
            "url": row.get("url"),
            "status": row.get("status"),
            "priority": row.get("priority"),
            "asker": reason,
            "waited_days": max(0, round(waited_ms / 86_400_000)),
        })
    return questions


def _internal(board_data):
    """板子自己的不確定——需人工確認的落差、盲區、以及任何沒把握的判定。"""
    questions = []
    for row in board_data.get("needs_confirmation") or []:
        questions.append({
            "source": "board",
            "ticket": row.get("ticket"),
            "title": f"票稱 {row.get('claim')}，證據看起來是 {row.get('evidence')}",
            "kind": "needs_confirmation",
            "divergence": row.get("divergence"),
            "claim": row.get("claim"),
            "evidence": row.get("evidence"),
            "reasons": row.get("reasons") or [],
        })
    for item in board_data.get("items") or []:
        verdict = (item.get("p0_assessment") or {}).get("verdict")
        if verdict != "needs_human":
            continue
        questions.append({
            "source": "board",
            "ticket": item.get("ticket"),
            "title": f"票稱 {item.get('clickup_claim')} 但證據是 {item.get('observed')}",
            "kind": "needs_human",
            "checks": (item.get("p0_assessment") or {}).get("checks") or [],
            "branches": item.get("branches") or [],
        })
    return questions


def _blocking_weight(question, board_data):
    """後面卡了多少工作。同單號的分支數 + 相關 issue 數。"""
    ticket = question.get("ticket")
    if not ticket:
        return 0
    # 等越久越該先問；urgent 再加權
    weight = min(question.get("waited_days", 0) // 7, 6)
    if question.get("priority") == "urgent":
        weight += 3
    for item in board_data.get("items") or []:
        if item.get("ticket") == ticket:
            weight += len(item.get("branches") or []) + len(item.get("issues") or [])
    for edge in board_data.get("relations") or []:
        if edge.get("ticket") == ticket:
            weight += len(edge.get("members") or [])
    return weight


def collect(board_data):
    """兩個來源合併、去重、依「後面卡了多少」排序。"""
    merged, seen = [], set()
    for question in _internal(board_data) + _external():
        key = (question.get("ticket"), question.get("source"))
        if key in seen:
            continue
        seen.add(key)
        question["weight"] = _blocking_weight(question, board_data)
        merged.append(question)
    merged.sort(key=lambda q: (-q["weight"], str(q.get("ticket"))))
    return merged


# ── 佇列：一次只准一個在途 ──────────────────────────────────────

def _load_queue():
    try:
        with open(QUEUE) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {"in_flight": None, "answered": {}}


def _save_queue(data):
    try:
        with open(QUEUE, "w") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
    except OSError:
        pass


def next_question(board_data):
    """回傳唯一該問的那一題。已有在途的就回它，不再開第二題。"""
    queue = _load_queue()
    if queue.get("in_flight"):
        return queue["in_flight"]
    for question in collect(board_data):
        key = f"{question.get('source')}:{question.get('ticket')}"
        if key in (queue.get("answered") or {}):
            continue
        queue["in_flight"] = question
        _save_queue(queue)
        return question
    return None


def record_answer(answer, note=""):
    """記下答案並清空在途，讓下一題可以出列。"""
    queue = _load_queue()
    current = queue.get("in_flight")
    if not current:
        return {"ok": False, "reason": "沒有在途的問題"}
    key = f"{current.get('source')}:{current.get('ticket')}"
    queue.setdefault("answered", {})[key] = {
        "answer": answer, "note": note, "ticket": current.get("ticket"),
    }
    queue["in_flight"] = None
    _save_queue(queue)
    return {"ok": True, "answered": key}


def render_for_mobile(question):
    """壓成手機可決策的量：問題本文短，脈絡放進選項描述、寫後果不寫名稱。"""
    if question.get("kind") == "needs_confirmation":
        why = "；".join(question.get("reasons") or [])[:88]
        claim, evidence = question.get("claim"), question.get("evidence")
        # 問法要跟著落差方向走——票超前和票落後是兩個不同的問題
        if question.get("divergence") == "BEHIND":
            return {
                "header": "票落後了？",
                "question": f"{question['ticket']}：票寫 {claim}，但程式看起來已到 {evidence}",
                "options": [
                    {"label": "票該往前更新",
                     "description": f"→ 產生回寫草稿把票改成 {evidence}（仍需你逐項核可才寫入）"},
                    {"label": "票是對的，程式只是先合了",
                     "description": f"→ 合併不等於這張單完成。標記為進行中，不再回報。（{why}）"},
                    {"label": "先跳過", "description": "→ 這輪不處理，下次盤點會再問"},
                ],
            }
        return {
            "header": "票超前了？",
            "question": f"{question['ticket']}：票寫 {claim}，但只查得到 {evidence}",
            "options": [
                {"label": "票是對的，已經完成了",
                 "description": f"→ 不再回報此單。程式沒把握的原因：{why}"},
                {"label": "還沒完成，票寫早了",
                 "description": f"→ 產生回寫草稿把票改回 {evidence}（仍需你逐項核可才寫入）"},
                {"label": "先跳過", "description": "→ 這輪不處理，下次盤點會再問"},
            ],
        }
    if question.get("source") == "board":
        checks = "；".join(
            f"{c['name']}={c['verdict']}" for c in question.get("checks") or []
            if c["verdict"] not in ("context",))
        return {
            "header": "落差確認",
            "question": f"{question['ticket']}：{question['title']}，是別人已經修掉了嗎？",
            "options": [
                {"label": "沒人修，票是錯的",
                 "description": f"→ 產生回寫草稿把票改回實際狀態。檢查結果：{checks}"},
                {"label": "已經修掉了，走別的路",
                 "description": "→ 標記為非程式解法或別的 PR 修掉，不再回報此單"},
                {"label": "先跳過",
                 "description": "→ 這輪不處理，下次盤點會再問一次"},
            ],
        }
    return {
        "header": "待回覆",
        "question": f"{question['ticket']} 等了 {question.get('waited_days', '?')} 天："
                    f"{(question.get('title') or '')[:36]}",
        "options": [
            {"label": "我現在回",
             "description": f"→ 開一個 session 帶著脈絡草擬回覆。對方說：{clickup.last_comment(question['ticket'])[:90]}"},
            {"label": "需要先查程式碼",
             "description": "→ 派一個唯讀調查 session，查完再擬回覆"},
            {"label": "先跳過",
             "description": "→ 這輪不處理，下次盤點會再問一次"},
        ],
    }


if __name__ == "__main__":
    import sys
    sys.path.insert(0, ".")
    board_data = json.load(open(sys.argv[1] if len(sys.argv) > 1 else "/tmp/board4.json"))
    items = collect(board_data)
    print(f"=== 待回答 {len(items)} 題（依後面卡住的工作量排序）===")
    for question in items[:10]:
        print(f"  [{question['weight']:2}] {question['source']:8} {question.get('ticket')}  "
              f"{str(question.get('title'))[:52]}")
    current = next_question(board_data)
    if current:
        print(f"\n=== 在途的那一題（一次只准一個）===")
        print(json.dumps(render_for_mobile(current), ensure_ascii=False, indent=2))
