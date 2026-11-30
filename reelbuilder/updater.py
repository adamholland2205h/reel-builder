"""In-app updates from GitHub (adamholland2205h/reel-builder), like Offload Helper.

- Checks version.json on the main branch (no login needed for a public repo).
- Install: backs up the current app code, downloads the main-branch zip, swaps in reelbuilder/, ui/,
  requirements.txt and setup.sh, installs any new Python packages, then restarts.
- Roll back: restores the previous backup.
Styles, settings and edits live in Application Support and are never touched.
"""
import io
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

from .config import SUPPORT, VERSION

REPO = os.environ.get("REELBUILDER_REPO", "adamholland2205h/reel-builder")
BRANCH = "main"
# The app's code runs from Application Support/Reel Builder/app (user-writable, outside the .app bundle,
# so macOS app protection never blocks an update). The launcher seeds it from the bundle.
RES = Path(__file__).resolve().parent.parent
BACKUPS = SUPPORT / "backups"
PARTS = ["reelbuilder", "ui", "requirements.txt", "setup.sh"]


def _vtuple(v):
    return tuple(int(x) for x in str(v).lstrip("v").split(".")[:3] if x.isdigit())


def _get(url, timeout=20):
    """HTTPS GET that works on any Mac Python: certifi if present, else the system curl."""
    req = urllib.request.Request(url, headers={"User-Agent": "ReelBuilder/" + VERSION, "Cache-Control": "no-cache"})
    try:
        import ssl
        ctx = None
        try:
            import certifi
            ctx = ssl.create_default_context(cafile=certifi.where())
        except Exception:
            ctx = ssl.create_default_context()
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            return r.read()
    except Exception as first:
        r = subprocess.run(["/usr/bin/curl", "-fsSL", "--max-time", str(timeout), "-H", "Cache-Control: no-cache", url],
                           capture_output=True)
        if r.returncode == 0 and r.stdout:
            return r.stdout
        raise RuntimeError(f"{first}; curl: {r.stderr.decode(errors='ignore').strip()[:200]}")


def _latest_sha():
    """Newest commit on main, straight from GitHub's API (no CDN cache)."""
    try:
        return json.loads(_get(f"https://api.github.com/repos/{REPO}/commits/{BRANCH}"))["sha"]
    except Exception:
        return None


def _meta(sha=None):
    ref = sha or BRANCH
    # API contents endpoint first (never stale), then the raw CDN as a fallback
    try:
        j = json.loads(_get(f"https://api.github.com/repos/{REPO}/contents/reelbuilder/version.json?ref={ref}"))
        import base64
        return json.loads(base64.b64decode(j["content"]))
    except Exception:
        return json.loads(_get(f"https://raw.githubusercontent.com/{REPO}/{ref}/reelbuilder/version.json?t={int(time.time())}"))


def check():
    try:
        sha = _latest_sha()
        meta = _meta(sha)
    except Exception as e:
        return {"ok": False, "current": VERSION, "message": f"Couldn't check for updates ({e})"}
    latest = meta.get("version", "0")
    return {"ok": True, "current": VERSION, "latest": latest, "notes": meta.get("notes", []), "sha": sha,
            "available": _vtuple(latest) > _vtuple(VERSION), "backups": backups()}


def backups():
    if not BACKUPS.exists():
        return []
    return sorted([d.name for d in BACKUPS.iterdir() if d.is_dir()], reverse=True)


def _backup():
    dst = BACKUPS / f"{VERSION}-{time.strftime('%Y%m%d-%H%M%S')}"
    dst.mkdir(parents=True, exist_ok=True)
    for p in PARTS:
        src = RES / p
        if src.is_dir():
            shutil.copytree(src, dst / p, ignore=shutil.ignore_patterns("__pycache__"))
        elif src.exists():
            shutil.copy2(src, dst / p)
    # keep the last 5 backups
    for old in backups()[5:]:
        shutil.rmtree(BACKUPS / old, ignore_errors=True)
    return dst


def _swap_in(src_root):
    for p in PARTS:
        new = src_root / p
        if not new.exists():
            continue
        cur = RES / p
        if cur.is_dir():
            shutil.rmtree(cur)
        elif cur.exists():
            cur.unlink()
        if new.is_dir():
            shutil.copytree(new, cur)
        else:
            shutil.copy2(new, cur)
    if (RES / "setup.sh").exists():
        os.chmod(RES / "setup.sh", 0o755)


def _pip(log):
    req = RES / "requirements.txt"
    py = sys.executable
    if req.exists():
        log("Installing any new packages…")
        r = subprocess.run([py, "-m", "pip", "install", "-q", "-r", str(req)], capture_output=True, text=True)
        if r.returncode != 0:
            log("pip warning: " + r.stderr[-400:])


def _writable_check():
    if not os.access(RES, os.W_OK):
        raise RuntimeError(f"Can't write to {RES}. Reinstall once with the latest zip (it moves the code somewhere updatable).")


def install(log=print):
    _writable_check()
    info = check()
    if not info.get("ok"):
        raise RuntimeError(info.get("message"))
    log(f"Updating {VERSION} → {info['latest']}…")
    bk = _backup()
    log(f"Backed up current version to {bk.name}")
    ref = info.get("sha") or f"refs/heads/{BRANCH}"   # exact commit, so a cached old zip can't sneak in
    data = _get(f"https://codeload.github.com/{REPO}/zip/{ref}", timeout=120)
    tmp = SUPPORT / "update_tmp"
    shutil.rmtree(tmp, ignore_errors=True)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        z.extractall(tmp)
    root = next(tmp.iterdir())           # reel-builder-main/
    # repo layout: reelbuilder/, ui/, packaging/requirements.txt, packaging/setup.sh
    stage = tmp / "stage"
    stage.mkdir()
    for d in ("reelbuilder", "ui"):
        if (root / d).exists():
            shutil.copytree(root / d, stage / d)
    for f in ("requirements.txt", "setup.sh"):
        for cand in (root / "packaging" / f, root / f):
            if cand.exists():
                shutil.copy2(cand, stage / f)
                break
    if not (stage / "reelbuilder" / "__init__.py").exists():
        raise RuntimeError("Update download looked wrong; nothing was changed.")
    try:
        _swap_in(stage)
    except Exception as e:
        log(f"Update failed ({e}), restoring previous version…")
        _swap_in(bk)
        raise
    shutil.rmtree(tmp, ignore_errors=True)
    _pip(log)
    log("Updated ✓ — restarting Reel Builder…")
    restart()
    return {"updated_to": info["latest"]}


def rollback(name=None, log=print):
    bks = backups()
    if not bks:
        raise RuntimeError("No previous version saved yet.")
    name = name or bks[0]
    log(f"Restoring {name}…")
    _swap_in(BACKUPS / name)
    _pip(log)
    log("Restored ✓ — restarting…")
    restart()
    return {"restored": name}


def restart():
    app = os.environ.get("REELBUILDER_APP", "")
    if sys.platform == "darwin" and app.endswith(".app"):
        subprocess.Popen(["/bin/bash", "-c", f"sleep 2; open -n '{app}'"], start_new_session=True)
        threading_exit()


def threading_exit():
    import threading
    threading.Timer(0.8, lambda: os._exit(0)).start()   # let the UI receive the last log line first
