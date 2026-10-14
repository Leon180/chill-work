#!/usr/bin/env python3
"""獨立重跑 worker 宣稱的依據——不是重做任務，是重跑它拿來說服人的那幾件事。

## 為什麼

2026-09-06：`a06f0d0d` 停滯 103 小時後被 `--wake` 喚醒，一輪就交出很好的結論
（blob 比對、抓到 squash 陷阱、主動更正自己的前提）。**然後 orchestrator 原封不動
把它的結論轉述給 Leon。** 那正是「done 但零產出」的 `ccea6efd` 能發生的原因：
**我們一直在驗證「有沒有回報」，沒有在驗證「回報是不是真的」。**

現有的 `broken_promises()` 只查「宣稱的產物檔案存不存在」，查不到內容對不對。

## 設計上的兩個硬決定

**① 只驗依據，不重做任務。** 重做任務的成本等於再跑一次；重跑依據通常是幾個
`git cat-file` 與 `gh` 查詢。成本差兩個數量級，而抓到的是同一類謊。

**② 述詞是封閉集合，沒有 `run_command`。**
claims 由 worker 產生。如果述詞能帶任意指令，等於讓 worker 決定 orchestrator 執行什麼
——那是提權，不是驗證。新增述詞要改這個檔，不能由資料驅動。

## claims 格式

`<worktree>/CLAIMS.jsonl` 或 `~/.claude/jobs/<id>/claims.jsonl`，一行一個 JSON：

    {"kind":"pr_state","pr":7035,"state":"MERGED","why":"我那輪的修正已隨它進去"}
    {"kind":"blob_equal","a":"be1dc2ae88:path/x_test.go","b":"HEAD:path/x_test.go"}
    {"kind":"no_unpushed","path":"/abs/worktree"}

`why` 是給人看的，不參與判定。
"""
import json
import os
import subprocess
import sys

import verify_rules

JOBS = os.path.expanduser("~/.claude/jobs")
# claim 沒帶 _cwd 時的預設 repo。2026-10-14：打包時被寫死成不存在的 /Users/me/…，那些 claim 會一律「驗不動」；
# 改讀 dispatch 的 config（repo.root），讀不到才退回目前目錄。
try:
    import config as _config
    REPO = getattr(_config, "REPO", "") or os.getcwd()
except Exception:  # noqa: BLE001 — config.json 缺或壞：驗證器不能因此不能 import
    REPO = os.getcwd()


def _run(*args, timeout=60, retry=1, strip=True):
    """回 (rc, stdout, stderr)。不丟例外——驗證器自己壞掉不該看起來像「宣稱為假」。

    **stderr 一定要帶回去。** 2026-09-06 第一版把 stderr 丟掉，於是 `gh` 的暫時性失敗
    印成「查不到 PR #7035」——與「這條宣稱是假的」長得一模一樣。
    這個工具存在的理由就是消除這種混淆，第一版卻在自己身上犯了。

    `retry` 是為了網路類的暫時失敗：同一條查詢前一分鐘成功、下一分鐘失敗，
    重試一次就能把「壞掉」與「為假」分開。
    """
    last = (-1, "", "<未執行>")
    for attempt in range(retry + 1):
        try:
            p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
            # strip=False：porcelain 的第一欄可能是空白（` M path`），剝掉就解析錯（K-2b）
            last = (p.returncode, p.stdout.strip() if strip else p.stdout, p.stderr.strip())
            if p.returncode == 0:
                return last
        except (OSError, subprocess.SubprocessError) as exc:
            last = (-1, "", f"<執行失敗: {exc}>")
    return last


def _git(*args, cwd=REPO, timeout=60):
    return _run("/usr/bin/git", "-C", cwd, *args, timeout=timeout)


# ── 述詞。每個回 (通過?, 說明)。說明要能讓人自己重跑，不是只寫 pass/fail ──

def _pr_repo(c):
    """PR 在哪個 repo：claim 給了就用；沒給就問 worker worktree（_cwd）的 origin。

    2026-10-02 提案①：原本沒給 repo 一律查預設 repo，派到別的 repo 的 4 支 worker
    被查成預設 repo 多年前同號的 PR → 判不符隔離，實際那 4 支 PR 都是 OPEN。
    派到預設 repo 的 worktree，origin 就是預設 repo，行為不變。
    兩者都問不到 → None，呼叫端回「驗不動」，**不再猜預設 repo**。
    """
    if c.get("repo"):
        return c["repo"]
    rc, url, _ = _git("config", "--get", "remote.origin.url", cwd=c.get("_cwd") or REPO)
    return verify_rules.repo_of(url) if rc == 0 else None


