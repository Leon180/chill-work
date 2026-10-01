#!/usr/bin/env python3
"""個人便條紙：Leon 寫給自己看的本機筆記，以 session id 為 key。

## 規格（Leon 2026-09-09 定的，照做）

目的是「來不及處理但不想立刻動手」時快速記一筆待辦，**省 token**。所以：

- **這支檔案完全不碰 Claude。** 不發通知、不進任何 session 的 context、不觸發任何 session、
  不寫 `dispatch-intent.json` 或任何控制平面狀態。便條寫完自動送給 orchestrator
  是**完全反效果**——那等於把一個省 token 的功能變成燒 token 的功能。
  這條可以用 grep 驗：本檔不 import `subprocess`、`inbox`、`capacity`。
- 存在 `~/.claude/panel-notes.json`（`PANEL_NOTES_PATH` 可覆寫——**測試一律用暫存路徑**）。
  **獨立於 session 生命週期**：它不在 `~/.claude/jobs/<id>/` 底下，`claude rm` 刪不到它。
- 原子寫入：寫同目錄的暫存檔、fsync、再 `os.replace`。寫到一半斷電，
  留下的是舊的整份或新的整份，不會是半份 JSON。
- 讀改寫整段持有鎖：行程內用 threading.Lock，行程之間用 `fcntl.flock`——
  8787 與 8797 可能同時開著兩份面板，指向同一個檔。

## 刻意的決定

- **超過上限就拒絕，不截斷。** 截斷等於靜靜吃掉 Leon 寫的字。
- **檔案壞了就不寫。** 讀不懂的 JSON 覆寫下去，舊的便條就全沒了；
  寧可這一筆存不進去並把原因講出來。
- 清成空白＝刪掉那一筆，不留空殼。
"""
import datetime
import fcntl
import json
import os
import re
import tempfile
import threading

NOTES_PATH = os.path.expanduser(os.environ.get("PANEL_NOTES_PATH") or "~/.claude/panel-notes.json")
MAX_NOTE_BYTES = 4096
_ID_RE = re.compile(r"^[0-9a-f]{8}$")

_lock = threading.Lock()


class NotesError(Exception):
    """便條檔讀不懂或寫不進去。訊息會原樣顯示給使用者。"""


def _load(path):
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise NotesError(f"讀不懂便條檔 {path}：{exc}（不覆寫，以免把舊便條清掉）") from exc
    if not isinstance(data, dict):
        raise NotesError(f"便條檔 {path} 的最外層不是物件（不覆寫，以免把舊便條清掉）")
    return data


def _write_atomic(path, data):
    folder = os.path.dirname(path) or "."
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".panel-notes-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o600)             # 私人筆記，別人不需要讀得到
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _shape(entry):
    """只放出長得對的那一筆；壞掉的留在檔案裡（不刪別人的資料），但不送給前端。"""
    if not isinstance(entry, dict) or not isinstance(entry.get("text"), str):
        return None
    return {"text": entry["text"], "updated_at": str(entry.get("updated_at") or "")}


def all_notes(path=None):
    """回 {session id: {"text", "updated_at"}}。讀不懂就丟 NotesError。"""
    data = _load(path or NOTES_PATH)
    shaped = {k: _shape(v) for k, v in data.items() if _ID_RE.match(str(k))}
    return {k: v for k, v in shaped.items() if v is not None}


def validate(sid, text):
    """回錯誤訊息，沒問題回 ""。**在拿鎖、碰檔案之前**檢查。"""
    if not isinstance(sid, str) or not _ID_RE.match(sid):
        return "session id 格式不符（只接受 8 碼十六進位）"
    if not isinstance(text, str):
        return "text 必須是字串"
    size = len(text.encode("utf-8"))
    if size > MAX_NOTE_BYTES:
        return f"便條太長：{size} bytes，上限 {MAX_NOTE_BYTES}。沒有存，也沒有截斷。"
    return ""


def _replace_entry(sid, entry, path):
    """讀改寫的唯一入口：把 sid 那一筆換成 entry（None＝拿掉），其餘原樣保留。
    回 (ok, 錯誤訊息, 改之前那一筆是否存在)。"""
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)   # 鎖檔也放在這個目錄
        with _lock, open(path + ".lock", "a") as lock_fh:
            fcntl.flock(lock_fh, fcntl.LOCK_EX)
            current = _load(path)
            existed = sid in current
            rest = {k: v for k, v in current.items() if k != sid}
            if entry is not None or existed:            # 刪一筆不存在的：不必重寫檔案
                _write_atomic(path, {**rest, sid: entry} if entry is not None else rest)
    except NotesError as exc:
        return False, str(exc), False
    except OSError as exc:
        return False, f"便條寫不進去：{type(exc).__name__}: {exc}", False
    return True, "", existed


def save(sid, text, path=None):
    """新增／修改一筆（清成空白＝刪除）。回 (ok, 訊息, 存進去的那一筆或 None)。"""
    err = validate(sid, text)
    if err:
        return False, err, None
    entry = None
    if text.strip():
        stamp = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
        entry = {"text": text, "updated_at": stamp}
    ok, err, _ = _replace_entry(sid, entry, path or NOTES_PATH)
    if not ok:
        return False, err, None
    return True, ("已存" if entry else "已清除"), entry


def delete(sid, path=None):
    """刪除一筆。CRUD 的 D——側欄的「刪除便條」與「不在名單上的便條」都走這裡。
    回 (ok, 訊息)。本來就沒有也算成功（冪等），但訊息講清楚。"""
    err = validate(sid, "")
    if err:
        return False, err
    ok, err, existed = _replace_entry(sid, None, path or NOTES_PATH)
    if not ok:
        return False, err
    return True, ("已刪除" if existed else "本來就沒有這張便條")
