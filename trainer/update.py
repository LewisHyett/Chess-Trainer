"""Auto-update for the Windows app.

At start the newest release's .exe is downloaded next to the running one. A running
one-file app can't be renamed or replaced, so when the app closes a small script swaps
the new file in. The next start runs the new version, and shortcuts keep working.
"""
import hashlib
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from .fetch import SESSION
from .version import VERSION

LATEST = "https://api.github.com/repos/LewisHyett/Chess-Trainer/releases/latest"
ASSET = "ChessTrainer-Windows.exe"
DOWNLOAD_PREFIX = "https://github.com/LewisHyett/Chess-Trainer/releases/download/"


def _num(tag: str | None) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", tag or ""))


def newer(tag: str, current: str | None = VERSION) -> bool:
    return bool(current) and _num(tag) > _num(current)


def download(exe: Path, current: str | None = VERSION) -> tuple[str, Path | None]:
    """(note for the menu bar, downloaded file or None). Never raises: no update is fine."""
    if not current:
        return "", None
    try:
        r = SESSION.get(LATEST, timeout=15)
        r.raise_for_status()
        rel = r.json()
        tag = rel["tag_name"]
        if not newer(tag, current):
            return "", None
        asset = next((a for a in rel.get("assets", []) if a["name"] == ASSET), None)
        if sys.platform != "win32" or asset is None:
            return f"{tag} is out: get it from the Releases page", None
        if not asset["browser_download_url"].startswith(DOWNLOAD_PREFIX):
            return "", None
        data = SESSION.get(asset["browser_download_url"], timeout=600).content
        sha = "sha256:" + hashlib.sha256(data).hexdigest()
        # A missing digest fails closed: never install a file that can't be checked.
        if len(data) != asset["size"] or asset.get("digest") != sha:
            return "", None  # incomplete, corrupt or unverifiable: try again next start
        new = exe.with_name(exe.stem + ".new")
        new.write_bytes(data)
        return f"{tag} downloaded: click Update now to install it", new
    except Exception:
        return "", None


def swap_on_exit(new: Path, exe: Path, restart: bool = False) -> None:
    """Move `new` over `exe` once this app has closed and let go of the file
    (retries for about 5 minutes), then open it again if `restart`."""
    then = f'(start "" "{exe}" & exit /b)' if restart else "exit /b"
    bat = Path(tempfile.gettempdir()) / "chesstrainer-update.bat"
    bat.write_text("@echo off\r\nfor /l %%i in (1,1,300) do (\r\n"
                   f'  move /y "{new}" "{exe}" >nul 2>&1 && {then}\r\n'
                   "  ping -n 2 127.0.0.1 >nul\r\n)\r\n")
    # The restarted exe must not inherit this app's PyInstaller state, or it reuses the
    # temp folder (_MEI...) that is deleted as we exit: "Failed to load Python DLL".
    env = {k: v for k, v in os.environ.items() if not k.startswith(("_PYI", "_MEIPASS2"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    subprocess.Popen(["cmd", "/c", str(bat)], close_fds=True, env=env,
                     creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