def c_pr_state(c):
    """PR 的實際狀態。這是最常被宣稱、也最容易過期的一種。"""
    repo = _pr_repo(c)
    if not repo:
        return None, f"PR #{c['pr']} 不知道在哪個 repo（claim 沒寫 repo、worktree 也讀不到 origin）"
    rc, out, err = _run("gh", "pr", "view", str(c["pr"]), "--repo", repo,
                   "--json", "state,mergedAt", "-q", ".state + \" \" + (.mergedAt // \"\")", retry=2)
    if rc != 0:
        return None, f"查不到 PR #{c['pr']}（rc={rc}）：{(err or out)[:110]}"
    actual = out.split()[0] if out else "?"
    ok = actual.upper() == str(c["state"]).upper()
    return ok, f"PR #{c['pr']} 實際 {actual}（宣稱 {c['state']}）{' ' + out.split()[1] if len(out.split())>1 else ''}"


def c_blob_equal(c):
    """兩個 <ref>:<path> 的 blob 是否逐位元組相同。

    這是 squash merge 之下唯一可信的「內容有沒有進去」判準——
    commit sha 比對與 cherry-pick 比對都會給假答案（2026-09-06 實測）。
    """
    hashes = []
    for side in ("a", "b"):
        rc, out, err = _git("rev-parse", c[side], cwd=c.get("_cwd") or REPO)
        if rc != 0:
            return None, f"取不到 {c[side]}（rc={rc}）：{(err or out)[:90]}"
        hashes.append(out)
    ok = hashes[0] == hashes[1]
    return ok, f"{c['a']} = {hashes[0][:12]} / {c['b']} = {hashes[1][:12]}"


def c_checks_green(c):
    repo = _pr_repo(c)
    if not repo:
        return None, f"PR #{c['pr']} 不知道在哪個 repo（claim 沒寫 repo、worktree 也讀不到 origin）"
    rc, out, err = _run("gh", "pr", "checks", str(c["pr"]), "--repo", repo, retry=2)
    # ⚠️ `gh pr checks` 在**有 check 失敗時回 rc=1**，那是資料不是錯誤。
    # 第一版把 rc≠0 一律當「查不到」→ 一支 CI 紅掉的 PR 會被報成「驗不動」而不是「不符」，
    # 正好在最該出聲的時候沉默（2026-09-06 被反例抓到）。
    # 判準改成：**只要 stdout 解析得出 check 列，就以資料為準**；解析不出才算查不動。
    lines = [l for l in out.splitlines() if "\t" in l]
    if not lines:
        return None, f"取不到 check 列（rc={rc}）：{(err or out)[:110]}"
    bad = [l for l in lines if "\tfail" in l or "\tcancelled" in l or "\ttimed_out" in l]
    pend = [l for l in lines if "\tpending" in l]
    ok = not bad and not pend
    first = (bad or pend or [""])[0].split("\t")[0][:30]
    # K-2b：計數由執行端從 gh 輸出算，轉給 auto_verify 分辨「CI 還在跑」與「CI 紅」。
    return ok, (f"失敗 {len(bad)} 待跑 {len(pend)}（共 {len(lines)} 項）"
                + (f" ← {first}" if not ok else "")), {
        "ci": {"failed": len(bad), "pending": len(pend), "total": len(lines)}}


def c_clean_worktree(c):
    """K-2b：未追蹤的流程產物／工具雜訊／派工 expect 不算（規則在 verify_rules，只有一份）。
    `_expect` 由 load_claims 從派工 intent 填入，worker 在 claim 裡寫的同名欄位會先被剝掉。"""
    rc, out, err = _run("/usr/bin/git", "-C", c["path"], *verify_rules.STATUS_ARGS, strip=False)
    if rc != 0:
        return None, f"不是有效的 worktree：{c['path']}（{(err or out)[:70]}）"
    dirty, exempt = verify_rules.split_dirty(out, c["path"], c.get("_expect") or [])
    note = ("（不算的未追蹤檔：" + "、".join(f"{p}〔{why}〕" for p, why in exempt[:4])
            + ("…" if len(exempt) > 4 else "") + "）") if exempt else ""
    first = f" ← {dirty[0][0]} {dirty[0][1][:60]}" if dirty else ""
    return (not dirty), f"未提交 {len(dirty)} 檔{first}{note}"


