#!/usr/bin/env python3
"""排隊 → drain 必須保住 --repo／--add-dir（2026-10-14 cf-explainer-mvp 開到預設 repo）。

  python3 test_drain_repo.py              跑全部案例
  python3 test_drain_repo.py --mutate     另外跑負對照：拿掉修正的任一處，對應案例必須變紅
  python3 test_drain_repo.py --baseline <git-rev>
                                          拿該 rev 的 dispatch.sh／capacity.py（例如修正前的 1a20e98）跑，
                                          預期 R1/R2 變紅（exit 0＝確實變紅）

沿用 test_k2.World：暫存 HOME、stub claude（不起真的 session）。這裡把 claude stub 換成
會記下「被呼叫時的 cwd」的版本——repo 只能從 cwd 看出來，argv 裡沒有它。
"""
import json
import os
import subprocess
import sys

import test_k2
from test_k2 import World, _bg_calls, _prompt, _write, git

# 跟 test_k2 的 stub 同形；--bg 另在 bg.log 記一行 JSON：cwd（pwd -P，macOS 暫存目錄有 /private 前綴）
# 與 --add-dir／-w 的值。prompt 有換行，所以不能從 claude.log 的相鄰行配對。
CLAUDE_STUB = r"""#!/bin/bash
printf '%s\n' "$*" >> "$FIX/claude.log"
if [ "$1" = "--bg" ]; then
  python3 -c 'import json,os,sys
a=sys.argv[1:]; pick=lambda f: [a[i+1] for i in range(len(a)-1) if a[i]==f]
print(json.dumps({"cwd": os.getcwd(), "add_dirs": pick("--add-dir"), "w": pick("-w")}))' "$@" >> "$FIX/bg.log"
  echo "bg: backgrounded 5eed5eed"; exit 0
fi
if [ "$1" = "agents" ]; then cat "$FIX/agents.json" 2>/dev/null || echo '[]'; exit 0; fi
exit 0
"""


def _setup(w):
    _write(os.path.join(w.bin, "claude"), CLAUDE_STUB, 0o755)
    other = os.path.join(w.home, "content-farm")
    os.makedirs(other)
    git(other, "init", "-q", "-b", "main")
    extra = os.path.join(w.home, "extra-dir")
    os.makedirs(extra)
    return other, extra


def _launches(w):
    """每次 claude --bg 一筆 {cwd, add_dirs, w}（cwd 已 realpath）。"""
    path = os.path.join(w.fix, "bg.log")
    rows = [json.loads(l) for l in open(path)] if os.path.exists(path) else []
    return [{**r, "cwd": _real(r["cwd"])} for r in rows]


def _queue_item(w, slug):
    path = os.path.join(w.home, ".claude", "dispatch-queue", f"{slug}.json")
    return json.load(open(path)) if os.path.exists(path) else None


def _real(p):
    return os.path.realpath(p)


def _full(w):
    w.agents(("11111111", "working"), ("22222222", "working"))


CASES = []


def case(name):
    def wrap(fn):
        CASES.append((name, fn))
        return fn
    return wrap


@case("R0 對照：不排隊直接派 --repo → cwd 是指定 repo、--add-dir 帶到（證明 stub 量得到 cwd）")
def _(w):
    other, extra = _setup(w)
    w.agents()
    rc, out = w.dispatch("dr-direct", "貓", _prompt(w), "--expect", "/abs/R.md", "--repo", other, "--add-dir", extra)
    got = _launches(w)
    assert rc == 0 and len(got) == 1, (rc, got, out[-400:])
    assert got[0]["cwd"] == _real(other), (got[0], other)
    assert got[0]["add_dirs"] == [_real(extra)], got[0]


@case("R1 排隊 → drain：--repo 與 --add-dir 都帶到 _launch（cwd＝指定 repo，不是預設 repo）")
def _(w):
    other, extra = _setup(w)
    _full(w)
    rc, out = w.dispatch("dr-q", "貓", _prompt(w), "--expect", "/abs/R.md", "--repo", other, "--add-dir", extra)
    assert "已排隊" in out and not _bg_calls(w), (rc, out[-400:])
    w.agents()
    rc, out = w.dispatch("--drain")
    got = _launches(w)
    assert rc == 0 and "已從佇列釋放：dr-q" in out and len(got) == 1, (rc, got, out[-400:])
    cwd = got[0]["cwd"]
    assert cwd == _real(other), f"drain 開在 {cwd}，應為 {_real(other)}（預設 repo 是 {_real(w.wt)}）"
    assert got[0]["add_dirs"] == [_real(extra)] and got[0]["w"] == ["dr-q"], got[0]


@case("R2 排隊時佇列項完整保存派發參數：repo、add_dirs、expect、require、prompt（含必備宣稱）、prompt_file、slug、name")
def _(w):
    other, extra = _setup(w)
    _full(w)
    prompt = _prompt(w)
    w.dispatch("dr-q", "貓", prompt, "--expect", "/abs/R.md", "--require", "pr_state", "--repo", other, "--add-dir", extra)
    item = _queue_item(w, "dr-q")
    assert item, "沒有排進佇列"
    assert item.get("repo") == other and item.get("cwd") == other, (item.get("repo"), item.get("cwd"))
    assert item["add_dirs"] == [_real(extra)], item["add_dirs"]
    assert item["intent"].get("expect") == ["/abs/R.md"] and item["intent"].get("require") == ["pr_state"], item["intent"]
    assert item["slug"] == "dr-q" and item["name"] == "貓" and item.get("prompt_file") == prompt, item
    assert item["prompt"].startswith("任務\n") and "必須包含以下項目" in item["prompt"], item["prompt"][-200:]


