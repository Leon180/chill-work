#!/usr/bin/env python3
"""決策收件匣的負對照：把 panel_decisions.py／panel.py／js/decisions.js 各改壞一處，對應的測試必須變紅；跑完一定還原。

    python3 tests/decisions_mutants.py            # 後端突變跑單元測試；前端突變跑 chromium 瀏覽器測試

「測試綠」只證明測試沒抓到東西——沒有這一步，分不出是程式對了還是測試瞎了。
"""
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BROWSER = [sys.executable, os.path.join(ROOT, "tests", "run-browser-engines.py"), "--engine", "chromium", "-k", "decisions"]
UNIT = [sys.executable, "-m", "unittest", "tests.test_panel_decisions"]

MUTANTS = (
    ("panel_decisions.py", "        fcntl.flock(lock_fh, fcntl.LOCK_EX)\n", "        pass\n", UNIT, "拿掉行程之間的 flock"),
    ("panel_decisions.py", "    if size > limit_bytes:\n        return f\"{name} 太長",
     "    if False:\n        return f\"{name} 太長", UNIT, "超限不拒絕（等於默默收下）"),
    ("panel_decisions.py", "    except (OSError, ValueError) as exc:\n        raise DecisionsError(f\"讀不懂決策檔",
     "    except (OSError, ValueError) as exc:\n        return {}\n        raise DecisionsError(f\"讀不懂決策檔", UNIT, "壞檔當成空的（會被覆寫）"),
    ("panel_decisions.py", "        if entry[\"status\"] != OPEN:\n            return None, (409",
     "        if False:\n            return None, (409", UNIT, "已回覆的還能再回（送兩次）"),
    ("panel_decisions.py", "        if not ok:\n            return None, (502",
     "        if False:\n            return None, (502", UNIT, "送 orchestrator 失敗也標成已回覆"),
    ("panel_decisions.py", "    if not sid:\n        return \"\", \"這一則沒有登記來源 session",
     "    if False:\n        return \"\", \"這一則沒有登記來源 session", UNIT, "沒登記 session 也放行 also_session"),
    ("panel.py", "_DECISION_POST_RE = re.compile(r\"^/api/decisions/([0-9a-f]{12})/(answer|withdraw)$\")",
     "_DECISION_POST_RE = re.compile(r\"^/api/decisions/([0-9a-f]{12})/(\\w+)$\")", UNIT, "動作不再是封閉的兩條"),
    ("panel.py", "f\"{stamp}-{tag}-panel.md\" if tag else f\"{stamp}-panel.md\"", "f\"{stamp}-panel.md\"", UNIT,
     "inbox 檔名不帶決策 id（同秒互蓋）"),
    ("js/decisions.js", "'<h2>' + esc(d.title) + '</h2>'", "'<h2>' + d.title + '</h2>'", BROWSER, "閱讀窗格標題不跳脫"),
    ("js/decisions.js", "return '<pre>' + esc(nl >= 0 ? seg.slice(nl + 1) : seg) + '</pre>';",
     "return '<pre>' + (nl >= 0 ? seg.slice(nl + 1) : seg) + '</pre>';", BROWSER, "程式碼區塊不跳脫"),
    ("js/decisions.js", "    if (/^https?:\\/\\//i.test(link)) {", "    if (true) {", BROWSER, "相關連結不檢查 scheme"),
    ("js/decisions.js", ".filter(function (d) { return d && ID_RE.test(d.id); })", ".filter(function (d) { return d; })",
     BROWSER, "不驗 id 就放進 data-*"),
    ("js/decisions.js", "also_session: !!DRAFT.also", "also_session: true", BROWSER, "預設就送來源 session"),
    ("js/decisions.js", "    if (!force && key === READ_KEY) return;\n", "", BROWSER, "輪詢重畫把游標踢出文字框"),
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
