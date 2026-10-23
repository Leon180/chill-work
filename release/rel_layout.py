"""~/.chill-work 的佈局與連結操作（DESIGN-release-deploy §2、§6）。

  releases/<semver>+<sha12>/   不可變（唯讀）；BUILD.json、MANIFEST.sha256
  current、current-<實例>       symlink（相對路徑 releases/X）；實例來自 ~/.claude/orch-instances.json
  shared/<component>/          私有設定與產生物（R1）
  revisions.log                每次切換／回退一行 JSON
  bad.json                     自我測試失敗、被標成不准再切的 release

切換＝`ln -s releases/X .tmp && mv -fh .tmp <link>`：一次 rename(2)，連結不會有不存在的瞬間
（🟢 本機實測；`ln -sfh` 是先 unlink 再建，不用它）。macOS 的 mv -h 不跟隨目標連結；Python 的 os.replace
對 symlink 也是 rename(2)，同樣原子，這裡直接用 os.replace（不叫外部 mv）。
"""
import datetime
import json
import os
import re

NAME_RE = re.compile(r"^\d+\.\d+\.\d+\+[0-9a-f]{12}$")
INSTANCE_RE = re.compile(r"^[a-z][a-z0-9-]{0,31}$")          # 與 dispatch/instances.py 的 _NAME 相同
LEGACY_INSTANCES = ("work", "personal")                       # 沒有實例設定檔時沿用最初的兩個


def home():
    return os.path.expanduser(os.environ.get("CHILL_HOME") or "~/.chill-work")


def instances_file():
    return os.path.expanduser(os.environ.get("ORCH_INSTANCES_FILE") or "~/.claude/orch-instances.json")


def instance_names():
    """實例名，work 一定排第一。檔案不存在＝LEGACY_INSTANCES；檔案壞掉或名稱不合法就 raise，
    不靜默少一個實例（少了 app 等於切換時漏掉它）。"""
    try:
        with open(instances_file(), encoding="utf-8") as handle:
            raw = json.load(handle).get("instances", [])
    except FileNotFoundError:
        return LEGACY_INSTANCES
    except (OSError, ValueError, AttributeError) as exc:
        raise ValueError(f"讀不到實例設定 {instances_file()}：{exc}") from exc
    names = [item.get("name") if isinstance(item, dict) else None for item in raw or []]
    bad_names = [n for n in names if not isinstance(n, str) or not INSTANCE_RE.match(n)]
    if bad_names:
        raise ValueError(f"{instances_file()} 有不合法的實例名：{bad_names!r}")
    return tuple(dict.fromkeys(["work", *names]))


def target_links():
    """target → 要換的連結。規則：current 永遠等於 current-work（work 的 worker 吃共用 hooks，§5 選項 C）。"""
    names = instance_names()
    out = {name: (f"current-{name}",) for name in names}
    out["work"] = ("current-work", "current")
    out["all"] = tuple(link for name in names for link in out[name])
    return out


def link_names():
    return ("current", *(f"current-{name}" for name in instance_names()))


def releases_dir(root=None):
    return os.path.join(root or home(), "releases")


def release_path(name, root=None):
    if not NAME_RE.match(name or ""):
        raise ValueError(f"release 名稱格式不符（<semver>+<sha12>）：{name!r}")
    return os.path.join(releases_dir(root), name)


def link_target(link, root=None):
    """連結目前指向的 release 名稱；沒有連結回 ""。"""
    path = os.path.join(root or home(), link)
    if not os.path.islink(path):
        return ""
    return os.path.basename(os.readlink(path).rstrip("/"))


def links(root=None):
    return {name: link_target(name, root) for name in link_names()}


def swap(link, name, root=None):
    """原子換連結。回舊目標（可能是 ""）。目的 release 不存在就拒絕。"""
    root = root or home()
    if not os.path.isdir(release_path(name, root)):
        raise FileNotFoundError(f"沒有這個 release：{name}")
    old = link_target(link, root)
    tmp = os.path.join(root, f".{link}.tmp.{os.getpid()}")
    if os.path.lexists(tmp):
        os.unlink(tmp)
    os.symlink(os.path.join("releases", name), tmp)
    os.replace(tmp, os.path.join(root, link))
    return old


def log_revision(entry, root=None):
    rec = {"at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), **entry}
    with open(os.path.join(root or home(), "revisions.log"), "a", encoding="utf-8") as handle:
        handle.write(json.dumps(rec, ensure_ascii=False) + "\n")
    return rec


def revisions(root=None):
    out = []
    try:
        with open(os.path.join(root or home(), "revisions.log"), encoding="utf-8") as handle:
            for line in handle:
                try:
                    out.append(json.loads(line))
                except ValueError:
                    continue
    except OSError:
        pass
    return out


def bad(root=None):
    try:
        with open(os.path.join(root or home(), "bad.json"), encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def mark_bad(name, why, root=None):
    data = {**bad(root), name: {"why": why[:500], "at": datetime.datetime.now().astimezone().isoformat(timespec="seconds")}}
    path = os.path.join(root or home(), "bad.json")
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def build_info(name, root=None):
    try:
        with open(os.path.join(release_path(name, root), "BUILD.json"), encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def all_releases(root=None):
    """[(name, BUILD.json)]，依 built_at 舊到新。"""
    try:
        names = [n for n in os.listdir(releases_dir(root)) if NAME_RE.match(n)]
    except OSError:
        return []
    rows = [(n, build_info(n, root)) for n in names]
    return sorted(rows, key=lambda r: (r[1].get("built_at", ""), r[0]))
