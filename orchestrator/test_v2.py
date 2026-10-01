#!/usr/bin/env python3
"""orchestrator v2 迴歸測試。

**這支的存在理由不是「覆蓋率」，是偵測器射程。**

v2 有兩個指令在真實環境下回「零命中」：

    orch.sh --projects --scan   →  沒登記的 repo 0 個
    orch.sh --control           →  沒有 set point 越線

零命中有兩種可能：真的沒有，或**偵測器根本不會響**。這兩者在畫面上長得一模一樣。
所以每一個零命中的宣稱，下面都有一個對照組：餵它一個已知會命中的情況，
確認它真的響。沒有對照組的零命中不得當成證據。

跑法：python3 ~/orchestrator/test_v2.py
"""
import atexit
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

sys.path[:] = [p for p in sys.path if p not in ("", ".", os.getcwd())]
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import config          # noqa: E402

# ─────────────────────────────────────────────────────────────────────
# 密封 fixture —— 在 import 其他模組**之前**把 config 指到暫存檔。
#
# 這支的對照組（拿掉專案 → unregistered、登記錯 base → branch_drift、constrain/stop
# 標成未啟用）都在對「登記表＋實體 repo 的實況」下斷言。若靠機器上恰好存在的
# config.json 與 repo，換一台（CI）就全紅。所以自己搭一份暫存 config ＋ 兩個帶
# origin/HEAD 的暫存 git repo，斷言才與環境無關。只碰 config 的 _PATH／_cache 與
# import 時算好的相容常數，不改任何 production 邏輯。
# ─────────────────────────────────────────────────────────────────────
_FIX_BASE = tempfile.mkdtemp(prefix="v2fix-")
atexit.register(lambda: shutil.rmtree(_FIX_BASE, ignore_errors=True))

_GIT_ENV = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}


def _git_fix(*args, cwd=None):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, env=_GIT_ENV)


def _make_repo(path, branch, url):
    """搭一個帶 origin/HEAD 的真 git repo。projects.scan 用 `.git` 是否為目錄分辨
    repo／worktree；base 與 branch_drift 的實況從 refs/remotes/origin/HEAD 讀。"""
    os.makedirs(path, exist_ok=True)
    _git_fix("init", "-q", path)
    with open(os.path.join(path, "README.md"), "w") as handle:
        handle.write("fixture\n")
    _git_fix("add", "-A", cwd=path)
    _git_fix("commit", "-qm", "init", cwd=path)
    _git_fix("branch", "-M", branch, cwd=path)
    _git_fix("remote", "add", "origin", url, cwd=path)
    _git_fix("update-ref", f"refs/remotes/origin/{branch}", "HEAD", cwd=path)
    _git_fix("symbolic-ref", "refs/remotes/origin/HEAD",
             f"refs/remotes/origin/{branch}", cwd=path)
    return path


# example-repo：預設專案，base=main（對照組 C 會把它登記成錯的 base 看 drift 響）。
# example-auth：巢狀路徑（測最長前綴）、base=master（≠origin/main，證明 v1 會給錯）、
#               無 hotfix 線（測 hotfix_base 明講不適用）。
_REPO_ROOT = _make_repo(os.path.join(_FIX_BASE, "example-repo"), "main",
                        "git@github.com:example-org/example-repo.git")
_AUTH_ROOT = _make_repo(os.path.join(_FIX_BASE, "example", "auth", "example-auth"), "master",
                        "git@github.com:example-org/example-auth.git")
_STATE_DIR = os.path.join(_FIX_BASE, "state")

_FIX_CONFIG = {
    "_version": 2,
    "default_project": "example-repo",
    "repo": {},
    "v1": {"lib_dir": ""},
    "projects": {
        "example-repo": {"root": _REPO_ROOT, "slug": "example-org/example-repo",
                         "main_branch": "main", "dev_branch": "develop",
                         "hotfix_line": "hotfix/vX.Y.Z", "branch_owner": "example-org", "ci": {}},
        "example-auth": {"root": _AUTH_ROOT, "slug": "example-org/example-auth",
                         "main_branch": "master", "dev_branch": "develop",
                         "branch_owner": "example-org", "ci": {}},
    },
    "scan": {"roots": [_FIX_BASE], "max_depth": 6, "exclude_path_contains": []},
    "capacity": {"max_active_workers": 4, "max_awaiting_human": 8,
                 "load_ratio_ceiling": 2.0, "reserved_cores_for_orchestrator": 2,
                 "worker_gomaxprocs": 2},
    "control": {"constrain": {"enabled": False},
                "steer": {"enabled": True, "cooldown_minutes": 15},
                "stop": {"enabled": False}},
    "deploy": {"approval_envs": []},
    "append_points": {"files": []},
    "hooks": {"watched_roots": [_REPO_ROOT]},
    "shared_state": {"intent": os.path.join(_STATE_DIR, "intent.json"),
                     "closed": os.path.join(_STATE_DIR, "closed.json"),
                     "active_marker": os.path.join(_STATE_DIR, "active")},
    "spawn_requests": {"auto_execute": False, "dir": os.path.join(_FIX_BASE, "requests")},
}

