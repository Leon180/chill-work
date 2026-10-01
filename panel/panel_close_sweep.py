#!/usr/bin/env python3
"""結案盤點：找出「可以結案」的 session，每一條結論都附依據。

跑法（不需要面板 server）：
    python3 panel_close_sweep.py            # 人看的表
    python3 panel_close_sweep.py --json     # 機器讀

輸出每支 `{id, name, state, verdict: suggest|hold|unknown, reasons:[{rule, label, ok, evidence}], summary}`。

判定只有一條：任一規則 ⛔（ok=False）→ hold；否則任一 ❔（ok=None）→ unknown；全部 ✅ → suggest。
**讀不到就是 ❔，不是 ✅**——「沒看到問題」與「看過了沒問題」在這裡是兩件事。

這一檔是**唯讀**：不結案、不送訊息、不讀 transcript 內容（只 stat）。
結案走 panel_close_sweep_close.py（面板的 POST）或 orch.sh --close。
"""
import argparse
import concurrent.futures
import json
import os
import re
import sys
import time

import panel_close_sweep_probe as probe

JOBS_DIR = os.path.expanduser(os.environ.get("PANEL_JOBS_DIR") or "~/.claude/jobs")
PROJECTS_DIR = os.path.expanduser(os.environ.get("PANEL_PROJECTS_DIR") or "~/.claude/projects")
CLOSED_PATH = os.path.expanduser(os.environ.get("PANEL_CLOSED_PATH") or "~/.claude/dispatch-closed.json")
QUIET_S = float(os.environ.get("PANEL_SWEEP_QUIET_S") or 3600)
WORKERS = 4

SUGGEST, HOLD, UNKNOWN = "suggest", "hold", "unknown"
LABELS = {"delivery": "交付", "pending": "待決", "worktree": "產物", "landed": "落地", "activity": "活體"}

# 未追蹤、但不算阻擋的報告類產物（派工契約要求 worker 留在 worktree 根目錄、不 commit 的那幾種）。
# NEXT_ACTION.json 與 CLAIMS.jsonl 是規格明列的兩個：
# ~/.claude/skills/dispatch/next_action.schema.md:8「git status 檢查時只忽略未追蹤的
# NEXT_ACTION.json 與 CLAIMS.jsonl」。這份清單只影響訊息措辭，不影響 ok（見 rule_worktree）。
_IGNORABLE_ROOT = re.compile(r"^(?:[A-Z0-9][A-Z0-9_.-]*\.md|CLAIMS\.jsonl|NEXT_ACTION\.json)$")
_IGNORABLE_ANY = re.compile(r"(?:^|/)[^/]*_repro_test\.go$")
_DOCS_SUBJECT = re.compile(r"^docs(?:\(|:|!)")
# 交付／needs 裡「還在等人決定」的字樣。啟發式，誤判情境見 PANEL-CLOSE-SWEEP.md。
_DECISION_RE = re.compile(
    r"待決|待.{0,4}(?:裁示|決定|確認|拍板)|等\s*(?:Leon|PM|你).{0,8}(?:決定|確認|裁示|回覆|拍板)"
    r"|需要?\s*(?:Leon|PM|你).{0,8}(?:決定|確認|裁示|拍板)|請\s*(?:Leon|PM).{0,8}(?:決定|確認|裁示)"
    r"|open question|needs? (?:a )?decision", re.I)
_CI_BAD = {"FAILURE", "ERROR", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STARTUP_FAILURE"}


def _reason(rule, ok, evidence):
    return {"rule": rule, "label": LABELS[rule], "ok": ok, "evidence": evidence}


def _snippet(text, match, width=40):
    start = max(0, match.start() - width)
    return text[start:match.end() + width].replace("\n", " ").strip()


def _output_text(job):
    out = job.get("output")
    if not out:
        return ""
    return out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)


# ── 規則：各自獨立的純函式 ─────────────────────────────

def rule_delivery(job, state):
    if not job:
        return _reason("delivery", None, "讀不到 jobs/<id>/state.json")
    if state == "blocked":
        return _reason("delivery", False, "state=blocked：牠在等你回答或核可")
    if _output_text(job).strip():
        return _reason("delivery", True, f"有交付（state={state or '?'}）")
    return _reason("delivery", None, f"state={state or '?'}，沒有交付欄位")


def rule_pending(job):
    if not job:
        return _reason("pending", None, "讀不到 state.json，看不到有沒有待決")
    needs = str(job.get("needs") or "").strip()
    if needs:
        return _reason("pending", False, "state.json needs：" + needs[:80])
    text = _output_text(job)
    hit = _DECISION_RE.search(text)
    if hit:
        return _reason("pending", False, "交付提到待決：…" + _snippet(text, hit) + "…")
    return _reason("pending", True, "交付與 needs 沒有等人決定的字樣")


