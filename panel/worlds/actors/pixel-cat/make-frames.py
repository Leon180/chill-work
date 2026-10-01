#!/usr/bin/env python3
"""產生 pixel-cat 的動作圖檔。

**這隻角色的存在理由是證明「純資料路徑」真的通**：
除了這個資料夾裡的 actor.json 與 .svg，整個 repo 沒有一行 .js 為它而改。
（想用程式畫、吃得到 coat 參數的角色才需要動 js/actors-vector.js。）

畫風刻意跟 soft-cat 站在對立面：25×24 的方格、沒有任何曲線、
shape-rendering="crispEdges" 關掉反鋸齒、限定色盤。
soft-cat 是 1.8 的手繪細線，這隻是硬邊像素塊——**看得出來是兩種畫法**，
不是同一隻貓換顏色。

著作權：通用的像素貓，不取材自任何特定作品的角色設計。

畫法：一張 25×24 的字元地圖當底（BASE），每個動作只換臉那六列（FACE_ROWS），
再加上臉外面的小記號（extra）。這樣改一個表情不會動到身體，
而且**地圖本身就是可讀的規格**——看字元就知道會畫出什麼。

跑法：python3 make-frames.py
"""
import os

HERE = os.path.dirname(os.path.abspath(__file__))

COLS, ROWS = 25, 24
CELL_W, CELL_H = 4, 4                       # viewBox 100×96

# 限定色盤。像素畫的「限定」不是省事，是風格本身。
PALETTE = {
    "O": "#4b4657",     # 輪廓（冷調深紫灰，不是純黑）
    "B": "#fdf6ea",     # 身體
    "E": "#3a3646",     # 眼睛
    "P": "#f4909e",     # 鼻子／舌頭
    "R": "#ffc9c9",     # 腮紅
    "W": "#7fb6d6",     # 水滴
    "Y": "#f2c14e",     # 食物屑／星星
    "G": "#c9c2b4",     # 動線
}

# 身體。臉的那六列（7〜12）先留空白，由每個動作自己填。
BASE = [
    ".........................",   # 0
    ".....OO...........OO.....",   # 1  耳尖
    ".....OBO.........OBO.....",   # 2
    ".....OBBO.......OBBO.....",   # 3
    ".....OBBOOOOOOOOOBBO.....",   # 4  頭頂
    ".....OBBBBBBBBBBBBBO.....",   # 5
    ".....OBBBBBBBBBBBBBO.....",   # 6
    ".....OBBBBBBBBBBBBBO.....",   # 7  ┐
    ".....OBBBBBBBBBBBBBO.....",   # 8  │
    ".....OBBBBBBBBBBBBBO.....",   # 9  ├ 臉：FACE_ROWS 會蓋掉 cols 5..19
    ".....OBBBBBBBBBBBBBO.....",   # 10 │
    ".....OBBBBBBBBBBBBBO.....",   # 11 │
    ".....OBBBBBBBBBBBBBO.....",   # 12 ┘
    ".....OBBBBBBBBBBBBBO.....",   # 13
    ".....OOBBBBBBBBBBBOO.....",   # 14 頸
    ".......OBBBBBBBBBO.......",   # 15
    ".......OBBBBBBBBBO.OBO...",   # 16 尾巴
    ".......OBBBBBBBBBO.OBO...",   # 17
    ".......OBBBBBBBBBOOBO....",   # 18
    ".......OBBBBBBBBBOO......",   # 19
    ".......OBBBBBBBBBO.......",   # 20
    ".......OOBBOOOBBOO.......",   # 21 腳
    ".........OO...OO.........",   # 22
    ".........................",   # 23
]

FACE_TOP = 7          # 臉區塊蓋在第幾列
FACE_LEFT = 5         # 蓋在第幾欄
FACE_W = 15

