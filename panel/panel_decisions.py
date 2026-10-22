#!/usr/bin/env python3
"""決策收件匣：需要 Leon 回覆的事，一則一則集中起來、在面板上就地回覆。

## 為什麼要有（Leon 2026-09-22）

「需要我回覆的可以做成像是信箱那樣，用比較好的 UI/UX 告訴我 session 需要回什麼，
並且讓我直接在那邊回覆，不用切來切去」。同日：「需要我回覆的丟訊息在這邊（orchestrator），
我不太喜歡一個一個切視窗」。

## 誰寫、誰讀（決定見 docs/adr/0021）

- **寫入者只有 orchestrator**（用本檔的 CLI：`python3 panel_decisions.py add …`）。
  worker 不該寫——deny 草稿在 `PANEL-DECISION-INBOX.md` §7，控制平面由 Leon 套。
  CLI 另有一道**防呆**（不是安全邊界）：`CLAUDE_JOB_DIR` 指向的 job 不在 orchestrator
  登記檔裡就拒絕 add。worker 拿掉環境變數就繞得過，所以真正的擋在 deny 清單。
- **面板只做兩件事**：把這份檔案畫出來；Leon 回覆／撤回時改狀態，並用既有的
  `do_tell` 管道把回覆**送給現任 orchestrator**（預設），或同時送給**這一則登記的那支 session**。
  收件人一律由伺服器從這份檔案決定，**請求裡不能指定收件人**——這不是通用送訊息端點。
- 面板不判斷、不執行決策（ADR-0006：不代按權限；不寫任何 worker 的檔案）。

## 存放（照 panel_notes.py 的寫法）

- `~/.claude/panel-decisions.json`（`PANEL_DECISIONS_PATH` 可覆寫——**測試一律用暫存路徑**）。
- 原子寫入（暫存檔＋fsync＋`os.replace`）；行程內 `threading.Lock`、行程之間 `fcntl.flock`
  （CLI、8787、8797 可能同時動同一個檔）。
- **超限拒絕、不截斷**；**檔案壞了就不寫**（覆寫壞檔會把所有未回覆的問題清掉）。

## 回覆的順序（為什麼先送再寫）

整段持有鎖：讀 → 確認還是 open → 送 orchestrator → （選配）送來源 session → 寫 answered。
- 送 orchestrator 失敗＝**什麼都不寫**，這一則維持 open，Leon 可以再按一次。
- 送出後寫檔失敗＝回報「已送出但狀態沒寫進去」，不假裝沒送。
- 反過來（先寫 answered 再送）會在送失敗時留下「已回覆」但沒人收到的狀態，那是最糟的。
- 同一則被連按兩次：第二次在鎖裡看到已經不是 open，回 409，**不會送兩次**。
"""
import argparse
import datetime
import fcntl
import json
import os
import re
import secrets
import sys
import tempfile
import threading

def _default_path():
    """PANEL_DECISIONS_PATH → 實例的 decisions_path → 舊預設。實例＝PANEL_ORCH_INSTANCE／ORCH_INSTANCE，否則呼叫者的歸屬
    （隔離稽核 #5，2026-10-15：CLI 不帶環境變數時一律寫進 work 的決策檔，personal 的 orchestrator 開的決策跑到 work）。"""
    explicit = os.environ.get("PANEL_DECISIONS_PATH")
    if explicit:
        return os.path.expanduser(explicit)
    here = os.path.dirname(os.path.realpath(__file__))
    for cand in (os.environ.get("ORCH_INSTANCES_LIB"), os.path.join(here, os.pardir, "dispatch"),
                 os.path.expanduser("~/.claude/skills/dispatch")):
        if cand and os.path.exists(os.path.join(cand, "instances.py")):
            if cand not in sys.path:
                sys.path.append(cand)
            try:
                import instances
                if os.path.exists(instances.config_path()):
                    name = ((os.environ.get("PANEL_ORCH_INSTANCE") or os.environ.get("ORCH_INSTANCE") or "").strip()
                            or instances.owner_for_caller()["instance"])
                    return instances.get(name)["decisions_path"]
            except (ImportError, ValueError, KeyError, OSError):
                pass
            break
    return os.path.expanduser("~/.claude/panel-decisions.json")


