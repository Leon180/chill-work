#!/usr/bin/env python3
"""產生 soft-sprite 這個示範角色的動作圖檔。

**這個角色的存在理由是證明「圖檔路徑真的會動」**，不是為了好看——
面板的主要素材路徑是圖檔（GIF／動圖），內建的向量角色只是 fallback。
如果只有向量角色，那條路徑就只是寫在文件裡沒跑過。

用動畫 SVG 而不是 GIF，因為：
  - `<img src="x.svg">` 載入時，SVG 內部的 CSS 動畫**會動**（跟 GIF 一樣）；
  - GIF 走的是同一條 `<img>` 路徑，所以這裡驗過就等於 GIF 驗過；
  - 而我可以自己畫，不需要內附任何受著作權保護的素材。

要換成自己的 GIF：把 .gif 丟進這個資料夾，改 actor.json 的 frames 指到檔名即可。
這支腳本不參與執行期，只是留著讓人知道這些圖是怎麼來的。

跑法：python3 make-frames.py
"""
import os

HERE = os.path.dirname(os.path.abspath(__file__))

INK = "#7d6c62"
SW = "1.8"
BODY = "#fffdfa"
EAR = "#ffd3cc"

HEAD = (
    f'<circle cx="50" cy="44" r="27" fill="{BODY}" stroke="{INK}" stroke-width="{SW}"/>'
)
EARS = (
    f'<path d="M30 30 q-3 -13 6 -12 q4 3 6 9 Z" fill="{BODY}" stroke="{INK}"'
    f' stroke-width="{SW}" stroke-linejoin="round"/>'
    f'<path d="M70 30 q3 -13 -6 -12 q-4 3 -6 9 Z" fill="{BODY}" stroke="{INK}"'
    f' stroke-width="{SW}" stroke-linejoin="round"/>'
    f'<path d="M32 27 q-1.4 -7 4 -6.6 q2.4 2 3.4 5.4 Z" fill="{EAR}"/>'
    f'<path d="M68 27 q1.4 -7 -4 -6.6 q-2.4 2 -3.4 5.4 Z" fill="{EAR}"/>'
)
# 身體極小、四肢短到近乎不存在
BODY_PARTS = (
    f'<ellipse cx="50" cy="80" rx="16" ry="12" fill="{BODY}" stroke="{INK}" stroke-width="{SW}"/>'
    f'<circle cx="33" cy="80" r="4.2" fill="{BODY}" stroke="{INK}" stroke-width="{SW}"/>'
    f'<circle cx="67" cy="80" r="4.2" fill="{BODY}" stroke="{INK}" stroke-width="{SW}"/>'
    f'<ellipse cx="42" cy="90" rx="5.4" ry="3.6" fill="{BODY}" stroke="{INK}" stroke-width="{SW}"/>'
    f'<ellipse cx="58" cy="90" rx="5.4" ry="3.6" fill="{BODY}" stroke="{INK}" stroke-width="{SW}"/>'
)
BLUSH = (
    '<ellipse cx="31" cy="57" rx="4.6" ry="3" fill="#ffb9b0" opacity=".55"/>'
    '<ellipse cx="69" cy="57" rx="4.6" ry="3" fill="#ffb9b0" opacity=".55"/>'
)


def eyes(r=2.8, cy=53):
    return (f'<circle cx="41" cy="{cy}" r="{r}" fill="{INK}"/>'
            f'<circle cx="59" cy="{cy}" r="{r}" fill="{INK}"/>')


def mouth_w(y=61):
    return (f'<path d="M45 {y} q2.6 3 5 0 q2.4 3 5 0" stroke="{INK}"'
            f' stroke-width="{SW}" fill="none" stroke-linecap="round" stroke-linejoin="round"/>')


def tail(anim=""):
    cls = ' class="tail"' if anim else ""
    return (f'<path{cls} d="M78 80 q13 -1 10 -13" stroke="{INK}"'
            f' stroke-width="{SW}" fill="none" stroke-linecap="round"/>')


