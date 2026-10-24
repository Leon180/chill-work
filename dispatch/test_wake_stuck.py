#!/usr/bin/env python3
"""dispatch.sh --wake 的「看起來在工作其實停住」旁路。端到端跑 dispatch.sh，
`claude` 與 `ps` 都是 PATH 前置的假貨，HOME 指到暫存目錄。

**絕不碰真的 session**：PATH 只放 stub 目錄與系統目錄，開跑前斷言 stub 以外找不到 claude。

  python3 test_wake_stuck.py            跑全部案例
  python3 test_wake_stuck.py --mutate   另外跑突變：每個突變都必須讓至少一個案例失敗

風格沿用 test_regression.py：直接建構危險輸入，斷言守門的輸出。
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time

HERE = os.environ.get("SKILL_HERE", os.path.dirname(os.path.abspath(__file__)))
SID = "ab12cd34"
UUID = "ab12cd34-0000-4000-8000-000000000001"
ORCH = "8e45a158"
ORCH_UUID = "8e45a158-0000-4000-8000-000000000002"
ROOT_PID, CHILD_PID, OTHER_PID = 4242, 4243, 5000
START = "Tue Sep 15 06:32:14 2026"          # UTC，與 procStart 同格式
START_LOCAL = "Tue Sep 15 14:32:14 2026"    # 沒設 TZ=UTC0 時 ps 會吐的本地時間

CLAUDE_STUB = r"""#!/bin/bash
printf '%s\n' "$*" >> "$FIX/claude.log"
case "$1" in
  agents) cat "$FIX/agents.json" ;;
  stop)   echo "stopped $2" ;;
  --bg)
    if [ "$2" = "--resume" ]; then
      printf '%s\n' "$PWD" >> "$FIX/resume_cwd"
      [ -f "$FIX/fork_line" ] && cat "$FIX/fork_line"
      [ -f "$FIX/resume_id" ] && printf 'backgrounded · \033[36m%s\033[39m\n' "$(cat "$FIX/resume_id")"
    else
      printf '%s\n' "$PWD" >> "$FIX/launch_cwd"
      printf 'backgrounded · \033[36m%s\033[39m\n' "$(cat "$FIX/new_id")"
    fi ;;
