#!/usr/bin/env python3
"""respawn：把被 daemon 閒置回收的 worker 叫回來。面板這邊**只是一個按鈕**。

## 檢查全部在 orchestrator 那邊

`~/orchestrator/orch.sh --respawn <id>`（實作 `respawn.py`）已經內建四道：
不叫回 orchestrator 自己、還有行程在跑就不動、只撤銷 `retire:idle-prompt`、叫回後驗證。
面板**不重寫那些判斷**——兩份判斷遲早會分岔，而分岔的那一天沒有人會發現。
這裡只做面板該做的：驗 id、固定 argv、限時、把結果原文交回去。

## 硬規則

- **固定 argv、不經 shell**：`[ORCH_SH, "--respawn", <8 碼十六進位>]`，
  外加可選的固定字面 `--dry-run`。POST body 決定不了任何其他 token。
- **沒有 `--force`。** 那一道是「不是閒置回收也照叫」，要用就去 CLI，
  那裡的摩擦力比一個按鈕大（README 原則③）。
- **拒絕訊息原文照給。** respawn.py 的拒絕寫在 stderr（`拒絕：…`），
  改寫成「失敗」會把「它為什麼不讓你叫」這個唯一有用的資訊丟掉。
- **同一支同時只跑一個。** 連點兩下不能變成兩次 `claude respawn`。

叫回來的 session 停在輸入框、**不會自己做事**；要交代工作用面板既有的「送訊息／喚醒」。
"""
import os
import re
import signal
import subprocess
import threading

def _default_orch_sh():
    """面板旁邊的 ../orchestrator/orch.sh（release 與 checkout 的佈局都是這樣；用邏輯路徑，經由 current-<實例> 進來就留在那個連結）。
    舊佈局（面板單獨一個 repo）旁邊沒有 → 退回 ~/orchestrator/orch.sh。"""
    sibling = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "orchestrator", "orch.sh")
    return sibling if os.path.isfile(sibling) else os.path.expanduser("~/orchestrator/orch.sh")


ORCH_SH = os.path.expanduser(os.environ.get("PANEL_ORCH_SH") or _default_orch_sh())
# respawn.py 的驗證迴圈最多 60 秒，加上數次 `claude agents`（每次 1–3 秒）與
# `claude respawn` 本身。240 秒是「一定出事了」的界線，不是預期時間。
TIMEOUT_S = float(os.environ.get("PANEL_RESPAWN_TIMEOUT_S") or 240)
MAX_MESSAGE = 4000
_ID_RE = re.compile(r"^[0-9a-f]{8}$")

_inflight = set()
_lock = threading.Lock()


def argv_for(sid, dry_run):
    """組 argv。**唯一**會組出指令的地方；兩個參數都先驗過型別與格式。"""
    if not isinstance(sid, str) or not _ID_RE.match(sid):
        raise ValueError("session id 格式不符（只接受 8 碼十六進位）")
    if not isinstance(dry_run, bool):
        raise ValueError("dry_run 必須是 true 或 false")
    return [ORCH_SH, "--respawn", sid] + (["--dry-run"] if dry_run else [])


def _cap(text):
    if len(text) <= MAX_MESSAGE:
        return text
    return text[:MAX_MESSAGE] + f"\n…（超過 {MAX_MESSAGE} 字已截斷；全文請在 CLI 跑同一條指令）"


def _run(argv):
    """回 (rc, stdout, stderr)。逾時殺整個行程群組——orch.sh 底下還有 python3。"""
    proc = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        out, err = proc.communicate(timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass
        out, err = proc.communicate()
        return None, out or "", err or ""
    return proc.returncode, out or "", err or ""


def respawn(sid, dry_run=False):
    """回 (ok, 訊息原文, 附帶欄位)。訊息**不改寫**：stderr 在前（拒絕理由在那裡）。"""
    try:
        argv = argv_for(sid, dry_run)
    except ValueError as exc:
        return False, str(exc), {}
    with _lock:
        if sid in _inflight:
            return False, f"{sid} 已經在叫回了，等那一次跑完。", {}
        _inflight.add(sid)
    try:
        rc, out, err = _run(argv)
    except OSError as exc:
        return False, f"執行不了 {ORCH_SH}：{type(exc).__name__}: {exc}", {}
    finally:
        with _lock:
            _inflight.discard(sid)
    cmd = " ".join(argv[1:])
    extra = {"rc": rc, "stdout": _cap(out.strip()), "stderr": _cap(err.strip()),
             "command": "orch.sh " + cmd, "dry_run": dry_run}
    if rc is None:
        head = f"orch.sh {cmd} 超過 {int(TIMEOUT_S)} 秒沒結束，已終止。去看 ~/.claude/daemon.log。"
        return False, _cap("\n".join(x for x in (head, err.strip(), out.strip()) if x)), extra
    if rc == 0:
        return True, _cap(out.strip() or err.strip() or f"rc=0（orch.sh {cmd} 沒有輸出）"), extra
    body = "\n".join(x for x in (err.strip(), out.strip()) if x)
    return False, _cap(body or f"rc={rc}（orch.sh {cmd} 沒有輸出）"), extra
