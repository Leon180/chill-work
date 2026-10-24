#!/usr/bin/env python3
"""投遞模式 `inbox|interrupt`（DESIGN-worker-task-model §5.7；Leon 決策 37d70c8b0072）。

- inbox：寫進收件 session 的 `~/.claude/jobs/<id>/inbox/`，Stop hook（deliver-inbox.sh）在**回合結束時**遞送。
- interrupt：同一個 inbox 檔，但檔名帶 `-int`：
  - 工作中的 session 由 PostToolUse hook（deliver-interrupt.sh）在**下一次工具呼叫後**遞送；
  - 閒置的由 orchestrator 依 wake 佇列叫醒（§5.7 第 4 點）。
  - 不管哪條路先到，Stop hook 照樣會遞——interrupt 永遠不會比 inbox 晚。

誰能送 interrupt（§5.7 第 3 點；角色上線前**只是慣例**，見 §6.4）：
  leon（面板）、orchestrator → 任何人；worker → 只能送給 orchestrator；hwmon → 只有機器危急。
不准的一律**降成 inbox**（fail-open：信照送，只是不打斷），並回理由。
"""
import os
import re
import sys
import time

DELIVERIES = ("inbox", "interrupt")
INT_MARK = "-int"
# 檔名：<stamp>-<tag>[-int][-<n>]-<source>.md；source 是 panel／orchestrator／mail…（deliver-inbox 依它判斷來源）
INT_NAME_RE = re.compile(r"-int(?:-\d+)?-[a-z]+\.md$")
TAG_RE = re.compile(r"^[a-z0-9-]{1,40}$")
SOURCE_RE = re.compile(r"^[a-z]{1,16}$")
SID_RE = re.compile(r"^[0-9a-f]{8}$")


def default_for(kind, sender="", critical=False):
    """依種類的預設（§5.7 表）。Leon 的報告留言由面板切換鈕決定，這裡給的是切換鈕的預設值。"""
    if sender == "hwmon":
        return "interrupt" if critical else "inbox"
    if sender == "leon" and kind in ("decision", "review"):
        return "interrupt"
    return "inbox"


def role_of(sender, orch_ids):
    if sender in ("leon", "panel"):
        return "leon"
    if sender == "hwmon":
        return "hwmon"
    if str(sender)[:8] in orch_ids:
        return "orchestrator"
    return "worker"


def allowed(delivery, sender, recipient, orch_ids, critical=False):
    """回 (實際的 delivery, 理由)。理由非空＝被降成 inbox。"""
    if delivery not in DELIVERIES:
        raise ValueError(f"delivery 要是 {DELIVERIES} 之一：{delivery!r}")
    if delivery == "inbox":
        return "inbox", ""
    role = role_of(sender, orch_ids)
    if role in ("leon", "orchestrator"):
        return "interrupt", ""
    if role == "hwmon":
        return ("interrupt", "") if critical else ("inbox", "hwmon 只有機器危急才能打斷")
    if str(recipient)[:8] in orch_ids:
        return "interrupt", ""
    return "inbox", "worker 只能打斷自己的 orchestrator"


def is_interrupt(name):
    return bool(INT_NAME_RE.search(name))


def tag_for(tag, delivery):
    """面板的 do_tell 用：interrupt 時在 tag 後面加 `-int`（檔名規則見上）。"""
    return f"{tag}{INT_MARK}" if delivery == "interrupt" else tag


def chill_inbox_root(jobs_dir_override=None):
    """互動 session（桌面 app）的信箱根目錄；與 dispatch/orchestrators.py chill_inbox_root() 同一個定義。

    jobs 目錄被指到別處（測試的暫存目錄）時，chill-inbox 放在它**旁邊**——與 wake_queue 的
    orch-wake 同一條規則。否則測試經 wake_queue 解析出 live 的桌面 orchestrator，信會寫進
    它真的信箱（2026-10-24 實際發生）。CHILL_INBOX_DIR 仍然最優先。"""
    env = os.environ.get("CHILL_INBOX_DIR")
    if env:
        return os.path.expanduser(env)
    if jobs_dir_override and os.path.realpath(jobs_dir_override) != os.path.realpath(jobs_dir()):
        return os.path.join(os.path.dirname(os.path.abspath(jobs_dir_override)), "chill-inbox")
    return os.path.expanduser("~/.claude/chill-inbox")


def inbox_dir(jobs_dir, sid):
    """收件匣位置（與 dispatch/orchestrators.py inbox_dir() 等價）：有 `jobs/<id>/` → `jobs/<id>/inbox`；
    否則有 `chill-inbox/<id>/`（orchestrators.py register 替 kind=interactive 建的）→ 它本身；都沒有回 None。"""
    if not SID_RE.match(sid or ""):
        return None
    job = os.path.join(jobs_dir, sid)
    if os.path.isdir(job):
        return os.path.join(job, "inbox")
    box = os.path.join(chill_inbox_root(jobs_dir), sid)
    return box if os.path.isdir(box) else None


def write_inbox(jobs_dir, sid, text, tag, source, delivery="inbox", now=None):
    """寫一個新的 inbox 檔（不覆蓋）。回檔名。收件 job 不存在 → FileNotFoundError（呼叫端決定怎麼報）。"""
    if not SID_RE.match(sid or ""):
        raise ValueError(f"收件 session id 格式不符：{sid!r}")
    if not TAG_RE.match(tag or "") or not SOURCE_RE.match(source or ""):
        raise ValueError("tag／source 格式不符")
    box = inbox_dir(jobs_dir, sid)
    if box is None:
        raise FileNotFoundError(f"查無此 job：{sid}")
    os.makedirs(box, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now))
    base = f"{stamp}-{tag_for(tag, delivery)}"
    for n in range(1, 100):
        name = f"{base}-{source}.md" if n == 1 else f"{base}-{n}-{source}.md"
        try:
            with open(os.path.join(box, name), "x", encoding="utf-8") as handle:
                handle.write(text.rstrip("\n") + "\n")
            return name
        except FileExistsError:
            continue
    raise OSError("同一秒內的投遞太多")


def jobs_dir():
    return os.path.expanduser(os.environ.get("ORCH_JOBS_DIR") or "~/.claude/jobs")


if __name__ == "__main__":
    print(__doc__)
    sys.exit(0)