_FIX_CONFIG_PATH = os.path.join(_FIX_BASE, "config.json")
with open(_FIX_CONFIG_PATH, "w") as _handle:
    json.dump(_FIX_CONFIG, _handle)

config._PATH = _FIX_CONFIG_PATH
config._cache = None
# REPO / APPEND_POINTS / WATCHED_ROOTS 是 import 時算好的 module-level 常數；指到暫存
# config 後要在 import branch_rules **之前**重算，branch_rules.REPO 才會抓到一致的值。
config.REPO = os.path.expanduser(config.get("repo.root", ""))
config.APPEND_POINTS = frozenset(config.get("append_points.files", []))
config.WATCHED_ROOTS = tuple(config.get("hooks.watched_roots", []))

import projects        # noqa: E402
import branch_rules    # noqa: E402
import active          # noqa: E402

sys.path.insert(1, config.V1_LIB)
import control         # noqa: E402

PASS, FAIL = [], []


def check(name, ok, detail=""):
    (PASS if ok else FAIL).append(name)
    print(f"  {'✓' if ok else '✗'} {name}" + (f"\n      {detail}" if detail and not ok else ""))


def section(title):
    print(f"\n=== {title} ===")


def raises(fn, exc):
    """fn 是否拋出指定例外。拋別的例外算沒通過——「爆了」不等於「正確地拒絕」。"""
    try:
        fn()
        return False
    except exc:
        return True
    except Exception:
        return False


def no_writes(fn):
    """跑 fn 前後比對 v2 目錄與共用狀態檔的 mtime。有變就是寫了東西。"""
    watch = [os.path.join(HERE, f) for f in os.listdir(HERE)]
    watch += [config.shared_path(k) for k in ("intent", "closed", "active_marker")]
    before = {p: (os.path.getmtime(p) if os.path.exists(p) else None) for p in watch}
    fn()
    after = {p: (os.path.getmtime(p) if os.path.exists(p) else None) for p in watch}
    return before == after


# ---------------------------------------------------------------- config 別名
section("① projects 登記表取代單數 repo，repo.* 仍是別名")

table = config.projects()
check("登記表非空", len(table) >= 2, f"只有 {len(table)} 個")
check("repo.root 別名 == 預設專案的 root",
      config.get("repo.root") == table[config.default_project()]["root"],
      f"{config.get('repo.root')} != {table[config.default_project()]['root']}")
check("repo.slug 別名可解析", config.get("repo.slug") == table[config.default_project()]["slug"])
check("config.json 的 repo 區塊是空的（真值只有一份）",
      config.load().get("repo") == {},
      "repo 區塊有值 → 兩份真相，會漂移")
check("查無此專案拋 UnknownProject（**不** 靜默 fallback）",
      raises(lambda: config.project("no-such-project"), config.UnknownProject))
check("project_for_path 認得 worktree 底下的路徑",
      (config.project_for_path(
          os.path.join(table[config.default_project()]["root"], ".claude/worktrees/x")) or {}
       ).get("name") == config.default_project())
check("project_for_path 對登記表外的路徑回 None（不猜）",
      config.project_for_path("/tmp") is None)

# 最長前綴優先：~/example/auth/example-auth 不能被更短的前綴搶走
if "example-auth" in table:
    check("最長前綴優先（example-auth 不被別的 root 搶走）",
          (config.project_for_path(table["example-auth"]["root"]) or {}).get("name") == "example-auth")


# ------------------------------------------------------ branch_rules 去單例化
section("② branch_rules 去單例化（研究 §⑤階段 2 的真 bug）")

bases = {name: branch_rules.base_for("fix", project=name).get("base") for name in table}
check("每個專案都拿得到 base", all(bases.values()))
non_main = {n: b for n, b in bases.items() if b != "origin/main"}
check("至少有一個專案的 base 不是 origin/main（v1 會給錯）",
      len(non_main) > 0,
      "全部都是 origin/main → 這個測試證明不了 v1 有 bug")
print(f"      base 不是 origin/main 的：{json.dumps(non_main, ensure_ascii=False)}")
check("base 與登記表一致",
      all(bases[n] == f"origin/{table[n]['main_branch']}" for n in table))
check("base_for 對未登記專案拋錯，不 fallback",
      raises(lambda: branch_rules.base_for("fix", project="nope"), config.UnknownProject))
check("沒有 hotfix 線的專案，hotfix_base 明講不適用（不回假答案）",
      any(branch_rules.hotfix_base(n).get("ok") is False
          and "沒有 hotfix 線" in branch_rules.hotfix_base(n).get("reason", "")
          for n, s in table.items() if not s.get("hotfix_line")))
