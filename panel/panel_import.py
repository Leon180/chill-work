#!/usr/bin/env python3
"""自訂匯入：把使用者給的圖檔變成 `worlds/` 那個目錄結構。

## 四個刻意的決定

**① 寫到 repo 外的第二個根，內建 `worlds/` 維持唯讀。**
匯入的東西進 `~/.cat-cafe-panel/worlds/`（`PANEL_USER_DIR` 可覆寫），
網址前綴是 `/imported/` 而不是 `/worlds/`。分開的理由有三個：
repo 不會被使用者的素材弄髒、「撞名」有明確語意（內建永遠贏，匯入擋下）、
而且**從網址就看得出這張圖是誰給的**——兩個前綴的回應標頭不一樣（見 IMPORT_HEADERS）。

**② 不收使用者的 JSON，也不收 zip；manifest 由這裡產生。**
`actor.json` 有三個不變量——`fallback`（不開天窗）、`identity`（分得出誰是誰）、
`coats`（項圈的顏色）。交給使用者寫，寫錯的症狀是「整個世界載不進來」或
「畫面上八隻長得一模一樣」，而後者**資料上完全正常**，正是這個 repo 一路在防的錯。
由伺服器產生就能用建構法保證。zip 另外多一個 zip-slip 的攻擊面，換到的只是少按幾次。

**③ 檔名由伺服器產生，不信任 client 送來的檔名。**
`frame-<action>.<ext>` / `art.<ext>` / `bg.<ext>`。這一步直接消掉整類路徑問題——
不是「把 `../` 濾掉」，是**根本不讀那個欄位**。

**④ SVG 走 `<img>`，不內嵌；上傳時另外設一條絆線。**
`<img>` 裡的 SVG 不執行 script、不載外部資源，而面板現有的
`appearance.js:drawSprite()` 與 `panel.html:propArtHTML()` 本來就是輸出 `<img src>`，
所以匯入的素材免費繼承這個安全性（代價：SVG 內的 script 動畫不能用，CSS 動畫可以）。
下面的 `_SVG_TRIPWIRE` **不是消毒器**——用 regex 消毒 SVG 是出了名的漏，
它的作用是在上傳時就告訴使用者「這張圖裡的東西本來就不會動」，
而不是讓人以為消毒過所以可以內嵌。
"""
import base64
import json
import os
import re
import shutil

HERE = os.path.dirname(os.path.abspath(__file__))
BUILTIN_WORLDS_DIR = os.path.join(HERE, "worlds")
USER_DIR = os.path.expanduser(os.environ.get("PANEL_USER_DIR", "~/.cat-cafe-panel"))
# 多實例（2026-10-03）：角色素材可以指到別的實例那份（`PANEL_WORLDS_DIR`），不必每個實例各複製一份。
# 沒設＝USER_DIR/worlds，與以前相同。
USER_WORLDS_DIR = os.path.expanduser(os.environ.get("PANEL_WORLDS_DIR") or os.path.join(USER_DIR, "worlds"))

KINDS = ("actors", "props", "scenes", "relations")

# base64 讓 body 膨脹 4/3，所以「單次上限」比「素材上限」寬。
MAX_FILE_BYTES = 2 * 1024 * 1024          # 單一素材
MAX_ASSET_TOTAL = 8 * 1024 * 1024         # 一次匯入的素材總量
MAX_IMPORT_BYTES = 12 * 1024 * 1024       # HTTP body（含 base64 膨脹與 JSON 外殼）

# id 會變成目錄名，所以字元集比檔名還要緊，而且**在任何 path join 之前**檢查。
ID_RE = re.compile(r"^[a-z][a-z0-9-]{1,31}$")
ACTION_RE = re.compile(r"^[a-z][a-z0-9-]{0,23}$")

# 路由用。與 panel.py 的 _WORLD_RE 同形，只有前綴與 id 字元集不同。
IMPORT_RE = re.compile(
    r"^/imported/(actors|props|scenes)/[a-z][a-z0-9-]{1,31}/[A-Za-z0-9_.-]{1,64}"
    r"\.(svg|gif|png|webp|apng|jpg|jpeg|json)$"
)

