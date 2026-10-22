#!/usr/bin/env python3
"""chill-release：release 式部署（DESIGN-release-deploy；Leon 決策 37d70c8b0072）。

  chill_release.py build <commit> --repo <chill-work> --version 0.3.0 [--allow-any-commit]
  chill_release.py verify <release>
  chill_release.py diff <release> --sub dispatch --against ~/.claude/skills/dispatch [--map scrub-map.json] [--expected expected.txt]
  chill_release.py switch <release> --target personal|work|all [--dry-run] [--force-retry]
  chill_release.py rollback --target personal|work|all
  chill_release.py prune [--keep 5] [--apply]
  chill_release.py status [--json]

切換只能由 Leon 下（面板按鈕或這支 CLI）；orchestrator 每次都要先經決策收件匣同意。worker 的 settings 擋寫 ~/.chill-work（R5）。
根目錄：CHILL_HOME（預設 ~/.chill-work）。
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)
import rel_build  # noqa: E402
import rel_layout  # noqa: E402
import rel_normdiff  # noqa: E402
import rel_switch  # noqa: E402


def _print(obj, as_json):
    if as_json:
        print(json.dumps(obj, ensure_ascii=False, indent=1))
        return
    for key, value in obj.items():
        if isinstance(value, list):
            print(f"{key}:")
            for item in value:
                print(f"  {item}")
        else:
            print(f"{key}: {value}")


def cmd_build(a):
    name = rel_build.build(a.repo, a.commit, a.version, allow_any=a.allow_any_commit)
    info = rel_layout.build_info(name)
    print(f"{name}  kind={info.get('kind')}  上一版={info.get('previous') or '—'}  {len(info.get('changed', []))} 檔有變")
    for line in info.get("log", [])[:20]:
        print(f"  {line}")
    return 0


def cmd_verify(a):
    problems = rel_build.verify(a.release)
    print("MANIFEST 一致" if not problems else "\n".join(problems))
    return 0 if not problems else 1


def cmd_diff(a):
    tree = os.path.join(rel_layout.release_path(a.release), a.sub) if a.sub else rel_layout.release_path(a.release)
    report = rel_normdiff.compare(tree, os.path.expanduser(a.against), a.map, a.expected)
    for line in report["unexpected"][:200]:
        print(line)
    print(f"非預期差異 {len(report['unexpected_keys'])} 段；預期內 {report['expected']} 段；只在 release {len(report['only_release'])} 檔；"
          f"只在對照 {len(report['only_other'])} 檔")
    return 0 if not report["unexpected"] else 1


def cmd_switch(a):
    result = rel_switch.switch(a.release, a.target, force_retry=a.force_retry, dry_run=a.dry_run)
    _print(result, a.json)
    return 0 if result.get("ok") else (3 if result.get("stuck") else 1)


def cmd_rollback(a):
    result = rel_switch.rollback(a.target)
    _print(result, a.json)
    return 0 if result.get("ok") else 1


def cmd_prune(a):
    doomed = rel_switch.prune(a.keep, apply=a.apply)
    print(("刪了 " if a.apply else "會刪（dry-run；加 --apply 才刪）") + (", ".join(doomed) or "沒有"))
    return 0


def cmd_status(a):
    rows = [{"name": n, "built_at": i.get("built_at", ""), "kind": i.get("kind", ""),
             "bad": n in rel_layout.bad()} for n, i in rel_layout.all_releases()]
    out = {"home": rel_layout.home(), "links": rel_layout.links(), "releases": rows, "recent": rel_layout.revisions()[-5:]}
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0
    for link, target in out["links"].items():
        print(f"{link:<17} → {target or '（沒有）'}")
    for r in rows:
        print(f"  {r['name']:<28} {r['kind']:<8} {r['built_at']}" + ("  ✗ bad" if r["bad"] else ""))
    return 0


def parser():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("commit")
    b.add_argument("--repo", required=True)
    b.add_argument("--version", required=True)
    b.add_argument("--allow-any-commit", action="store_true", help="演練／測試用：不要求 commit 在 main 上")
    v = sub.add_parser("verify")
    v.add_argument("release")
    d = sub.add_parser("diff")
    d.add_argument("release")
    d.add_argument("--against", required=True, help="對照目錄（例如 ~/.claude/skills/dispatch）")
    d.add_argument("--sub", help="release 裡對應的子目錄（例如 dispatch）")
    d.add_argument("--map")
    d.add_argument("--expected")
    s = sub.add_parser("switch")
    s.add_argument("release")
    s.add_argument("--target", required=True, choices=sorted(rel_layout.TARGET_LINKS))
    s.add_argument("--dry-run", action="store_true")
    s.add_argument("--force-retry", action="store_true")
    s.add_argument("--json", action="store_true")
    r = sub.add_parser("rollback")
    r.add_argument("--target", required=True, choices=sorted(rel_layout.TARGET_LINKS))
    r.add_argument("--json", action="store_true")
    p = sub.add_parser("prune")
    p.add_argument("--keep", type=int)
    p.add_argument("--apply", action="store_true")
    st = sub.add_parser("status")
    st.add_argument("--json", action="store_true")
    return ap


def main(argv=None):
    a = parser().parse_args(argv)
    fn = {"build": cmd_build, "verify": cmd_verify, "diff": cmd_diff, "switch": cmd_switch,
          "rollback": cmd_rollback, "prune": cmd_prune, "status": cmd_status}[a.cmd]
    try:
        return fn(a)
    except (rel_build.BuildError, ValueError, FileNotFoundError) as exc:
        print(f"❌ {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