FRAMES = {
    # 沒宣告的動作用這張。整個角色至少要有 default，否則載入時就會被驗證擋下來。
    "idle": dict(
        face=eyes() + mouth_w(),
        css="#all{animation:bob 2.4s ease-in-out infinite;transform-origin:50% 95%}"
            "@keyframes bob{0%,100%{transform:translateY(0)}50%{transform:translateY(-2.5px)}}",
        tail_anim=True,
    ),
    "working": dict(
        face=eyes() + mouth_w(),
        css="#all{animation:walk 1.1s ease-in-out infinite;transform-origin:50% 95%}"
            "@keyframes walk{0%,100%{transform:translateY(0) rotate(-2.5deg)}"
            "50%{transform:translateY(-4px) rotate(2.5deg)}}",
        tail_anim=True,
    ),
    # 在等你回話。**沒有舉手**——訊號是張開的小嘴、放大的點眼，
    # 外加面板那邊給的 ❓、泡泡分色、常駐名牌與光暈。
    "asking": dict(
        face=eyes(3.4, 53) + f'<ellipse cx="50" cy="62" rx="2.8" ry="3.2" fill="{INK}"/>',
        css="#all{animation:perk 1.5s ease-in-out infinite;transform-origin:50% 96%}"
            "@keyframes perk{0%,100%{transform:translateY(0) rotate(0)}"
            "35%{transform:translateY(-5px) rotate(-4deg)}"
            "60%{transform:translateY(0) rotate(-1deg)}}",
        tail_anim=True,
    ),
    "blocked": dict(
        face=(f'<path d="M36 46 l6 2.4 M64 46 l-6 2.4" stroke="{INK}"'
              f' stroke-width="{SW}" stroke-linecap="round"/>'
              + eyes(2.6, 54)
              + f'<path d="M44 62 h12" stroke="{INK}" stroke-width="{SW}" stroke-linecap="round"/>'),
        css="#all{animation:perk 1.5s ease-in-out infinite;transform-origin:50% 96%}"
            "@keyframes perk{0%,100%{transform:translateY(0) rotate(0)}"
            "35%{transform:translateY(-5px) rotate(4deg)}"
            "60%{transform:translateY(0) rotate(1deg)}}",
        tail_anim=True,
    ),
    "sleeping": dict(
        face=(f'<path d="M37 54 q4 -4 8 0 M55 54 q4 -4 8 0" stroke="{INK}"'
              f' stroke-width="{SW}" fill="none" stroke-linecap="round"/>' + mouth_w()
              + f'<text id="z" x="78" y="24" font-size="13" fill="{INK}">z</text>'),
        css="#all{animation:sleepy 4s ease-in-out infinite;transform-origin:50% 100%}"
            "@keyframes sleepy{0%,100%{transform:scaleY(1)}50%{transform:scaleY(.94)}}"
            "#z{animation:zzz 2.6s ease-in-out infinite;opacity:0}"
            "@keyframes zzz{0%{transform:translateY(2px);opacity:0}"
            "40%{opacity:.9}100%{transform:translateY(-14px);opacity:0}}",
        tail_anim=False,
    ),
    "drinking": dict(
        face=(f'<path d="M37 53 q4 3.5 8 0 M55 53 q4 3.5 8 0" stroke="{INK}"'
              f' stroke-width="{SW}" fill="none" stroke-linecap="round"/>'
              f'<ellipse cx="50" cy="61" rx="3.2" ry="2.6" fill="{INK}"/>'),
        css="#all{animation:dip 2.8s ease-in-out infinite;transform-origin:50% 90%}"
            "@keyframes dip{0%,55%,100%{transform:rotate(0) translateY(0)}"
            "70%{transform:rotate(6deg) translateY(5px)}"
            "85%{transform:rotate(-3deg) translateY(2px)}}",
        tail_anim=False,
    ),
}


def build(spec):
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" width="66" height="62" viewBox="0 0 100 98">'
        f'<style>{spec["css"]}'
        '.tail{transform-origin:78px 80px;animation:wag 1.2s ease-in-out infinite}'
        '@keyframes wag{0%,100%{transform:rotate(-8deg)}50%{transform:rotate(12deg)}}'
        '</style>'
        '<g id="all">'
        + tail(spec["tail_anim"])
        + BODY_PARTS + EARS + HEAD + spec["face"] + BLUSH +
        '</g></svg>'
    )


if __name__ == "__main__":
    for name, spec in FRAMES.items():
        path = os.path.join(HERE, name + ".svg")
        with open(path, "w") as fh:
            fh.write(build(spec))
        print("wrote", os.path.basename(path))
