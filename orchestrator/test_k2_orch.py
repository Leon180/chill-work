#!/usr/bin/env python3
"""K-2 在 orch.sh（v2 當班）的測試：`--expect` 必填、intent 跟著佇列走、settings 少了收工 hook 就拒派。

  python3 test_k2_orch.py            跑全部案例
  python3 test_k2_orch.py --mutate   負對照：把每一項改動拿掉，對應案例必須變紅

暫存 HOME：`~/orchestrator` 放本目錄的副本，`~/.claude/skills/dispatch` 放 v1 lib 的副本
（config.V1_LIB，跑快照時用 ORCH_V1_LIB 指過去）。`claude`／`ps`／`renice` 是 stub，
開跑前斷言 `claude` 解析到 stub——**真的 `claude --bg` 會開一支真的 session。**
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:] = [p for p in sys.path if p not in ("", ".", os.getcwd())]
sys.path.insert(0, HERE)
import config  # noqa: E402  v2 的 config，只拿 V1_LIB

V1_LIB = config.V1_LIB
V2_FILES = ("orch.sh", "config.py", "config.json", "active.py", "spawn_requests.py", "_run.py", "event_bus.py",
            "worker-settings.template.json")
V1_FILES = ("capacity.py", "auto_verify.py", "inbox.py", "config.py", "config.json", "verify.py",
            "next_action.py", "worker-contract.md", "verify_rules.py", "instances.py", "task.py", "attempts.py")

CLAUDE_STUB = r"""#!/bin/bash
printf '%s\n' "$*" >> "$FIX/claude.log"
if [ "$1" = "agents" ]; then cat "$FIX/agents.json" 2>/dev/null || echo '[]'; exit 0; fi
if [ "$1" = "--bg" ]; then echo "bg: backgrounded 5eed5eed"; exit 0; fi
exit 0
"""


def _write(path, text, mode=None):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as handle:
        handle.write(text)
    if mode:
        os.chmod(path, mode)


def _read(path):
    with open(path) as handle:
        return handle.read()


class World:
    def __init__(self, v2_sources):
        self.home = tempfile.mkdtemp(prefix="k2orch-")
        self.v2 = os.path.join(self.home, "orchestrator")
        self.v1 = os.path.join(self.home, ".claude", "skills", "dispatch")
        self.fix = os.path.join(self.home, "fix")
        self.bin = os.path.join(self.home, "bin")
        for name in V2_FILES:
            _write(os.path.join(self.v2, name), v2_sources[name], 0o755)
        for name in V1_FILES:
            _write(os.path.join(self.v1, name), _read(os.path.join(V1_LIB, name)), 0o755)
        for name, body in (("claude", CLAUDE_STUB), ("ps", "#!/bin/bash\nexit 0\n"),
                           ("renice", "#!/bin/bash\nexit 0\n")):
            _write(os.path.join(self.bin, name), body, 0o755)
        os.makedirs(self.fix)
        # 硬體閘門讀不到 hwmon 會 fail-closed 拒派（正確行為，但不是這裡測的）；給永遠放行的 stub
        self.hwmon = os.path.join(self.home, "stub-hwmon.py")
        _write(self.hwmon, "def admission():\n    return True, '', {}\n")
        self.repo = os.path.join(self.home, "repo")
        os.makedirs(self.repo)
        subprocess.run(["git", "init", "-q", self.repo], check=True, capture_output=True)
        self._config()
        _write(os.path.join(self.home, ".claude", "dispatch-active"), "v2\n")
        self.agents()
        self.prompt = os.path.join(self.home, "prompt.md")
        _write(self.prompt, "任務本文\n")

    def _config(self):
        path = os.path.join(self.v2, "config.json")
        cfg = json.load(open(path))
        cfg["projects"][cfg["default_project"]]["root"] = self.repo
        cfg["capacity"] = {"max_active_workers": 2, "load_ratio_ceiling": 999,
                           "reserved_cores_for_orchestrator": 0, "worker_gomaxprocs": 1,
                           "max_awaiting_human": 0}
        cfg["v1"]["lib_dir"] = "~/.claude/skills/dispatch"
        _write(path, json.dumps(cfg, ensure_ascii=False))
        # 2026-10-14 拿掉「樣板渲染成字面 /Users/me」的配合：validator 改用實際家目錄，暫存 HOME 照 {home} 渲染即可。

    def agents(self, *rows):
        _write(os.path.join(self.fix, "agents.json"),
               json.dumps([{"kind": "background", "id": i, "state": s, "name": i} for i, s in rows]))

    def env(self):
        path = os.pathsep.join([self.bin, os.path.dirname(shutil.which("python3")),
                                "/usr/bin", "/bin", "/usr/sbin", "/sbin"])
        # orch.sh 會在 PATH 前面補 /opt/homebrew/bin:/usr/local/bin——那兩處不得有 claude
        full = "/opt/homebrew/bin:/usr/local/bin:" + path
        if shutil.which("claude", path=full) != os.path.join(self.bin, "claude"):
            raise SystemExit("中止：claude 沒有解析到 stub（會開真的 session）")
        return {"HOME": self.home, "FIX": self.fix, "LANG": "en_US.UTF-8", "PATH": path,
                "DISPATCH_LABEL": "0", "HWMON_PY": self.hwmon}

    def orch(self, *args):
        proc = subprocess.run(["bash", os.path.join(self.v2, "orch.sh"), *args], env=self.env(),
                              capture_output=True, text=True, timeout=120)
        return proc.returncode, proc.stdout + proc.stderr

    def bg_calls(self):
        try:
            return [l for l in open(os.path.join(self.fix, "claude.log")) if l.startswith("--bg")]
        except OSError:
            return []

    def intents(self):
        path = os.path.join(self.home, ".claude", "dispatch-intent.json")
        return json.load(open(path)) if os.path.exists(path) else {}

    def queue_dir(self):
        return os.path.join(self.home, ".claude", "dispatch-queue")

    def close(self):
        shutil.rmtree(self.home, ignore_errors=True)


CASES = []


def case(name):
    def wrap(fn):
        CASES.append((name, fn))
        return fn
    return wrap


@case("O1 orch.sh：沒有 --expect → 拒派（一般／--submit／--force 都一樣），claude --bg 從未被叫")
def _(w):
    for extra in ([], ["--submit"], ["--force"]):
        rc, out = w.orch("k2-slug", "貓", w.prompt, *extra)
        assert rc == 2 and "沒有 --expect，拒絕派發" in out, (extra, rc, out[-400:])
    assert not w.bg_calls(), w.bg_calls()
    assert not os.path.isdir(os.path.join(w.home, ".claude", "orchestrator-spawn-requests")), "被拒的也登記了請求"


@case("O2 orch.sh：帶 --expect ＋ --submit → 通過閘門、登記請求（含 expect）")
def _(w):
    rc, out = w.orch("k2-slug", "貓", w.prompt, "--expect", "/abs/REPORT.md", "--submit")
    assert rc == 0 and "已登記派工請求" in out, (rc, out[-400:])
    d = os.path.join(w.home, ".claude", "orchestrator-spawn-requests")
    bodies = [_read(os.path.join(d, f)) for f in os.listdir(d) if f.endswith(".json")]
    assert any("/abs/REPORT.md" in b for b in bodies), bodies


@case("O3 orch.sh：帶 --expect → 派出，intent 記下 expect")
def _(w):
    rc, out = w.orch("k2-slug", "貓", w.prompt, "--expect", "/abs/REPORT.md")
    assert rc == 0 and w.bg_calls(), (rc, out[-400:])
    got = w.intents().get("5eed5eed") or {}
    assert got.get("expect") == ["/abs/REPORT.md"] and got.get("dispatched_by") == "v2", got


@case("O9 orch.sh＋task 旗標（PLAN-P1 PR-1）：派工前寫 task.created、派出後 task.attempt{attempt_id, launcher=orch.sh}；intent 帶同一個 attempt id")
def _(w):
    open(os.path.join(w.home, ".claude", "dispatch-tasks.on"), "w").close()
    rc, out = w.orch("k2-task", "貓", w.prompt, "--expect", "/abs/REPORT.md")
    assert rc == 0 and w.bg_calls(), (rc, out[-400:])
    got = w.intents().get("5eed5eed") or {}
    tid, aid = got.get("task", ""), got.get("attempt", "")
    assert tid.startswith("t-") and aid == f"{tid}.1", got
    import sqlite3
    db = sqlite3.connect(os.path.join(w.home, ".claude", "event-bus.sqlite3"))
    rows = db.execute("SELECT kind, writer, payload FROM events WHERE stream=? ORDER BY stream_ver", (f"task:{tid}",)).fetchall()
    db.close()
    assert [k for k, _, _ in rows] == ["task.created", "task.attempt"], rows
    payload = json.loads(rows[1][2])
    assert (payload.get("attempt_id"), payload.get("launcher"), rows[0][1]) == (aid, "orch.sh", "orch.sh"), rows


@case("O7 orch.sh 搬離 ~/orchestrator 也照跑：用自己所在的目錄（不是寫死的 ~/orchestrator）；私有契約層附進 prompt")
def _(w):
    moved = os.path.join(w.home, "elsewhere", "orchestrator")
    os.makedirs(os.path.dirname(moved))
    shutil.move(w.v2, moved)                                    # ~/orchestrator 從此不存在
    w.v2 = moved
    _write(os.path.join(w.v1, "worker-contract.local.md"), "PRIVATE-LAYER-MARKER\n")
    rc, out = w.orch("k2-moved", "貓", w.prompt, "--expect", "/abs/REPORT.md")
    assert rc == 0 and w.bg_calls(), (rc, out[-400:])
    assert "PRIVATE-LAYER-MARKER" in open(os.path.join(w.fix, "claude.log")).read(), "私有契約層沒有附進 prompt"


@case("O4 orch.sh：滿載排隊帶 intent → drain 時記進 intent 帳；沒有 expect 的舊佇列項被跳過、不刪")
def _(w):
    _write(os.path.join(w.queue_dir(), "legacy.json"),
           json.dumps({"slug": "legacy", "name": "舊", "prompt": "舊任務", "cwd": w.repo, "add_dirs": [],
                       "queued_at": "2026-09-01T00:00:00", "priority": -5}))
    w.agents(("11111111", "working"), ("22222222", "working"))
    rc, out = w.orch("k2-q", "貓", w.prompt, "--expect", "/abs/REPORT.md")
    assert "已排隊" in out, out[-400:]
    item = json.load(open(os.path.join(w.queue_dir(), "k2-q.json")))
    assert item["intent"].get("expect") == ["/abs/REPORT.md"], item.get("intent")
    w.agents()
    rc, out = w.orch("--drain")
    assert rc == 0 and "已從佇列釋放：k2-q" in out, (rc, out[-400:])
    assert "跳過" in out and "legacy" in out, out[-400:]
    assert os.path.exists(os.path.join(w.queue_dir(), "legacy.json")), "舊佇列項不該被刪"
    got = w.intents().get("5eed5eed") or {}
    assert got.get("expect") == ["/abs/REPORT.md"], f"drain 出去的 session 沒有 intent：{got}"


@case("O5 orch.sh：worker-settings 少了收工自動 verify 的 Stop hook → 拒派")
def _(w):
    tpl = os.path.join(w.v2, "worker-settings.template.json")
    cfg = json.load(open(tpl))
    for group in cfg["hooks"]["Stop"]:
        group["hooks"] = [h for h in group["hooks"] if "auto_verify.py" not in h.get("command", "")]
    _write(tpl, json.dumps(cfg))
    rc, out = w.orch("k2-slug", "貓", w.prompt, "--expect", "/abs/REPORT.md")
    assert rc == 2 and "auto_verify.py hook" in out and not w.bg_calls(), (rc, out[-400:])


@case("O6 orch.sh --verify：收工記錄 awaiting_ci → 重判寫回（這裡轉 pass）；fail 記錄不動（K-2b）")
def _(w):
    # orch.sh 在 PATH 最前面補 /opt/homebrew/bin，stub gh 會被真的 gh 蓋過（實測踩到過）——
    # 所以這裡只驗「--verify 有叫 refresh」，claims 不含任何要打 gh 的述詞。CI 本身的判定在 test_k2b。
    jid = "ab12cd34"
    wt = os.path.join(w.home, "wt")
    os.makedirs(wt)
    subprocess.run(["git", "init", "-q", wt], check=True, capture_output=True)
    _write(os.path.join(w.home, ".claude", "jobs", jid, "state.json"), json.dumps({"worktreePath": wt}))
    _write(os.path.join(wt, "REPORT.md"), "報告\n")
    _write(os.path.join(wt, "CLAIMS.jsonl"), json.dumps({"kind": "file_exists", "path": os.path.join(wt, "REPORT.md")}) + "\n")
    rec_path = os.path.join(w.home, ".claude", "dispatch-verify", f"{jid}.json")
    _write(rec_path, json.dumps({"job": jid, "status": "awaiting_ci", "awaiting_prs": ["7512"],
                                 "awaiting_since": 0, "at_epoch": 0}))
    rc, out = w.orch("--verify", jid)
    got = json.load(open(rec_path))
    assert got["status"] == "pass" and "awaiting_ci → pass" in out, (got.get("status"), out[-400:])
    _write(rec_path, json.dumps({"job": jid, "status": "fail", "at_epoch": 0}))
    w.orch("--verify", jid)
    assert json.load(open(rec_path))["status"] == "fail", "fail 的記錄不該被 --verify 改動"


def run_cases(sources, only=None, quiet=False):
    failed = {}
    for name, fn in CASES:
        key = name.split()[0]
        if only and key not in only:
            continue
        w = World(sources)
        try:
            fn(w)
            quiet or print(f"  ✅ {name}")
        except AssertionError as error:
            failed[key] = str(error)[:300]
            quiet or print(f"  ❌ {name}：{error}")
        finally:
            w.close()
    return failed


SOURCES = {name: _read(os.path.join(HERE, name)) for name in V2_FILES}

MUTATIONS = [
    ("orch.sh 不要求 --expect", [('_require_expect "${#EXPECT[@]}" || exit 2', ": # removed")], {"O1"}),
    ("排隊不帶 intent", [("cwd=sys.argv[4], add_dirs=sys.argv[6:], intent=json.loads(sys.argv[5]))",
                        "cwd=sys.argv[4], add_dirs=sys.argv[6:], intent=None)")], {"O4"}),
    ("drain 不把 intent 交給 _launch", [("    export INTENT_JSON\n    SLUG=", "    INTENT_JSON=\n    SLUG=")], {"O4"}),
    ("drain 不跳過缺 expect 的舊項", [("ok = [x for x in q if ((x.get('intent') or {}).get('expect'))]", "ok = list(q)")], {"O4"}),
    ("settings 不驗收工 hook", [('if not any("auto_verify.py hook" in c for c in stops):', "if False:")], {"O5"}),
    ("--verify 不叫 refresh（K-2b）",
     [("_run.py", "        note = auto_verify.refresh(args[0]) if args else None", "        note = None")], {"O6"}),
]


def run_mutations():
    survived = 0
    for desc, edits, expect in MUTATIONS:
        sources = dict(SOURCES)
        for edit in edits:
            fname, old, new = edit if len(edit) == 3 else ("orch.sh", *edit)
            assert sources[fname].count(old) == 1, f"錨點不唯一或不存在：{old[:50]!r}"
            sources[fname] = sources[fname].replace(old, new)
        caught = run_cases(sources, only=expect, quiet=True)
        missed = expect - set(caught)
        survived += bool(missed)
        print(f"  {'✅ 變紅' if not missed else '❌ 仍綠'} 拿掉「{desc}」→ 紅：{sorted(caught)}"
              + (f"，預期卻沒紅：{sorted(missed)}" if missed else ""))
        for key in sorted(caught):
            print(f"       {key}: {caught[key][:220]}")
    return survived, len(MUTATIONS)


if __name__ == "__main__":
    print(f"v1 lib = {V1_LIB}")
    failed = run_cases(SOURCES)
    print(f"\n{len(CASES) - len(failed)}/{len(CASES)} 通過")
    survived = 0
    if "--mutate" in sys.argv:
        print("\n負對照（拿掉改動，對應案例必須變紅）：")
        survived, total = run_mutations()
        print(f"\n{total - survived}/{total} 負對照變紅")
    sys.exit(1 if failed or survived else 0)