def _ignorable(line):
    if not line.startswith("?? "):
        return False
    name = line[3:].strip().strip('"')
    return bool(_IGNORABLE_ROOT.match(name) or _IGNORABLE_ANY.search(name))


def rule_worktree(facts):
    """擋的是「工作可能還沒落地」，不是「目錄裡有檔案」。

    結案只往帳本寫一筆 mark_closed（panel_close_sweep_close.py），不刪檔、不碰 worktree，
    所以未追蹤的報告／實驗產物**不會因為結案而遺失**——擋它是在防一個不存在的風險。
    真正該擋的是未提交的**已追蹤檔案異動**：那代表工作還沒做完或還沒落地。
    """
    if not facts or not facts.get("path"):
        return _reason("worktree", True, "沒有登記 worktree")
    if not facts.get("exists"):
        return _reason("worktree", None, "worktree 目錄已經不在，無法確認")
    if facts.get("dirty_err"):
        return _reason("worktree", None, "git status 讀不到：" + facts["dirty_err"])
    lines = facts.get("dirty") or []
    tracked = [x for x in lines if not x.startswith("?? ")]
    if tracked:
        return _reason("worktree", False,
                       f"未提交的已追蹤異動 {len(tracked)} 項（例：{tracked[0].strip()[:60]}）")
    if lines:
        names = ", ".join(x[3:].strip().strip('"') for x in lines[:3])
        if all(_ignorable(x) for x in lines):
            return _reason("worktree", True, f"只剩未追蹤的報告檔（{names}）")
        return _reason("worktree", True, f"只剩未追蹤的產物（{len(lines)} 項，例：{names}）")
    return _reason("worktree", True, "worktree 乾淨")


def _ci(pr):
    checks = pr.get("statusCheckRollup") or []
    if not isinstance(checks, list) or not checks:
        return "無 CI"
    bad = sum(1 for c in checks if isinstance(c, dict) and
              (str(c.get("conclusion") or "").upper() in _CI_BAD or str(c.get("state") or "").upper() in _CI_BAD))
    running = sum(1 for c in checks if isinstance(c, dict) and
                  (str(c.get("status") or "COMPLETED").upper() != "COMPLETED" or str(c.get("state") or "").upper() == "PENDING"))
    return f"CI 紅 {bad}" if bad else (f"CI 進行中 {running}" if running else "CI 綠")


def _landed_panel(facts):
    if facts.get("panel_err") or facts.get("panel_ahead") is None:
        return _reason("landed", None, "面板分支比對 main 讀不到：" + (facts.get("panel_err") or "非數字"))
    ahead = facts["panel_ahead"]
    branch = facts.get("branch") or "HEAD"
    if ahead == 0:
        return _reason("landed", True, f"面板分支 {branch} 領先 {probe.PANEL_MAIN} 0（已進 main）")
    return _reason("landed", False, f"面板分支 {branch} 領先 {probe.PANEL_MAIN} {ahead}，還沒合進去")


def rule_landed(facts):
    if not facts or not facts.get("path"):
        return _reason("landed", True, "沒有登記 worktree，沒有程式產物要落地")
    if not facts.get("exists"):
        return _reason("landed", None, "worktree 目錄已經不在，無法確認")
    if facts.get("is_panel"):
        return _landed_panel(facts)
    prs = [p for p in (facts.get("prs") or []) if isinstance(p, dict)]
    merged = next((p for p in prs if p.get("state") == "MERGED"), None)
    if merged:
        return _reason("landed", True, f"PR #{merged.get('number')} 已合併")
    if facts.get("cherry_err"):
        return _reason("landed", None, "git cherry 讀不到：" + facts["cherry_err"])
    rest = [s for sign, s in facts.get("cherry") or [] if sign == "+"]
    code = [s for s in rest if not _DOCS_SUBJECT.match(s)]
    target = facts.get("target") or "?"
    if not code:
        tail = f"，只剩 {len(rest)} 個 docs commit" if rest else ""
        return _reason("landed", True, f"程式 commit 在 {target} 皆已有等價（git cherry）{tail}")
    if facts.get("pr_err"):
        return _reason("landed", None, f"{len(code)} 個 commit 不在 {target}，gh 讀不到 PR：{facts['pr_err']}")
    opened = next((p for p in prs if p.get("state") == "OPEN"), None)
    if opened:
        return _reason("landed", False, f"PR #{opened.get('number')} 還開著（{_ci(opened)}）；{len(code)} 個 commit 不在 {target}")
    return _reason("landed", False, f"{len(code)} 個 commit 不在 {target}，且沒有已合併的 PR")