# 匯入素材的回應標頭。**內建素材不套這組**，兩者的信任層級不同。
#   nosniff  —— 不讓瀏覽器把 .png 猜成 HTML
#   sandbox  —— 有人直接用網址開那張 SVG 時，它是 top-level document、script 會跑，
#               而且會跑在**面板自己的 origin 上，讀得到頁面裡的 TOKEN**。
#               sandbox 把它丟進 opaque origin，碰不到面板。
IMPORT_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
}

ASSET_EXTS = ("svg", "png", "gif", "webp", "apng", "jpg", "jpeg")

# 絆線，不是消毒器（見檔案開頭 ④）。
_SVG_TRIPWIRE = re.compile(
    rb"<\s*script"
    rb"|<\s*foreignObject"
    rb"|<!ENTITY"
    rb"|\son[a-z]{3,20}\s*=",
    re.I,
)
_SVG_EXTERNAL = re.compile(rb"""(?:xlink:)?href\s*=\s*["']?\s*(?:https?:|//|javascript:)""", re.I)

# 匯入角色一律拿這一組毛色。**不是隨便挑的**：
# `worlds/actors/pixel-cat/actor.json` 的註解已經量測過——借 soft-cat 那組
# 低彩度色會讓八隻裡有五隻的項圈看起來同一個顏色。這組是六個色相拉到最開、
# 而且都比淺色身體暗，才壓得住。匯入的圖是什麼樣子我們不知道，
# 所以只能給對比最強的那一組。
DEFAULT_COATS = [
    {"b": "#fdf6ea", "e": "#e8615c"},
    {"b": "#fdf6ea", "e": "#f0a02e"},
    {"b": "#fdf6ea", "e": "#4f9a5f"},
    {"b": "#fdf6ea", "e": "#3f7fbf"},
    {"b": "#fdf6ea", "e": "#9a6bc4"},
    {"b": "#fdf6ea", "e": "#5f6472"},
]


class ImportError_(Exception):
    """使用者輸入的問題。訊息會原話回到畫面上，所以要寫得像對人講話。"""


# ── 路徑 ────────────────────────────────────────────────

def imported_file(path):
    """`/imported/...` → 真實檔案；不合法一律 None。與 panel.py 的 _worlds_file 同形：
    先用正規表達式擋掉字串層（含 `..`），再 realpath 確認沒被 symlink 帶出去。"""
    if not IMPORT_RE.match(path):
        return None
    target = os.path.realpath(os.path.join(USER_WORLDS_DIR, path[len("/imported/"):]))
    root = os.path.realpath(USER_WORLDS_DIR) if os.path.isdir(USER_WORLDS_DIR) else None
    if not root:
        return None
    try:
        if os.path.commonpath([target, root]) != root:
            return None
    except ValueError:
        return None
    return target if os.path.isfile(target) else None


def _user_dir(kind, ident):
    """要寫進去的目錄。id 已驗過格式，這裡再做一次 realpath 圍欄——
    兩層都要，第一層只看字串，看不出 symlink。"""
    if kind not in KINDS:
        raise ImportError_(f"不認得的類別：{kind}")
    if not ID_RE.match(ident):
        raise ImportError_("id 只接受小寫英數與「-」，開頭要是字母，長度 2–32")
    os.makedirs(os.path.join(USER_WORLDS_DIR, kind), exist_ok=True)
    root = os.path.realpath(USER_WORLDS_DIR)
    target = os.path.realpath(os.path.join(USER_WORLDS_DIR, kind, ident))
    try:
        if os.path.commonpath([target, root]) != root or target == root:
            raise ImportError_("id 解出來的路徑跑到 worlds/ 外面了")
    except ValueError:
        raise ImportError_("id 解出來的路徑無法比較")
    return target


# ── 目錄盤點 ────────────────────────────────────────────

def _ids(base, kind):
    d = os.path.join(base, kind)
    if not os.path.isdir(d):
        return set()
    if kind == "relations":
        return {n[:-5] for n in os.listdir(d) if n.endswith(".json") and not n.startswith(".")}
    return {n for n in os.listdir(d)
            if os.path.isdir(os.path.join(d, n)) and not n.startswith(".")}


def builtin_ids(kind):
    return _ids(BUILTIN_WORLDS_DIR, kind)


def user_ids(kind):
    return _ids(USER_WORLDS_DIR, kind)


def _manifest_name(kind):
    return {"actors": "actor.json", "props": "props.json", "scenes": "scene.json"}[kind]