check("沒有保留前綴的專案，violations 回空（不套 example-repo 的規則）",
      all(branch_rules.violations(n) == []
          for n, s in table.items() if "hotfix/**" not in (s.get("reserved_branch_prefixes") or [])))
check("v1 相容 shim：branch_rules.REPO 仍在（借用的 board.py:26 需要）",
      getattr(branch_rules, "REPO", None) == config.REPO)


# ------------------------------------------- projects --scan 偵測器射程（對照組）
section("③ projects --scan 的偵測器射程 —— 零命中需要對照組")

real = projects.scan()
print(f"      真實環境：unregistered={len(real['unregistered'])} "
      f"worktrees={len(real['worktrees'])} missing={len(real['missing'])} drift={len(real['drift'])}")

# 對照組 A：把一個真的存在的專案從登記表拿掉 → 它必須出現在 unregistered
victim = "example-auth" if "example-auth" in table else sorted(table)[0]
_orig_projects = projects.config.projects
projects.config.projects = lambda: {k: v for k, v in table.items() if k != victim}
try:
    probed = projects.scan()
    hit = [u for u in probed["unregistered"] if os.path.realpath(u["path"])
           == os.path.realpath(table[victim]["root"])]
    check(f"對照組A：拿掉 {victim} 後，它出現在 unregistered", len(hit) == 1,
          f"unregistered={[u['path'] for u in probed['unregistered']]}")
finally:
    projects.config.projects = _orig_projects

# 對照組 B：登記一個不存在的 root → 必須出現在 missing
projects.config.projects = lambda: dict(table, ghost={
    "name": "ghost", "root": "/tmp/definitely-not-a-repo-" + str(os.getpid()),
    "main_branch": "main", "slug": "x/y"})
try:
    probed = projects.scan()
    check("對照組B：登記一個不存在的 root → 出現在 missing",
          any(m["name"] == "ghost" for m in probed["missing"]))
finally:
    projects.config.projects = _orig_projects

# 對照組 C：登記錯的 base → 必須出現在 drift
wrong = dict(table)
wrong[config.default_project()] = dict(table[config.default_project()],
                                       main_branch="definitely-not-the-default")
projects.config.projects = lambda: wrong
try:
    probed = projects.scan()
    check("對照組C：登記錯的 base → 出現在 drift（branch_drift）",
          any(d["branch_drift"] for d in probed["drift"]))
finally:
    projects.config.projects = _orig_projects

check("linked worktree 被歸到 worktrees 而非 unregistered（.git 是檔案）",
      all(os.path.isfile(os.path.join(w["path"], ".git")) for w in real["worktrees"]))
check("scan() 不寫任何檔案（只印不寫）", no_writes(lambda: projects.scan()))


# -------------------------------------------- control 偵測器射程（對照組）
section("④ control steer 的偵測器射程 —— 零命中需要對照組")

live_snap = control.capacity.snapshot()
live_result = control.evaluate(live_snap)
print(f"      真實環境：load_ratio={live_snap.get('load_ratio')} "
      f"awaiting={live_snap.get('awaiting_human')} → 計畫 {len(live_result['plan'])} 則")

over_load = dict(live_snap, load1=99.0, cores=10, load_ratio=9.9,
                 busy_workers=[{"id": "deadbeef", "name": "probe"}], busy_count=1)
fired = control._rule_load(over_load)
check("對照組D：load 9.9× → load 規則觸發", fired is not None)
check("對照組D：訊息點名了實際數字", fired and "9.9" in fired["body"])
check("對照組D：目標是 busy worker", fired and fired["targets"] == ["deadbeef"])

under = dict(live_snap, load_ratio=0.1)
check("負面：load 0.1× → load 規則不觸發", control._rule_load(under) is None)

over_wait = dict(live_snap, awaiting_human=999)
fired_w = control._rule_awaiting(over_wait)
check("對照組E：awaiting_human 999 → 評審頻寬規則觸發", fired_w is not None)
check("對照組E：訊息叫 worker 重新檢查在等的是什麼",
      fired_w and "自己選" in fired_w["body"])
check("負面：awaiting_human 0 → 不觸發",
      control._rule_awaiting(dict(live_snap, awaiting_human=0)) is None)

plan = control.evaluate(over_load)["plan"]
check("對照組F：越線時 evaluate() 產出計畫（非空）", len(plan) > 0)
check("對照組F：不存在的 session 被標成跳過，不是靜默投遞",
      all(p["skip"] for p in plan if p["id"] == "deadbeef"))
check("evaluate() 不投遞任何東西（dry-run 是預設）",
      no_writes(lambda: control.evaluate(over_load)))