def c_no_unpushed(c):
    """「只存在本機」= 不在任何遠端 ref 上。**不要用 origin/<branch>..HEAD**
    ——rebase／merge 之後會嚴重高估（實測曾報 73，實際 1）。"""
    rc, out, err = _git("log", "--oneline", "HEAD", "--not", "--remotes", cwd=c["path"])
    if rc != 0:
        return None, f"不是有效的 worktree：{c['path']}（{(err or out)[:70]}）"
    n = len(out.splitlines())
    # K-2b：只在本機合併的 repo（面板），「不在任何遠端」是設計本身，不是沒備份。
    # 由執行端依登記表＋git common dir＋pushurl 判，不看 claim 寫什麼（verify_rules.local_merge_repo）。
    repo, why = verify_rules.local_merge_repo(c["path"], lambda wt, *a: _git(*a, cwd=wt))
    if repo:
        return True, f"不適用：{why}；本機領先 {n} 個 commit，合進 main 由 panel_merge_restart 的 A4 前提負責", {"na": True}
    return (n == 0), f"只存在本機的 commit：{n}" + (f"（{out.splitlines()[0][:50]}…）" if n else "")


def c_file_exists(c):
    p = os.path.expanduser(c["path"])
    if not os.path.exists(p):
        return False, f"不存在：{p}"
    size = os.path.getsize(p)
    need = c.get("min_bytes", 1)
    return (size >= need), f"{size:,} bytes（門檻 {need:,}）"


def c_commit_on_remote(c):
    # K-2：跟 blob_equal 一樣在 worker 的 worktree 問（_cwd）。原本寫死問主 checkout，
    # 別的 repo（面板、另一個服務 repo）的 sha 在那裡查不到 → 永遠「驗不動」。
    rc, out, err = _git("branch", "-r", "--contains", c["sha"], cwd=c.get("_cwd") or REPO)
    if rc != 0:
        return None, f"查不到 commit {c['sha'][:10]}（rc={rc}）：{(err or out)[:90]}"
    refs = [l.strip() for l in out.splitlines() if l.strip()]
    return bool(refs), f"在 {len(refs)} 個遠端 ref 上" + (f"（{refs[0]}）" if refs else "")


def c_grep_absent(c):
    """宣稱「某個東西已經清乾淨了」時用。

    ⚠️ **必須排除 `.git/`。** 這裡呼叫的是 grep **二進位檔**，而這台機器的 shell 把 `grep`
    換成了帶 `--exclude-dir=.git` 的函式 —— 於是 worker 在終端機自我檢查得 0 命中、
    驗證器得 4 命中（打到 git 自帶的 `sendemail-validate.sample`）。
    2026-09-08 由 `a8d52ac5` 發現，而且它的判斷是對的：**會騙人的是終端機那一邊**，
    因為人在終端機看到的與驗證器看到的不是同一個母體。
    """
    rc, out, err = _run("grep", "-rn", "--exclude-dir=.git", "--", c["pattern"],
                        os.path.expanduser(c["path"]))
    n = len(out.splitlines()) if out else 0
    return (n == 0), f"命中 {n} 處" + (f"（{out.splitlines()[0][:60]}）" if n else "")


CHECKS = {
    "pr_state": c_pr_state,
    "blob_equal": c_blob_equal,
    "checks_green": c_checks_green,
    "clean_worktree": c_clean_worktree,
    "no_unpushed": c_no_unpushed,
    "file_exists": c_file_exists,
    "commit_on_remote": c_commit_on_remote,
    "grep_absent": c_grep_absent,
}


