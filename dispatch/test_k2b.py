#!/usr/bin/env python3
"""K-2b 測試：上線第一天的三種誤隔離（交件檔未 commit、CI 還在跑、面板 no_unpushed）＋不得放寬的反例。

  python3 test_k2b.py            跑全部案例
  python3 test_k2b.py --mutate   負對照：把每一項 K-2b 改動拿掉，對應案例必須變紅

沿用 test_k2 的 World（暫存 HOME、本機 bare origin、stub gh／claude，**真的** verify／next_action／
auto_verify／capacity／inbox）。案例形狀取自 `~/lab/k2-fix2/evidence/` 與當時的 worktree：
  K1 = 6a627618（主 repo：`?? DEPT-STATUS-PARAM.md`＋checks_green 7494 待跑 3/17，intent key 帶 ANSI 色碼）
  K2 = 50a11328（checks_green 7512 失敗 0 待跑 7/9，沒有排定 push）
  K3 = c14110e0（面板：`?? .ignore`、`?? NEXT_ACTION.json`＋no_unpushed 5，panel_merge_restart）
  K4 = 4e1d659a（面板唯讀研究：expect 在 worktree 外，只有 `?? .ignore`）
  R5 = e6defaf9（checks_green 失敗 1 待跑 0——真的紅，照舊隔離）
"""
import json
import os
import subprocess
import sys
import time

import test_k2 as base
from test_k2 import JID, World, _write, git

ANSI = "\x1b[36m{}\x1b[39m"
PANEL_URL = "git@github.com:example-org/chill-work.git"
PANEL_BRANCH = "worktree-panel-change-flow"
SOURCES = dict(base.SOURCES)


# ── fixture ──────────────────────────────────────────────────
def ansi_intent(w, jid, expect):
    """正式環境的形狀：v2 派工的 intent key 夾在 ANSI 色碼裡（orch.sh 從彩色輸出取 id）。"""
    path = os.path.join(w.home, ".claude", "dispatch-intent.json")
    _write(path, json.dumps({ANSI.format(jid): {"slug": "k2b", "expect": list(expect), "require": [],
                                                "dispatched_by": "v2"}}, ensure_ascii=False))


def gh_checks(w, rows, rc):
    """`gh pr checks` 的非 TTY 輸出：name\\tstatus\\telapsed\\turl\\tdescription。"""
    lines = "".join(f"{name}\t{state}\t1m2s\thttps://github.com/example-org/x/actions/runs/1\t\n"
                    for name, state in rows)
    _write(os.path.join(w.fix, "gh.pr-checks.out"), lines)
    _write(os.path.join(w.fix, "gh.pr-checks.rc"), str(rc))


def ci(passed=0, pending=0, failed=0, first="Load shared variables / load_all"):
    rows = [(first if i == 0 else f"job {i}", state)
            for i, state in enumerate(["fail"] * failed + ["pending"] * pending + ["pass"] * passed)]
    return rows


def gh_calls(w):
    try:
        return [l for l in open(os.path.join(w.fix, "gh.log")) if l.startswith("pr checks")]
    except OSError:
        return []


def untracked(w, *rels, root=None):
    for rel in rels:
        _write(os.path.join(root or w.wt, rel), "x\n" * 20)


def local_merge_mode(w, mode="local"):
    """K-2b 測的是本機合併豁免；範本預設 panel.merge_mode=pr（J6），這裡明確切成 local。"""
    path = os.path.join(w.skill, "config.json")
    cfg = json.load(open(path))
    cfg.setdefault("panel", {})["merge_mode"] = mode
    _write(path, json.dumps(cfg, ensure_ascii=False))