DECISIONS_PATH = _default_path()
VERSION = 1

MAX_DECISIONS = 200            # 整份檔案的筆數上限（含已結束的）；超過就拒絕 add，用 prune 清
MAX_OPEN = 50                  # 同時未回覆的上限：超過代表問法出了問題，不是收件匣該撐的量
MAX_TITLE = 120                # 字元
MAX_QUESTION_BYTES = 8000      # 同 panel.MAX_TEXT：面板是下決定的地方，不是寫規格的地方
MAX_OPTIONS = 6
MAX_OPTION_TEXT = 200
MAX_REF = 64
MAX_LINKS = 5
MAX_LINK = 500
MAX_ANSWER_BYTES = 4000
MAX_REASON_BYTES = 1000

ID_RE = re.compile(r"^[0-9a-f]{12}$")
SID_RE = re.compile(r"^[0-9a-f]{8}$")
KEY_RE = re.compile(r"^[A-Za-z0-9_-]{1,16}$")
# 單行欄位不准有控制字元；多行欄位只放行 \n 與 \t
_CTRL_LINE = re.compile(r"[\x00-\x1f\x7f]")
_CTRL_TEXT = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
URGENCIES = ("normal", "urgent")
OPEN, ANSWERED, WITHDRAWN = "open", "answered", "withdrawn"

_lock = threading.Lock()


class DecisionsError(Exception):
    """決策檔讀不懂或寫不進去。訊息會原樣顯示給使用者。"""


def _now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


# ── 檔案 ─────────────────────────────────────────────────
def _load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise DecisionsError(f"讀不懂決策檔 {path}：{exc}（不覆寫，以免把未回覆的問題清掉）") from exc
    if not isinstance(data, dict) or not isinstance(data.get("decisions", {}), dict):
        raise DecisionsError(f"決策檔 {path} 的形狀不對（不覆寫，以免把未回覆的問題清掉）")
    if data.get("version", VERSION) != VERSION:
        raise DecisionsError(f"決策檔 {path} 的版本是 {data.get('version')!r}，這版只認 {VERSION}（不覆寫）")
    return dict(data.get("decisions", {}))


def _write_atomic(path, decisions):
    folder = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".panel-decisions-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"version": VERSION, "decisions": decisions}, fh, ensure_ascii=False, indent=1, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _locked(path, fn):
    """讀改寫的唯一入口。fn(current) 回 (new 或 None＝不寫, result)。回 result。
    DecisionsError／OSError 往外丟，由呼叫端轉成訊息。"""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with _lock, open(path + ".lock", "a") as lock_fh:
        fcntl.flock(lock_fh, fcntl.LOCK_EX)
        new, result = fn(_load(path))
        if new is not None:
            _write_atomic(path, new)
        return result


# ── 驗證（在拿鎖、碰檔案之前）──────────────────────────────
def _bytes(text):
    return len(text.encode("utf-8"))


def _line(value, name, limit, required=True):
    if not isinstance(value, str):
        return f"{name} 必須是字串"
    if required and not value.strip():
        return f"{name} 是空的"
    if len(value) > limit:
        return f"{name} 太長：{len(value)} 字，上限 {limit}。沒有存，也沒有截斷。"
    if _CTRL_LINE.search(value):
        return f"{name} 含控制字元（單行欄位）"
    return ""


def _text(value, name, limit_bytes, required=True):
    if not isinstance(value, str):
        return f"{name} 必須是字串"
    if required and not value.strip():
        return f"{name} 是空的"
    size = _bytes(value)
    if size > limit_bytes:
        return f"{name} 太長：{size} bytes，上限 {limit_bytes}。沒有存，也沒有截斷。"
    if _CTRL_TEXT.search(value):
        return f"{name} 含控制字元"
    return ""


def _link_ok(link):
    """http(s) 網址，或本機路徑（絕對或 ~ 開頭）。路徑前端只畫成文字，不變成連結。"""
    return bool(re.match(r"^(https?://[^\s]+|/[^\s]*|~/[^\s]*)$", link))