# 每個動作的臉。六列 × 15 欄，對齊到頭的左右輪廓。
FACES = {
    # 發呆／預設：2×2 點眼 ＋ 小小的 w 嘴
    "idle": [
        "OBBBBBBBBBBBBBO",
        "OBBEEBBBBBEEBBO",
        "OBBEEBBBBBEEBBO",
        "OBBBBBBPBBBBBBO",
        "OBBBBBOBOBBBBBO",
        "OBRRBBBBBBBRRBO",
    ],
    # 工作中：眼睛整組往下一格＝盯著手邊的東西。
    # 跟 idle 只差一列，但那一列在 66px 下真的看得出來（截圖驗過才留）。
    "working": [
        "OBBBBBBBBBBBBBO",
        "OBBBBBBBBBBBBBO",
        "OBBEEBBBBBEEBBO",
        "OBBEEBBPBBEEBBO",
        "OBBBBBOBOBBBBBO",
        "OBRRBBBBBBBRRBO",
    ],
    # 等你回話：眼睛加寬一格 ＋ 嘴巴張開成 3×2。**沒有舉手。**
    "asking": [
        "OBBBBBBBBBBBBBO",
        "OBEEEBBBBBEEEBO",
        "OBEEEBBBBBEEEBO",
        "OBBBBBBPBBBBBBO",
        "OBBBBBOOOBBBBBO",
        "OBRRBBOOOBBRRBO",
    ],
    # 卡權限：眉毛壓下來 ＋ 嘴抿成一條線。與 asking 的差別不能只靠 🔐。
    "blocked": [
        "OBOOBBBBBBBOOBO",
        "OBBBOBBBBBOBBBO",
        "OBBEEBBBBBEEBBO",
        "OBBBBBBPBBBBBBO",
        "OBBBBOOOOOBBBBO",
        "OBRRBBBBBBBRRBO",
    ],
    # 睡著：眼睛變成兩條橫線（外加臉外面的 z）
    "sleeping": [
        "OBBBBBBBBBBBBBO",
        "OBOOOBBBBBOOOBO",
        "OBBBBBBBBBBBBBO",
        "OBBBBBBPBBBBBBO",
        "OBBBBBOBOBBBBBO",
        "OBRRBBBBBBBRRBO",
    ],
    # 喝水：閉眼 ＋ 舌頭往下（外加一顆水滴）
    "drinking": [
        "OBBBBBBBBBBBBBO",
        "OBOOOBBBBBOOOBO",
        "OBBBBBBBBBBBBBO",
        "OBBBBBBPBBBBBBO",
        "OBBBBBPPPBBBBBO",
        "OBRRBBBPBBBRRBO",
    ],
    # 吃飯：閉眼 ＋ 嘴巴張大在嚼（外加一顆食物屑）。
    # 跟喝水的差別在嘴型與記號顏色，不是只有動畫。
    "eating": [
        "OBBBBBBBBBBBBBO",
        "OBOOOBBBBBOOOBO",
        "OBBBBBBBBBBBBBO",
        "OBBBBBBPBBBBBBO",
        "OBBBBOOOOOBBBBO",
        "OBRRBOPPPOBRRBO",
    ],
    # 玩：眼睛睜大 ＋ 大大的笑（外加一顆星星）
    "playing": [
        "OBBBBBBBBBBBBBO",
        "OBEEEBBBBBEEEBO",
        "OBBEEBBBBBEEBBO",
        "OBBBBBBPBBBBBBO",
        "OBBBOOOOOOOBBBO",
        "OBRRBBOOOBBRRBO",
    ],
    # 抓抓：瞇眼（單格）＋ 歪一邊的嘴（外加動線）
    "scratching": [
        "OBBBBBBBBBBBBBO",
        "OBBOOBBBBBOOBBO",
        "OBBBBBBBBBBBBBO",
        "OBBBBBBPBBBBBBO",
        "OBBBBOOBBBBBBBO",
        "OBRRBBBBBBBRRBO",
    ],
    # 聞聞：閉眼 ＋ 鼻子加大（外加三顆氣味點）。
    # 記號放在臉外面，是因為在 66px 下「瞇眼」跟「點眼」只差幾個像素——
    # sleeping 的 z 用的是同一招。
    "sniffing": [
        "OBBBBBBBBBBBBBO",
        "OBOOOBBBBBOOOBO",
        "OBBBBBBBBBBBBBO",
        "OBBBBBPPPBBBBBO",
        "OBBBBBBPBBBBBBO",
        "OBRRBBBBBBBRRBO",
    ],
}

# 臉外面的小記號：(列, 欄, 顏色代號)。這些是角色自己的美術，
# 跟面板畫在角色外面的 ❓／🔐（.mark）是兩回事。
EXTRAS = {
    "sleeping":   [(3, 21, "O"), (3, 22, "O"), (4, 21, "O"), (4, 22, "O")],
    "drinking":   [(11, 21, "W"), (12, 21, "W"), (12, 22, "W")],
    "eating":     [(10, 21, "Y"), (11, 22, "Y")],
    "playing":    [(8, 21, "Y"), (9, 20, "Y"), (9, 22, "Y"), (10, 21, "Y")],
    "scratching": [(9, 21, "G"), (9, 23, "G"), (11, 21, "G"), (11, 23, "G")],
    "sniffing":   [(11, 20, "O"), (10, 22, "O"), (9, 23, "O")],
}

