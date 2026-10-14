#!/usr/bin/env python3
"""「全部復原」的執行：**只做預覽列過的動作**，而且照著現在的狀態再核一次。

## 流程

1. POST 帶預覽的 `plan_hash` 與勾選的 `[{id, action}]`。
2. 雜湊必須是伺服器自己存過、未滿 10 分鐘的預覽；每一項都必須在那份預覽裡、動作一樣。
   （所以瀏覽器送不出預覽沒列過的動作，也拿不了過期的畫面來動手。）
3. **伺服器重新分類一次**：跟預覽不一樣的那幾支拒絕，並說明「預覽時是什麼、現在是什麼」。
4. 其餘的在背景**逐支**執行；每一支動手前**再分類一次**（整批跑完可能要幾分鐘）。
   逐支回報 exit code 與原文，前端輪詢 `/api/restore/job`。

## 動作只有兩種，都走既有的指令，面板不自己拼 claude 指令

- respawn → `orch.sh --respawn <id>`（panel_respawn；四道檢查照舊，不帶 --force）
  exit：0 成功／2 拒絕／3 叫了但驗證不到／1 錯誤／4 ACTIVE 不是 v2
- wake → `dispatch.sh --wake <id> restore/resume-after-disconnect.md`（固定訊息檔）
  exit：0 接回原 session／2 拒絕（它正在工作）／3 CLI 開了複本（分岔）／1 錯誤

**絕不** `claude rm`、`--discard-unpushed`、`--force`、`--force-remove-worktree`。
一次最多 4 支 wake（跟 worker 並行上限一致）；respawn 會各佔一個常駐行程，一次最多 8 支。
同一時間只跑一批。
"""
import os
import re
import secrets
import signal
import subprocess
import threading
import time

import panel_respawn
import panel_restore

HERE = os.path.dirname(os.path.abspath(__file__))
# 與 panel.py 的 DISPATCH 同一個預設：repo 裡相鄰的 dispatch/（不是已安裝的 ~/.claude/skills/dispatch）
_DISPATCH = os.path.expanduser(os.environ.get("DISPATCH_DIR") or os.path.normpath(
    os.path.join(HERE, os.pardir, "dispatch")))
DISPATCH_SH = os.environ.get("PANEL_DISPATCH_SH") or os.path.join(_DISPATCH, "dispatch.sh")
WAKE_MESSAGE = os.path.join(HERE, "restore", "resume-after-disconnect.md")
WAKE_TIMEOUT_S = float(os.environ.get("PANEL_WAKE_TIMEOUT_S") or 180)
MAX_WAKES = 4
MAX_RESPAWNS = int(os.environ.get("PANEL_RESTORE_MAX_RESPAWN") or 8)
MAX_ITEMS = 50
MAX_MESSAGE = 4000
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_ID_RE = re.compile(r"^[0-9a-f]{8}$")

_runs = {}
_lock = threading.Lock()
_busy = {"job": None}


def parse(body):
    """驗 POST body。回 (digest, [(id, action)…])；不合法丟 ValueError（訊息給使用者看）。"""
    digest, items = body.get("plan_hash"), body.get("items")
    if not isinstance(digest, str) or not _HASH_RE.match(digest):
        raise ValueError("plan_hash 格式不符（要預覽回傳的 64 碼十六進位）")
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_ITEMS:
        raise ValueError(f"items 必須是 1–{MAX_ITEMS} 項的清單")
    out, seen = [], set()
    for it in items:
        sid = it.get("id") if isinstance(it, dict) else None
        action = it.get("action") if isinstance(it, dict) else None
        if not isinstance(sid, str) or not _ID_RE.match(sid):
            raise ValueError(f"session id 格式不符：{sid!r}")
        if action not in ("respawn", "wake"):
            raise ValueError(f"{sid} 的動作只能是 respawn 或 wake，收到 {action!r}")
        if sid in seen:
            raise ValueError(f"{sid} 重複出現")
        seen.add(sid)
        out.append((sid, action))
    wakes = sum(1 for _, a in out if a == "wake")
    respawns = len(out) - wakes
    if wakes > MAX_WAKES:
        raise ValueError(f"一次最多 {MAX_WAKES} 支 wake（跟 worker 並行上限一致），這次勾了 {wakes} 支。請分批。")
    if respawns > MAX_RESPAWNS:
        raise ValueError(f"一次最多 {MAX_RESPAWNS} 支 respawn（每支會佔一個常駐行程），這次勾了 {respawns} 支。請分批。")
    return digest, out


def _drift(sid, action, was, now):
    """回拒絕理由；沒變就回 ""。"""
    if now is None:
        return f"預覽時是「{was['label']}」，現在 claude agents 查不到 {sid}"
    if now["action"] != action:
        return (f"預覽時是「{was['label']}」（{action}），現在是「{now['label']}」"
                f"（{now['action'] or '不動'}）：{'；'.join(now['reasons'])}")
    return ""