# 冷卻。直接測 `_cooled_down`，**不透過 evaluate()**：
# evaluate() 的 skip 判定是 if/elif，「沒有行程」排在冷卻之前，所以拿一個假 id
# 去跑 evaluate 永遠得到「沒有行程」，測不到冷卻。這個順序是對的（沒有行程是更
# 根本的理由），但它讓冷卻在那條路上無法觀測——那就直接測函式本身。
_orig_state = control._state
control._state = lambda: {"deadbeef": {"load": time.time()}}
try:
    check("冷卻期內同一條規則回 False（不重複投遞）",
          control._cooled_down("deadbeef", "load") is False)
    check("不同規則不受同一份冷卻影響",
          control._cooled_down("deadbeef", "awaiting_human") is True)
    check("沒投過的 session 不在冷卻中", control._cooled_down("never-sent", "load") is True)
    old = config.get("control.steer.cooldown_minutes", 60)
    control._state = lambda: {"deadbeef": {"load": time.time() - (old + 1) * 60}}
    check("超過冷卻期後可以再投", control._cooled_down("deadbeef", "load") is True)
finally:
    control._state = _orig_state

check("skip 判定順序：沒有行程優先於冷卻（更根本的理由先講）",
      [p["skip"] for p in control.evaluate(over_load)["plan"] if p["id"] == "deadbeef"]
      == ["沒有行程（Stop hook 不會觸發，訊息永遠不會被讀）"])

check("constrain / stop 明確標為未啟用（不是沉默的缺席）",
      config.get("control.constrain.enabled") is False
      and config.get("control.stop.enabled") is False)


# ------------------------------------------------------------- ACTIVE 當班
section("⑤ ACTIVE 當班守門")

marker = active.marker_path()
backup = open(marker).read() if os.path.exists(marker) else None
try:
    if os.path.exists(marker):
        os.remove(marker)
    check("標記不存在時預設 v1 當班（v2 不默默接管）", active.current() == "v1")
    check("不當班時派工被拒", active.require("dispatch") is False)
    for ro in ("--inbox", "--handoff", "--report", "--verify", "--projects", "--status"):
        check(f"不當班時 {ro} 仍可用（唯讀不受限）", active.require(ro) is True)

    active.switch("v2")
    check("切換後標記檔內容為 v2", active.current() == "v2")
    check("當班時派工放行", active.require("dispatch") is True)

    active.switch("v1")
    check("可以切回 v1", active.current() == "v1")
    check("非法值被拒", raises(lambda: active.switch("v3"), ValueError))
finally:
    if backup is None:
        if os.path.exists(marker):
            os.remove(marker)
    else:
        with open(marker, "w") as h:
            h.write(backup)
    print(f"      （已還原 {marker} 為量測前的狀態："
          f"{'不存在' if backup is None else backup.strip()}）")


# ------------------------------------------------------- spawn requests
section("⑥ spawn-requests：請求與執行解耦")

import spawn_requests  # noqa: E402

check("auto_execute 預設 OFF", spawn_requests.auto_execute() is False)
with tempfile.TemporaryDirectory() as tmp:
    _orig_dir = spawn_requests._dir
    spawn_requests._dir = lambda: tmp
    try:
        pf = os.path.join(tmp, "p.md")
        with open(pf, "w") as h:
            h.write("測試任務")
        path, item = spawn_requests.submit("probe-slug", "probe", pf, why="測試")
        check("submit 寫出請求檔", os.path.isfile(path))
        check("請求狀態是 pending", item["state"] == "pending")
        check("prompt 內容存進請求（不存路徑）", item["prompt"] == "測試任務")
        check("請求帶專案與 cwd", item["project"] == config.default_project())
        check("pending() 讀得到它", len(spawn_requests.pending()) == 1)
        check("submit 沒有啟動任何東西（請求留在目錄，不失敗不刪除）",
              os.path.isfile(path) and spawn_requests.pending()[0]["state"] == "pending")
        check("未登記的專案在 submit 當場失敗（不排隊之後才發現）",
              raises(lambda: spawn_requests.submit("s", "n", pf, project="nope"),
                     config.UnknownProject))
    finally:
        spawn_requests._dir = _orig_dir


# ---------------------------------------------------------------------- 總結
print(f"\n{'='*70}")
print(f"通過 {len(PASS)}　失敗 {len(FAIL)}")
if FAIL:
    print("失敗項目：")
    for name in FAIL:
        print(f"  ✗ {name}")


class V2Regression(unittest.TestCase):
    """讓 `python3 -m unittest discover -p test_v2.py` 收斂成一個測試結果。
    所有 check() 在 import 本模組時就跑完了，這裡把累積的 FAIL 轉成斷言。"""

    def test_no_failures(self):
        self.assertEqual(FAIL, [], "；".join(FAIL))


if __name__ == "__main__":
    sys.exit(1 if FAIL else 0)
