"""伺服端的預設角色組合（多實例共用一份）。

為什麼要有：前端把「選了哪一組角色」存在 localStorage（panel.html 的 PICK_KEY），
而 localStorage 依 origin 分開——新實例換一個埠就是新 origin，會退回寫死的 DEFAULT_PICK
（pocket），不是 Leon 要的吉伊卡娃。

前端優先序（panel.html 的 loadPick）：URL 參數 > 這台瀏覽器已存的 > **這份** > DEFAULT_PICK。

檔案：`PANEL_DEFAULT_PICK_PATH`，預設 `~/.cat-cafe-panel/default-pick.json`。
**刻意不放在 PANEL_USER_DIR 底下**：所有實例讀同一份，改一次全部跟著變。
檔案不存在：吉伊卡娃三人的角色素材已匯入（PANEL_WORLDS_DIR，預設 PANEL_USER_DIR/worlds）
就用吉伊卡娃組合當預設（每個實例行為一致，不必先跑 orch-instance new）；沒匯入＝沒有伺服端預設。
角色素材是使用者自己匯入的，**不隨 repo 附**（第三方角色的著作權）。內容不合法也當作沒有（並記在 error），
不讓一份壞檔把整個前端弄壞。值經過白名單驗證後才以 <meta> 送出（html.escape）。
"""
import html
import json
import os
import re

# panel.html 的 THEME_PICKS.meadow＋選「淡綠草地小天地」時補上的 mixed／TRIO（同檔 world-theme onchange）
CHIIKAWA = {
    "actor": "chiikawa-motion-v1",
    "props": "meadow",
    "scene": "meadow",
    "relations": "meadow",
    "actorMode": "mixed",
    "actorPool": ["chiikawa-motion-v1", "hachiware-motion-v1", "usagi-motion-v1"],
}

_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_STR_KEYS = ("actor", "props", "scene", "relations")
_MODES = ("single", "mixed")
_POOL_MAX = 12


def path():
    return os.path.expanduser(os.environ.get("PANEL_DEFAULT_PICK_PATH") or "~/.cat-cafe-panel/default-pick.json")


def validate(data):
    """回清過的 dict；不合法丟 ValueError。只收已知鍵，多的鍵直接拒絕（不是默默丟掉）。"""
    if not isinstance(data, dict):
        raise ValueError("預設組合必須是物件")
    unknown = set(data) - set(_STR_KEYS) - {"actorMode", "actorPool"}
    if unknown:
        raise ValueError(f"不認得的鍵：{', '.join(sorted(unknown))}")
    out = {}
    for key in _STR_KEYS:
        if key in data:
            if not isinstance(data[key], str) or not _ID.match(data[key]):
                raise ValueError(f"{key} 不合法：{data[key]!r}")
            out[key] = data[key]
    if "actorMode" in data:
        if data["actorMode"] not in _MODES:
            raise ValueError(f"actorMode 只能是 {'/'.join(_MODES)}")
        out["actorMode"] = data["actorMode"]
    if "actorPool" in data:
        pool = data["actorPool"]
        if not isinstance(pool, list) or not pool or len(pool) > _POOL_MAX \
                or not all(isinstance(x, str) and _ID.match(x) for x in pool):
            raise ValueError("actorPool 必須是 1–12 個角色 id")
        out["actorPool"] = list(pool)
    return out


def _worlds_dir():
    user_dir = os.path.expanduser(os.environ.get("PANEL_USER_DIR", "~/.cat-cafe-panel"))
    return os.path.expanduser(os.environ.get("PANEL_WORLDS_DIR") or os.path.join(user_dir, "worlds"))


def builtin_default():
    """沒有設定檔時的預設：吉伊卡娃素材都在才用它，否則回 {}（前端退回內建 DEFAULT_PICK）。"""
    actors = os.path.join(_worlds_dir(), "actors")
    have = all(os.path.isdir(os.path.join(actors, actor)) for actor in CHIIKAWA["actorPool"])
    return dict(CHIIKAWA, actorPool=list(CHIIKAWA["actorPool"])) if have else {}


def load():
    """回 (組合, 錯誤)。沒有檔案＝(builtin_default(), "")。"""
    try:
        with open(path(), encoding="utf-8") as handle:
            raw = json.load(handle)
    except FileNotFoundError:
        return builtin_default(), ""
    except (OSError, ValueError) as exc:
        return {}, f"預設組合讀不到：{type(exc).__name__}: {exc}"
    try:
        return validate(raw), ""
    except ValueError as exc:
        return {}, f"預設組合不合法，已忽略：{exc}"


def meta_value():
    """放進 <meta name="default-pick" content="…"> 的字串（已 escape）。"""
    pick, _err = load()
    return html.escape(json.dumps(pick, ensure_ascii=False), quote=True)