@case("R3 舊佇列項（沒有 repo 欄位）→ drain 拒派並列出，不退回預設 repo、不刪")
def _(w):
    _setup(w)
    w.agents()
    legacy = {"slug": "old-q", "name": "舊", "prompt": "任務\n", "cwd": w.wt, "add_dirs": [],
              "intent": {"expect": ["/abs/R.md"]}, "queued_at": "2026-10-13T00:00:00", "priority": 0}
    _write(os.path.join(w.home, ".claude", "dispatch-queue", "old-q.json"), json.dumps(legacy))
    rc, out = w.dispatch("--drain")
    assert rc == 0 and "沒有 repo 欄位" in out and "old-q" in out, (rc, out[-400:])
    assert not _bg_calls(w), _bg_calls(w)
    assert _queue_item(w, "old-q"), "舊佇列項不該被刪"


@case("R4 佇列項的 repo 已不存在 → drain 拒派、佇列項保留")
def _(w):
    other, _ = _setup(w)
    _full(w)
    w.dispatch("dr-q", "貓", _prompt(w), "--expect", "/abs/R.md", "--repo", other)
    os.rename(other, other + "-moved")
    w.agents()
    rc, out = w.dispatch("--drain")
    assert rc != 0 and "--repo 目錄不存在" in out and not _bg_calls(w), (rc, out[-400:])
    assert _queue_item(w, "dr-q"), "佇列項不該被刪"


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


# 負對照：(說明, [(檔名, 原字串, 拿掉修正後)], 必須變紅, 必須仍綠)
MUTATIONS = [
    ("排隊不傳 repo（回到修正前的 enqueue 呼叫）",
     [("dispatch.sh", "cwd=sys.argv[5],\n                 prompt_file", "cwd=None,\n                 prompt_file")],
     {"R1", "R2"}, {"R0"}),
    ("drain 不還原 repo",
     [("dispatch.sh", '    _set_repo "$(python3 -c "import json,sys;print(json.loads(sys.argv[1])[\'repo\'])" "$NEXT")"\n',
       "")],
     {"R1", "R4"}, {"R0", "R2"}),
    ("drain 不擋缺 repo 的舊項（且不還原）",
     [("dispatch.sh", "    if not x.get('repo'):\n", "    if False:\n"),
      ("dispatch.sh", '    _set_repo "$(python3 -c "import json,sys;print(json.loads(sys.argv[1])[\'repo\'])" "$NEXT")"\n',
       "")],
     {"R3"}, {"R0"}),
    ("capacity 不寫 repo 欄位", [("capacity.py", '                   "repo": cwd or None,\n', "")], {"R1", "R2"}, {"R0"}),
]


def run_mutations():
    bad = 0
    for desc, edits, want_red, want_green in MUTATIONS:
        caught = run_cases(test_k2._apply(test_k2.SOURCES, edits), only=want_red | want_green, quiet=True)
        missed, leaked = want_red - set(caught), want_green & set(caught)
        bad += bool(missed or leaked)
        print(f"  {'✅' if not (missed or leaked) else '❌'} 拿掉「{desc}」→ 紅：{sorted(caught)}"
              + (f"，預期卻沒紅：{sorted(missed)}" if missed else "")
              + (f"，不該紅卻紅：{sorted(leaked)}" if leaked else ""))
    return bad, len(MUTATIONS)


def run_baseline(rev):
    """拿 git <rev> 的 dispatch.sh／capacity.py（例如修正前的 main）跑同一組案例。"""
    sources = dict(test_k2.SOURCES)
    for name in ("dispatch.sh", "capacity.py"):
        sources[name] = subprocess.run(["git", "-C", test_k2.HERE, "show", f"{rev}:dispatch/{name}"],
                                       capture_output=True, text=True, check=True).stdout
    print(f"基準版本：{rev}（dispatch.sh、capacity.py）")
    failed = run_cases(sources)
    print(f"\n{len(CASES) - len(failed)}/{len(CASES)} 通過（基準版本預期 R1/R2 紅）")
    return failed


if __name__ == "__main__":
    if "--baseline" in sys.argv:
        failed = run_baseline(sys.argv[sys.argv.index("--baseline") + 1])
        sys.exit(0 if {"R1", "R2"} <= set(failed) else 1)
    failed = run_cases(test_k2.SOURCES)
    print(f"\n{len(CASES) - len(failed)}/{len(CASES)} 通過")
    survived = 0
    if "--mutate" in sys.argv:
        print("\n負對照（拿掉修正，對應案例必須變紅）：")
        survived, total = run_mutations()
        print(f"\n{total - survived}/{total} 負對照符合預期")
    sys.exit(1 if failed or survived else 0)
