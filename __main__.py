#!/usr/bin/env python3
"""Bootstrap for the single-file chill-work app (``python3 chill-work.pyz``).

Why this exists instead of a naive zipapp: the panel (``panel/panel.py``) serves
``panel/panel.html``, ``panel/js/`` and friends by ``open()``-ing files on disk
relative to ``__file__``. Inside a ``.pyz`` zip those paths do not exist, so the
panel 404s on its own assets. This bootstrap self-extracts the bundle to a
content-hashed cache dir and launches the panel *from that extracted tree*, so
every ``__file__``-relative asset path resolves like a normal checkout.

Pure stdlib. No pip deps.
"""
import hashlib
import os
import shutil
import subprocess
import sys
import zipfile


def _archive_path():
    """Absolute path to the .pyz we are running from."""
    loader = globals().get("__loader__")
    archive = getattr(loader, "archive", None)
    if archive and os.path.isfile(archive):
        return os.path.abspath(archive)
    candidate = os.path.abspath(sys.argv[0])
    if os.path.isfile(candidate) and zipfile.is_zipfile(candidate):
        return candidate
    raise SystemExit("chill-work: 找不到自己的 .pyz 封存檔，無法自解壓。")


def _content_hash(path):
    """Stable short hash of the archive bytes — keys the cache dir."""
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()[:16]


def _extract(archive, dest):
    """Extract the bundle into dest. Atomic via a tmp dir + rename.

    Skipped entirely by the caller when dest is already complete, so repeat runs
    pay nothing. __main__.py (this file) is skipped — it is not part of the app.
    """
    tmp = f"{dest}.tmp-{os.getpid()}"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp, exist_ok=True)
    with zipfile.ZipFile(archive) as bundle:
        for name in bundle.namelist():
            if name == "__main__.py" or name.startswith("__pycache__/"):
                continue
            bundle.extract(name, tmp)
    with open(os.path.join(tmp, ".extracted"), "w") as marker:
        marker.write(_content_hash(archive))
    shutil.rmtree(dest, ignore_errors=True)
    os.replace(tmp, dest)


def _seed_config(root, component):
    """config.py raises on a missing config.json; seed it from the example."""
    config = os.path.join(root, component, "config.json")
    example = os.path.join(root, component, "config.example.json")
    if not os.path.exists(config) and os.path.exists(example):
        shutil.copyfile(example, config)


def main():
    archive = _archive_path()
    digest = _content_hash(archive)
    cache_root = os.environ.get("CHILL_WORK_CACHE") or os.path.join(
        os.path.expanduser("~"), ".cache", "chill-work")
    dest = os.path.join(cache_root, digest)
    marker = os.path.join(dest, ".extracted")

    if not os.path.isfile(marker):
        os.makedirs(cache_root, exist_ok=True)
        _extract(archive, dest)

    for component in ("dispatch", "orchestrator", "panel"):
        _seed_config(dest, component)

    env = dict(os.environ)
    # Default DISPATCH_DIR to the extracted tree; honour any user override.
    env.setdefault("DISPATCH_DIR", os.path.join(dest, "dispatch"))
    # PANEL_PORT / PANEL_HEADLESS / PANEL_SESSIONS_DIR / … pass through as-is.

    panel = os.path.join(dest, "panel", "panel.py")
    if not os.path.isfile(panel):
        raise SystemExit(f"chill-work: 解壓後找不到 panel.py：{panel}")
    completed = subprocess.run(
        [sys.executable, panel], env=env, cwd=os.path.join(dest, "panel"))
    sys.exit(completed.returncode)


if __name__ == "__main__":
    main()