def panel(w, pushurl="DISABLED-use-personal", commits=5, mode="local"):
    """~/chill-work（主 checkout，common dir 符合登記）＋ .claude/worktrees/panel-change-flow。"""
    local_merge_mode(w, mode)
    main = os.path.join(w.home, "chill-work")
    subprocess.run(["git", "clone", "-q", w.bare, main], check=True, capture_output=True)
    w._identity(main)
    git(main, "config", "remote.origin.url", PANEL_URL)
    git(main, "config", f"url.{w.bare}.insteadOf", PANEL_URL)
    git(main, "config", "remote.origin.pushurl", pushurl)
    _write(os.path.join(main, ".gitignore"), "CLAIMS.jsonl\n.claude/worktrees/\n/graft/\n")
    git(main, "add", ".gitignore")
    git(main, "commit", "-qm", "gitignore（照面板的形狀）")
    wt = os.path.join(main, ".claude", "worktrees", "panel-change-flow")
    git(main, "worktree", "add", "-q", "-b", PANEL_BRANCH, wt, "main")
    for i in range(commits):
        name = "PANEL-CHANGE-FLOW.md" if i == 0 else f"progress_{i}.py"
        _write(os.path.join(wt, name), f"內容 {i}\n" * 40)
        git(wt, "add", name)
        git(wt, "commit", "-qm", f"panel {i}")
    head = git(wt, "rev-parse", "HEAD")
    w.job(JID, wt)
    return wt, head