# 每個動作的動畫。用 steps() 而不是連續補間——
# 像素角色連續位移會糊掉，那就等於把 crispEdges 白做了。
ANIMS = {
    "idle": ("#all{animation:px-bob 1.6s steps(1) infinite}"
             "@keyframes px-bob{0%,50%{transform:translateY(0)}"
             "50.01%,100%{transform:translateY(-4px)}}"),
    "working": ("#all{animation:px-type .6s steps(1) infinite}"
                "@keyframes px-type{0%,50%{transform:translateY(0)}"
                "50.01%,100%{transform:translateY(-3px)}}"),
    "asking": ("#all{animation:px-perk 1s steps(1) infinite}"
               "@keyframes px-perk{0%,50%{transform:translateY(0) translateX(0)}"
               "50.01%,100%{transform:translateY(-5px) translateX(-2px)}}"),
    "blocked": ("#all{animation:px-shake 1.1s steps(1) infinite}"
                "@keyframes px-shake{0%,50%{transform:translateX(0)}"
                "50.01%,100%{transform:translateX(3px)}}"),
    "sleeping": ("#all{animation:px-breathe 3.2s steps(1) infinite}"
                 "@keyframes px-breathe{0%,50%{transform:translateY(0)}"
                 "50.01%,100%{transform:translateY(2px)}}"
                 "#zzz{animation:px-zzz 2.4s steps(3) infinite}"
                 "@keyframes px-zzz{0%{transform:translateY(4px);opacity:0}"
                 "40%{opacity:1}100%{transform:translateY(-12px);opacity:0}}"),
    "drinking": ("#all{animation:px-dip 2.4s steps(1) infinite}"
                 "@keyframes px-dip{0%,60%{transform:translateY(0)}"
                 "60.01%,100%{transform:translateY(4px)}}"),
    "eating": ("#all{animation:px-chew .5s steps(1) infinite}"
               "@keyframes px-chew{0%,50%{transform:translateY(0)}"
               "50.01%,100%{transform:translateY(2px)}}"),
    "playing": ("#all{animation:px-hop .7s steps(2) infinite}"
                "@keyframes px-hop{0%,50%{transform:translateY(0)}"
                "50.01%,100%{transform:translateY(-7px)}}"),
    "scratching": ("#all{animation:px-scratch .34s steps(1) infinite}"
                   "@keyframes px-scratch{0%,50%{transform:translateX(0)}"
                   "50.01%,100%{transform:translateX(-3px)}}"),
    "sniffing": ("#all{animation:px-sniff 1.4s steps(1) infinite}"
                 "@keyframes px-sniff{0%,50%{transform:translateY(0)}"
                 "50.01%,100%{transform:translateY(2px)}}"),
}


def grid_for(action):
    """把 BASE、臉、記號疊成一張完整的字元地圖。回傳 list[list[str]]。"""
    g = [list(row) for row in BASE]
    for i, line in enumerate(FACES[action]):
        if len(line) != FACE_W:
            raise ValueError(f"{action} 第 {i} 列寬度是 {len(line)}，應該是 {FACE_W}")
        for j, ch in enumerate(line):
            g[FACE_TOP + i][FACE_LEFT + j] = ch
    for (r, c, ch) in EXTRAS.get(action, []):
        g[r][c] = ch
    return g


def rects(g):
    """同一列連續同色的格子合併成一個 <rect>，不然一張圖 600 個矩形。"""
    out = []
    for r, row in enumerate(g):
        c = 0
        while c < COLS:
            ch = row[c]
            if ch == ".":
                c += 1
                continue
            run = 1
            while c + run < COLS and row[c + run] == ch:
                run += 1
            out.append(f'<rect x="{c * CELL_W}" y="{r * CELL_H}"'
                       f' width="{run * CELL_W}" height="{CELL_H}"'
                       f' fill="{PALETTE[ch]}"/>')
            c += run
    return "".join(out)


def build(action):
    body = rects(grid_for(action))
    zzz = ""
    if action == "sleeping":
        # z 用兩條橫槓 + 一條斜槓拼，仍然全部是方塊——不破格。
        zzz = ('<g id="zzz" fill="' + PALETTE["O"] + '">'
               '<rect x="76" y="8" width="16" height="4"/>'
               '<rect x="84" y="12" width="4" height="4"/>'
               '<rect x="80" y="16" width="4" height="4"/>'
               '<rect x="76" y="20" width="16" height="4"/></g>')
    return ('<svg xmlns="http://www.w3.org/2000/svg" width="66" height="62"'
            ' viewBox="0 0 100 96" shape-rendering="crispEdges">'
            f'<style>{ANIMS[action]}</style>'
            f'<g id="all">{body}</g>{zzz}</svg>')


if __name__ == "__main__":
    for action in FACES:
        path = os.path.join(HERE, action + ".svg")
        with open(path, "w") as fh:
            fh.write(build(action))
        print("wrote", os.path.basename(path))