def load_claims(jid):
    """回 (claims, 來源路徑)。找不到回 ([], None)——**沒有 claims 不是通過，是沒驗**。"""
    import inbox
    cands = [os.path.join(JOBS, jid, "claims.jsonl")]
    wt = (inbox._job(jid) or {}).get("worktreePath")
    expect = verify_rules.intent_expect(jid)
    if wt:
        cands.insert(0, os.path.join(wt, "CLAIMS.jsonl"))
    for path in cands:
        if os.path.exists(path):
            out = []
            with open(path) as fh:
                for i, line in enumerate(fh, 1):
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    try:
                        obj = json.loads(line)
                        # K-2b：`_` 開頭是執行端注入的欄位。worker 寫的同名欄位先剝掉再填（下面）——
                        # 否則 claim 裡寫 `"_expect": ["src/x.go"]` 就能讓 clean_worktree 放過未 commit 的碼。
                        obj = ({k: v for k, v in obj.items() if not str(k).startswith("_")}
                               if isinstance(obj, dict) else {"kind": "<不是 JSON 物件>"})
                    except ValueError as exc:
                        obj = {"kind": "<壞掉的 JSON>", "_err": f"第 {i} 行: {exc}"}
                    # worker 的 ref（尤其 `HEAD`）是相對**它的 worktree** 說的。
                    # 2026-09-07：`eceade1d` 的 5 個 blob_equal 全被判不符，因為這裡
                    # 一律在主 checkout（develop）解析 HEAD——比對的根本是另一棵樹。
                    # 症狀是「worker 說謊」，病因是驗證器問錯了對象。
                    # 這是同一天第三次「驗證器誤判」，也是最貴的一次：它會把一份
                    # 全部做對的交付整份打成可疑。
                    obj["_cwd"] = wt or REPO
                    obj["_expect"] = expect
                    out.append(obj)
            return out, path
    return [], None


def required(jid):
    """派工當下（`--require` / `--expect`）指定的必備宣稱。回 (kinds, paths)。

    **為什麼必須由派工方指定**：claims 若完全由 worker 自選，它可以只列必然為真的、
    或一條都不列——那還是自報，只是換了個格式。指定之後，「省略」本身就變成不通過。
    """
    try:
        import inbox
        it = (inbox.intents() or {}).get(verify_rules.job_key(jid)) or {}
    except (ImportError, OSError, ValueError):
        return [], []
    return [k for k in (it.get("require") or []) if k], list(it.get("expect") or [])


# K-2：`--json` 輸出給 next_action.py／auto_verify.py 用。**只帶執行端需要的欄位，
# 白名單複製**——worker 在 claim 裡多寫的任何欄位（例如自標「推送前類」）不會出現在這裡，
# 下游就算想信也拿不到。
_ECHO_FIELDS = ("path", "a", "b", "sha", "pr", "state", "repo", "pattern", "min_bytes")


# K-2b：述詞可以多回一個 dict，給下游判定用。**只收這幾個 key**，而且只來自述詞本身（執行端算的），
# 不來自 claim：ci＝checks_green 的失敗／待跑計數，na＝這條在這個 repo 結構上不適用。
_EXTRA_FIELDS = ("ci", "na")


def _judge(c):
    """跑一條 claim。回 (ok, detail, extra)；未知述詞回 (None, 說明, {})。"""
    fn = CHECKS.get(c.get("kind")) if isinstance(c, dict) else None
    if fn is None:
        return None, "未知述詞 —— 述詞是封閉集合，新增要改 verify.py", {}
    try:
        got = fn(c)
    except (KeyError, TypeError) as exc:
        return None, f"claim 欄位不全：{exc}", {}
    extra = got[2] if len(got) > 2 and isinstance(got[2], dict) else {}
    return got[0], got[1], {k: extra[k] for k in _EXTRA_FIELDS if k in extra}


def evaluate(jid):
    """結構化結果，不印東西。`verify()` 與 `--json` 共用這一份判定。"""
    claims, src = load_claims(jid)
    req_kinds, req_paths = required(jid)
    out = {"job": jid, "source": src, "results": [], "missing": [],
           "required": {"kinds": req_kinds, "paths": req_paths}}
    if src is None:
        out["rc"] = 2
        return out
    for index, c in enumerate(claims):
        ok, detail, extra = _judge(c)
        row = {"index": index, "kind": c.get("kind"), "ok": ok, "detail": detail,
               "known": c.get("kind") in CHECKS, "cwd": c.get("_cwd")}
        row.update({k: c[k] for k in _ECHO_FIELDS if k in c and isinstance(c[k], (str, int))})
        row.update(extra)
        out["results"].append(row)
    seen_kinds = {c.get("kind") for c in claims}
    seen_paths = {os.path.expanduser(str(c.get("path", ""))) for c in claims
                  if c.get("kind") == "file_exists"}
    seen_bases = {os.path.basename(p) for p in seen_paths}
    out["missing"] = ([{"what": "kind", "value": k} for k in req_kinds if k not in seen_kinds]
                      + [{"what": "file_exists", "value": p} for p in req_paths
                         if os.path.expanduser(p) not in seen_paths
                         and os.path.basename(p) not in seen_bases])
    counts = {"good": sum(r["ok"] is True for r in out["results"]),
              "bad": sum(r["ok"] is False for r in out["results"]) + len(out["missing"]),
              "err": sum(r["ok"] is None for r in out["results"])}
    out["counts"] = counts
    out["rc"] = 1 if counts["bad"] else 0
    return out