def claims_at(wt, *rows):
    _write(os.path.join(wt, "CLAIMS.jsonl"), "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def panel_na(wt, head):
    _write(os.path.join(wt, "NEXT_ACTION.json"), json.dumps({"version": 1, "actions": [
        {"action": "panel_merge_restart", "repo": "example-org/chill-work", "branch": PANEL_BRANCH,
         "base": "main", "head_sha": head, "claims_ref": "CLAIMS.jsonl"}]}))


def verify_rows(w):
    rc, out, err = w.py(os.path.join(w.skill, "verify.py"), JID, "--json")
    try:
        return json.loads(out)["results"]
    except (ValueError, KeyError):
        raise AssertionError(f"verify --json 讀不懂（rc={rc}）：{out[-300:]} {err[-300:]}")


def row_of(rows, kind):
    hits = [r for r in rows if r["kind"] == kind]
    assert hits, f"沒有 {kind}：{rows}"
    return hits[0]


def old_record(w, status, pr, age, **extra):
    path = os.path.join(w.home, ".claude", "dispatch-verify", f"{JID}.json")
    _write(path, json.dumps({"job": JID, "status": status, "at_epoch": time.time() - age,
                             "awaiting_prs": [str(pr)], "awaiting_since": time.time() - age, **extra}))


CASES = []


def case(name):
    def wrap(fn):
        CASES.append((name, fn))
        return fn
    return wrap


# ── 真實案例形狀 ───────────────────────────────────────────────
@case("K1 6a627618：`?? DEPT-STATUS-PARAM.md`（expect、ANSI key）＋CI 待跑 3/17 → awaiting_ci、不隔離")
def _(w):
    ansi_intent(w, JID, ["DEPT-STATUS-PARAM.md"])
    report = os.path.join(w.wt, "DEPT-STATUS-PARAM.md")
    _write(report, "報告\n" * 3000)
    gh_checks(w, ci(passed=14, pending=3, first="blocking_tests (core)"), rc=8)
    w.claims({"kind": "file_exists", "path": report, "min_bytes": 10000},
             {"kind": "clean_worktree", "path": w.wt, "why": "只有未追蹤的報告與 CLAIMS 檔"},
             {"kind": "checks_green", "pr": 7494})
    clean = row_of(verify_rows(w), "clean_worktree")
    assert clean["ok"] is True and "DEPT-STATUS-PARAM.md〔派工 expect〕" in clean["detail"], clean
    w.hook()
    rec = w.read_record()
    assert rec["status"] == "awaiting_ci" and rec["quarantined"] is False, rec
    assert [a["pr"] for a in rec["awaiting"]] == [7494], rec.get("awaiting")


@case("K2 50a11328：已推送、CI 失敗 0 待跑 7/9、沒有排定 push → awaiting_ci，不佔名額")
def _(w):
    gh_checks(w, ci(passed=2, pending=7), rc=8)
    w.claims(w.report_claim(), {"kind": "checks_green", "pr": 7512})
    w.hook()
    rec = w.read_record()
    assert rec["status"] == "awaiting_ci" and rec["quarantined"] is False, rec
    w.agents(("11111111", "working"), (JID, "done"))
    rc, out, err = w.py("-c", "import capacity, json; ok, why, s = capacity.admit(); "
                              "print(json.dumps({'ok': ok, 'why': why, 'aw': s['awaiting_ci'], 'q': s['quarantined']}, ensure_ascii=False))")
    got = json.loads(out)
    assert got["ok"] is True and got["aw"] == [JID] and not got["q"], got
    rc, out, err = w.py(os.path.join(w.skill, "auto_verify.py"), "run", JID)
    assert rc == 0 and '"awaiting_ci"' in out, f"awaiting_ci 不是不符，run 應回 0：rc={rc} {out[-200:]}"


@case("K3 c14110e0：面板 `?? .ignore`、`?? NEXT_ACTION.json`＋no_unpushed 5 → pass；閘門 A0.repo 認得、ready")
def _(w):
    wt, head = panel(w)
    ansi_intent(w, JID, ["PANEL-CHANGE-FLOW.md"])
    untracked(w, ".ignore", "graft/INDEX.md", root=wt)
    claims_at(wt, {"kind": "file_exists", "path": os.path.join(wt, "PANEL-CHANGE-FLOW.md")},
              {"kind": "clean_worktree", "path": wt},
              {"kind": "no_unpushed", "path": wt, "why": "預期不符：面板只推 personal"})
    panel_na(wt, head)
    status = git(wt, "status", "--porcelain", "--untracked-files=all").splitlines()
    assert sorted(status) == ["?? .ignore", "?? NEXT_ACTION.json"], f"fixture 形狀不對：{status}"
    rows = verify_rows(w)
    nu = row_of(rows, "no_unpushed")
    assert nu["ok"] is True and nu.get("na") is True and "不適用" in nu["detail"], nu
    w.hook()
    rec = w.read_record()
    assert rec["status"] == "pass" and rec["quarantined"] is False, rec
    rc, res = w.gate()
    repo = base.rule(res, "A0.repo")
    assert repo["ok"] is True and "只在本機合併" in repo["evidence"], repo
    assert res["summary"] == "ready", [r for r in res["rules"] if r["ok"] is not True]


@case("K4 4e1d659a：面板唯讀研究（expect 在 worktree 外）只有 `?? .ignore` → pass")
def _(w):
    wt, _ = panel(w, commits=1)
    out = os.path.join(w.home, "lab", "research-merge-deploy", "MERGE-DEPLOY-PRACTICES.md")
    _write(out, "研究\n" * 3000)
    ansi_intent(w, JID, [out])
    untracked(w, ".ignore", root=wt)
    claims_at(wt, {"kind": "file_exists", "path": out, "min_bytes": 6000},
              {"kind": "clean_worktree", "path": wt})
    w.hook()
    assert w.read_record()["status"] == "pass", w.read_record()


@case("K5 閘門 check_clean 與 verify 共用排除清單（expect＋.ignore＋graft/＋流程產物）")
def _(w):
    ansi_intent(w, JID, ["DEPT-STATUS-PARAM.md"])
    untracked(w, "DEPT-STATUS-PARAM.md", ".ignore", "graft/INDEX.md")
    w.claims(w.report_claim())
    w.na(w.act("push"))
    rc, res = w.gate()
    r = base.rule(res, "A1.clean_worktree")
    assert r["ok"] is True, r


# ── 不得放寬 ───────────────────────────────────────────────────
@case("R1 被修改的已追蹤檔一律照算——就算它列在 expect 裡（verify 與閘門都擋）")
def _(w):
    ansi_intent(w, JID, ["a.txt"])
    _write(os.path.join(w.wt, "a.txt"), "改過\n")
    w.claims({"kind": "clean_worktree", "path": w.wt})
    w.na(w.act("push"))
    assert base.rule(w.gate()[1], "A1.clean_worktree")["ok"] is False
    w.hook()
    rec = w.read_record()
    assert rec["status"] == "fail" and rec["quarantined"] is True, rec


@case("R2 流程產物名字的檔一旦被 commit 過，再改就算（` M CLAIMS.jsonl`）")
def _(w):
    w.claims({"kind": "clean_worktree", "path": w.wt})
    git(w.wt, "add", "CLAIMS.jsonl")
    git(w.wt, "commit", "-qm", "誤把 CLAIMS commit 進去")
    w.claims({"kind": "clean_worktree", "path": w.wt}, {"kind": "file_exists", "path": w.report})
    row = row_of(verify_rows(w), "clean_worktree")
    assert row["ok"] is False and "CLAIMS.jsonl" in row["detail"], row


@case("R3 未追蹤的一般檔照算：不在 expect、子目錄同名（不做 basename 比對）、非根目錄的 graft/")
def _(w):
    ansi_intent(w, JID, ["DEPT-STATUS-PARAM.md"])
    for rel in ("src/new.go", "sub/DEPT-STATUS-PARAM.md", "pkg/graft/x.go", "sub/.ignore"):
        wt_before = set(os.listdir(w.wt))
        untracked(w, rel)
        w.claims({"kind": "clean_worktree", "path": w.wt})
        row = row_of(verify_rows(w), "clean_worktree")
        assert row["ok"] is False and rel in row["detail"], (rel, row)
        for name in set(os.listdir(w.wt)) - wt_before:
            subprocess.run(["git", "-C", w.wt, "clean", "-fdq", "--", name], check=True)


@case("R4 worker 自標豁免無效：claim 裡寫 `_expect`／exempt 仍擋")
def _(w):
    untracked(w, "src/new.go")
    w.claims({"kind": "clean_worktree", "path": w.wt, "_expect": ["src/new.go"], "exempt": ["src/new.go"],
              "_cwd": "/tmp"})
    row = row_of(verify_rows(w), "clean_worktree")
    assert row["ok"] is False and "src/new.go" in row["detail"], row


@case("R5 e6defaf9：CI 失敗 1 待跑 0 → fail、隔離")
def _(w):
    gh_checks(w, ci(passed=6, failed=1, first="Run Go unit tests"), rc=1)
    w.claims(w.report_claim(), {"kind": "checks_green", "pr": 7534})
    w.hook()
    rec = w.read_record()
    assert rec["status"] == "fail" and rec["quarantined"] is True, rec


@case("R6 CI 失敗 1＋待跑 3 → fail（有失敗就不是「還在跑」）")
def _(w):
    gh_checks(w, ci(passed=3, pending=3, failed=1), rc=1)
    w.claims(w.report_claim(), {"kind": "checks_green", "pr": 7512})
    w.hook()
    assert w.read_record()["status"] == "fail", w.read_record()


@case("R7 CI 待跑＋另一條真的不符（產物不存在）→ fail（awaiting 不蓋掉真的不符）")
def _(w):
    gh_checks(w, ci(passed=2, pending=7), rc=8)
    w.claims({"kind": "file_exists", "path": w.home + "/lab/沒寫.md"}, {"kind": "checks_green", "pr": 7512})
    w.hook()
    assert w.read_record()["status"] == "fail", w.read_record()


@case("R8 claim 裡自帶 ci 計數無效：gh 說失敗 1，claim 寫 failed 0／pending 2 → fail")
def _(w):
    gh_checks(w, ci(passed=6, failed=1), rc=1)
    w.claims(w.report_claim(), {"kind": "checks_green", "pr": 7534, "ci": {"failed": 0, "pending": 2}})
    w.hook()
    assert w.read_record()["status"] == "fail", w.read_record()


@case("R9 閘門不變：CI 待跑、沒有排定 push → A1.verify 照舊不符（閘門問的是「現在能不能執行」）")
def _(w):
    gh_checks(w, ci(passed=2, pending=7), rc=8)
    w.claims(w.report_claim(), {"kind": "checks_green", "pr": 7512})
    w.na(w.act("open_pr", base="develop"))
    assert base.rule(w.gate()[1], "A1.verify")["ok"] is False


@case("R10 一般 repo（主 repo 形狀）的未推 commit 照舊不符")
def _(w):
    w.claims(w.report_claim(), {"kind": "no_unpushed", "path": w.wt})
    row = row_of(verify_rows(w), "no_unpushed")
    assert row["ok"] is False and not row.get("na"), row
    w.hook()
    assert w.read_record()["status"] == "fail"


@case("R11 冒充面板：主 repo 的 worktree 把 origin 改成面板 url＋停用 pushurl → 仍不符（common dir 不是登記的）")
def _(w):
    git(w.wt, "config", "remote.origin.url", PANEL_URL)
    git(w.wt, "config", "remote.origin.pushurl", "DISABLED-use-personal")
    w.claims(w.report_claim(), {"kind": "no_unpushed", "path": w.wt})
    row = row_of(verify_rows(w), "no_unpushed")
    assert row["ok"] is False and not row.get("na"), row


@case("R12 面板 pushurl 改回能推 → 回到一般規則，no_unpushed 不符")
def _(w):
    wt, _ = panel(w, pushurl="git@github.com:Leon180/chill-work.git", commits=2)
    claims_at(wt, {"kind": "no_unpushed", "path": wt})
    row = row_of(verify_rows(w), "no_unpushed")
    assert row["ok"] is False and not row.get("na"), row


@case("R13 面板排 push／open_pr → A0.repo 不符（pushurl 停用＝不推 origin，只收 panel_merge_restart）")
def _(w):
    wt, head = panel(w, commits=1)
    claims_at(wt, {"kind": "file_exists", "path": os.path.join(wt, "PANEL-CHANGE-FLOW.md")})
    _write(os.path.join(wt, "NEXT_ACTION.json"), json.dumps({"version": 1, "actions": [
        {"action": "push", "repo": "example-org/chill-work", "branch": PANEL_BRANCH, "head_sha": head,
         "claims_ref": "CLAIMS.jsonl"}]}))
    r = base.rule(w.gate()[1], "A0.repo")
    assert r["ok"] is False and "只收 panel_merge_restart" in r["evidence"], r


@case("R15 J6：同 K3 的面板形狀但 panel.merge_mode=pr → 沒有本機合併豁免（no_unpushed 不符）、A4 擋")
def _(w):
    wt, head = panel(w, commits=2, mode="pr")
    claims_at(wt, {"kind": "no_unpushed", "path": wt})
    row = row_of(verify_rows(w), "no_unpushed")
    assert row["ok"] is False and not row.get("na"), row
    panel_na(wt, head)
    rc, res = w.gate()
    assert res["summary"] != "ready", res["summary"]
    mode = base.rule(res, "A4.merge_mode")
    assert mode["ok"] is False and "只能走 PR" in mode["evidence"], mode


@case("R14 沒登記的 repo，pushurl 看不懂 → A0.repo 照舊 unknown")
def _(w):
    git(w.wt, "config", "remote.origin.pushurl", "DISABLED-use-personal")
    w.claims(w.report_claim())
    w.na(w.act("push"))
    r = base.rule(w.gate()[1], "A0.repo")
    assert r["ok"] is None and "看不懂" in r["evidence"], r


# ── awaiting_ci 的生命週期 ─────────────────────────────────────
def _admit(w):
    w.agents(("11111111", "working"), (JID, "done"))
    return w.admit()


@case("S1 awaiting_ci 超過門檻、CI 仍 pending → 容量閘門重判一次 → ci_stale、隔離、佔名額")
def _(w):
    gh_checks(w, ci(passed=2, pending=7), rc=8)
    w.claims(w.report_claim(), {"kind": "checks_green", "pr": 7512})
    old_record(w, "awaiting_ci", 7512, age=7 * 3600)
    got = _admit(w)
    assert got["ok"] is False and got["quar"] and got["quar"][0]["status"] == "ci_stale", got
    assert w.read_record()["status"] == "ci_stale", w.read_record()


@case("S2 awaiting_ci 超過門檻、CI 已經綠了 → 重判為 pass、放行（不是直接當逾時隔離）")
def _(w):
    gh_checks(w, ci(passed=9), rc=0)
    w.claims(w.report_claim(), {"kind": "checks_green", "pr": 7512})
    old_record(w, "awaiting_ci", 7512, age=7 * 3600)
    got = _admit(w)
    assert got["ok"] is True and not got["quar"], got
    assert w.read_record()["status"] == "pass", w.read_record()


@case("S3 剛記下的 awaiting_ci 不重判、不打 gh、不佔名額")
def _(w):
    gh_checks(w, ci(passed=2, pending=7), rc=8)
    w.claims(w.report_claim(), {"kind": "checks_green", "pr": 7512})
    old_record(w, "awaiting_ci", 7512, age=60)
    got = _admit(w)
    assert got["ok"] is True and not got["quar"] and not gh_calls(w), (got, gh_calls(w))


@case("S4 起算時間沿用（同一組 PR）：重判不歸零；換了 PR 才重算")
def _(w):
    gh_checks(w, ci(passed=2, pending=7), rc=8)
    w.claims(w.report_claim(), {"kind": "checks_green", "pr": 7512})
    old_record(w, "awaiting_ci", 7512, age=7 * 3600)
    w.py(os.path.join(w.skill, "auto_verify.py"), "recheck")
    assert w.read_record()["status"] == "ci_stale", w.read_record()
    old_record(w, "awaiting_ci", 7512, age=7 * 3600)
    w.claims(w.report_claim(), {"kind": "checks_green", "pr": 7600})
    w.py(os.path.join(w.skill, "auto_verify.py"), "recheck")
    rec = w.read_record()
    assert rec["status"] == "awaiting_ci" and rec["awaiting_prs"] == ["7600"], rec


@case("S5 `--verify` 重判：awaiting_ci 在 CI 綠後轉 pass（auto_verify refresh）；dispatch.sh 有接上；fail 的記錄不動")
def _(w):
    gh_checks(w, ci(passed=9), rc=0)
    w.claims(w.report_claim(), {"kind": "checks_green", "pr": 7512})
    old_record(w, "awaiting_ci", 7512, age=600)
    rc, out, err = w.py(os.path.join(w.skill, "auto_verify.py"), "refresh", JID)
    assert w.read_record()["status"] == "pass" and "awaiting_ci → pass" in out, (w.read_record(), out, err)
    # dispatch.sh 在 PATH 最前面補 /opt/homebrew/bin，stub gh 會被真的 gh 蓋過——
    # 所以這一段只驗「dispatch.sh --verify 有叫 refresh」，claims 不含任何要打 gh 的述詞。
    w.claims(w.report_claim())
    old_record(w, "awaiting_ci", 7512, age=600)
    rc, out = w.dispatch("--verify", JID)
    assert w.read_record()["status"] == "pass" and "awaiting_ci → pass" in out, (w.read_record(), out[-300:])
    old_record(w, "fail", 7512, age=600)
    w.dispatch("--verify", JID)
    assert w.read_record()["status"] == "fail", w.read_record()


# ── intent key ────────────────────────────────────────────────
@case("I1 intent key 正規化：讀的時候剝 ANSI、乾淨 key 優先；寫的時候存乾淨 key")
def _(w):
    path = os.path.join(w.home, ".claude", "dispatch-intent.json")
    _write(path, json.dumps({ANSI.format("aaaa1111"): {"expect": ["舊"]}, "aaaa1111": {"expect": ["新"]},
                             ANSI.format("bbbb2222"): {"expect": ["B"]}}))
    code = ("import inbox, json; b = inbox.intents(); inbox.record_intent('\\x1b[36mcccc3333\\x1b[39m', {'expect': ['C']});"
            " print(json.dumps([b.get('aaaa1111'), b.get('bbbb2222'), sorted(json.load(open(inbox.INTENT)))]))")
    rc, out, err = w.py("-c", code)
    a, b, keys = json.loads(out)
    assert a == {"expect": ["新"]} and b == {"expect": ["B"]} and keys == ["aaaa1111", "bbbb2222", "cccc3333"], (out, err)


@case("I2 ANSI key 的派工：expect 沒列 → 不通過（K-2 的必備項檢查在正式環境重新生效）")
def _(w):
    ansi_intent(w, JID, ["REFUND-GUARDS-REWORK.md"])
    w.claims(w.report_claim())
    w.hook()
    rec = w.read_record()
    assert rec["status"] == "fail" and rec["missing"], rec


@case("T1 兩份 worker-settings 樣板都 deny worker 寫 dispatch-intent.json（expect 是豁免依據）")
def _(w):
    here = os.path.dirname(os.path.abspath(__file__))
    for tpl in (os.path.join(here, "worker-settings.template.json"),
                os.path.join(here, "..", "orchestrator", "worker-settings.template.json")):
        if not os.path.exists(tpl):
            continue
        deny = json.load(open(tpl))["permissions"]["deny"]
        for verb in ("Edit", "Write"):
            assert f"{verb}({{home}}/.claude/dispatch-intent.json)" in deny, (tpl, verb)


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
        except (AssertionError, KeyError, ValueError, TypeError, IndexError) as error:
            failed[key] = f"{type(error).__name__}: {error}"[:300]
            quiet or print(f"  ❌ {name}：{failed[key]}")
        finally:
            w.close()
    return failed


# 負對照：(說明, [(檔名, 原字串, 拿掉改動後)], 必須變紅的案例)
MUTATIONS = [
    ("expect 不排除", [("verify_rules.py", '    if relpath in expect_rel:\n        return "派工 expect"',
                       '    if False:\n        return "派工 expect"')], {"K1", "K5"}),
    ("流程產物不排除", [("verify_rules.py", "    if relpath in FLOW_ARTIFACTS:", "    if False:")], {"K1", "K5"}),
    ("工具雜訊不排除", [("verify_rules.py", "    if relpath in TOOL_NOISE_FILES or any(", "    if False and any(")],
     {"K3", "K4", "K5"}),
    ("已追蹤檔也排除（不看 `??`）", [("verify_rules.py", 'if code == "??" else None', "")], {"R1", "R2"}),
    ("expect 用 basename 比對", [("verify_rules.py", "    if relpath in expect_rel:",
                                 "    if os.path.basename(relpath) in {os.path.basename(e) for e in expect_rel}:")],
     {"R3"}),
    ("信 claim 自帶的 `_expect`",
     [("verify.py", 'obj = ({k: v for k, v in obj.items() if not str(k).startswith("_")}',
       "obj = (dict(obj)"),
      ("verify.py", '                    obj["_expect"] = expect', '                    obj.setdefault("_expect", expect)')],
     {"R4"}),
    ("閘門 check_clean 不讀 expect", [("next_action.py", "check_clean(worktree, verify_rules.intent_expect(jid))",
                                      "check_clean(worktree)")], {"K5"}),
    ("intent key 不剝 ANSI", [("inbox.py", "        clean = _intent_key(key)", "        clean = key")], {"K1", "I1", "I2"}),
    ("CI 待跑不分出來", [("next_action.py", "        elif awaiting is not None and ci_pending_only(row):",
                          "        elif False:")], {"K1", "K2"}),
    ("有失敗也算「還在跑」", [("next_action.py", 'and ci.get("failed") == 0 and', "and")], {"R6"}),
    ("信 claim 自帶的 ci 計數", [("verify.py", "        row.update(extra)\n",
                                "        row.update(extra)\n        row.update({k: c[k] for k in (\"ci\",) if k in c})\n")],
     {"R8"}),
    ("ci_stale 不隔離", [("auto_verify.py", "QUARANTINE = frozenset({FAIL, NO_CLAIMS, UNVERIFIABLE, ERROR, CI_STALE})",
                         "QUARANTINE = frozenset({FAIL, NO_CLAIMS, UNVERIFIABLE, ERROR})")], {"S1"}),
    ("不轉 ci_stale", [("auto_verify.py", "        if now - since > ci_stale_seconds():", "        if False:")],
     {"S1", "S4"}),
    ("容量閘門不重判逾時的 awaiting_ci", [("capacity.py", "        if jid not in closed and _ci_wait_expired(rec, now):",
                                           "        if False:")], {"S1", "S2"}),
    ("逾時直接隔離、不重判", [("capacity.py", "        return auto_verify.run(jid, trigger=\"capacity-recheck\", retry=False)",
                               "        return {**rec, \"status\": auto_verify.CI_STALE}")], {"S2"}),
    ("起算時間不沿用", [("auto_verify.py",
                        '    if prev.get("status") in (AWAITING_CI, CI_STALE) and prev.get("awaiting_prs") == prs:',
                        "    if False:")], {"S4"}),
    ("--verify 不重判", [("auto_verify.py", '    new = run(jid, trigger="verify-cmd", retry=False)', "    new = rec")],
     {"S5"}),
    ("面板 no_unpushed 不適用拿掉", [("verify.py", "    if repo:\n        return True, f\"不適用",
                                      "    if False:\n        return True, f\"不適用")], {"K3"}),
    ("只看 url 不看 common dir", [("verify_rules.py",
                                  "    if rc != 0 or _real(common) != _real(LOCAL_MERGE_REPOS[repo]):", "    if False:")],
     {"R11"}),
    ("不看 pushurl 是否停用", [("verify_rules.py", "    if rc != 0 or not pushurl_disabled(push):", "    if False:")],
     {"R12"}),
    ("run 對 awaiting_ci 回 1", [("auto_verify.py", "in (PASS, DEFERRED, AWAITING_CI) else 1", "in (PASS, DEFERRED) else 1")],
     {"K2"}),
    ("A0.repo 不認面板 pushurl", [("next_action.py", "            if repo:\n                local = why",
                                   "            if False:\n                local = why")], {"K3"}),
    ("面板也放行 push", [("next_action.py", '    if local and action.get("action") != "panel_merge_restart":',
                         "    if False:")], {"R13"}),
]


def _apply(sources, edits):
    out = dict(sources)
    for fname, old, new in edits:
        assert out[fname].count(old) == 1, f"負對照錨點不唯一或不存在：{fname} {old[:60]!r}（{out[fname].count(old)} 次）"
        out[fname] = out[fname].replace(old, new)
    return out


def run_mutations():
    bad = 0
    for desc, edits, want_red in MUTATIONS:
        caught = run_cases(_apply(SOURCES, edits), only=want_red, quiet=True)
        missed = want_red - set(caught)
        bad += bool(missed)
        print(f"  {'✅ 變紅' if not missed else '❌ 仍綠'} 拿掉「{desc}」→ 紅：{sorted(caught)}"
              + (f"，預期卻沒紅：{sorted(missed)}" if missed else ""))
        for key in sorted(caught):
            print(f"       {key}: {caught[key][:200]}")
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