def rule_activity(age_s, quiet_s=None):
    quiet_s = QUIET_S if quiet_s is None else quiet_s
    if age_s is None:
        return _reason("activity", None, "找不到 transcript，看不出牠是不是還在動")
    if age_s < quiet_s:
        return _reason("activity", False, f"transcript {max(1, round(age_s / 60))} 分鐘前還有動靜")
    return _reason("activity", True, f"transcript 已 {age_s / 3600:.1f} 小時沒動")


def verdict(reasons):
    oks = [r["ok"] for r in reasons]
    if any(ok is False for ok in oks):
        return HOLD
    if any(ok is None for ok in oks):
        return UNKNOWN
    return SUGGEST


def evaluate(agent, job, facts, age_s, quiet_s=None):
    sid = str(agent.get("id") or "")
    state = str(agent.get("state") or job.get("state") or "")
    reasons = [rule_delivery(job, state), rule_pending(job), rule_worktree(facts),
               rule_landed(facts), rule_activity(age_s, quiet_s)]
    summary = "結案盤點：" + "；".join(r["evidence"] for r in reasons if r["ok"])
    return {"id": sid, "name": agent.get("name") or job.get("name") or sid, "state": state,
            "verdict": verdict(reasons), "reasons": reasons, "summary": summary[:600]}


# ── 來源（測試可換）與整體盤點 ─────────────────────────

class Sources:
    agents = staticmethod(probe.agents_all)
    facts = staticmethod(probe.worktree_facts)

    @staticmethod
    def closed():
        try:
            with open(CLOSED_PATH, encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            return {}, ""
        except (OSError, ValueError) as exc:
            return None, f"結案帳本讀不到：{type(exc).__name__}: {exc}"
        return (data, "") if isinstance(data, dict) else (None, "結案帳本不是物件")

    @staticmethod
    def orch_ids():
        import panel_orch
        return panel_orch.ids()

    @staticmethod
    def job(sid):
        try:
            with open(os.path.join(JOBS_DIR, sid, "state.json"), encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    @staticmethod
    def age(sid):
        return probe.transcript_age_s(sid, JOBS_DIR, PROJECTS_DIR)


def _one(src, agent):
    sid = str(agent.get("id") or "")
    job = src.job(sid)
    path = job.get("worktreePath") if isinstance(job.get("worktreePath"), str) else ""
    return evaluate(agent, job, src.facts(path) if path else {}, src.age(sid))


def sweep(src=Sources):
    """回 {at, items, excluded, errors}。**讀不到帳本就不盤點**——不然已結案的會被重新建議一次。"""
    started = time.time()
    agents, err = src.agents()
    if agents is None:
        return {"at": time.strftime("%H:%M:%S"), "items": [], "excluded": {}, "errors": [err]}
    closed, err2 = src.closed()
    if closed is None:
        return {"at": time.strftime("%H:%M:%S"), "items": [], "excluded": {}, "errors": [err2]}
    orch = set(src.orch_ids())
    todo, excluded = [], {"closed": 0, "orchestrator": 0}
    for agent in agents:
        sid = str(agent.get("id") or "")
        if sid in closed:
            excluded["closed"] += 1
        elif sid[:8] in orch:
            excluded["orchestrator"] += 1
        elif re.match(r"^[0-9a-f]{8}$", sid):
            todo.append(agent)
    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as pool:
        items = list(pool.map(lambda a: _one(src, a), todo))
    order = {SUGGEST: 0, UNKNOWN: 1, HOLD: 2}
    items.sort(key=lambda i: (order[i["verdict"]], i["id"]))
    return {"at": time.strftime("%H:%M:%S"), "elapsed_s": round(time.time() - started, 1),
            "items": items, "excluded": excluded, "errors": []}


_ICON = {True: "✅", False: "⛔", None: "❔"}


def _print_table(result):
    for err in result["errors"]:
        print("錯誤：" + err)
    for item in result["items"]:
        print(f"\n[{item['verdict']}] {item['id']}  {item['name']}  (state={item['state']})")
        for r in item["reasons"]:
            print(f"   {_ICON[r['ok']]} {r['label']}：{r['evidence']}")
    ex = result["excluded"]
    print(f"\n共 {len(result['items'])} 支；略過已結案 {ex.get('closed', 0)}、orchestrator {ex.get('orchestrator', 0)}")


def main(argv=None):
    ap = argparse.ArgumentParser(description="結案盤點（唯讀）")
    ap.add_argument("--json", action="store_true", help="輸出 JSON")
    args = ap.parse_args(argv)
    result = sweep()
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        _print_table(result)
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