def validate_new(fields):
    """回錯誤訊息，沒問題回 ""。fields 見 add()。"""
    for name, limit in (("title", MAX_TITLE),):
        err = _line(fields.get(name), name, limit)
        if err:
            return err
    err = _text(fields.get("question"), "question", MAX_QUESTION_BYTES)
    if err:
        return err
    session = fields.get("session") or ""
    if not isinstance(session, str) or (session and not SID_RE.match(session)):
        return "session 格式不符（只接受 8 碼十六進位，或留空＝orchestrator 自己的問題）"
    err = _line(fields.get("ref") or "", "ref", MAX_REF, required=False)
    if err:
        return err
    links = fields.get("links") or []
    if not isinstance(links, list) or len(links) > MAX_LINKS:
        return f"links 最多 {MAX_LINKS} 個"
    for link in links:
        err = _line(link, "link", MAX_LINK)
        if err:
            return err
        if not _link_ok(link):
            return f"link 只接受 http(s) 網址或本機路徑（/… 或 ~/…）：{link[:80]!r}"
    options = fields.get("options") or []
    if not isinstance(options, list) or len(options) > MAX_OPTIONS:
        return f"選項最多 {MAX_OPTIONS} 個"
    keys = []
    for opt in options:
        if not isinstance(opt, dict) or not KEY_RE.match(str(opt.get("key") or "")):
            return "選項的 key 只接受英數、底線、減號，1～16 字"
        err = _line(opt.get("text"), f"選項 {opt['key']} 的文字", MAX_OPTION_TEXT)
        if err:
            return err
        if opt["key"] in keys:
            return f"選項 key 重複：{opt['key']}"
        keys.append(opt["key"])
    recommend = fields.get("recommend") or ""
    if keys and recommend not in keys:
        return "有選項時必須用 --recommend 指定 orchestrator 建議的那一個（要是選項裡的 key）"
    if not keys and recommend:
        return "沒有選項就不能有 --recommend"
    if (fields.get("urgency") or "normal") not in URGENCIES:
        return "urgency 只接受 normal／urgent"
    return ""


def validate_answer(choice, text):
    if not isinstance(choice, str) or not isinstance(text, str):
        return "choice 與 text 必須是字串"
    if choice and not KEY_RE.match(choice):
        return "choice 格式不符"
    err = _text(text, "回覆文字", MAX_ANSWER_BYTES, required=False)
    if err:
        return err
    if not choice and not text.strip():
        return "請選一個選項或寫幾個字（兩者都空就沒有東西可以送）"
    return ""


# ── 對外的形狀 ───────────────────────────────────────────
def _shape(entry):
    """只放出長得對的；壞掉的留在檔案裡（不刪別人的資料），但不送給前端。"""
    if not isinstance(entry, dict) or not ID_RE.match(str(entry.get("id") or "")):
        return None
    if validate_new(entry) or entry.get("status") not in (OPEN, ANSWERED, WITHDRAWN):
        return None
    answer = entry.get("answer") if isinstance(entry.get("answer"), dict) else None
    return {
        "id": entry["id"], "created_at": str(entry.get("created_at") or ""),
        "session": entry.get("session") or "", "ref": entry.get("ref") or "",
        "links": list(entry.get("links") or []), "title": entry["title"], "question": entry["question"],
        "options": [{"key": o["key"], "text": o["text"]} for o in entry.get("options") or []],
        "recommend": entry.get("recommend") or "", "urgency": entry.get("urgency") or "normal",
        "status": entry["status"],
        "answer": None if not answer else {
            "choice": str(answer.get("choice") or ""), "text": str(answer.get("text") or ""),
            "at": str(answer.get("at") or ""),
            "delivered": [{"to": str(d.get("to") or ""), "id": str(d.get("id") or ""), "ok": bool(d.get("ok")),
                           "message": str(d.get("message") or "")}
                          for d in answer.get("delivered") or [] if isinstance(d, dict)]},
        "withdrawn_at": str(entry.get("withdrawn_at") or ""),
        "withdrawn_by": str(entry.get("withdrawn_by") or ""),
        "withdraw_reason": str(entry.get("withdraw_reason") or ""),
    }