def read_manifest(kind, ident):
    """讀一份既有的 manifest，**使用者的優先，找不到才回內建**。
    給「從既有的複製一份」用。"""
    if kind == "relations":
        paths = [os.path.join(USER_WORLDS_DIR, kind, ident + ".json"),
                 os.path.join(BUILTIN_WORLDS_DIR, kind, ident + ".json")]
    else:
        fname = _manifest_name(kind)
        paths = [os.path.join(USER_WORLDS_DIR, kind, ident, fname),
                 os.path.join(BUILTIN_WORLDS_DIR, kind, ident, fname)]
    for p in paths:
        if os.path.isfile(p):
            with open(p) as fh:
                return json.load(fh), os.path.dirname(p)
    raise ImportError_(f"找不到 {kind}/{ident}")


def _check_new(kind, ident, overwrite):
    """撞名的兩種情況要分開講——原因不一樣。"""
    if not ID_RE.match(ident or ""):
        raise ImportError_("id 只接受小寫英數與「-」，開頭要是字母，長度 2–32")
    if ident in builtin_ids(kind):
        # 內建 id 被遮蔽時，`?actor=soft-cat` 這種分享連結會靜默指到別的東西。
        # 所以這一種**不給覆蓋選項**。
        raise ImportError_(f"「{ident}」是內建的{_zh(kind)}，不能覆蓋也不能遮蔽，換一個 id")
    if ident in user_ids(kind) and not overwrite:
        raise ImportError_(f"你已經匯入過「{ident}」了。要換掉的話勾「覆蓋」。")


def _zh(kind):
    return {"actors": "角色", "props": "擺設", "scenes": "場景", "relations": "互動規則"}[kind]


# ── 素材 ────────────────────────────────────────────────

def _sniff(data, ext):
    """副檔名說了不算，看檔頭。副檔名是使用者給的字串，檔頭是檔案自己的性質。"""
    if ext in ("png", "apng"):
        return data[:8] == b"\x89PNG\r\n\x1a\n"
    if ext in ("jpg", "jpeg"):
        return data[:3] == b"\xff\xd8\xff"
    if ext == "gif":
        return data[:6] in (b"GIF87a", b"GIF89a")
    if ext == "webp":
        return data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    if ext == "svg":
        return b"<svg" in data[:4096].lower() or b"<svg" in data.lower()
    return False


def _decode_asset(item, where):
    """回 (ext, bytes)。這裡是系統邊界，所以每一步都要說得出擋掉了什麼。"""
    if not isinstance(item, dict):
        raise ImportError_(f"{where} 不是一個物件")
    ext = str(item.get("ext") or "").lower().lstrip(".")
    if ext == "jpeg":
        ext = "jpg"
    if ext not in ASSET_EXTS:
        raise ImportError_(f"{where} 的副檔名不在白名單（只收 {'/'.join(ASSET_EXTS)}）：{ext!r}")
    try:
        data = base64.b64decode(str(item.get("data") or ""), validate=True)
    except (ValueError, TypeError):
        raise ImportError_(f"{where} 的圖檔內容不是合法的 base64")
    if not data:
        raise ImportError_(f"{where} 是空檔案")
    if len(data) > MAX_FILE_BYTES:
        raise ImportError_(f"{where} 有 {len(data) // 1024} KB，超過單檔上限 "
                           f"{MAX_FILE_BYTES // 1024} KB")
    if not _sniff(data, ext):
        raise ImportError_(f"{where} 的內容看起來不是 {ext}（檔頭對不上）")
    if ext == "svg":
        if _SVG_TRIPWIRE.search(data):
            raise ImportError_(
                f"{where}：這張 SVG 裡有 script／事件屬性。面板用 <img> 載入圖檔，"
                "那些東西**本來就不會執行**，所以留著只會讓你以為它會動。拿掉再上傳。")
        if _SVG_EXTERNAL.search(data):
            raise ImportError_(
                f"{where}：這張 SVG 指到外部網址。<img> 裡的 SVG 載不到外部資源，"
                "畫出來會缺一塊。把素材內嵌進 SVG 再上傳。")
    return ext, data


