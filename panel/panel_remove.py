#!/usr/bin/env python3
"""刪除 session（`claude rm`）。Leon 2026-09-11 核可放上面板，條件是強認證。

## 為什麼原本不提供、現在提供

README 原則③原本寫「刻意不提供 `claude rm`」：它會**連 worktree 一起刪**，
手上有未推 commit 就沒了，而不可逆的動作留在 CLI、摩擦力比一個按鈕大。
Leon 09-11 定了單一畫面原則（「在這個畫面上可以做完所有動作」），調和方式是
**完整＋封閉＋強認證**：動作可以放上來，但原本「不提供」的理由要變成伺服器端的硬條件。

## 守門（全在伺服器端，前端只是把它們講出來）

1. **未提交或未推的 commit 一律拒絕。** 自己用 git 數（rc 非 0 就當作「無法確認」→ 拒絕，
   不像 `inbox._at_risk` 那樣把失敗讀成 0）。`claude rm` 本身遇到未推 commit 也會拒絕並要求
   `--discard-unpushed`——**面板永遠不帶那個旗標**，也不帶 `--force-remove-worktree`。
2. **打字確認 session id**：body 的 `confirm` 必須逐字等於 id。按「確定」不算。
3. **orchestrator 自己不准刪**（`~/.claude/dispatch-orchestrators` 裡的 id）。
4. **還有行程在跑的不刪**（pid／sessions 登記／背景喚醒，任一個）。刪一支正在跑的等於砍掉進行中的工作；
   面板上有「停止 session」，先停再刪，不是斷點。

argv 固定為 `[claude, "rm", <8 碼十六進位>]`，不經 shell。刪完再查一次 `claude agents`，
還列著就不算成功。**便條不跟著刪**（panel_notes.py 刻意獨立於 session 生命週期）。
"""
import os
import re
import signal
import subprocess
import threading

CLAUDE_BIN = os.environ.get("PANEL_CLAUDE_BIN") or "claude"
TIMEOUT_S = float(os.environ.get("PANEL_RM_TIMEOUT_S") or 180)
MAX_MESSAGE = 4000
_ID_RE = re.compile(r"^[0-9a-f]{8}$")
NEVER_FLAGS = ("--discard-unpushed", "--force-remove-worktree")

_inflight = set()
_lock = threading.Lock()


def argv_for(sid):
    """唯一會組出指令的地方。"""
    if not isinstance(sid, str) or not _ID_RE.match(sid):
        raise ValueError("session id 格式不符（只接受 8 碼十六進位）")
    argv = [CLAUDE_BIN, "rm", sid]
    assert not any(f in argv for f in NEVER_FLAGS)
    return argv


def _git(path, *args):
    try:
        r = subprocess.run(["git", "-C", path, *args], capture_output=True, text=True,
                           timeout=30, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"{type(exc).__name__}: {exc}"
    if r.returncode != 0:
        return None, f"git {' '.join(args)} rc={r.returncode}：{(r.stderr or r.stdout).strip()[:200]}"
    return r.stdout, ""


def worktree_risk(path):
    """回 (未提交檔數, 未推 commit 數, 錯誤訊息, 說明)。**算不出來一律帶錯誤訊息**，由呼叫端拒絕。

    「未推」＝不在任何遠端 ref 上（`HEAD --not --remotes`），與 inbox._at_risk 同一個算法；
    沒有遠端的 repo 因此每個 commit 都算未推——那正是刪了就沒了的情況。
    """
    if not path:
        return 0, 0, "", "這支沒有登記 worktree"
    if not os.path.isdir(path):
        return 0, 0, "", f"worktree 目錄已經不在：{path}"
    dirty, err = _git(path, "status", "--porcelain")
    if err:
        return None, None, "無法確認 worktree 有沒有未提交的東西：" + err, path
    ahead, err = _git(path, "log", "--oneline", "HEAD", "--not", "--remotes")
    if err:
        return None, None, "無法確認 worktree 有沒有未推的 commit：" + err, path
    return len(dirty.splitlines()), len(ahead.splitlines()), "", path


def refusals(sid, confirm, dry_run, protected, job, signals):
    """回 (拒絕理由清單, 風險說明)。空清單＝可以刪。純函式以外只碰 git（唯讀）。"""
    if not isinstance(sid, str) or not _ID_RE.match(sid):
        return ["session id 格式不符（只接受 8 碼十六進位）"], ""
    out = []
    if sid in protected:
        out.append(f"{sid} 是 orchestrator，面板不刪它。")
    if signals:
        out.append(f"{sid} 還有行程在跑（{'；'.join(signals)}）。先按「停止 session」，再來刪。")
    dirty, ahead, err, where = worktree_risk((job or {}).get("worktreePath") or "")
    if err:
        out.append(err)
    elif dirty or ahead:
        out.append(f"worktree 有未提交 {dirty} 檔、未推 {ahead} 個 commit（{where}）。"
                   "面板永遠不帶 --discard-unpushed：要留就先 commit／push，確定要丟請在 CLI 自己決定。")
    if not dry_run and confirm != sid:
        out.append("確認字串與 session id 不符：要逐字輸入 " + sid + " 才會刪。")
    info = where if err else f"{where}（未提交 {dirty}、未推 {ahead}）"
    return out, info


def _cap(text):
    return text if len(text) <= MAX_MESSAGE else text[:MAX_MESSAGE] + "\n…（已截斷）"


def _run(argv):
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


def remove(sid, confirm, dry_run, protected, job, signals, still_listed):
    """回 (ok, 訊息原文, 附帶欄位)。`still_listed()` 在刪完後回「claude agents 還列著它嗎」。"""
    if not isinstance(dry_run, bool):
        return False, "dry_run 必須是 true 或 false", {}
    reasons, info = refusals(sid, confirm, dry_run, protected, job, signals)
    extra = {"rc": None, "dry_run": dry_run, "command": f"claude rm {sid}", "worktree": info}
    if reasons:
        return False, "拒絕：" + "\n拒絕：".join(reasons), extra
    if dry_run:
        return True, f"檢查全數通過：會執行 claude rm {sid}，連同 worktree 一起刪除——{info}", extra
    with _lock:
        if sid in _inflight:
            return False, f"{sid} 已經在刪了，等那一次跑完。", extra
        _inflight.add(sid)
    try:
        rc, out, err = _run(argv_for(sid))
    except OSError as exc:
        return False, f"執行不了 {CLAUDE_BIN}：{type(exc).__name__}: {exc}", extra
    finally:
        with _lock:
            _inflight.discard(sid)
    extra.update(rc=rc, stdout=_cap(out.strip()), stderr=_cap(err.strip()))
    body = "\n".join(x for x in (err.strip(), out.strip()) if x)
    if rc is None:
        return False, _cap(f"claude rm {sid} 超過 {int(TIMEOUT_S)} 秒沒結束，已終止。\n" + body), extra
    if rc != 0:
        return False, _cap(body or f"rc={rc}（claude rm 沒有輸出）"), extra
    if still_listed():
        return False, _cap((body + "\n" if body else "")
                           + f"⚠️ rc=0，但 claude agents --all 仍列著 {sid}，不算刪除成功。"), extra
    return True, _cap(body or f"已刪除 {sid}（claude agents 已查不到它）。"), extra
