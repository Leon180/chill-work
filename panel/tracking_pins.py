"""手動釘選的 PR／issue：Leon 在面板上貼一個 GitHub 網址，按「追蹤」就加入。

- 網址用嚴格正則驗證：只收 `https://github.com/<owner>/<repo>/pull/<n>` 或 `/issues/<n>`，
  可帶結尾斜線或 `#片段`（從留言複製的連結常帶 `#issuecomment-…`）；其他一律拒絕。
- 只收設定裡的 org（`config.json` 的 `github_orgs`）。**沒設＝一個 org 都不收**，拒絕訊息會說要設哪個鍵；
  2026-10-14 前預設是 scrub 過的範例 org，live 沒設這個鍵，切過去會靜悄悄地收不到自家 org 的 pin 與通知。
- 存在 `<追蹤目錄>/pins.json`，原子寫入、權限 600，跨重啟保留。
- 上限 50 條，**超過就拒絕並說明，不截斷**（不會替你丟掉舊的釘選）。
- 檔案壞了**不覆寫**：讀不到或形狀不對時，新增／移除都拒絕，讓人先處理那個檔。
- 釘選的目標關閉（merged／closed）後**不自動停追**，清單上標「已關閉」，由 Leon 手動停止。
"""
import json
import os
import re

PIN_CAP = 50
URL_MAX = 300
DEFAULT_ORGS = ()
FILE_NAME = "pins.json"

_OWNER = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})"
_REPO = r"(?!\.\.?/)[A-Za-z0-9._-]{1,100}"
_NUM = r"[1-9][0-9]{0,6}"
URL_RE = re.compile(rf"^https://github\.com/({_OWNER})/({_REPO})/(pull|issues)/({_NUM})/?(?:#[A-Za-z0-9_-]{{1,80}})?$")
ID_RE = re.compile(rf"^gh:({_OWNER})/({_REPO})#({_NUM})$")
ORG_RE = re.compile(rf"^{_OWNER}$")


def normalize_orgs(value):
    """設定裡的 org 清單 → tuple。不是合法清單就回預設（不猜、不部分採用）。"""
    if isinstance(value, list) and value and all(isinstance(o, str) and ORG_RE.match(o) for o in value):
        return tuple(value)
    return DEFAULT_ORGS


def org_allowed(owner, orgs):
    return str(owner or "").lower() in {o.lower() for o in orgs}


def target_spec(repo, kind, number):
    """釘選／通知目標 → 綁定層的 target 形狀（source、ref、kind、label、url），另帶 repo。"""
    path = "pull" if kind == "pr" else "issues"
    return {"source": "github", "ref": number, "kind": kind, "repo": repo,
            "label": f"{repo.split('/', 1)[1]}#{number}", "url": f"https://github.com/{repo}/{path}/{number}"}


def parse_url(url, orgs):
    """回 (pin, "") 或 (None, 拒絕原因)。原因會原樣顯示在面板上。"""
    if not isinstance(url, str):
        return None, "要給 url（字串）"
    text = url.strip()
    if len(text) > URL_MAX:
        return None, f"網址太長（上限 {URL_MAX} 字）"
    m = URL_RE.match(text)
    if not m:
        return None, "格式不符：只收 https://github.com/<owner>/<repo>/pull/<編號> 或 …/issues/<編號>"
    owner, name, path, number = m.groups()
    if not orgs:
        return None, "追蹤設定（config.json）沒設 github_orgs——一個 org 都不收"
    if not org_allowed(owner, orgs):
        return None, f"只收這些 org 的 repo：{'、'.join(orgs)}（{owner} 不在內）"
    repo = f"{owner}/{name}"
    return {"id": f"gh:{repo}#{int(number)}", "repo": repo, "kind": "pr" if path == "pull" else "issue",
            "number": int(number)}, ""


def _valid_entry(entry):
    if not isinstance(entry, dict):
        return False
    m = ID_RE.match(str(entry.get("id") or ""))
    return bool(m) and entry.get("kind") in ("pr", "issue") and entry.get("number") == int(m.group(3)) \
        and entry.get("repo") == f"{m.group(1)}/{m.group(2)}"


class PinStore:
    def __init__(self, base_dir):
        self.path = os.path.join(base_dir, FILE_NAME)

    def load(self):
        """回 (pins, error)。沒有檔案＝空清單；壞檔回錯誤原文（呼叫端據此拒絕寫入）。"""
        try:
            with open(self.path, encoding="utf-8") as fh:
                data = json.load(fh)
        except FileNotFoundError:
            return [], ""
        except (OSError, ValueError) as exc:
            return [], f"讀不到 {self.path}：{exc}"
        pins = data.get("pins") if isinstance(data, dict) else None
        if not isinstance(pins, list) or not all(_valid_entry(p) for p in pins):
            return [], f"{self.path} 的內容形狀不對"
        return [dict(p) for p in pins], ""

    def _write(self, pins):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = f"{self.path}.tmp{os.getpid()}"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"pins": pins}, fh, ensure_ascii=False)
        os.replace(tmp, self.path)

    def add(self, url, orgs, now):
        """回 (ok, message)。"""
        pins, err = self.load()
        if err:
            return False, f"{err}；為了不覆寫你的釘選，這次不寫入（修好或移走這個檔再試）"
        pin, why = parse_url(url, orgs)
        if not pin:
            return False, why
        if any(p["id"].lower() == pin["id"].lower() for p in pins):
            return False, f"{pin['id'][3:]} 已經在追蹤清單裡了"
        if len(pins) >= PIN_CAP:
            return False, f"釘選已達上限 {PIN_CAP} 條，先停止追蹤幾條再加（不會自動丟掉舊的）"
        try:
            self._write(pins + [{**pin, "at": now}])
        except OSError as exc:
            return False, f"寫不進 {self.path}：{type(exc).__name__}"
        return True, f"已加入追蹤：{pin['id'][3:]}。下一輪會建立基準線，之後有新留言／review／狀態／CI 才列成動態。"

    def remove(self, pin_id):
        if not isinstance(pin_id, str) or not ID_RE.match(pin_id):
            return False, "要給 id（gh:<owner>/<repo>#<編號>）"
        pins, err = self.load()
        if err:
            return False, f"{err}；為了不覆寫你的釘選，這次不寫入"
        kept = [p for p in pins if p["id"].lower() != pin_id.lower()]
        if len(kept) == len(pins):
            return False, "清單裡沒有這條"
        try:
            self._write(kept)
        except OSError as exc:
            return False, f"寫不進 {self.path}：{type(exc).__name__}"
        return True, f"已停止追蹤 {pin_id[3:]}（已經列出的動態保留）"