def _closed_at(d):
    return (d.get("answer") or {}).get("at") or d.get("withdrawn_at") or d.get("created_at") or ""


def ordered(items):
    """未回覆在上（緊急先、等最久的先），已結束的在下（最近結束的先）。回新的 list。"""
    opened = sorted((d for d in items if d["status"] == OPEN),
                    key=lambda d: (d["urgency"] != "urgent", d["created_at"]))
    closed = sorted((d for d in items if d["status"] != OPEN), key=_closed_at, reverse=True)
    return opened + closed


def listing(path=None):
    """回排好序的 list。讀不懂就丟 DecisionsError。"""
    shaped = [_shape(dict(v, id=k)) if isinstance(v, dict) else None
              for k, v in _load(path or DECISIONS_PATH).items() if ID_RE.match(str(k))]
    return ordered([d for d in shaped if d is not None])


# ── 寫入：orchestrator 的 add／withdraw／prune ────────────────
def add(fields, path=None, now=None):
    """新增一則。回 (ok, 訊息, id 或 "")。"""
    err = validate_new(fields)
    if err:
        return False, err, ""
    did = secrets.token_hex(6)
    entry = {
        "id": did, "created_at": now or _now_iso(), "session": fields.get("session") or "",
        "ref": fields.get("ref") or "", "links": list(fields.get("links") or []),
        "title": fields["title"], "question": fields["question"],
        "options": [{"key": o["key"], "text": o["text"]} for o in fields.get("options") or []],
        "recommend": fields.get("recommend") or "", "urgency": fields.get("urgency") or "normal",
        "status": OPEN, "answer": None,
    }

    def change(current):
        if len(current) >= MAX_DECISIONS:
            return None, (False, f"決策檔已有 {len(current)} 筆（上限 {MAX_DECISIONS}）。先 prune 已結束的，沒有新增。")
        opened = sum(1 for v in current.values() if isinstance(v, dict) and v.get("status") == OPEN)
        if opened >= MAX_OPEN:
            return None, (False, f"未回覆的已有 {opened} 則（上限 {MAX_OPEN}）。沒有新增。")
        return {**current, did: entry}, (True, "已新增")

    try:
        ok, msg = _locked(path or DECISIONS_PATH, change)
    except (DecisionsError, OSError) as exc:
        return False, str(exc), ""
    return ok, msg, did if ok else ""


def prune(days, path=None, now=None):
    """刪掉結束超過 days 天的（answered／withdrawn）。open 的一律不動。回 (ok, 訊息, 刪了幾筆)。"""
    now = now or datetime.datetime.now().astimezone()
    cutoff = (now - datetime.timedelta(days=days)).isoformat(timespec="seconds")

    def change(current):
        keep = {k: v for k, v in current.items()
                if not (isinstance(v, dict) and v.get("status") in (ANSWERED, WITHDRAWN)
                        and (_closed_at(v) or "9") < cutoff)}
        gone = len(current) - len(keep)
        return (keep if gone else None), gone

    try:
        gone = _locked(path or DECISIONS_PATH, change)
    except (DecisionsError, OSError) as exc:
        return False, str(exc), 0
    return True, f"刪了 {gone} 筆結束超過 {days} 天的", gone


# ── 回覆與撤回（面板呼叫）──────────────────────────────────
def compose_answer(entry, choice, text, also_session):
    """給 orchestrator（與來源 session）的訊息。開頭帶決策 id 與原問題標題。"""
    opts = {o["key"]: o["text"] for o in entry.get("options") or []}
    lines = [f"[決策 {entry['id']}] {entry['title']}",
             "Leon 在面板「決策收件匣」的回覆："]
    if choice:
        mark = "（= 你的建議）" if choice == entry.get("recommend") else (
            f"（你建議的是 {entry.get('recommend')}）" if entry.get("recommend") else "")
        lines.append(f"- 選擇：{choice} — {opts.get(choice, '')}{mark}")
    if text.strip():
        lines.append("- 補充：")
        lines.extend("  " + ln for ln in text.strip().splitlines())
    lines.append(f"- 來源 session：{entry.get('session') or '（orchestrator 自己的問題）'}"
                 + (f"；單號／PR：{entry['ref']}" if entry.get("ref") else ""))
    if entry.get("session"):
        lines.append("- 已同時直接送給來源 session。" if also_session
                     else "- 沒有直接送給來源 session——請你轉達或執行。")
    return "\n".join(lines)