def _write_dir(target, assets, manifest_name, manifest):
    """全部驗完才動磁碟。中途失敗留下半套目錄，會讓下一次載入整個世界壞掉。"""
    os.makedirs(target, exist_ok=True)
    keep = {manifest_name} | {n for n, _ in assets}
    for name in os.listdir(target):
        # 只清我們自己會產的檔名。使用者手動丟進去的東西不碰。
        if name not in keep and (name.startswith(("frame-", "art.", "bg."))
                                 or name == manifest_name):
            try:
                os.unlink(os.path.join(target, name))
            except OSError:
                pass
    for name, data in assets:
        with open(os.path.join(target, name), "wb") as fh:
            fh.write(data)
    with open(os.path.join(target, manifest_name), "w") as fh:
        json.dump(manifest, fh, ensure_ascii=False, indent=2)


def _total_ok(assets):
    total = sum(len(d) for _, d in assets)
    if total > MAX_ASSET_TOTAL:
        raise ImportError_(f"素材總共 {total // 1024} KB，超過一次上限 "
                           f"{MAX_ASSET_TOTAL // 1024} KB")


def _num(v, default, lo, hi):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return default
    if f != f or f in (float("inf"), float("-inf")):
        return default
    return max(lo, min(hi, round(f, 2)))


def _label(v, fallback):
    s = " ".join(str(v or "").split())[:40]
    return s or fallback


# ── 角色 ────────────────────────────────────────────────

def declared_actions():
    """所有 relations 檔宣告過的動作名。用來回報「你沒給圖的那些會長得跟發呆一樣」。

    這是 `World.indistinctActions()` 的伺服器端版本，理由一樣：
    退到預設是刻意的（不開天窗），但**看的人分不出來**是要講出來的警告。
    """
    out = set()
    for base in (BUILTIN_WORLDS_DIR, USER_WORLDS_DIR):
        d = os.path.join(base, "relations")
        if not os.path.isdir(d):
            continue
        for name in os.listdir(d):
            if not name.endswith(".json"):
                continue
            try:
                with open(os.path.join(d, name)) as fh:
                    raw = json.load(fh)
            except (OSError, ValueError):
                continue
            for entry in raw.get("propGives") or []:
                for g in (entry.get("gives") or []):
                    if isinstance(g, str):
                        out.add(g)
    return out


def import_actor(body):
    ident = str(body.get("id") or "").strip()
    _check_new("actors", ident, bool(body.get("overwrite")))
    frames_in = body.get("frames")
    if not isinstance(frames_in, list) or not frames_in:
        raise ImportError_("至少要上傳一張圖")
    if len(frames_in) > 24:
        raise ImportError_("一次最多 24 張")

    assets, frames = [], {}
    for i, item in enumerate(frames_in):
        action = str((item or {}).get("action") or "").strip()
        if not ACTION_RE.match(action):
            raise ImportError_(f"第 {i + 1} 張圖的動作名不合法（小寫英數與「-」）：{action!r}")
        if action in frames:
            raise ImportError_(f"動作「{action}」給了兩張圖")
        ext, data = _decode_asset(item, f"第 {i + 1} 張圖")
        name = f"frame-{action}.{ext}"       # ← 檔名由伺服器產生
        assets.append((name, data))
        frames[action] = name
    _total_ok(assets)

    cfg = body.get("identity") if isinstance(body.get("identity"), dict) else {}
    size = body.get("size") if isinstance(body.get("size"), dict) else {}
    manifest = {
        "id": ident,
        "label": _label(body.get("label"), ident),
        "kind": "sprite",
        "_generated": ("由面板的匯入功能產生。手改沒問題，但 fallback／identity／coats "
                       "三欄是「不開天窗」與「一眼分得出誰是誰」的最低限度，別拿掉。"),
        "size": {"w": _num(size.get("w"), 66, 24, 160), "h": _num(size.get("h"), 62, 24, 160)},
        "frames": frames,
        # 沒宣告的動作先退 frames.default；連 default 都沒有才走這條。
        # **一律補上**，而不是要求使用者自己寫對——那條規則的價值在「不要開天窗」，
        # 不在「擋住使用者」。
        "fallback": "vector:soft-cat",
        # 動畫在圖檔自己裡面（GIF 影格／SVG 的 <style>），面板不要再套一層。
        "anims": {"default": ""},
        # 圖檔角色沒有毛色，而毛色是這個面板唯一「一眼分得出誰是誰」的欄位。
        "identity": {
            "mode": "collar",
            "x": _num(cfg.get("x"), 50, 0, 100),
            "y": _num(cfg.get("y"), 74, 0, 100),
            "w": _num(cfg.get("w"), 40, 4, 100),
            "h": _num(cfg.get("h"), 11, 2, 60),
        },
        "coats": DEFAULT_COATS,
    }
    _write_dir(_user_dir("actors", ident), assets, "actor.json", manifest)

    indistinct = sorted(declared_actions() - set(frames))
    msg = f"已匯入角色「{manifest['label']}」。在 🐾 下拉選單裡選它就看得到。"
    return True, msg, {"id": ident, "kind": "actors", "indistinct": indistinct}


