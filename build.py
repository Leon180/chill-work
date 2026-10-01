#!/usr/bin/env python3
"""Package the whole chill-work repo into one portable file: dist/chill-work.pyz.

Goal: copy that one file anywhere with python3 and run it
(``python3 chill-work.pyz``). The bundled ``__main__.py`` self-extracts and
launches the panel — see that file for why a naive zipapp cannot serve the
panel's on-disk assets.

Pure stdlib (zipfile, hashlib, os, subprocess). No pip deps.

Source set: ``git ls-files`` (the intentional, .gitignore-respecting source
tree — this already drops the untracked graft index, config.json, demo-data/,
__pycache__, worker-settings.json). If git is unavailable, falls back to an
os.walk with the same exclusions applied by hand.
"""
import hashlib
import os
import subprocess
import sys
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
DIST = os.path.join(ROOT, "dist")
OUT = os.path.join(DIST, "chill-work.pyz")

# Never ship these (the builder itself, the output dir, per-user/local state).
_SKIP_EXACT = {"build.py", "__main__.py"}
_WALK_SKIP_DIRS = {
    ".git", "__pycache__", "dist", "demo-data", "node_modules", "graft",
}
_WALK_SKIP_NAMES = {"config.json", "worker-settings.json", ".env", ".DS_Store"}


def _tracked_files():
    """The git-tracked source set, or None if git is unavailable."""
    try:
        result = subprocess.run(
            ["git", "-C", ROOT, "ls-files"],
            capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        return None
    return [line for line in result.stdout.splitlines() if line.strip()]


def _walked_files():
    """Fallback source set: walk the tree, applying the same exclusions."""
    files = []
    for base, dirs, names in os.walk(ROOT):
        dirs[:] = [d for d in dirs if d not in _WALK_SKIP_DIRS]
        for name in names:
            if name in _WALK_SKIP_NAMES or name.endswith(".pyc"):
                continue
            files.append(os.path.relpath(os.path.join(base, name), ROOT))
    return files


def _collect():
    files = _tracked_files()
    source = "git ls-files" if files is not None else "os.walk fallback"
    if files is None:
        files = _walked_files()
    kept = sorted(
        f for f in files
        if f not in _SKIP_EXACT and not f.startswith("dist/")
        and os.path.isfile(os.path.join(ROOT, f)))
    return kept, source


def _content_digest(files):
    digest = hashlib.sha256()
    for rel in files:
        digest.update(rel.encode("utf-8"))
        with open(os.path.join(ROOT, rel), "rb") as handle:
            digest.update(handle.read())
    return digest.hexdigest()[:16]


def build():
    files, source = _collect()
    if not files:
        raise SystemExit("build: 收不到任何檔案可打包。")
    os.makedirs(DIST, exist_ok=True)
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as bundle:
        for rel in files:
            bundle.write(os.path.join(ROOT, rel), rel)
        # Bootstrap goes in last, at the archive root, as the zip entry point.
        bundle.write(os.path.join(ROOT, "__main__.py"), "__main__.py")

    size = os.path.getsize(OUT)
    print(f"打包來源   {source}（{len(files)} 個檔案）")
    print(f"內容雜湊   {_content_digest(files)}")
    print(f"輸出       {OUT}")
    print(f"大小       {size:,} bytes（{size / 1024:.0f} KiB）")
    print("執行       python3 dist/chill-work.pyz")


if __name__ == "__main__":
    build()
    sys.exit(0)