def compose_withdraw(entry, reason, was):
    lines = [f"[決策 {entry['id']}] {entry['title']}",
             ("Leon 撤回了先前的回覆。**先不要照那個回覆執行**；已經開始的請回報做到哪裡。"
              if was == ANSWERED else "Leon 撤回了這一則（不打算回覆）。請不要再等這一則的答案。")]
    if reason.strip():
        lines.append("- 原因：")
        lines.extend("  " + ln for ln in reason.strip().splitlines())
    return "\n".join(lines)


def _session_target(entry, also_session, orch_ids):
    """回 (session id 或 "", 錯誤訊息)。收件人**只**從檔案來，不從請求來。"""
    if not also_session:
        return "", ""
    sid = entry.get("session") or ""
    if not sid:
        return "", "這一則沒有登記來源 session（是 orchestrator 自己的問題），不能「同時送給來源 session」。"
    if sid in orch_ids:
        return "", f"來源 session {sid} 本身就是 orchestrator，不必另外送。"
    return sid, ""


def answer(did, body, deliver, current_orch, orch_ids, path=None):
    """回覆一則。回 (http 狀態碼, payload)。

    - deliver(sid, text, tag) → (ok, 訊息)：panel.do_tell。
    - current_orch() → (orchestrator id 或 None, 理由)。
    - orch_ids：登記檔裡的 orchestrator（寬鬆集合），用來擋「來源 session 就是 orchestrator」。
    """
    if not isinstance(did, str) or not ID_RE.match(did):
        return 400, {"ok": False, "message": "決策 id 格式不符"}
    choice, text = body.get("choice", ""), body.get("text", "")
    also = body.get("also_session", False)
    if not isinstance(also, bool):
        return 400, {"ok": False, "message": "also_session 必須是 true／false"}
    err = validate_answer(choice, text)
    if err:
        return 400, {"ok": False, "message": err}

    def change(current):
        raw = current.get(did)
        entry = _shape(dict(raw, id=did)) if isinstance(raw, dict) else None
        if entry is None:
            return None, (404, {"ok": False, "message": "查無這一則決策（或它的內容壞了）"})
        if entry["status"] != OPEN:
            return None, (409, {"ok": False, "message": f"這一則已經是 {entry['status']}，沒有再送一次"})
        if choice and choice not in {o["key"] for o in entry["options"]}:
            return None, (400, {"ok": False, "message": "choice 不是這一則的選項"})
        session, err = _session_target(entry, also, orch_ids)
        if err:
            return None, (400, {"ok": False, "message": err})
        orch, why = current_orch()
        if not orch:
            return None, (409, {"ok": False, "message": f"找不到現任 orchestrator，回覆沒有送出、維持未回覆：{why}"})
        msg = compose_answer(entry, choice, text, bool(session))
        tag = f"dec-{did}-int"           # Leon 回答決策＝interrupt（§5.7；檔名帶 -int，下一次工具呼叫就遞送）
        ok, m = deliver(orch, msg, tag)
        if not ok:
            return None, (502, {"ok": False, "message": f"送給 orchestrator {orch} 失敗，維持未回覆：{m}"})
        delivered = [{"to": "orchestrator", "id": orch, "ok": True, "message": m}]
        if session:
            s_ok, s_m = deliver(session, msg, tag)
            delivered.append({"to": "session", "id": session, "ok": s_ok, "message": s_m})
        stamp = _now_iso()
        new = dict(raw, status=ANSWERED, answer={"choice": choice, "text": text, "at": stamp,
                                                 "delivered": delivered})
        return {**current, did: new}, (200, {"ok": True, "message": _summary(delivered),
                                             "decision": _shape(dict(new, id=did))})

    return _guarded(path, change, "回覆已送出，但決策檔寫不進去（它在檔案裡仍是未回覆）")


