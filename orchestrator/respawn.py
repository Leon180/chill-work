#!/usr/bin/env python3
"""orch.sh --respawn：把被 daemon 閒置回收的 **worker** 叫回來。

`claude respawn <id>` 本身不做任何檢查。這支把四道檢查寫死，不靠每次手動判斷：

1. **不叫回 orchestrator 自己**。它被回收時就不在執行，自己叫不回自己；
   在執行時叫回自己只會砍掉當前回合。那一條路歸 `watchdog.sh`（launchd）。
2. **還有行程在跑就不動**。`claude agents` 有 pid，或 `ps` 裡有 `--resume <id>`
   （`dispatch.sh --wake` 走的無頭路徑）——這時再 respawn，同一個 session 會有兩個行程。
3. **只撤銷閒置回收**。daemon.log 最後一次上線之後的退場原因必須是
   `retire:idle-prompt`；被 kill、正常 settled 的一律不動，除非明示 `--force`
   （`--force` 只跳過這一道，1、2 永遠不跳）。
4. **叫回後驗證**：`claude agents` 重新有 pid，且 daemon.log 多一行 `claimed-spare <id>`。
   ⚠️ 不量 transcript——respawn 回來的 session 停在輸入框、不跑 turn，transcript 不會長。

respawn 不能帶訊息。要交代新工作用 `dispatch.sh --wake`。

exit: 0 成功（或 --dry-run 通過）、2 檢查拒絕、3 叫了但驗不到、1 執行錯誤。
"""
import json
import os
import re
import shutil
import subprocess
import sys
import time

HOME = os.path.expanduser("~")
CLAUDE = os.environ.get("CLAUDE_BIN") or shutil.which("claude") or f"{HOME}/.local/bin/claude"
DAEMON_LOG = os.environ.get("DAEMON_LOG", f"{HOME}/.claude/daemon.log")
ORCH_REGISTRY = f"{HOME}/.claude/dispatch-orchestrators"


def refuse(msg):
    print(f"拒絕：{msg}", file=sys.stderr)
    sys.exit(2)


def orchestrator_ids():
    ids = set()
    try:
        for line in open(ORCH_REGISTRY, encoding="utf-8"):
            s = line.split("#", 1)[0].strip()[:8]
            if s:
                ids.add(s)
    except OSError:
        pass
    me = (os.environ.get("CLAUDE_CODE_SESSION_ID") or "")[:8]
    if me:
        ids.add(me)
    return ids


def agents():
    out = subprocess.run([CLAUDE, "agents", "--json", "--all"], capture_output=True,
                         text=True, timeout=90)
    if out.returncode != 0:
        print(f"claude agents --json --all 失敗：{out.stderr.strip() or out.stdout.strip()}",
              file=sys.stderr)
        sys.exit(1)
    return json.loads(out.stdout)


def full_uuid(sid):
    try:
        with open(f"{HOME}/.claude/jobs/{sid}/state.json", encoding="utf-8") as f:
            return json.load(f).get("sessionId") or ""
    except (OSError, ValueError):
        return ""


def resume_processes(sid, uuid):
    ps = subprocess.run(["ps", "-axo", "pid,command"], capture_output=True, text=True).stdout
    keys = [k for k in (sid, uuid) if k]
    return [l.strip()[:120] for l in ps.splitlines()
            if "--resume" in l and any(k in l for k in keys)]


def last_exit_reason(sid):
    """最後一次上線之後的退場原因。規則與 watchdog.sh 的 awk 一致。"""
    r = ""
    try:
        for line in open(DAEMON_LOG, encoding="utf-8", errors="replace"):
            if f"bg claimed-spare {sid} " in line:
                r = "claimed"
            elif f"bg retire {sid}: " in line:
                r = "retire:" + line.split(f"bg retire {sid}: ", 1)[1].split(",", 1)[0].strip()
            elif f"bg settled {sid} " in line and r == "claimed":
                r = "settled:" + line.strip().split()[-1]
    except OSError as e:
        print(f"讀不到 {DAEMON_LOG}：{e}", file=sys.stderr)
        sys.exit(1)
    return r


def claimed_lines(sid):
    try:
        return sum(1 for l in open(DAEMON_LOG, encoding="utf-8", errors="replace")
                   if f"bg claimed-spare {sid} " in l)
    except OSError:
        return 0


def main(argv):
    args = [a for a in argv if not a.startswith("--")]
    dry, force = "--dry-run" in argv, "--force" in argv
    if len(args) != 1:
        print("用法：orch.sh --respawn <session-id> [--dry-run] [--force]", file=sys.stderr)
        sys.exit(1)
    m = re.match(r"^([0-9a-f]{8})", args[0])
    if not m:
        refuse(f"session id 格式不對：{args[0]!r}（要 8 碼十六進位開頭）")
    sid = m.group(1)

    # 1. 不叫回 orchestrator 自己
    if sid in orchestrator_ids():
        refuse(f"{sid} 是 orchestrator。它被回收時不在執行、叫不回自己；"
               f"這條路歸 ~/orchestrator/watchdog.sh（launchd 每 10 分鐘）。")

    # 2. 還有行程在跑就不動
    hit = [a for a in agents() if str(a.get("id", "")).startswith(sid)]
    if not hit:
        refuse(f"claude agents --all 查無 {sid}（可能已被 claude rm）。")
    if len(hit) > 1:
        refuse(f"{sid} 對到 {len(hit)} 支 session，不確定是哪一支。")
    a = hit[0]
    if a.get("pid"):
        refuse(f"{sid} 還有行程在跑（pid={a.get('pid')}、state={a.get('state')}），不需要也不該 respawn。")
    procs = resume_processes(sid, full_uuid(sid))
    if procs:
        refuse(f"{sid} 有 --resume 行程在跑（多半是 dispatch.sh --wake）：{procs[0]}")

    # 3. 只撤銷閒置回收
    reason = last_exit_reason(sid)
    if reason != "retire:idle-prompt":
        msg = f"{sid} 最後退場原因是「{reason or 'daemon.log 查無紀錄'}」，不是閒置回收。"
        if not force:
            refuse(msg + " 確定要叫回就加 --force。")
        print(f"⚠️ --force：{msg} 仍然叫回。")

    name = (a.get("name") or "")[:40]
    if dry:
        print(f"DRY_RUN：檢查全數通過，會執行 `claude respawn {sid}`（{name}；退場原因 {reason}）")
        return 0

    # 4. 叫回並驗證
    before = claimed_lines(sid)
    out = subprocess.run([CLAUDE, "respawn", sid], capture_output=True, text=True, timeout=120)
    print(f"claude respawn {sid} → rc={out.returncode} {(out.stdout + out.stderr).strip()[:200]}")
    if out.returncode != 0:
        return 1
    for _ in range(12):
        time.sleep(5)
        got = [x for x in agents() if str(x.get("id", "")).startswith(sid)]
        if got and got[0].get("pid") and claimed_lines(sid) > before:
            print(f"✅ 已叫回 {sid}（{name}）：pid={got[0].get('pid')}，daemon.log 新增 claimed-spare。"
                  f"它停在輸入框、不跑 turn；要交代工作用 dispatch.sh --wake。")
            return 0
    print(f"⚠️ 已執行 respawn，但 60 秒內沒看到 {sid} 的 pid 與新的 claimed-spare。去看 daemon.log。",
          file=sys.stderr)
    return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