def check(body, src):
    """回 (accepted [(id, action)], rejected [{id, reason}], 整體錯誤訊息)。"""
    digest, wanted = parse(body)
    stored = panel_restore.stored_preview(digest)
    if stored is None:
        return [], [], "這份預覽不存在或已超過 10 分鐘，請重新預覽（不照過期的畫面動手）。"
    current, errors = panel_restore.current_items(src)
    if errors and not current:
        return [], [], "無法重新分類：" + "；".join(errors)
    accepted, rejected = [], []
    for sid, action in wanted:
        was = stored["items"].get(sid)
        if was is None or was["action"] != action:
            rejected.append({"id": sid, "reason": f"預覽裡沒有「{sid} → {action}」這一項"})
            continue
        why = _drift(sid, action, was, current.get(sid))
        if why:
            rejected.append({"id": sid, "reason": why})
        else:
            accepted.append((sid, action))
    return accepted, rejected, ""


def _cap(text):
    return text if len(text) <= MAX_MESSAGE else text[:MAX_MESSAGE] + "\n…（已截斷）"


def wake(sid, message_path):
    """dispatch.sh --wake <id> <訊息檔>。固定 argv、限時、逾時殺整個行程群組。回 (rc, stdout, stderr)。
    面板所有的喚醒都走這裡（全部復原、側欄「跟牠說話」）——不自己拼 claude 指令：
    stop 後立刻 --bg --resume 會分岔成新 id 的複本，dispatch.sh 會等 12 秒並檢查分岔（exit 3）。"""
    if not isinstance(sid, str) or not _ID_RE.match(sid):
        raise ValueError("session id 格式不符（只接受 8 碼十六進位）")
    argv = [DISPATCH_SH, "--wake", sid, message_path]
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        out, err = proc.communicate(timeout=WAKE_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass
        out, err = proc.communicate()
        return None, out or "", (err or "") + f"\n超過 {int(WAKE_TIMEOUT_S)} 秒沒結束，已終止。"
    return proc.returncode, out or "", err or ""


def _run_one(sid, action, src):
    was = {"label": panel_restore.CATEGORIES[{"respawn": "idle_retired", "wake": "disconnected"}[action]]}
    current, _ = panel_restore.current_items(src)
    why = _drift(sid, action, was, current.get(sid))
    if why:
        return {"status": "skipped", "rc": None, "message": "動手前再核一次，狀態變了，跳過：" + why}
    try:
        if action == "respawn":
            ok, msg, extra = panel_respawn.respawn(sid, False)
            return {"status": "done" if ok else "failed", "rc": extra.get("rc"), "message": msg,
                    "command": extra.get("command", f"orch.sh --respawn {sid}")}
        rc, out, err = wake(sid, WAKE_MESSAGE)
    except OSError as exc:
        return {"status": "failed", "rc": None, "message": f"執行不了：{type(exc).__name__}: {exc}"}
    body = "\n".join(x for x in (err.strip(), out.strip()) if x)
    return {"status": "done" if rc == 0 else "failed", "rc": rc,
            "message": _cap(body or f"rc={rc}（沒有輸出）"),
            "command": f"dispatch.sh --wake {sid} restore/{os.path.basename(WAKE_MESSAGE)}"}


def _worker(jid, accepted, src):
    try:
        for idx, (sid, action) in enumerate(accepted):
            with _lock:
                _runs[jid]["items"][idx]["status"] = "running"
            try:
                result = _run_one(sid, action, src)
            except Exception as exc:          # noqa: BLE001 背景執行緒，這一支失敗要講出來、下一支照跑
                result = {"status": "failed", "rc": None,
                          "message": f"面板內部錯誤：{type(exc).__name__}: {exc}"}
            with _lock:
                _runs[jid]["items"][idx].update(result)
    finally:
        with _lock:
            _runs[jid]["state"] = "finished"
            _runs[jid]["finished_at"] = time.time()
            _busy["job"] = None


def start(accepted, rejected, src):
    """開一批背景執行。回 (job id 或 None, 錯誤訊息)。respawn 先、wake 後。"""
    ordered = sorted(accepted, key=lambda x: x[1] != "respawn")
    with _lock:
        if _busy["job"]:
            return None, f"上一批（{_busy['job']}）還在跑，等它結束再來。"
        jid = secrets.token_urlsafe(8)
        _busy["job"] = jid
        _runs[jid] = {"state": "running", "started_at": time.time(), "rejected": rejected,
                      "items": [{"id": s, "action": a, "status": "pending"} for s, a in ordered]}
    threading.Thread(target=_worker, args=(jid, ordered, src), daemon=True).start()
    return jid, ""


def status(jid):
    with _lock:
        run = _runs.get(jid)
        return None if run is None else {**run, "items": [dict(i) for i in run["items"]]}