def withdraw(did, body, deliver, current_orch, orch_ids, path=None, by="panel"):
    """撤回一則（open → withdrawn，或 answered → withdrawn）。回 (http 狀態碼, payload)。

    送不回已經送出的訊息，所以撤回＝**再送一則固定格式的撤回通知**給 orchestrator，
    回覆當時也送了來源 session 的話也通知它。通知送不出去時照樣撤回（Leon 的意思優先），
    但把失敗寫進回應。`by="cli"`（orchestrator 自己撤）不送任何通知。
    """
    if not isinstance(did, str) or not ID_RE.match(did):
        return 400, {"ok": False, "message": "決策 id 格式不符"}
    reason = body.get("reason", "")
    err = _text(reason, "撤回原因", MAX_REASON_BYTES, required=False)
    if err:
        return 400, {"ok": False, "message": err}

    def change(current):
        raw = current.get(did)
        entry = _shape(dict(raw, id=did)) if isinstance(raw, dict) else None
        if entry is None:
            return None, (404, {"ok": False, "message": "查無這一則決策（或它的內容壞了）"})
        if entry["status"] == WITHDRAWN:
            return None, (409, {"ok": False, "message": "這一則已經撤回了"})
        notified = _notify_withdraw(entry, reason, deliver, current_orch, orch_ids) if by == "panel" else []
        new = dict(raw, status=WITHDRAWN, withdrawn_at=_now_iso(), withdrawn_by=by, withdraw_reason=reason,
                   withdraw_notified=notified)
        return {**current, did: new}, (200, {"ok": True, "message": "已撤回。" + _summary(notified),
                                             "decision": _shape(dict(new, id=did))})

    return _guarded(path, change, "撤回通知已送出，但決策檔寫不進去（它在檔案裡仍是原狀態）")


def _notify_withdraw(entry, reason, deliver, current_orch, orch_ids):
    msg = compose_withdraw(entry, reason, entry["status"])
    tag = f"dec-{entry['id']}-wd"
    orch, why = current_orch()
    if orch:
        ok, m = deliver(orch, msg, tag)
        notified = [{"to": "orchestrator", "id": orch, "ok": ok, "message": m}]
    else:
        notified = [{"to": "orchestrator", "id": "", "ok": False, "message": f"找不到現任 orchestrator：{why}"}]
    # 回覆當時直接送到來源 session 的，也通知它（收件人仍然只從檔案來）
    sent = [d for d in (entry["answer"] or {}).get("delivered", [])
            if d["to"] == "session" and d["ok"] and d["id"] not in orch_ids]
    for d in sent:
        ok, m = deliver(d["id"], msg, tag)
        notified.append({"to": "session", "id": d["id"], "ok": ok, "message": m})
    return notified


def _summary(results):
    parts = []
    for d in results:
        who = "orchestrator" if d["to"] == "orchestrator" else "來源 session"
        parts.append(f"{who} {d['id'] or '？'}：" + ("已投遞" if d["ok"] else "失敗——" + d["message"]))
    return "；".join(parts)


def _guarded(path, change, write_fail):
    try:
        return _locked(path or DECISIONS_PATH, change)
    except DecisionsError as exc:
        return 409, {"ok": False, "message": str(exc)}
    except OSError as exc:
        return 500, {"ok": False, "message": f"{write_fail}：{type(exc).__name__}: {exc}"}