# ── 擺設 ────────────────────────────────────────────────

def _fork_props(set_id, from_id):
    """把一組擺設複製到使用者的根。**連 art.image 指到的圖檔一起複製**——
    base 換了而圖沒跟著搬，畫面上就是一個破圖，而 JSON 看起來完全正常。"""
    raw, src_dir = read_manifest("props", from_id)
    target = _user_dir("props", set_id)
    os.makedirs(target, exist_ok=True)
    for p in raw.get("props") or []:
        img = ((p.get("art") or {}).get("image") or "")
        if img and "/" not in img and ".." not in img:
            src = os.path.join(src_dir, img)
            if os.path.isfile(src):
                shutil.copyfile(src, os.path.join(target, img))
    raw["id"] = set_id
    raw["label"] = raw.get("label", from_id) + "（自訂）"
    return raw, target


def _fork_relations(set_id, from_id):
    raw, _ = read_manifest("relations", from_id)
    raw["id"] = set_id
    raw["label"] = raw.get("label", from_id) + "（自訂）"
    return raw


def import_prop(body):
    """加一個擺設 = 改一組 props + 一組 relations。內建那兩組是 repo 檔案，
    所以第一次匯入時**先把它們複製成使用者自己的一組**，再往裡面加。"""
    set_id = str(body.get("setId") or "").strip()
    if not ID_RE.match(set_id):
        raise ImportError_("這一組的 id 只接受小寫英數與「-」，開頭要是字母，長度 2–32")
    if set_id in builtin_ids("props") or set_id in builtin_ids("relations"):
        raise ImportError_(f"「{set_id}」是內建的組名，換一個")

    spec = body.get("prop") if isinstance(body.get("prop"), dict) else {}
    prop_id = str(spec.get("id") or "").strip()
    if not ID_RE.match(prop_id):
        raise ImportError_("擺設 id 只接受小寫英數與「-」，開頭要是字母，長度 2–32")

    # 座標要對著**實際會用的場景**驗。world.js 允許 bounds ±12，
    # 超出去的擺設不是「畫出去一點」，是永遠不會被看到。
    scene_id = str(body.get("sceneId") or "").strip()
    if not scene_id:
        raise ImportError_("要指定這個擺設會擺在哪個場景（座標是對著場景的 bounds 驗的）")
    scene, _ = read_manifest("scenes", scene_id)
    bx, by = scene["bounds"]["x"], scene["bounds"]["y"]
    x = _num(spec.get("x"), None, -1e9, 1e9)
    y = _num(spec.get("y"), None, -1e9, 1e9)
    if x is None or y is None:
        raise ImportError_("擺設要有 x 與 y")
    if not (bx[0] - 12 <= x <= bx[1] + 12) or not (by[0] - 12 <= y <= by[1] + 12):
        raise ImportError_(
            f"x/y ({x},{y}) 落在場景「{scene.get('label', scene_id)}」的可見範圍之外"
            f"（x {bx[0] - 12}–{bx[1] + 12}、y {by[0] - 12}–{by[1] + 12}），畫出來看不到")

    ext, data = _decode_asset(spec, "擺設的圖")
    _total_ok([("art", data)])

    if set_id in user_ids("props"):
        props_raw, target = read_manifest("props", set_id)[0], _user_dir("props", set_id)
    else:
        from_props = str(body.get("fromProps") or "").strip()
        if not from_props:
            raise ImportError_("第一次建立自訂組時要指定「從哪一組複製」")
        props_raw, target = _fork_props(set_id, from_props)

    if any(str(p.get("id")) == prop_id for p in props_raw.get("props") or []):
        raise ImportError_(f"這一組裡已經有「{prop_id}」了")

    art_name = f"art.{prop_id}.{ext}"        # ← 檔名由伺服器產生
    props_raw.setdefault("props", []).append({
        "id": prop_id,
        "x": x, "y": y,
        "label": _label(spec.get("label"), ""),
        "z": int(_num(spec.get("z"), 0, -5, 9)),
        "art": {"image": art_name,
                "w": _num(spec.get("w"), 54, 8, 200),
                "h": _num(spec.get("h"), 54, 8, 200)},
        "_imported": True,
    })
    os.makedirs(target, exist_ok=True)
    with open(os.path.join(target, art_name), "wb") as fh:
        fh.write(data)
    with open(os.path.join(target, "props.json"), "w") as fh:
        json.dump(props_raw, fh, ensure_ascii=False, indent=2)

    # relations：有勾「提供什麼動作」才動它。沒勾就是純裝飾——
    # 這是刻意留的選項，湊數的互動會讓「畫面上每一隻在做什麼都說得出來源」失效。
    gives = body.get("gives") if isinstance(body.get("gives"), dict) else {}
    action = str(gives.get("action") or "").strip()
    rel_msg = "（純裝飾，沒有提供互動）"
    rel_id = ""
    if action:
        if not ACTION_RE.match(action):
            raise ImportError_(f"動作名不合法（小寫英數與「-」）：{action!r}")
        rel_id = set_id
        if rel_id in user_ids("relations"):
            rel_raw = read_manifest("relations", rel_id)[0]
        else:
            from_rel = str(body.get("fromRelations") or "").strip()
            if not from_rel:
                raise ImportError_("第一次建立自訂互動規則時要指定「從哪一組複製」")
            rel_raw = _fork_relations(rel_id, from_rel)
        rel_raw.setdefault("propGives", []).append({
            "prop": prop_id,
            "gives": [action],
            "seats": [{"dx": _num(s.get("dx"), 0, -30, 30), "dy": _num(s.get("dy"), 4, -30, 30)}
                      for s in (gives.get("seats") or [{"dx": 0, "dy": 4}])[:6]],
            "_imported": True,
        })
        os.makedirs(os.path.join(USER_WORLDS_DIR, "relations"), exist_ok=True)
        rel_path = os.path.join(USER_WORLDS_DIR, "relations", rel_id + ".json")
        if os.path.realpath(os.path.dirname(rel_path)) != os.path.realpath(
                os.path.join(USER_WORLDS_DIR, "relations")):
            raise ImportError_("互動規則的路徑跑到 worlds/ 外面了")
        with open(rel_path, "w") as fh:
            json.dump(rel_raw, fh, ensure_ascii=False, indent=2)
        rel_msg = f"，並提供動作「{action}」"

    return True, (f"已把「{_label(spec.get('label'), prop_id)}」加進自訂擺設組「{set_id}」"
                  f"{rel_msg}。在 🪑 選「{set_id}」就看得到。"), {
        "id": set_id, "kind": "props", "relations": rel_id,
        "indistinct": sorted({action} - declared_actions()) if action else [],
    }


