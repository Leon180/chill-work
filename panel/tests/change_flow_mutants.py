#!/usr/bin/env python3
"""變更流向的負對照：把 js/change-flow.js 與 progress_flow.py 各改壞一處，對應的測試必須變紅；跑完一定還原。

    python3 tests/change_flow_mutants.py            # 前端突變跑 chromium 瀏覽器測試；判定突變跑單元測試

「測試綠」只證明測試沒抓到東西——沒有這一步，分不出是程式對了還是測試瞎了。
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BROWSER = [sys.executable, os.path.join(ROOT, "tests", "run-browser-engines.py"), "--engine", "chromium", "-k", "change-flow"]
UNIT = [sys.executable, "-m", "unittest", "tests/test_progress_flow.py"]

MUTANTS = (
    ("js/change-flow.js", "return lag.over ? '<span", "return true ? '<span", BROWSER, "⚠️ 不看伺服器的 over"),
    ("js/change-flow.js", "+ '<span class=\"cf-title\" title=\"' + esc(r.title) + '\">' + esc(r.title)",
     "+ '<span class=\"cf-title\" title=\"' + esc(r.title) + '\">' + r.title", BROWSER, "PR 標題不跳脫"),
    ("js/change-flow.js", "const safeUrl = u => /^https:\\/\\/github\\.com\\//.test(String(u || '')) ? String(u) : '';",
     "const safeUrl = u => String(u || '');", BROWSER, "連結不過白名單"),
    ("js/change-flow.js", "const state = BADGE[st.state] ? st.state : 'unknown';", "const state = 'done';", BROWSER, "徽章一律 ✅"),
    ("progress_flow.py", "        \"github_only\": bool(files) and all(", "        \"github_only\": all(", UNIT, "空的變更也當成只改 .github"),
    ("progress_flow.py", "    if dev[\"state\"] == UNKNOWN:\n        return None, change, dev[\"reason\"]",
     "    if dev[\"state\"] == UNKNOWN:\n        dev = _st(DONE)", UNIT, "develop 判不出也列進 C"),
    ("progress_flow.py", "    return {\"lag_s\": lag, \"kind\": arrival[\"kind\"], \"over\": lag > threshold_s}",
     "    return {\"lag_s\": lag, \"kind\": arrival[\"kind\"], \"over\": lag >= 0}", UNIT, "門檻不生效"),
    ("progress_flow.py", "    if base != \"main\" and not stages.is_hotfix(pr):\n        return",
     "    if False:\n        return", UNIT, "base feature 的 PR 也算"),
    ("progress_flow.py", "(\"label_na\", f\"label「{SYNC_NA_LABEL}」\", (\"A\", \"C\")),",
     "(\"label_na\", f\"label「{SYNC_NA_LABEL}」\", (\"A\", \"B\", \"C\")),", UNIT, "label 也排除 B"),
)


def main():
    survived = 0
    for rel, old, new, cmd, what in MUTANTS:
        path = os.path.join(ROOT, rel)
        with open(path, encoding="utf-8") as fh:
            original = fh.read()
        if original.count(old) != 1:
            print(f"?? 找不到突變點（{what}）：程式改過了，突變要跟著改")
            survived += 1
            continue
        try:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(original.replace(old, new))
            r = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=900)
        finally:
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(original)
        killed = r.returncode != 0
        survived += not killed
        print(f"{'殺掉' if killed else '存活'}  {rel}：{what}")
    print("全部殺掉" if not survived else f"{survived} 個突變存活")
    return 1 if survived else 0


if __name__ == "__main__":
    sys.exit(main())