# ── CLI（給 orchestrator）────────────────────────────────
def _caller_guard():
    """防呆，不是安全邊界：在某支 job 裡跑、而那支不在 orchestrator 登記檔裡，就拒絕寫。"""
    job_dir = os.environ.get("CLAUDE_JOB_DIR") or ""
    if not job_dir:
        return ""                          # 人在終端機直接跑
    import panel_orch                      # 延後 import：純函式的使用者（測試、面板）不需要它
    jid = os.path.basename(os.path.normpath(job_dir))
    if jid not in panel_orch.ids():
        return (f"拒絕：這支 session（{jid}）不在 orchestrator 登記檔裡。決策收件匣只由 orchestrator 寫入；"
                "worker 有需要 Leon 決定的事，請回報給 orchestrator。")
    return ""


def _parse_option(raw):
    key, sep, text = raw.partition("=")
    if not sep:
        raise argparse.ArgumentTypeError(f"--option 要寫成 key=文字：{raw!r}")
    return {"key": key.strip(), "text": text.strip()}


def _question_arg(args):
    if args.question_file:
        with open(args.question_file, encoding="utf-8") as fh:
            return fh.read()
    return args.question or ""


def _attach_reports(did, links):
    """context-link 指到指標倉的信 → 那封報告標成 attached（報告生命週期，見 orch_mail.py）。
    stdout 只印決策 id（呼叫端會拿去用），結果寫 stderr；指標倉不在或失敗都不影響決策本身。"""
    try:
        import panel_mail
        for mid, result in panel_mail.attach_links(did, links):
            print(f"報告 {mid}：{result}", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 — 決策已經建好，這步失敗只回報
        print(f"報告狀態沒更新：{type(exc).__name__}: {exc}", file=sys.stderr)


def main(argv=None):
    parser = argparse.ArgumentParser(description="決策收件匣（orchestrator 用）。資料：" + DECISIONS_PATH)
    sub = parser.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="新增一則要 Leon 決定的事")
    a.add_argument("--session", default="", help="來源 session 短 id（8 碼）；留空＝orchestrator 自己的問題")
    a.add_argument("--title", required=True)
    q = a.add_mutually_exclusive_group(required=True)
    q.add_argument("--question", help="問題全文（markdown）")
    q.add_argument("--question-file", help="從檔案讀問題全文（長的 markdown 用這個，避免 shell 跳脫）")
    a.add_argument("--option", action="append", type=_parse_option, default=[], help="key=文字，可重複，最多 6 個")
    a.add_argument("--recommend", default="", help="你建議的選項 key")
    a.add_argument("--ref", default="", help="單號或 PR（例：#7486、86exabc）")
    a.add_argument("--context-link", action="append", default=[], help="相關連結或路徑，可重複，最多 5 個")
    a.add_argument("--urgent", action="store_true")
    sub.add_parser("list", help="列出（JSON）")
    w = sub.add_parser("withdraw", help="撤回一則（orchestrator 發現問題已不成立時）")
    w.add_argument("id")
    w.add_argument("--reason", default="")
    p = sub.add_parser("prune", help="刪掉結束超過 N 天的")
    p.add_argument("--days", type=int, default=14)
    args = parser.parse_args(argv)

    if args.cmd == "list":
        try:
            print(json.dumps(listing(), ensure_ascii=False, indent=1))
        except DecisionsError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        return 0
    refusal = _caller_guard()
    if refusal:
        print(refusal, file=sys.stderr)
        return 2
    if args.cmd == "add":
        ok, msg, did = add({"session": args.session, "title": args.title, "question": _question_arg(args),
                            "options": args.option, "recommend": args.recommend, "ref": args.ref,
                            "links": args.context_link, "urgency": "urgent" if args.urgent else "normal"})
        print(did if ok else msg, file=sys.stdout if ok else sys.stderr)
        if ok:
            _attach_reports(did, args.context_link)
        return 0 if ok else 1
    if args.cmd == "withdraw":
        # CLI 的撤回＝orchestrator 自己撤，不必通知自己（by="cli" 不呼叫 deliver）
        code, payload = withdraw(args.id, {"reason": args.reason}, deliver=None, current_orch=None,
                                 orch_ids=frozenset(), by="cli")
        print(payload["message"], file=sys.stdout if code == 200 else sys.stderr)
        return 0 if code == 200 else 1
    ok, msg, _ = prune(args.days)
    print(msg, file=sys.stdout if ok else sys.stderr)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
