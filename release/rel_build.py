"""建 release：`git archive <commit>` 解到 releases/<semver>+<sha12>/，寫 MANIFEST 與 BUILD.json，整棵改唯讀。

- 只收 main 上的 commit（`git merge-base --is-ancestor <sha> main`）；`--allow-any-commit` 只給演練／測試。
- 從 git 物件建、不從工作樹建：沒有「dirty」這回事，同一個 sha 重建內容一定相同。
- kind：跟上一版（目前 current 指的那版）比對改了哪些檔。全部落在 release-kinds.json 的 ui 規則裡 → "ui"；
  其他一律 "control"（控制平面的變更絕不默默切，§7）。沒有上一版 → "control"。
"""
import fnmatch
import hashlib
import datetime
import json
import os
import shutil
import stat
import subprocess
import tarfile
import tempfile

import rel_layout

HERE = os.path.dirname(os.path.realpath(__file__))
KINDS_FILE = os.path.join(HERE, "release-kinds.json")
LOG_MAX = 50


class BuildError(Exception):
    pass


def _git(repo, *args, text=True):
    out = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=text, timeout=120)
    if out.returncode != 0:
        err = out.stderr if text else out.stderr.decode("utf-8", "replace")
        raise BuildError(f"git {' '.join(args)} 失敗：{err.strip()[:400]}")
    return out.stdout


def resolve(repo, commit, allow_any=False, main="main"):
    sha = _git(repo, "rev-parse", "--verify", f"{commit}^{{commit}}").strip()
    if not allow_any:
        ok = subprocess.run(["git", "-C", repo, "merge-base", "--is-ancestor", sha, main],
                            capture_output=True, timeout=60).returncode == 0
        if not ok:
            raise BuildError(f"{sha[:12]} 不在 {main} 上：release 只從 main 建（DESIGN-release-deploy §6）")
    return sha


def ui_patterns():
    with open(KINDS_FILE, encoding="utf-8") as handle:
        return json.load(handle)["ui"]


def classify(changed, patterns=None):
    patterns = patterns if patterns is not None else ui_patterns()
    if not changed:
        return "control"
    return "ui" if all(any(fnmatch.fnmatchcase(p, pat) for pat in patterns) for p in changed) else "control"


# Capistrano 的 linked_dirs：release 唯讀，但有些程式會寫「程式旁邊」的目錄。建置時把它們換成指向 shared 的連結，
# 原本的寫入路徑（例：hwmon 的 ~/orchestrator/state/hwmon、chill-guards 狀態列讀的 state.json）照舊能用。
LINKED_DIRS = ("orchestrator/state",)
# 單檔版：worker-settings.json 是渲染到 shared 的產物（.gitignore），但舊 worker 的 respawnFlags 釘著
# `--settings <引擎目錄>/worker-settings.json`。引擎目錄換成指向 release 的連結後，這條路徑要能解析到 shared。
# 目標檔不預先建立：第一次渲染前連結是懸空的，渲染（config.render_worker_settings）寫的是 shared 那份。
LINKED_FILES = ("dispatch/worker-settings.json", "orchestrator/worker-settings.json")


def link_shared(tree, root):
    for rel in LINKED_DIRS:
        path = os.path.join(tree, rel)
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path)                        # repo 裡若有（只該是 .gitkeep 之類），以 shared 為準
        os.makedirs(os.path.dirname(path), exist_ok=True)
        target = os.path.join(root, "shared", rel)
        os.makedirs(target, exist_ok=True)
        os.symlink(target, path)
    for rel in LINKED_FILES:
        path = os.path.join(tree, rel)
        if not os.path.isdir(os.path.dirname(path)):
            continue                                   # 這個元件不在這份 tree 裡（測試用的小 repo）
        if os.path.lexists(path):
            os.remove(path)
        os.symlink(os.path.join(root, "shared", rel), path)