esac
"""

# 依呼叫次數吐 ps.1、ps.2…；TZ 不是 UTC0 就把 lstart 換成本地時間（重現 8 小時差的真實坑）。
PS_STUB = r"""#!/bin/bash
n=$(( $(cat "$FIX/ps.count" 2>/dev/null || echo 0) + 1 )); echo "$n" > "$FIX/ps.count"
[ -f "$FIX/ps.rc" ] && exit "$(cat "$FIX/ps.rc")"
f="$FIX/ps.$n"; [ -f "$f" ] || f="$FIX/ps.last"
if [ "${TZ:-}" = "UTC0" ]; then cat "$f"; else sed "s/06:32:14/14:32:14/" "$f"; fi
"""

SLEEP_STUB = "#!/bin/bash\necho \"$*\" >> \"$FIX/sleep.log\"\n"

CONFIG_PY = ("def render_worker_settings():\n    pass\n\ndef get(key, default=''):\n    return default\n\n"
             "def permission_mode():\n    return 'acceptEdits'\n\ndef path(key):\n    return ()\n\n"
             "def setting(key):\n    return ''\n")

SETTINGS = {"permissions": {"defaultMode": "acceptEdits", "deny": [
    "Bash(rm:*)", "Bash(curl:*)", "Bash(git push:*)",
    "Write(/Users/me/.claude/settings.json)",
    "Write(/Users/me/.claude/hooks/**)",
    "Write(/Users/me/.claude/skills/**)",
    "Write(/Users/me/.chill-work/**)"]},                     # R5：validator 也要求擋 release 目錄
    "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "python3 auto_verify.py hook"}]}]}}


def _write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)
    if mode:
        os.chmod(path, mode)


def ps_line(pid, ppid, cpu, start=START, comm=""):
    return f"{pid:5d} {ppid:5d} {start}  {cpu:5.1f}" + (f" {comm}" if comm else "") + "\n"


def tool_use(tid, name):
    return json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "id": tid, "name": name, "input": {}}]}})


def tool_result(tid):
    return json.dumps({"type": "user", "message": {"content": [
        {"type": "tool_result", "tool_use_id": tid, "content": "ok"}]}})


class World:
    """一個假 HOME：skill 目錄、jobs、sessions、transcript、stub。"""

    def __init__(self, sources):
        self.home = tempfile.mkdtemp(prefix="wake-stuck-")
        self.fix = os.path.join(self.home, "fix")
        self.bin = os.path.join(self.home, "bin")
        skill = os.path.join(self.home, ".claude", "skills", "dispatch")
        for name, text in sources.items():
            _write(os.path.join(skill, name), text, 0o755)
        _write(os.path.join(skill, "config.py"), CONFIG_PY)
        _write(os.path.join(skill, "worker-contract.md"), "契約（測試用）\n")
        _write(os.path.join(skill, "worker-settings.json"), self.settings_json())
        _write(os.path.join(self.bin, "claude"), CLAUDE_STUB, 0o755)
        _write(os.path.join(self.bin, "ps"), PS_STUB, 0o755)
        _write(os.path.join(self.bin, "sleep"), SLEEP_STUB, 0o755)
        _write(os.path.join(self.home, ".claude", "dispatch-orchestrators"),
               f"# 註解\n{ORCH}  # orchestrator\n")
        os.makedirs(os.path.join(self.home, ".claude", "sessions"))
        self.cwd = os.path.join(self.home, "wt")
        os.makedirs(self.cwd)
        self.msg = os.path.join(self.home, "msg.md")
        _write(self.msg, "醒來看一下\n")
        self.session(SID, UUID, "working")

    def session(self, sid, uuid, state, idle_s=1200, sub_idle_s=None, transcript=True,
                registry=((ROOT_PID, START),)):
        _write(os.path.join(self.fix, "agents.json"), json.dumps(
            [{"id": sid, "sessionId": uuid, "state": state, "cwd": self.cwd, "name": "測試貓"}]))
        _write(os.path.join(self.fix, "resume_id"), sid)
        path = os.path.join(self.home, ".claude", "projects", "-wt", uuid + ".jsonl")
        _write(os.path.join(self.home, ".claude", "jobs", sid, "state.json"),
               json.dumps({"linkScanPath": path}))
        if transcript:
            self._aged(path, idle_s)
            if sub_idle_s is not None:
                self._aged(os.path.join(path[:-6], "subagents", "agent-1.jsonl"), sub_idle_s)
        for i, (pid, start) in enumerate(registry):
            _write(os.path.join(self.home, ".claude", "sessions", f"{pid}.json"),
                   json.dumps({"pid": pid, "sessionId": uuid, "procStart": start, "kind": "bg"}))
        self.ps(ps_line(1, 0, 3.0) + ps_line(OTHER_PID, 1, 90.0) + ps_line(ROOT_PID, 1, 0.0)
                + ps_line(CHILD_PID, ROOT_PID, 0.0))

    def _aged(self, path, age_s, text='{"type":"assistant"}\n'):
        _write(path, text)
        then = time.time() - age_s
        os.utime(path, (then, then))

    def transcript(self, lines, idle_s=1200, uuid=UUID):
        """以指定內容覆寫主 transcript（測「最後一個 tool_use 有沒有結果」）。"""
        path = os.path.join(self.home, ".claude", "projects", "-wt", uuid + ".jsonl")
        self._aged(path, idle_s, "".join(line + "\n" for line in lines))

    def settings_json(self):
        """validator 用實際家目錄組路徑（2026-10-14 修掉打包時寫死的 /Users/me）：fixture 跟著暫存 HOME 走。"""
        return json.dumps(SETTINGS).replace("/Users/me", self.home)

    def intent(self, sid, dispatched_by, v2_settings=True):
        _write(os.path.join(self.home, ".claude", "dispatch-intent.json"),
               json.dumps({sid: {"slug": "t", "dispatched_by": dispatched_by}}))
        if v2_settings:
            _write(os.path.join(self.home, "orchestrator", "worker-settings.json"), self.settings_json())

    def resume_line(self):
        return next((l for l in self.log("claude.log").splitlines() if "--resume" in l), "")

    def ps(self, *snapshots):
        for i, text in enumerate(snapshots, 1):
            _write(os.path.join(self.fix, f"ps.{i}"), text)
        _write(os.path.join(self.fix, "ps.last"), snapshots[-1])

    def run(self, sid=SID):
        env = {"HOME": self.home, "FIX": self.fix, "LANG": "en_US.UTF-8",
               "PATH": os.pathsep.join([self.bin, os.path.dirname(shutil.which("python3")),
                                        "/usr/bin", "/bin", "/usr/sbin", "/sbin"]),
               "DISPATCH_WAKE_STUCK_GAP_S": "0"}
        _assert_no_real_claude(env["PATH"], self.bin)
        script = os.path.join(self.home, ".claude", "skills", "dispatch", "dispatch.sh")
        run = subprocess.run([script, "--wake", sid, self.msg], env=env, capture_output=True,
                             text=True, timeout=60)
        self.rc, self.out = run.returncode, run.stdout + run.stderr
        return self

    def log(self, name):
        try:
            with open(os.path.join(self.fix, name)) as handle:
                return handle.read()
        except FileNotFoundError:
            return ""

    def stopped(self):
        return any(line.startswith("stop ") for line in self.log("claude.log").splitlines())

    def resumed(self):
        return "--resume" in self.log("claude.log")

    def close(self):
        shutil.rmtree(self.home, ignore_errors=True)


def _assert_no_real_claude(path, stub_dir):
    # dispatch.sh 會再前置這兩個目錄
    for d in ["/opt/homebrew/bin", "/usr/local/bin"] + path.split(os.pathsep):
        if d != stub_dir and os.path.exists(os.path.join(d, "claude")):
            raise SystemExit(f"中止：{d}/claude 存在，stub 可能被真的 claude 蓋過")


# ── 案例 ─────────────────────────────────────────────────────
CASES = []


def case(name):
    def wrap(fn):
        CASES.append((name, fn))
        return fn
    return wrap


def _allowed(w):
    assert w.rc == 0, f"應放行，rc={w.rc}\n{w.out}"
    assert w.stopped() and w.resumed(), f"應 stop＋resume，log={w.log('claude.log')!r}"


def _refused(w, *needles):
    assert w.rc == 2, f"應拒絕 rc=2，得到 rc={w.rc}\n{w.out}"
    assert not w.stopped() and not w.resumed(), f"拒絕時不得 stop/resume，log={w.log('claude.log')!r}"
    for needle in needles:
        assert needle in w.out, f"輸出缺 {needle!r}\n{w.out}"
    assert "`" not in w.out, "訊息不得含反引號"


@case("1 working＋閒置 20 分＋CPU 0＋root 在 → 放行，stop 後等 12 秒再 resume")
def _(w):
    w.run()
    _allowed(w)
    assert "20 分鐘" in w.out and "0.0%／0.0%" in w.out and f"root PID {ROOT_PID} 在" in w.out, w.out
    assert "12" in w.log("sleep.log"), f"應 sleep 12，得到 {w.log('sleep.log')!r}"
    assert w.log("ps.count").strip() == "2", f"ps 應呼叫 2 次，得到 {w.log('ps.count')!r}"


@case("2 working＋閒置 3 分 → 拒絕，訊息含實際分鐘數；ps 不必呼叫")
def _(w):
    w.session(SID, UUID, "working", idle_s=180)
    w.run()
    _refused(w, "transcript 最後動靜 3 分鐘前（門檻 15 分鐘）", "--tell")


@case("3 working＋閒置 20 分＋CPU 第一次 0、第二次 8% → 拒絕")
def _(w):
    idle = ps_line(ROOT_PID, 1, 0.0) + ps_line(CHILD_PID, ROOT_PID, 0.0)
    busy = ps_line(ROOT_PID, 1, 0.5) + ps_line(CHILD_PID, ROOT_PID, 7.5)
    w.ps(idle, busy)
    w.run()
    _refused(w, "行程樹 CPU 0.0%／8.0%（門檻 1）")


@case("3b 對照：CPU 在子孫行程（root 0、子行程 12.5）也算進去 → 拒絕")
def _(w):
    busy = ps_line(ROOT_PID, 1, 0.0) + ps_line(CHILD_PID, ROOT_PID, 12.5)
    w.ps(busy, busy)
    w.run()
    _refused(w, "12.5%／12.5%")


@case("4 主 transcript 閒置 20 分但 subagent 1 分鐘前有動 → 拒絕")
def _(w):
    w.session(SID, UUID, "working", idle_s=1200, sub_idle_s=60)
    w.run()
    _refused(w, "transcript 最後動靜 1 分鐘前")


@case("4b 對照：subagent 也閒置 20 分 → 放行")
def _(w):
    w.session(SID, UUID, "working", idle_s=1500, sub_idle_s=1200)
    w.run()
    _allowed(w)


@case("5 transcript 不存在 → 拒絕（讀不到不猜）")
def _(w):
    # 不要在這裡重建 World：它會改用未突變的 SOURCES，突變測試因此抓不到（實際踩過一次）
    shutil.rmtree(os.path.join(w.home, ".claude", "projects"))
    w.run()
    _refused(w, "讀不到 transcript")


@case("5b ps 失敗 → 拒絕")
def _(w):
    _write(os.path.join(w.fix, "ps.rc"), "1")
    w.run()
    _refused(w, "讀不到行程表")


@case("6 root PID procStart 對不上（PID 重用、那支在跑 50%）→ 不當成它；找不到 root → 條件 2 成立 → 放行")
def _(w):
    w.session(SID, UUID, "working", registry=((ROOT_PID, "Mon Sep 14 01:00:00 2026"),))
    w.ps(ps_line(ROOT_PID, 1, 50.0))
    w.run()
    _allowed(w)
    assert "root PID 不在" in w.out and f"PID {ROOT_PID} procStart 對不上" in w.out, w.out


@case("6b 對照：procStart 相符、那支在跑 50% → 拒絕（證明上一條是靠 procStart 分辨）")
def _(w):
    w.ps(ps_line(ROOT_PID, 1, 50.0))
    w.run()
    _refused(w, "50.0%／50.0%")


@case("6c PID 重用＋閒置只有 3 分 → 仍拒絕（條件 1 仍要成立）")
def _(w):
    w.session(SID, UUID, "working", idle_s=180, registry=((ROOT_PID, "Mon Sep 14 01:00:00 2026"),))
    w.ps(ps_line(ROOT_PID, 1, 50.0))
    w.run()
    _refused(w, "3 分鐘前")


@case("6d PID 重用＋transcript 不存在 → 仍拒絕（條件 3 仍要成立）")
def _(w):
    shutil.rmtree(os.path.join(w.home, ".claude", "projects"))
    w.session(SID, UUID, "working", transcript=False, registry=((ROOT_PID, "Mon Sep 14 01:00:00 2026"),))
    w.run()
    _refused(w, "讀不到 transcript")


@case("6e 登記檔完全沒有（行程已結束）＋閒置＋ps 正常 → 放行")
def _(w):
    shutil.rmtree(os.path.join(w.home, ".claude", "sessions"))
    os.makedirs(os.path.join(w.home, ".claude", "sessions"))
    w.run()
    _allowed(w)
    assert "root PID 不在（行程已結束）" in w.out, w.out


@case("7 orchestrator id（working 且三條件都成立）→ 一律拒絕")
def _(w):
    w.session(ORCH, ORCH_UUID, "working")
    w.run(ORCH)
    _refused(w, "是 orchestrator")


@case("7b orchestrator id 即使 state=idle 也拒絕")
def _(w):
    w.session(ORCH, ORCH_UUID, "idle")
    w.run(ORCH)
    _refused(w, "是 orchestrator")


@case("8 state=idle → 原流程：stop＋resume，不做停住判定（ps 沒被呼叫）")
def _(w):
    w.session(SID, UUID, "idle", idle_s=5)
    w.run()
    _allowed(w)
    assert w.log("ps.count") == "", "idle 不該跑 ps"


@case("8b state=stopped → 原流程：不 stop、不 sleep，直接 resume")
def _(w):
    w.session(SID, UUID, "stopped", idle_s=5)
    w.run()
    assert w.rc == 0 and w.resumed() and not w.stopped(), f"rc={w.rc} log={w.log('claude.log')!r}\n{w.out}"
    assert w.log("sleep.log") == "" and w.log("ps.count") == ""


SHELL_PID = 6000


def _busy_root(shell=False, root_cpu=1.6):
    """2026-10-01 f2f6b202 實測的樣子：root 閒置也有 1.6%，MCP 子行程 0%。"""
    text = (ps_line(1, 0, 3.0) + ps_line(OTHER_PID, 1, 90.0)
            + ps_line(ROOT_PID, 1, root_cpu, comm="claude")
            + ps_line(CHILD_PID, ROOT_PID, 0.0, comm="node"))
    return text + (ps_line(SHELL_PID, ROOT_PID, 0.0, comm="/bin/zsh") if shell else "")


@case("9 卡在權限提示：最後的 Write 沒結果、沒 shell、root CPU 1.6% → 放行")
def _(w):
    w.transcript([tool_use("t1", "Write")])
    w.ps(_busy_root(), _busy_root())
    w.run()
    _allowed(w)
    assert "卡在權限提示" in w.out and "Write" in w.out, w.out


@case("9b Bash 沒結果但有 shell 子行程（指令真的在跑）→ 照 CPU 規則拒絕")
def _(w):
    w.transcript([tool_use("t1", "Bash")])
    w.ps(_busy_root(shell=True), _busy_root(shell=True))
    w.run()
    _refused(w, "行程樹 CPU 1.6%")


@case("9c 最後的 tool_use 已有結果（不是等提示）→ 照 CPU 規則拒絕")
def _(w):
    w.transcript([tool_use("t1", "Write"), tool_result("t1")])
    w.ps(_busy_root(), _busy_root())
    w.run()
    _refused(w, "行程樹 CPU 1.6%")


@case("9d Bash 沒結果、沒 shell、root CPU 2% → 放行（等 make wire 的提示）")
def _(w):
    w.transcript([tool_use("t0", "Read"), tool_result("t0"), tool_use("t1", "Bash")])
    w.ps(_busy_root(root_cpu=2.0), _busy_root(root_cpu=2.0))
    w.run()
    _allowed(w)
    assert "Bash" in w.out, w.out


@case("9e 等提示但只閒置 3 分 → 閒置規則先擋，拒絕")
def _(w):
    w.transcript([tool_use("t1", "Write")], idle_s=180)
    w.run()
    _refused(w, "transcript 最後動靜 3 分鐘前")


@case("10 叫回的 resume 不得帶任何旗標（帶了 CLI 會開複本而非接回；2026-10-01 實際分岔 3 次）")
def _(w):
    w.session(SID, UUID, "stopped", idle_s=5)
    w.run()
    line = w.resume_line()
    assert w.rc == 0, f"rc={w.rc}\n{w.out}"
    assert line.startswith(f"--bg --resume {UUID} "), f"resume 前後多了旗標：{line!r}"
    for flag in ("--settings", "--permission-mode", "--remote-control", "--add-dir"):
        assert flag not in line, f"resume 帶了 {flag}：{line!r}"


FORK = "f0f0f0f0"
NEW = "beefcafe"


def _fork_world(w, worktree=True, fork_id=FORK, flags=("--add-dir", "/tmp")):
    w.session(SID, UUID, "stopped", idle_s=5)
    _write(os.path.join(w.fix, "new_id"), NEW)
    if fork_id:
        _write(os.path.join(w.fix, "resume_id"), fork_id)
    else:
        os.remove(os.path.join(w.fix, "resume_id"))
        _write(os.path.join(w.fix, "fork_line"), "something went wrong\n")
    wt = os.path.join(w.home, "repo", ".claude", "worktrees", "deptdup")
    os.makedirs(wt)
    state = os.path.join(w.home, ".claude", "jobs", SID, "state.json")
    d = json.load(open(state))
    d.update({"respawnFlags": ["--permission-mode", "acceptEdits", "--settings", "x", *flags, "-n", "n"]})
    if worktree:
        d["worktreePath"] = wt
    _write(state, json.dumps(d))
    _write(os.path.join(w.home, ".claude", "dispatch-intent.json"),
           json.dumps({SID: {"slug": "deptdup", "name": "orig", "expect": ["/x/REPORT.md"], "require": ["test_passes"]}}))
    return wt


def _json(w, name):
    try:
        return json.load(open(os.path.join(w.home, ".claude", name)))
    except (OSError, ValueError):
        return {}


@case("F1 分岔＋有原 worktree → stop 複本、在原 worktree 改派（帶 --settings、acceptEdits、原 --add-dir、無 -w），兩者記結案")
def _(w):
    wt = _fork_world(w)
    w.run()
    log = w.log("claude.log").splitlines()
    assert w.rc == 0, f"rc={w.rc}\n{w.out}"
    assert f"stop {FORK}" in log, f"應 stop 複本：{log}"
    launch = [l for l in log if l.startswith("--bg --permission-mode")]
    assert len(launch) == 1, f"應改派一次：{log}"
    settings = os.path.join(w.home, ".claude", "skills", "dispatch", "worker-settings.json")
    # /tmp resolves to /private/tmp on macOS, but stays /tmp on Linux.
    add_dir = os.path.realpath("/tmp")
    for need in ("--permission-mode acceptEdits", f"--settings {settings}", f"--add-dir {add_dir}", "接手 " + SID):
        assert need in launch[0], f"改派缺 {need!r}：{launch[0]!r}"
    assert " -w " not in launch[0], f"改派不得帶 -w：{launch[0]!r}"
    assert os.path.realpath(w.log("launch_cwd").strip()) == os.path.realpath(wt), w.log("launch_cwd")
    body = w.log("claude.log").split("--bg --permission-mode", 1)[1]
    assert "REPORT-*.md" in body and "醒來看一下" in body and "test_passes" in body and "契約" in body, body
    closed = _json(w, "dispatch-closed.json")
    assert SID in closed and FORK in closed and NEW in closed[SID]["reason"], closed
    intent = _json(w, "dispatch-intent.json").get(NEW) or {}
    assert intent.get("after") == [SID] and intent.get("expect") == ["/x/REPORT.md"], intent
    assert f"已停複本 {FORK}，改派新 worker {NEW}（帶 settings" in w.out, w.out


@case("F2 分岔＋取不到原 worktree → 停複本但不改派、rc=4、原 session 不結案")
def _(w):
    _fork_world(w, worktree=False)
    w.run()
    log = w.log("claude.log")
    assert w.rc == 4, f"rc={w.rc}\n{w.out}"
    assert f"stop {FORK}" in log and "--permission-mode" not in log, log
    assert "不改派" in w.out and SID not in _json(w, "dispatch-closed.json"), w.out


@case("F3 分岔但連複本 id 都取不到 → 不 stop、不改派、rc=3")
def _(w):
    _fork_world(w, fork_id="")
    w.run()
    log = w.log("claude.log")
    assert w.rc == 3, f"rc={w.rc}\n{w.out}"
    assert "--permission-mode" not in log and not w.stopped(), log


@case("F4 接回原 id＋respawnFlags 含 --settings → 報間接證據；沒有 → 警告，兩者 rc=0")
def _(w):
    w.session(SID, UUID, "stopped", idle_s=5)
    state = os.path.join(w.home, ".claude", "jobs", SID, "state.json")
    settings = os.path.join(w.home, ".claude", "skills", "dispatch", "worker-settings.json")
    _write(state, json.dumps({"respawnFlags": ["--settings", settings]}))
    w.run()
    assert w.rc == 0 and "接回原 session" in w.out and "間接證據" in w.out, w.out
    _write(state, json.dumps({"respawnFlags": []}))
    w.run()
    assert w.rc == 0 and "respawnFlags 沒有 --settings" in w.out, w.out


@case("F5 一般派發（--force）仍帶 -w <slug>、cwd=REPO（_launch 改動不得影響原路徑）")
def _(w):
    _write(os.path.join(w.fix, "new_id"), NEW)
    subprocess.run(["/usr/bin/git", "init", "-q", w.cwd], check=True)
    env = {"HOME": w.home, "FIX": w.fix, "LANG": "en_US.UTF-8",
           "PATH": os.pathsep.join([w.bin, os.path.dirname(shutil.which("python3")), "/usr/bin", "/bin"])}
    _assert_no_real_claude(env["PATH"], w.bin)
    script = os.path.join(w.home, ".claude", "skills", "dispatch", "dispatch.sh")
    run = subprocess.run([script, "myslug", "名字", w.msg, "--repo", w.cwd, "--expect", "/x", "--force"],
                         env=env, capture_output=True, text=True, timeout=60)
    log = w.log("claude.log")
    assert " -w myslug -n 名字 " in log, f"一般派發應帶 -w：{log!r}\nrc={run.returncode}\n{run.stdout}{run.stderr}"


@case("F6 resume 的 cwd＝state.json 的 worktreePath（不是 agents 的 cwd）")
def _(w):
    w.session(SID, UUID, "stopped", idle_s=5)
    wt = os.path.join(w.home, "repo", ".claude", "worktrees", "deptdup")
    os.makedirs(wt)
    state = os.path.join(w.home, ".claude", "jobs", SID, "state.json")
    _write(state, json.dumps({**json.load(open(state)), "worktreePath": wt}))
    w.run()
    assert w.rc == 0, f"rc={w.rc}\n{w.out}"
    assert os.path.realpath(w.log("resume_cwd").strip()) == os.path.realpath(wt), w.log("resume_cwd")
    assert "退回 agents 的 cwd" not in w.out, w.out


@case("F7 取不到 worktreePath → resume 退回 agents cwd 並警告")
def _(w):
    w.session(SID, UUID, "stopped", idle_s=5)
    w.run()
    assert w.rc == 0, f"rc={w.rc}\n{w.out}"
    assert os.path.realpath(w.log("resume_cwd").strip()) == os.path.realpath(w.cwd), w.log("resume_cwd")
    assert "取不到" in w.out and "退回 agents 的 cwd" in w.out, w.out


def run_cases(sources, only=None, quiet=False):
    failed = []
    for name, fn in CASES:
        if only and not name.split()[0] in only:
            continue
        w = World(sources)
        try:
            fn(w)
            quiet or print(f"  ✅ {name}")
        except AssertionError as error:
            failed.append(name)
            quiet or print(f"  ❌ {name}：{error}")
        finally:
            w.close()
    return failed


def _read(name):
    with open(os.path.join(HERE, name)) as handle:
        return handle.read()


SOURCES = {"dispatch.sh": open(os.environ.get("NEW_DISPATCH", os.path.join(HERE, "dispatch.sh"))).read(),
           "wake_stuck.py": _read("wake_stuck.py"), "inbox.py": _read("inbox.py"), "instances.py": _read("instances.py")}

# (說明, 檔名, 原字串, 突變後, 預期會抓到它的案例)
MUTATIONS = [
    ("拿掉 subagent mtime", "wake_stuck.py",
     'SUBAGENT_DIR = "subagents"', 'SUBAGENT_DIR = "no-such-dir"', {"4"}),
    ("拿掉第二次 CPU 取樣", "wake_stuck.py", "SAMPLES = 2", "SAMPLES = 1", {"3"}),
    ("讀不到 transcript 改成放行", "wake_stuck.py",
     'return False, [REFUSE + "讀不到 transcript', 'return True, [REFUSE + "讀不到 transcript', {"5", "6d"}),
    ("ps 失敗改成當 0", "wake_stuck.py",
     "            return False, [REFUSE + \"讀不到行程表", "            continue\n            return False, [REFUSE + \"讀不到行程表", {"5b"}),
    ("不驗 procStart", "wake_stuck.py",
     'proc["start"] == start', "True", {"6"}),
    ("ps 不設 TZ=UTC0", "wake_stuck.py", '"TZ": "UTC0", ', "", {"6b", "1"}),
    ("不聚合子孫", "wake_stuck.py",
     "stack.extend(k for k in kids.get(pid, ()) if k != pid)", "pass", {"3", "3b"}),
    ("閒置門檻比較反向", "wake_stuck.py", "if idle < idle_min:", "if idle > idle_min:", {"2"}),
    ("拿掉 orchestrator 守門", "dispatch.sh",
     'python3 wake_stuck.py guard-orchestrator "$_id" || exit 2', ":", {"7", "7b"}),
    ("working 回到一律放行", "dispatch.sh",
     'if ! python3 wake_stuck.py check "$_id" "$_uuid"; then', "if false; then", {"2"}),
    ("不看等提示（回到只看 CPU）", "wake_stuck.py",
     "    if pending and not shell_running:", "    if False:", {"9", "9d"}),
    ("不看 shell 子行程", "wake_stuck.py",
     "    shell_running = any(shell for _, _, _, shell in samples)", "    shell_running = False", {"9b"}),
    ("tool_result 不銷帳", "wake_stuck.py",
     'open_calls = {k: v for k, v in open_calls.items() if k != block.get("tool_use_id")}', "pass", {"9c"}),
    ("resume 又被加回旗標", "dispatch.sh",
     '_out=$(env -C "$_rcwd" claude --bg --resume "$_uuid"',
     '_out=$(env -C "$_rcwd" claude --bg --settings "$SETTINGS" --resume "$_uuid"', {"10"}),
    ("resume 回到 agents cwd（主 checkout）", "dispatch.sh",
     '_out=$(env -C "$_rcwd" claude --bg --resume "$_uuid"', '_out=$(env -C "$_cwd" claude --bg --resume "$_uuid"', {"F6"}),
    ("改派又帶 -w（會另開新 worktree）", "dispatch.sh",
     'if [ -n "${LAUNCH_CWD:-}" ]; then where="$LAUNCH_CWD"; wt=(); fi', 'if [ -n "${LAUNCH_CWD:-}" ]; then where="$LAUNCH_CWD"; fi', {"F1"}),
    ("分岔不停複本", "dispatch.sh", '[ -n "$fork" ] && _wake_stop_fork "$fork" "$orig"', ":", {"F1", "F2"}),
    ("取不到 worktree 仍改派", "dispatch.sh", 'if [ -z "$wt" ] || [ ! -d "$wt" ]; then', "if false; then", {"F2"}),
]


def run_mutations():
    survived = 0
    for desc, fname, old, new, expect in MUTATIONS:
        src = SOURCES[fname]
        assert src.count(old) == 1, f"突變錨點不唯一或不存在：{desc}（{src.count(old)} 次）"
        mutated = {**SOURCES, fname: src.replace(old, new)}
        caught = set(n.split()[0] for n in run_cases(mutated, only=expect, quiet=True))
        missed = expect - caught
        if missed:
            survived += 1
        print(f"  {'✅ 抓到' if not missed else '❌ 存活'} 突變「{desc}」→ 失敗案例 {sorted(caught)}"
              + (f"，預期卻沒失敗 {sorted(missed)}" if missed else ""))
    return survived


if __name__ == "__main__":
    failed = run_cases(SOURCES)
    print(f"\n{len(CASES) - len(failed)}/{len(CASES)} 通過")
    survived = 0
    if "--mutate" in sys.argv:
        print("\n突變：")
        survived = run_mutations()
        print(f"\n{len(MUTATIONS) - survived}/{len(MUTATIONS)} 突變被抓到")
    sys.exit(1 if failed or survived else 0)
