#!/usr/bin/env python3
"""數「寫死的顏色」與「px 字級」，並把顏色分成三類，給 FONTSIZE-DARKMODE.md 的收斂統計用。

**為什麼要一支程式而不是 grep**：`grep -c '#[0-9a-f]\\{3,8\\}'` 在 panel.html 上會數到 238，
其中二十幾個是 **`#cafe` 這個 id 選擇器**（`#cafe` 剛好是合法的四位 hex）。
2026-09-15 orchestrator 盤點寫的「242 處」就是這樣數出來的，直接引用會高估約 12%。

判準（兩道，缺一不可）：
  1. 必須在 `{ … }` 裡面——選擇器永遠在外面。**只靠「前面有沒有 `:`」不夠**：
     `#cafe .cat:hover,#cafe .cat:focus{…}` 的第二個 `#cafe` 前面就有 `:hover` 的冒號，
     只用第一版的判準會把它算成顏色（實測，這支自己踩過）。
  2. 在宣告的值那一側（從該行最後一個 `{`／`;` 起算，前面出現過 `:`）。

分類（--list 會標出來）：
  token   宣告的屬性名是 `--*`——色票定義，**hex 就該在這裡**，不算未收斂。
  stage   舞台插畫（`#cafe` 底下、`.rug`／`.fixture`／`.bubble`／`.cat` 等）與舊咖啡廳色票。
          深色模式對它只降亮度不換色，所以刻意保留原色。
  rule    其餘——介面規則裡還寫死的顏色，這個數字要趨近 0。

跑法：
    python3 tests/count_colors.py                 # panel.html / js/tracking.js / term.html
    python3 tests/count_colors.py --list          # 連每一處的行號與分類一起印
"""
import re
import sys
import os

HEX = re.compile(r"#[0-9a-fA-F]{3,8}\b")
RGBA = re.compile(r"\brgba?\(")
FONT_PX = re.compile(r"font(?:-size)?\s*:[^;}\n]*?\b[0-9.]+px")
VAR = re.compile(r"var\(--")
# 屬性名要收得進數字：`--wood2` 這種名字用 [-a-zA-Z]+ 會對不上，於是色票被誤判成規則。
PROP = re.compile(r"([-a-zA-Z0-9]+)\s*:[^:;{]*$")

# 舞台插畫：`#cafe` 底下的一切，加上住在全域選擇器但只畫在舞台上的那幾個。
STAGE_SELECTORS = ("#cafe", ".rug", ".fixture", ".bubble", ".cat", "#nest", "#imp-preview",
                   "#hint", "#deeplink", "#empty", ".art", "#stage-frame")


def _stage(selector):
    """選擇器裡有沒有舞台的東西。**要看邊界**：`.trk-cat`（任務動態的標籤）裡有 `.cat`，
    但它在右邊那一格不在舞台上——不看邊界的話 js/tracking.js 的 12 處會整批被歸成「舞台」，
    而那正是最不該被放過的一類（實測，這支自己踩過）。"""
    for tok in STAGE_SELECTORS:
        for m in re.finditer(re.escape(tok), selector):
            before = selector[m.start() - 1] if m.start() else " "
            after = selector[m.end():m.end() + 1]
            if before in " ,>+~(\t" and not (after and (after.isalnum() or after in "-_")):
                return True
    return False


def scan(path):
    """回 (hits, rgba, font_px, var_count)；hits 是 (line, hex, kind)。"""
    text = open(path, encoding="utf-8").read()
    hits, rgba, fonts, vars_ = [], 0, 0, 0
    depth = 0
    selector = ""          # 目前這個 { } 區塊的選擇器（用來判斷是不是舞台）
    pending = ""           # 還沒遇到 `{` 的那一段，就是選擇器
    for n, line in enumerate(text.splitlines(), 1):
        rgba += len(RGBA.findall(line))
        fonts += len(FONT_PX.findall(line))
        vars_ += len(VAR.findall(line))
        i = 0
        while i < len(line):
            ch = line[i]
            if ch == "{":
                depth += 1
                if depth == 1:
                    selector = pending.strip()
                pending = ""
            elif ch == "}":
                depth = max(0, depth - 1)
                pending = ""
            elif depth == 0:
                pending += ch
            i += 1
            if depth == 0:
                continue
            m = HEX.match(line, i - 1)
            if not m:
                continue
            head = line[:i - 1]
            cut = max(head.rfind("{"), head.rfind(";"), head.rfind("}"))
            if ":" not in head[cut + 1:]:
                continue                       # 值那一側才算（`{` 之後、`:` 之前的不算）
            prop = PROP.search(head[cut + 1:])
            name = prop.group(1) if prop else ""
            kind = "token" if name.startswith("--") else ("stage" if _stage(selector) else "rule")
            hits.append((n, m.group(0), kind))
            i = m.end()
    return hits, rgba, fonts, vars_


def main(argv):
    show = "--list" in argv or os.environ.get("COUNT_COLORS_LIST") == "1"
    # 預設掃的是「會畫出介面的那幾支」。js/*.js 各自注入自己的樣式，
    # 漏掉任何一支，深色模式就會在那一塊留下一片白（對話框與燈箱正是這樣被抓到的）。
    paths = [a for a in argv[1:] if not a.startswith("--")] or \
        ["panel.html", "js/tracking.js", "js/close-sweep.js", "js/confirm.js",
         "js/progress.js", "js/change-flow.js", "term.html"]
    total = {"token": 0, "stage": 0, "rule": 0, "rgba": 0, "font_px": 0, "var": 0}
    for p in paths:
        hits, rgba, fonts, vars_ = scan(p)
        by = {"token": 0, "stage": 0, "rule": 0}
        for _, _, k in hits:
            by[k] += 1
        total["token"] += by["token"]
        total["stage"] += by["stage"]
        total["rule"] += by["rule"]
        total["rgba"] += rgba
        total["font_px"] += fonts
        total["var"] += vars_
        print(f"{os.path.basename(p):<16} hex={len(hits):<4} "
              f"(色票 {by['token']} / 舞台 {by['stage']} / **規則 {by['rule']}**)  "
              f"rgba={rgba:<3} font-px={fonts:<4} var()={vars_}")
        if show:
            for n, h, k in hits:
                print(f"    {k:<6} {os.path.basename(p)}:{n}: {h}")
    print(f"{'合計':<14} hex={total['token'] + total['stage'] + total['rule']:<4} "
          f"(色票 {total['token']} / 舞台 {total['stage']} / **規則 {total['rule']}**)  "
          f"rgba={total['rgba']:<3} font-px={total['font_px']:<4} var()={total['var']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
