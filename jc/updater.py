"""Version notifications using the project's published Windows release."""
import json
import re
import threading
import time
import urllib.request
from . import __version__

REPOSITORY = "https://github.com/nelkejannis-lab/junglecoach"
API = "https://api.github.com/repos/nelkejannis-lab/junglecoach/releases/latest"
_lock = threading.Lock()
_cached = {}
_at = 0

def version(value):
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", str(value))
    return tuple(map(int, match.groups())) if match else None

def release_info(data):
    tag = data.get("tag_name", "")
    newer = version(tag)
    asset = next((a for a in data.get("assets", []) if a.get("name") == "Moosi-Setup.exe"), {})
    expected = f"{REPOSITORY}/releases/download/{tag}/Moosi-Setup.exe"
    available = bool(newer and newer > version(__version__) and not data.get("draft")
                     and not data.get("prerelease") and asset.get("browser_download_url") == expected)
    return {"current": __version__, "latest": tag.lstrip("v") if newer else None,
            "available": available, "url": expected if available else None}

def check():
    global _cached, _at
    with _lock:
        if _cached and time.time() - _at < 900:
            return dict(_cached)
        try:
            req = urllib.request.Request(API, headers={"User-Agent": "Moosi-Updater", "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=10) as response:
                result = release_info(json.load(response))
        except Exception:
            result = {"current": __version__, "available": False, "error": "Update-Prüfung gerade nicht möglich."}
        _cached, _at = result, time.time()
        return dict(result)


# ---- one-click update: download the installer, verify it, run it silently, close Moosi, start again
STATUS = {"phase": "idle", "pct": 0, "error": None}
OVERLAY_PROCS = []   # the launcher registers the overlay process so it can be closed before installing


def _asset(data):
    return next((a for a in data.get("assets", []) if a.get("name") == "Moosi-Setup.exe"), None)


def download_and_install(quit_app):
    """Runs in a thread. quit_app() is called once the installer has started."""
    import hashlib
    import os
    import subprocess
    import sys
    import tempfile
    try:
        STATUS.update(phase="download", pct=0, error=None)
        req = urllib.request.Request(API, headers={"User-Agent": "Moosi-Updater", "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=15) as r:
            data = json.load(r)
        info, asset = release_info(data), _asset(data)
        if not info.get("available") or not asset:
            raise RuntimeError("Kein Update verfügbar.")
        size, digest = asset.get("size") or 0, (asset.get("digest") or "")
        path = os.path.join(tempfile.gettempdir(), f"Moosi-Setup-{info['latest']}.exe")
        h, got = hashlib.sha256(), 0
        with urllib.request.urlopen(urllib.request.Request(info["url"], headers={"User-Agent": "Moosi-Updater"}), timeout=30) as r, \
                open(path + ".part", "wb") as f:
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
                h.update(chunk)
                got += len(chunk)
                if size:
                    STATUS["pct"] = min(99, int(100 * got / size))
        if size and got != size:
            raise RuntimeError("Download unvollständig – bitte erneut versuchen.")
        if digest.startswith("sha256:") and digest[7:].lower() != h.hexdigest():
            raise RuntimeError("Prüfsumme stimmt nicht – Update abgebrochen.")
        os.replace(path + ".part", path)
        STATUS.update(phase="install", pct=100)
        if sys.platform != "win32":
            raise RuntimeError("Automatisches Update gibt es nur unter Windows.")
        exe = sys.executable if getattr(sys, "frozen", False) else ""
        scope = "/ALLUSERS" if exe and os.environ.get("ProgramFiles", "C:\\Program Files").lower() in exe.lower() else "/CURRENTUSER"
        # silent install, close what is still running, start Moosi again afterwards (see installer [Run])
        subprocess.Popen([path, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLOSEAPPLICATIONS", scope],
                         creationflags=0x00000008 | 0x00000200, close_fds=True)   # DETACHED + NEW_PROCESS_GROUP
        time.sleep(1.0)
        quit_app()
    except Exception as e:  # noqa: BLE001
        STATUS.update(phase="error", error=str(e)[:200])