def manifest(tree):
    lines = []
    for dirpath, dirs, files in os.walk(tree):
        dirs.sort()
        for name in sorted(files):
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, tree)
            if rel in ("MANIFEST.sha256",):
                continue
            if os.path.islink(path):
                digest = "link:" + os.readlink(path)
            else:
                with open(path, "rb") as handle:
                    digest = hashlib.sha256(handle.read()).hexdigest()
            lines.append(f"{digest}  {rel}")
    return "\n".join(sorted(lines, key=lambda l: l.split("  ", 1)[1])) + "\n"


def verify(name, root=None):
    """MANIFEST 與實際內容一致 → []；否則回不符的說明。"""
    tree = rel_layout.release_path(name, root)
    try:
        with open(os.path.join(tree, "MANIFEST.sha256"), encoding="utf-8") as handle:
            want = handle.read()
    except OSError as exc:
        return [f"讀不到 MANIFEST：{exc}"]
    got = manifest(tree)
    if got == want:
        return []
    w, g = set(want.splitlines()), set(got.splitlines())
    return [f"缺少或不同：{l}" for l in sorted(w - g)][:20] + [f"多出或不同：{l}" for l in sorted(g - w)][:20]


def _readonly(tree):
    for dirpath, dirs, files in os.walk(tree, topdown=False):
        for name in files:
            path = os.path.join(dirpath, name)
            if not os.path.islink(path):
                mode = os.stat(path).st_mode
                os.chmod(path, mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
        os.chmod(dirpath, os.stat(dirpath).st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def _changes(repo, prev_sha, sha):
    if not prev_sha:
        return [], []
    try:
        files = [l for l in _git(repo, "diff", "--name-only", prev_sha, sha).splitlines() if l]
        log = _git(repo, "log", "--oneline", "--no-merges", f"{prev_sha}..{sha}").splitlines()[:LOG_MAX]
    except BuildError:
        return None, []                       # 上一版的 sha 不在這個 repo：不知道改了什麼 → 當 control
    return files, log


def build(repo, commit, version, root=None, allow_any=False, now=None):
    """回 release 名稱。已存在同名 → 不重建，只驗 MANIFEST。"""
    root = root or rel_layout.home()
    sha = resolve(repo, commit, allow_any)
    name = f"{version}+{sha[:12]}"
    dest = rel_layout.release_path(name, root)
    if os.path.isdir(dest):
        problems = verify(name, root)
        if problems:
            raise BuildError(f"{name} 已存在但內容跟 MANIFEST 不符：{problems[:3]}")
        return name
    prev = rel_layout.link_target("current", root)
    prev_sha = rel_layout.build_info(prev, root).get("sha", "") if prev else ""
    files, log = _changes(repo, prev_sha, sha)
    os.makedirs(rel_layout.releases_dir(root), exist_ok=True)
    tmp = tempfile.mkdtemp(prefix=f".build-{name}-", dir=rel_layout.releases_dir(root))
    try:
        data = _git(repo, "archive", "--format=tar", sha, text=False)
        with tempfile.TemporaryFile() as handle:
            handle.write(data)
            handle.seek(0)
            with tarfile.open(fileobj=handle) as tar:
                tar.extractall(tmp, filter="data")
        info = {"version": version, "sha": sha, "name": name, "built_at": now or datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
                "built_from": os.path.realpath(repo), "previous": prev, "previous_sha": prev_sha,
                "kind": "control" if files is None else classify(files), "changed": (files or [])[:500], "log": log}
        link_shared(tmp, root)
        with open(os.path.join(tmp, "BUILD.json"), "w", encoding="utf-8") as handle:
            json.dump(info, handle, ensure_ascii=False, indent=1)
        text = manifest(tmp)
        with open(os.path.join(tmp, "MANIFEST.sha256"), "w", encoding="utf-8") as handle:
            handle.write(text)
        os.rename(tmp, dest)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    _readonly(dest)
    return name