# ── 場景 ────────────────────────────────────────────────

def import_scene(body):
    ident = str(body.get("id") or "").strip()
    _check_new("scenes", ident, bool(body.get("overwrite")))
    from_scene = str(body.get("fromScene") or "").strip()
    if not from_scene:
        raise ImportError_("要指定從哪個場景複製邊界與遊蕩點")
    base, _ = read_manifest("scenes", from_scene)
    ext, data = _decode_asset(body, "背景圖")
    _total_ok([("bg", data)])

    name = f"bg.{ext}"                        # ← 檔名由伺服器產生
    manifest = {
        "id": ident,
        "label": _label(body.get("label"), ident),
        "_generated": (f"由面板匯入產生。bounds／roam／rug 是從「{from_scene}」複製的——"
                       "遊蕩點決定了半個畫面有沒有人，重畫背景之後通常要跟著調。"),
        "background": {"image": name},
        "bounds": base["bounds"],
        "roam": base.get("roam") or [],
    }
    if base.get("rug"):
        manifest["rug"] = base["rug"]
    _write_dir(_user_dir("scenes", ident), [(name, data)], "scene.json", manifest)
    return True, f"已匯入場景「{manifest['label']}」。在 🏠 下拉選單裡選它。", {
        "id": ident, "kind": "scenes", "indistinct": []}