def verify(jid):
    claims, src = load_claims(jid)
    req_kinds, req_paths = required(jid)
    if src is None:
        print(f"❌ {jid} 沒有 CLAIMS.jsonl —— **這不是通過，是沒驗**。")
        print(f"   期望位置：<worktree>/CLAIMS.jsonl 或 {JOBS}/{jid}/claims.jsonl")
        return 2
    print(f"claims 來源：{src}（{len(claims)} 條）\n")
    good = bad = err = 0
    for c in claims:
        kind = c.get("kind")
        if kind not in CHECKS:
            print(f"  ⚠️  未知述詞 {kind!r} —— 述詞是封閉集合，新增要改 verify.py")
            err += 1
            continue
        ok, detail, extra = _judge(c)
        mark = {True: "✅", False: "❌", None: "⚠️ "}[ok]
        if extra.get("na"):
            mark = "➖"
        elif ok is False and (extra.get("ci") or {}).get("pending") and not extra["ci"].get("failed"):
            mark = "⏳"      # CI 還在跑、沒有失敗：收工自動 verify 記成 awaiting_ci，不隔離
        print(f"  {mark} {kind:<18} {detail}")
        if c.get("why"):
            print(f"       宣稱用途：{c['why'][:90]}")
        good += ok is True
        bad += ok is False
        err += ok is None
    # 派工方指定的必備項目：**少列＝不通過**，不是「驗不動」。
    # 「只列會過的項目」與「什麼都沒做」在報告裡長得一模一樣，這一段就是拿來分開它們的。
    seen_kinds = {c.get("kind") for c in claims}
    # 比對用 basename 而不是完整路徑：`--expect` 常給相對路徑（派工當下還不知道
    # worktree 在哪），worker 則必然用絕對路徑。2026-09-07 因此誤判過一次——
    # **驗證器誤判比漏判更傷**，它會讓人去質問一個做對事的 worker。
    seen_paths = {os.path.expanduser(str(c.get("path", ""))) for c in claims
                  if c.get("kind") == "file_exists"}
    seen_bases = {os.path.basename(p) for p in seen_paths}
    missing = [k for k in req_kinds if k not in seen_kinds]
    missing_p = [p for p in req_paths
                 if os.path.expanduser(p) not in seen_paths
                 and os.path.basename(p) not in seen_bases]
    if req_kinds or req_paths:
        print(f"\n  ── 派工時指定的必備宣稱（{len(req_kinds)} 種述詞 / {len(req_paths)} 個預期產物）──")
        for k in req_kinds:
            print(f"  {'✅' if k not in missing else '❌'} 必備述詞 {k}")
        for p in req_paths:
            ok_p = (os.path.expanduser(p) in seen_paths
                    or os.path.basename(p) in seen_bases)
            print(f"  {'✅' if ok_p else '❌'} 必備產物宣稱 file_exists → {p}")
        bad += len(missing) + len(missing_p)
        if missing or missing_p:
            print("  → 少列的項目按**不通過**計。派工時就告訴過它要列什麼，漏列不是疏忽是結果。")
        if "no_unpushed" in req_kinds:
            print("  ⚠️ 提醒：`no_unpushed` 與「本輪不要 push」的任務**自相矛盾**——"
                  "不 push 就必然有只存在本機的 commit。要驗『手上的東西有沒有備份』"
                  "請改用 `commit_on_remote`，或在允許 push 的任務才用它。")

    print(f"\n  相符 {good}　不符 {bad}　驗不動 {err}")
    if bad:
        print("  → 用 dispatch.sh --wake 把不符的項目送回去要它重做。")
    if err:
        print("  → 「驗不動」不等於通過。查不動的項目要另外處理，不要當成沒問題。")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    _args = [a for a in sys.argv[1:] if a != "--json"]
    if "--json" in sys.argv[1:]:
        _doc = evaluate(_args[0] if _args else "")
        print(json.dumps(_doc, ensure_ascii=False))
        sys.exit(_doc["rc"])
    sys.exit(verify(_args[0] if _args else ""))
