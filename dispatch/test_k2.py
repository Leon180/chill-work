#!/usr/bin/env python3
"""K-2 測試：閘門不擋「推送前必然不符」、收工自動 verify、驗不過佔額度、v1 `--expect` 必填。

  python3 test_k2.py            跑全部案例
  python3 test_k2.py --mutate   另外跑負對照：把每一項 K-2 改動拿掉，對應案例必須變紅

暫存 HOME、本機 bare origin、stub `gh`／`claude`，**真的** verify.py／next_action.py／
auto_verify.py／capacity.py／inbox.py（不是 stub——閘門判的是 verify 的逐條結果，stub 會
把要測的東西整個跳過）。不碰網路、不碰真的 claude：開跑前斷言兩者都解析到 stub。
風格沿用 test_next_action.py。
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
JID = "ab12cd34"
OTHER = "ee11ff22"
EMAIL = "leon@example.com"
BRANCH = "fix/LeonLi/CU-86k2-gate"
TRIP_URL = "git@github.com:example-org/example-repo.git"
SKILL_FILES = ("verify.py", "next_action.py", "auto_verify.py", "capacity.py", "inbox.py",
               "config.py", "config.json", "dispatch.sh", "worker-contract.md",
               "worker-settings.template.json", "verify_rules.py", "task.py", "instances.py", "attempts.py")

GH_STUB = r"""#!/bin/bash
printf '%s\n' "$*" >> "$FIX/gh.log"
key="$1-$2"
[ -f "$FIX/gh.$key.out" ] && cat "$FIX/gh.$key.out"
exit "$(cat "$FIX/gh.$key.rc" 2>/dev/null || echo 0)"
"""

# claude stub：`agents --json --all` 回 fixture；`--bg` 只記一行並印出帶 id 的 backgrounded 行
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


def git(cwd, *args):
    env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "HOME": cwd, "GIT_TERMINAL_PROMPT": "0"}
    proc = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, env=env)
    if proc.returncode != 0:
        raise RuntimeError(f"fixture git {args} 失敗：{proc.stderr}")
    return proc.stdout.strip()


class World:
    def __init__(self, sources):
        self.home = tempfile.mkdtemp(prefix="k2-")
        self.fix = os.path.join(self.home, "fix")
        self.bin = os.path.join(self.home, "bin")
        self.skill = os.path.join(self.home, ".claude", "skills", "dispatch")
        for name in SKILL_FILES:
            _write(os.path.join(self.skill, name), sources[name], 0o755)
        self._config()
        _write(os.path.join(self.bin, "gh"), GH_STUB, 0o755)
        _write(os.path.join(self.bin, "claude"), CLAUDE_STUB, 0o755)
        # capacity.protect() 會 ps＋renice 真機上的 bg 行程；測試裡換成空的
        _write(os.path.join(self.bin, "ps"), "#!/bin/bash\nexit 0\n", 0o755)
        _write(os.path.join(self.bin, "renice"), "#!/bin/bash\nexit 0\n", 0o755)
        # 硬體閘門（capacity._hw_gate）讀不到 hwmon 會 fail-closed 拒派——那是對的行為，
        # 但這裡測的不是它；給一支永遠放行的 stub，由 HWMON_PY 指過去。
        self.hwmon = os.path.join(self.home, "stub-hwmon.py")
        _write(self.hwmon, "def admission():\n    return True, '', {}\n")
        os.makedirs(self.fix)
        self._repos()
        self.job(JID, self.wt)
        self.report = os.path.join(self.home, "lab", "REPORT.md")
        _write(self.report, "報告\n" * 50)
        self.intent(JID, [self.report])

    def _config(self):
        path = os.path.join(self.skill, "config.json")
        cfg = json.load(open(path))
        cfg["capacity"] = {"max_active_workers": 2, "load_ratio_ceiling": 999,
                           "reserved_cores_for_orchestrator": 0, "worker_gomaxprocs": 1,
                           "max_awaiting_human": 0}
        cfg.setdefault("repo", {})["root"] = os.path.join(self.home, "wt")
        _write(path, json.dumps(cfg, ensure_ascii=False))
        # 2026-10-14 拿掉：以前這裡把樣板渲染成字面 /Users/me 來配合 validator，等於把「裝到 live 會拒絕所有派發」的
        # bug 藏起來。validator 改用實際家目錄後，暫存 HOME 照正常 {home} 渲染即可（D4 驗 validator 本身）。

    def _repos(self):
        self.seed, self.bare, self.wt = (os.path.join(self.home, n) for n in ("seed", "origin.git", "wt"))
        os.makedirs(self.seed)
        git(self.seed, "init", "-q", "-b", "main")
        self._identity(self.seed)
        _write(os.path.join(self.seed, "a.txt"), "base\n")
        git(self.seed, "add", "a.txt")
        git(self.seed, "commit", "-qm", "base")
        git(self.seed, "branch", "develop")
        subprocess.run(["git", "clone", "-q", "--bare", self.seed, self.bare], check=True, capture_output=True)
        subprocess.run(["git", "clone", "-q", self.bare, self.wt], check=True, capture_output=True)
        self._identity(self.wt)
        git(self.wt, "config", "remote.origin.url", TRIP_URL)
        git(self.wt, "config", f"url.{self.bare}.insteadOf", TRIP_URL)
        git(self.wt, "checkout", "-qb", BRANCH)
        _write(os.path.join(self.wt, "b.txt"), "work\n")
        git(self.wt, "add", "b.txt")
        git(self.wt, "commit", "-qm", "work")
        self.head = git(self.wt, "rev-parse", "HEAD")

    def _identity(self, repo):
        git(repo, "config", "user.email", EMAIL)
        git(repo, "config", "user.name", "Leon")

    # ── fixture 寫入 ──
    def job(self, jid, worktree):
        _write(os.path.join(self.home, ".claude", "jobs", jid, "state.json"),
               json.dumps({"worktreePath": worktree, "name": "測試貓"}))

    def intent(self, jid, expect, require=()):
        path = os.path.join(self.home, ".claude", "dispatch-intent.json")
        book = json.load(open(path)) if os.path.exists(path) else {}
        book[jid] = {"slug": "k2", "expect": list(expect), "require": list(require)}
        _write(path, json.dumps(book, ensure_ascii=False))

    def claims(self, *rows):
        _write(os.path.join(self.wt, "CLAIMS.jsonl"), "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))

    def act(self, action, **fields):
        base = {"action": action, "repo": "example-org/example-repo", "branch": BRANCH,
                "head_sha": self.head, "claims_ref": "CLAIMS.jsonl"}
        return {**base, **fields}

    def na(self, *actions):
        _write(os.path.join(self.wt, "NEXT_ACTION.json"), json.dumps({"version": 1, "actions": list(actions)}))

    def report_claim(self):
        return {"kind": "file_exists", "path": self.report}

    def pre_push_claims(self):
        """推送前必然不符的三類（任務點名的那三種）。"""
        return [{"kind": "no_unpushed", "path": self.wt},
                {"kind": "commit_on_remote", "sha": self.head},
                {"kind": "blob_equal", "a": f"origin/{BRANCH}:b.txt", "b": "HEAD:b.txt"}]

    def agents(self, *rows):
        _write(os.path.join(self.fix, "agents.json"),
               json.dumps([{"kind": "background", "id": i, "state": s, "name": i} for i, s in rows]))

    def record(self, jid, status, age=0):
        path = os.path.join(self.home, ".claude", "dispatch-verify", f"{jid}.json")
        _write(path, json.dumps({"job": jid, "status": status, "at_epoch": time.time() - age}))

    def close_job(self, jid):
        _write(os.path.join(self.home, ".claude", "dispatch-closed.json"), json.dumps({jid: {"reason": "人看過"}}))

    # ── 執行 ──
    def env(self, **extra):
        path = os.pathsep.join([self.bin, os.path.dirname(shutil.which("python3")),
                                "/usr/bin", "/bin", "/usr/sbin", "/sbin"])
        env = {"HOME": self.home, "FIX": self.fix, "LANG": "en_US.UTF-8", "PATH": path,
               "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0", "K2_VERIFY_RETRY_DELAY": "0",
               "HWMON_PY": self.hwmon,
               # 第 1a 期：task.py 從這裡 import event_bus；匯流與 spool 落在暫存 HOME 的 ~/.claude/ 底下
               "ORCH_MAIL_LIB": os.path.normpath(os.path.join(HERE, os.pardir, "orchestrator"))}
        for tool in ("gh", "claude"):
            if shutil.which(tool, path=path) != os.path.join(self.bin, tool):
                raise SystemExit(f"中止：{tool} 沒有解析到 stub")
        return {**env, **extra}

    def py(self, *args, stdin=None, **extra):
        proc = subprocess.run([sys.executable, *args], cwd=self.skill, env=self.env(**extra),
                              input=stdin, capture_output=True, text=True, timeout=120)
        return proc.returncode, proc.stdout, proc.stderr

    def gate(self):
        rc, out, err = self.py(os.path.join(self.skill, "next_action.py"), "check", JID)
        try:
            return rc, json.loads(out)
        except ValueError:
            raise AssertionError(f"next_action 輸出不是 JSON（rc={rc}）：{out[-300:]} {err[-300:]}")

    def hook(self, session_id=JID + "-0000-4000-8000-000000000000", sync=True):
        payload = json.dumps({"session_id": session_id})
        extra = {"K2_AUTO_VERIFY_SYNC": "1"} if sync else {}
        return self.py(os.path.join(self.skill, "auto_verify.py"), "hook", stdin=payload, **extra)

    def read_record(self, jid=JID):
        path = os.path.join(self.home, ".claude", "dispatch-verify", f"{jid}.json")
        return json.load(open(path)) if os.path.exists(path) else None

    def admit(self):
        code = ("import capacity, json\nok, why, snap = capacity.admit()\n"
                "print(json.dumps({'ok': ok, 'why': why, 'quar': snap['quarantined'],"
                " 'occupied': snap['occupied_count']}, ensure_ascii=False))")
        rc, out, err = self.py("-c", code)
        if rc != 0:
            raise AssertionError(f"capacity 出錯：{err[-400:]}")
        return json.loads(out)

    def dispatch(self, *args):
        proc = subprocess.run(["bash", os.path.join(self.skill, "dispatch.sh"), *args],
                              env=self.env(), capture_output=True, text=True, timeout=120)
        return proc.returncode, proc.stdout + proc.stderr

    def close(self):
        shutil.rmtree(self.home, ignore_errors=True)


def rule(result, name):
    hits = [r for r in result["rules"] if r["rule"] == name]
    assert hits, f"沒有規則 {name}：{[r['rule'] for r in result['rules']]}"
    return hits[0]


CASES = []


def case(name):
    def wrap(fn):
        CASES.append((name, fn))
        return fn
    return wrap


# ── 閘門 ─────────────────────────────────────────────────────
@case("G1 閘門：純推送前類不符（no_unpushed／commit_on_remote／origin blob_equal）→ 不擋，延後並要求重驗")
def _(w):
    w.claims(w.report_claim(), *w.pre_push_claims())
    w.na(w.act("push"))
    rc, res = w.gate()
    r = rule(res, "A1.verify")
    assert r["ok"] is True, f"A1.verify 應放行：{r}"
    assert sorted(d["kind"] for d in res["deferred_claims"]) == ["blob_equal", "commit_on_remote", "no_unpushed"], res["deferred_claims"]
    assert res["summary"] == "ready" and rc == 0, f"應 ready：{res['summary']} {[x for x in res['rules'] if x['ok'] is not True]}"
    assert any("[reverify]" in s for s in res["steps"]), f"延後了卻沒要求動作後重驗：{res['steps']}"


@case("G2 閘門：推送前類＋一條真失敗（產物不存在）→ 擋")
def _(w):
    w.claims(w.report_claim(), *w.pre_push_claims(), {"kind": "file_exists", "path": w.home + "/lab/沒寫.md"})
    w.na(w.act("push"))
    rc, res = w.gate()
    r = rule(res, "A1.verify")
    assert r["ok"] is False and "不可延後" in r["evidence"] and "file_exists" in r["evidence"], r
    assert res["summary"] == "blocked" and rc == 1, res["summary"]


@case("G3 閘門：worker 自標「推送前類」的標記無效（file_exists 帶 reach/deferrable 欄位仍擋）")
def _(w):
    w.claims(w.report_claim(), *w.pre_push_claims(),
             {"kind": "file_exists", "path": w.home + "/lab/沒寫.md", "reach": "other-reachable",
              "deferrable": True, "pre_push": True, "class": "other"})
    w.na(w.act("push"))
    rc, res = w.gate()
    assert rule(res, "A1.verify")["ok"] is False and res["summary"] == "blocked", rule(res, "A1.verify")


@case("G3b 閘門：改名成推送前類的述詞也混不過（no_unpushed 指向別的 repo、blob_equal 兩側都本地）")
def _(w):
    other = os.path.join(w.home, "other")
    subprocess.run(["git", "clone", "-q", w.bare, other], check=True, capture_output=True)
    w._identity(other)
    _write(os.path.join(other, "c.txt"), "x\n")
    git(other, "add", "c.txt")
    git(other, "commit", "-qm", "local only")
    w.claims(w.report_claim(), {"kind": "no_unpushed", "path": other},
             {"kind": "blob_equal", "a": "main:a.txt", "b": "HEAD:b.txt"})
    w.na(w.act("push"))
    rc, res = w.gate()
    r = rule(res, "A1.verify")
    assert r["ok"] is False and "no_unpushed" in r["evidence"] and "blob_equal" in r["evidence"], r


@case("G4 閘門：沒有排定 push（只剩 open_pr）時 no_unpushed 不符 → 擋")
def _(w):
    w.claims(w.report_claim(), {"kind": "no_unpushed", "path": w.wt})
    w.na(w.act("open_pr", base="develop"))
    rc, res = w.gate()
    r = rule(res, "A1.verify")
    assert r["ok"] is False and "沒有排定 push" in r["evidence"], r


@case("G5 閘門：派工指定的產物沒列 → 擋（缺項不可延後）")
def _(w):
    w.claims(*w.pre_push_claims())
    w.na(w.act("push"))
    rc, res = w.gate()
    r = rule(res, "A1.verify")
    assert r["ok"] is False and "必備宣稱沒列" in r["evidence"], r


@case("G6 閘門：全符 → ready、沒有延後、沒有重驗步驟")
def _(w):
    w.claims(w.report_claim(), {"kind": "blob_equal", "a": "HEAD:b.txt", "b": f"{w.head}:b.txt"})
    w.na(w.act("push"))
    rc, res = w.gate()
    assert res["summary"] == "ready" and not res["deferred_claims"], res
    assert not any("[reverify]" in s for s in res["steps"]), res["steps"]


# ── 收工自動 verify ───────────────────────────────────────────
@case("V1 收工自動 verify：Stop hook 觸發 → 寫入 job 記錄（fail、隔離）＋稽核行")
def _(w):
    w.claims({"kind": "file_exists", "path": w.home + "/lab/沒寫.md"})
    rc, out, err = w.hook()
    assert rc == 0, f"hook 不得擋收工：rc={rc} {err}"
    rec = w.read_record()
    assert rec and rec["status"] == "fail" and rec["quarantined"] is True and rec["trigger"] == "stop-hook", rec
    log = open(os.path.join(w.home, ".claude", "dispatch-verify", "log.jsonl")).read()
    assert JID in log and "fail" in log, log


@case("V1b 收工自動 verify：全符 → pass、不隔離")
def _(w):
    w.claims(w.report_claim())
    w.hook()
    rec = w.read_record()
    assert rec and rec["status"] == "pass" and rec["quarantined"] is False, rec


@case("V2 收工自動 verify：預設背景模式 → hook 立即返回，記錄隨後寫回")
def _(w):
    w.claims({"kind": "file_exists", "path": w.home + "/lab/沒寫.md"})
    start = time.time()
    rc, out, err = w.hook(sync=False)
    assert rc == 0 and time.time() - start < 10, (rc, err)
    for _ in range(100):
        rec = w.read_record()
        if rec and rec["status"] != "running":
            break
        time.sleep(0.2)
    assert rec and rec["status"] == "fail", f"背景驗證沒寫回：{rec}"


@case("V3 收工自動 verify：inbox 有未讀（deliver-inbox 會讓它續跑）→ 這一輪不驗")
def _(w):
    w.claims(w.report_claim())
    _write(os.path.join(w.home, ".claude", "jobs", JID, "inbox", "m1.md"), "orchestrator 的話")
    w.hook()
    assert w.read_record() is None, w.read_record()


@case("V4 收工自動 verify：遠端類不符重驗一次；本地類不符不重驗")
def _(w):
    w.claims(w.report_claim(), {"kind": "no_unpushed", "path": w.wt})
    w.hook()
    rec = w.read_record()
    assert rec and len(rec["runs"]) == 2, f"遠端類不符應重驗一次：{rec and rec['runs']}"
    w.claims({"kind": "file_exists", "path": w.home + "/lab/沒寫.md"})
    w.hook()
    rec = w.read_record()
    assert rec and len(rec["runs"]) == 1, f"本地類不重驗：{rec['runs']}"


@case("V5 收工自動 verify：只剩推送前類不符且排了 push → deferred、不隔離")
def _(w):
    w.claims(w.report_claim(), *w.pre_push_claims())
    w.na(w.act("push"))
    w.hook()
    rec = w.read_record()
    assert rec and rec["status"] == "deferred" and rec["quarantined"] is False, rec


@case("V6 收工自動 verify：沒有 CLAIMS → no_claims 隔離；非 job 的 session → 不寫任何東西")
def _(w):
    w.hook()
    rec = w.read_record()
    assert rec and rec["status"] == "no_claims" and rec["quarantined"] is True, rec
    rc, out, err = w.hook(session_id="99999999-aaaa")
    assert rc == 0 and w.read_record("99999999") is None


# ── 容量 ─────────────────────────────────────────────────────
@case("C1 容量：1 支在跑＋1 支驗不過（已收工）＝ 滿載（上限 2）→ 拒派；對照：沒有隔離時放行")
def _(w):
    w.agents(("11111111", "working"), (JID, "done"))
    got = w.admit()
    assert got["ok"] is True, f"對照組：沒有隔離記錄時應放行：{got}"
    w.record(JID, "fail")
    got = w.admit()
    assert got["ok"] is False and "隔離" in got["why"] and got["occupied"] == 2, got


@case("C2 容量：人工結案（--close）→ 釋放")
def _(w):
    w.agents(("11111111", "working"), (JID, "done"))
    w.record(JID, "fail")
    assert w.admit()["ok"] is False
    w.close_job(JID)
    got = w.admit()
    assert got["ok"] is True and not got["quar"], got


@case("C3 容量：之後的自動 verify 轉為 pass／deferred → 釋放")
def _(w):
    w.agents(("11111111", "working"), (JID, "done"))
    w.record(JID, "no_claims")
    assert w.admit()["ok"] is False
    w.record(JID, "deferred")
    assert w.admit()["ok"] is True


@case("C4 容量：還在 working／blocked 的不算隔離（working 已算 busy；blocked 歸評審頻寬那道）")
def _(w):
    w.agents(("11111111", "working"), (JID, "blocked"))
    w.record(JID, "fail")
    got = w.admit()
    assert got["ok"] is True and not got["quar"], got


@case("C5 容量：背景驗證寫了 running 卻逾時未寫回 → 隔離；剛開始的 running 不算")
def _(w):
    w.agents(("11111111", "working"), (JID, "done"))
    w.record(JID, "running", age=60)
    assert w.admit()["ok"] is True
    w.record(JID, "running", age=3 * 3600)
    got = w.admit()
    assert got["ok"] is False and "逾時" in got["why"], got


# ── v1 dispatch.sh ───────────────────────────────────────────
def _prompt(w):
    path = os.path.join(w.home, "prompt.md")
    _write(path, "任務\n")
    return path


def _bg_calls(w):
    try:
        return [l for l in open(os.path.join(w.fix, "claude.log")) if l.startswith("--bg")]
    except OSError:
        return []


@case("D1 v1 dispatch.sh：沒有 --expect → 拒派（含 --force），claude --bg 從未被叫")
def _(w):
    for extra in ([], ["--force"]):
        rc, out = w.dispatch("k2-slug", "貓", _prompt(w), *extra)
        assert rc == 2 and "沒有 --expect，拒絕派發" in out, (rc, out[-400:])
    assert not _bg_calls(w), _bg_calls(w)


@case("D2 v1 dispatch.sh：帶 --expect → 派出，intent 記下 expect")
def _(w):
    w.agents()
    rc, out = w.dispatch("k2-slug", "貓", _prompt(w), "--expect", "/abs/REPORT.md")
    assert rc == 0 and _bg_calls(w), (rc, out[-400:])
    book = json.load(open(os.path.join(w.home, ".claude", "dispatch-intent.json")))
    assert book.get("5eed5eed", {}).get("expect") == ["/abs/REPORT.md"], book


@case("D9 dispatch.sh：config models.worker 有值 → claude --bg 帶 --model；空字串 → 不帶，沿用使用者層（§5.5 第 8 項）")
def _(w):
    w.agents()
    rc, out = w.dispatch("k2-m0", "貓", _prompt(w), "--expect", "/abs/REPORT.md")
    assert rc == 0 and _bg_calls(w) and "--model" not in _bg_calls(w)[-1], (rc, out[-300:], _bg_calls(w))
    path = os.path.join(w.skill, "config.json")
    data = json.load(open(path))
    data["models"] = {**data.get("models", {}), "worker": "claude-sonnet-5-5"}
    json.dump(data, open(path, "w"))
    rc, out = w.dispatch("k2-m1", "貓", _prompt(w), "--expect", "/abs/REPORT.md")
    assert rc == 0 and "--model claude-sonnet-5-5" in _bg_calls(w)[-1], (rc, out[-300:], _bg_calls(w)[-1:])
    data["models"]["worker"] = "bad model; rm -rf"
    json.dump(data, open(path, "w"))
    before = len(_bg_calls(w))
    rc, out = w.dispatch("k2-m2", "貓", _prompt(w), "--expect", "/abs/REPORT.md")
    assert rc != 0 and len(_bg_calls(w)) == before and "model" in out, (rc, out[-300:])


@case("D3 v1 dispatch.sh：滿載排隊 → 佇列項帶 intent 與必備宣稱段落")
def _(w):
    w.agents(("11111111", "working"), ("22222222", "working"))
    rc, out = w.dispatch("k2-q", "貓", _prompt(w), "--expect", "/abs/REPORT.md")
    item = json.load(open(os.path.join(w.home, ".claude", "dispatch-queue", "k2-q.json")))
    assert item["intent"].get("expect") == ["/abs/REPORT.md"], item.get("intent")
    assert "必須包含以下項目" in item["prompt"], item["prompt"][-200:]


def _bus(w):
    return os.path.join(w.home, ".claude", "event-bus.sqlite3")


def _task_show(w, tid):
    rc, out, err = w.py(os.path.join(w.skill, "task.py"), "show", tid, "--json")
    assert rc == 0, (rc, out[-300:], err[-300:])
    return json.loads(out)


@case("D5 v1 dispatch.sh＋DISPATCH_TASKS=1：派工前寫 task.created、派出後 task.attempt；intent 帶 task id（task.verified 在 test_task.py 的 AutoVerifyHookTest）")
def _(w):
    w.agents()
    proc = subprocess.run(["bash", os.path.join(w.skill, "dispatch.sh"), "k2-t", "貓", _prompt(w),
                           "--expect", "/abs/REPORT.md", "--require", "pr_state"],
                          env=w.env(DISPATCH_TASKS="1"), capture_output=True, text=True, errors="replace", timeout=120)
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0 and _bg_calls(w), (proc.returncode, out[-400:])
    book = json.load(open(os.path.join(w.home, ".claude", "dispatch-intent.json")))
    tid = book.get("5eed5eed", {}).get("task", "")
    assert tid.startswith("t-"), book
    got = _task_show(w, tid)
    assert [e["kind"] for e in got["events"]] == ["task.created", "task.attempt"], got["events"]
    assert got["session"] == "5eed5eed" and got["state"] == "running", got


@case("D10 attempt id（PLAN-P1 PR-1）：同一個 attempt id 出現在 intent、task.attempt、eval dispatch 事件；同一任務再派一次是 .2")
def _(w):
    w.agents()
    eval_dir = os.path.join(w.home, ".claude", "skills", "eval")
    os.makedirs(eval_dir, exist_ok=True)
    shutil.copy(os.path.join(os.path.dirname(HERE), "eval", "events.py"), eval_dir)
    events_file = os.path.join(w.home, "dispatch_events.jsonl")
    env = w.env(DISPATCH_TASKS="1", DISPATCH_EVENTS_PATH=events_file)
    proc = subprocess.run(["bash", os.path.join(w.skill, "dispatch.sh"), "k2-a", "貓", _prompt(w), "--expect", "/abs/R.md"],
                          env=env, capture_output=True, text=True, errors="replace", timeout=120)
    assert proc.returncode == 0, (proc.returncode, (proc.stdout + proc.stderr)[-400:])
    intent = json.load(open(os.path.join(w.home, ".claude", "dispatch-intent.json")))["5eed5eed"]
    tid, aid = intent.get("task", ""), intent.get("attempt", "")
    assert aid == f"{tid}.1", intent
    import sqlite3
    db = sqlite3.connect(_bus(w))
    (payload,) = db.execute("SELECT payload FROM events WHERE kind='task.attempt' AND stream=?", (f"task:{tid}",)).fetchone()
    db.close()
    payload = json.loads(payload)
    assert (payload.get("attempt_id"), payload.get("launcher")) == (aid, "dispatch.sh"), payload
    dispatch_events = [json.loads(l) for l in open(events_file) if '"dispatch"' in l]
    assert dispatch_events and dispatch_events[-1]["detail"]["attempt"] == aid, dispatch_events
    rc, out, err = w.py(os.path.join(w.skill, "attempts.py"), "mint", "--session", "abcdef01", "--task", tid)
    assert (rc, out.strip()) == (0, f"{tid}.2"), (rc, out, err)


@case("D11 去重（PLAN-P1 PR-2）：滿載時同一件事重派三次 → 只有一個 task.created，佇列項帶同一個 task id")
def _(w):
    w.agents(("11111111", "working"), ("22222222", "working"))
    for _ in range(3):
        proc = subprocess.run(["bash", os.path.join(w.skill, "dispatch.sh"), "k2-dup", "貓", _prompt(w),
                               "--expect", "/abs/REPORT.md"],
                              env=w.env(DISPATCH_TASKS="1"), capture_output=True, text=True, errors="replace", timeout=120)
        assert proc.returncode == 0 and "已排隊" in proc.stdout, (proc.returncode, (proc.stdout + proc.stderr)[-300:])
    import sqlite3
    db = sqlite3.connect(_bus(w))
    created = db.execute("SELECT entity FROM events WHERE kind='task.created'").fetchall()
    db.close()
    item = json.load(open(os.path.join(w.home, ".claude", "dispatch-queue", "k2-dup.json")))
    assert len(created) == 1 and item["intent"]["task"] == created[0][0][5:], (created, item["intent"])


@case("D6 v1 dispatch.sh＋DISPATCH_TASKS=1：匯流不可寫 → 拒派、claude --bg 從未被叫；DISPATCH_TASKS 未設 → 零匯流寫入")
def _(w):
    w.agents()
    blocked = os.path.join(w.home, "ro")
    os.makedirs(blocked)
    os.chmod(blocked, 0o500)
    try:
        proc = subprocess.run(["bash", os.path.join(w.skill, "dispatch.sh"), "k2-t", "貓", _prompt(w),
                               "--expect", "/abs/REPORT.md"],
                              env=w.env(DISPATCH_TASKS="1", EVENT_BUS_DB=os.path.join(blocked, "bus.sqlite3")),
                              capture_output=True, text=True, errors="replace", timeout=120)
    finally:
        os.chmod(blocked, 0o700)
    out = proc.stdout + proc.stderr
    assert proc.returncode == 2 and "拒絕派發" in out, (proc.returncode, out[-400:])
    assert not _bg_calls(w), _bg_calls(w)
    rc, out = w.dispatch("k2-off", "貓", _prompt(w), "--expect", "/abs/REPORT.md")
    assert rc == 0 and _bg_calls(w), (rc, out[-300:])
    assert not os.path.exists(_bus(w)), "旗標關閉時不應建立匯流檔"


@case("D7 v1 dispatch.sh：旗標檔 ~/.claude/dispatch-tasks.on 開啟 task 事件；DISPATCH_TASKS=0 明示關閉優先於旗標檔")
def _(w):
    w.agents()
    flag = os.path.join(w.home, ".claude", "dispatch-tasks.on")
    _write(flag, "")
    proc = subprocess.run(["bash", os.path.join(w.skill, "dispatch.sh"), "k2-off", "貓", _prompt(w),
                           "--expect", "/abs/REPORT.md"], env=w.env(DISPATCH_TASKS="0"),
                          capture_output=True, text=True, errors="replace", timeout=120)
    assert proc.returncode == 0 and not os.path.exists(_bus(w)), (proc.returncode, (proc.stdout + proc.stderr)[-300:])
    rc, out = w.dispatch("k2-on", "貓", _prompt(w), "--expect", "/abs/REPORT.md")
    assert rc == 0 and "任務 t-" in out and os.path.exists(_bus(w)), (rc, out[-300:])


@case("D8 dispatch.sh 從 release 跑：用自己所在的目錄（不是寫死的 ~/.claude/skills/dispatch），私有契約層從 shared/dispatch 讀")
def _(w):
    w.agents()
    chill = os.path.join(w.home, ".chill-work")
    rel = os.path.join(chill, "releases", "0.0.1+aaaaaaaaaaaa", "dispatch")
    shared = os.path.join(chill, "shared", "dispatch")
    os.makedirs(os.path.dirname(rel))
    shutil.move(w.skill, rel)                                   # ~/.claude/skills/dispatch 從此不存在
    os.makedirs(shared)
    shutil.copy(os.path.join(rel, "config.json"), os.path.join(shared, "config.json"))
    _write(os.path.join(shared, "worker-contract.local.md"), "PRIVATE-LAYER-MARKER\n")
    proc = subprocess.run(["bash", os.path.join(rel, "dispatch.sh"), "k2-rel", "貓", _prompt(w),
                           "--expect", "/abs/REPORT.md"], env=w.env(CHILL_HOME=chill),
                          capture_output=True, text=True, errors="replace", timeout=120)
    out = proc.stdout + proc.stderr
    assert proc.returncode == 0 and _bg_calls(w), (proc.returncode, out[-400:])
    assert "PRIVATE-LAYER-MARKER" in open(os.path.join(w.fix, "claude.log")).read(), "私有契約層沒有附進 prompt"
    assert not os.path.exists(w.skill)


@case("D4 v1 dispatch.sh：settings 少了收工 hook → 派發拒絕；--wake 等非派發指令不受影響（頂層 VALIDATE 不含這條）")
def _(w):
    tpl = os.path.join(w.skill, "worker-settings.template.json")
    cfg = json.load(open(tpl))
    for group in cfg["hooks"]["Stop"]:
        group["hooks"] = [h for h in group["hooks"] if "auto_verify.py" not in h.get("command", "")]
    _write(tpl, json.dumps(cfg))
    w.agents()
    rc, out = w.dispatch("k2-slug", "貓", _prompt(w), "--expect", "/abs/REPORT.md")
    assert rc == 2 and "auto_verify.py hook" in out and not _bg_calls(w), (rc, out[-400:])
    rc, out = w.dispatch("--status")
    assert "auto_verify.py hook" not in out, f"非派發指令被收工 hook 檢查擋住：{out[-300:]}"


# ── 執行 ─────────────────────────────────────────────────────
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


def _read(name):
    with open(os.path.join(HERE, name)) as handle:
        return handle.read()


SOURCES = {name: _read(name) for name in SKILL_FILES}

# 負對照：(說明, [(檔名, 原字串, 拿掉改動後)], 必須變紅的案例, 必須仍綠的案例)
_TRUST_FLAG = ("next_action.py", '    if reach_class(row, worktree) != "other":\n        return False, "self-reachable',
               '    if row.get("deferrable"):\n        return True, "worker 自標"\n'
               '    if reach_class(row, worktree) != "other":\n        return False, "self-reachable')
_ECHO_FLAG = ("verify.py", '_ECHO_FIELDS = ("path", "a", "b", "sha", "pr", "state", "repo", "pattern", "min_bytes")',
              '_ECHO_FIELDS = ("path", "a", "b", "sha", "pr", "state", "repo", "pattern", "min_bytes", "deferrable")')
MUTATIONS = [
    ("閘門不延後（拿掉 K-2 閘門修正）", [("next_action.py", "        if can:\n", "        if False:\n")], {"G1"}, set()),
    ("閘門回到只看 rc（不讀逐條結果）",
     [("next_action.py", "    if doc is not None and worktree and actions is not None:", "    if False:")], {"G1"}, set()),
    ("延後不看排定動作（no_unpushed 不驗 push／path）",
     [("next_action.py", 'ok = bool(pushes) and _same_path(row.get("path", ""), worktree)', "ok = True")], {"G3b", "G4"}, set()),
    # 「worker 自標無效」靠兩層：verify 只白名單轉出欄位、閘門只看 kind。兩層都拿掉才是完整的洞；
    # 各拿一層時 G3 必須仍綠——證明兩層是各自獨立的防線，不是只有一層在撐。
    ("信 worker 自標（閘門採信＋verify 轉出，兩層都拿掉）", [_TRUST_FLAG, _ECHO_FLAG], {"G3"}, set()),
    ("只拿掉閘門那層（verify 仍不轉出標記）", [_TRUST_FLAG], set(), {"G3"}),
    ("只拿掉 verify 那層（閘門仍只看 kind）", [_ECHO_FLAG], set(), {"G3"}),
    ("缺項也可延後", [("next_action.py", '    if doc.get("missing"):', "    if False:")], {"G5"}, set()),
    ("延後了不要求重驗",
     [("next_action.py", "    if deferred:\n        # 延後不是通過", "    if False:\n        # 延後不是通過")], {"G1"}, set()),
    ("hook 不跑 verify", [("auto_verify.py", '        run(jid, trigger="stop-hook")\n', "        pass\n")],
     {"V1", "V1b", "V6"}, set()),
    ("背景模式不啟動",
     [("auto_verify.py", "    (spawn or subprocess.Popen)(", "    (spawn or (lambda *a, **k: None))(")], {"V2"}, set()),
    ("不管 inbox 續跑", [("auto_verify.py", "    if _inbox_pending(jid):", "    if False:")], {"V3"}, set()),
    # K-2b：run() 多了 retry 參數、classify 多了 awaiting_ci，錨點跟著換（突變的意思不變）
    ("不重驗", [("auto_verify.py", "if retry and status not in (PASS, NO_CLAIMS) and _needs_retry(doc):", "if False:")],
     {"V4"}, set()),
    ("自動 verify 不認延後", [("auto_verify.py", "else DEFERRED if deferred else PASS", "else PASS")], {"V5"}, set()),
    ("隔離不佔額度", [("capacity.py", '    quar = [q for q in quarantined(rows) if q["id"] not in orch]', "    quar = []")],
     {"C1", "C2", "C3", "C5"}, set()),
    ("結案不釋放", [("capacity.py", "        if jid in closed or not (", "        if not (")], {"C2"}, set()),
    ("收工判定不看狀態（working／blocked 也算隔離）",
     [("capacity.py", "        if rows is not None and jid in state and state[jid] not in _FINISHED:", "        if False:")],
     {"C4"}, set()),
    ("running 逾時不算", [("capacity.py", "RUNNING_STALE_SECONDS = 30 * 60", "RUNNING_STALE_SECONDS = 10 ** 9")], {"C5"}, set()),
    ("v1 不要求 --expect", [("dispatch.sh", "if [ ${#EXPECT[@]} -eq 0 ]; then", "if false; then")], {"D1"}, set()),
    ("v1 派發不驗收工 hook",
     [("dispatch.sh", '_require_verify_hook || { echo "worker-settings.json 無效，拒絕派發。" >&2; exit 2; }\n\nINTENT_JSON=',
       ': # removed\n\nINTENT_JSON=')], {"D4"}, set()),
    ("v1 排隊不帶 intent",
     [("dispatch.sh", "                 intent=json.loads(sys.argv[4]))", "                 intent=None)")], {"D3"}, set()),
]


def _apply(sources, edits):
    out = dict(sources)
    for fname, old, new in edits:
        assert out[fname].count(old) == 1, f"負對照錨點不唯一或不存在：{fname} {old[:50]!r}（{out[fname].count(old)} 次）"
        out[fname] = out[fname].replace(old, new)
    return out


def run_mutations():
    bad = 0
    for desc, edits, want_red, want_green in MUTATIONS:
        caught = run_cases(_apply(SOURCES, edits), only=want_red | want_green, quiet=True)
        missed = want_red - set(caught)
        leaked = want_green & set(caught)
        bad += bool(missed or leaked)
        if want_red:
            print(f"  {'✅ 變紅' if not missed else '❌ 仍綠'} 拿掉「{desc}」→ 紅：{sorted(caught)}"
                  + (f"，預期卻沒紅：{sorted(missed)}" if missed else ""))
        else:
            print(f"  {'✅ 仍綠' if not leaked else '❌ 變紅'} 拿掉「{desc}」→ {sorted(want_green)} 應仍綠"
                  + (f"，卻紅了：{sorted(leaked)}" if leaked else ""))
        for key in sorted(caught):
            print(f"       {key}: {caught[key][:220]}")
    return bad, len(MUTATIONS)


if __name__ == "__main__":
    failed = run_cases(SOURCES)
    print(f"\n{len(CASES) - len(failed)}/{len(CASES)} 通過")
    survived = 0
    if "--mutate" in sys.argv:
        print("\n負對照（拿掉改動，對應案例必須變紅）：")
        survived, total = run_mutations()
        print(f"\n{total - survived}/{total} 負對照符合預期")
    sys.exit(1 if failed or survived else 0)
