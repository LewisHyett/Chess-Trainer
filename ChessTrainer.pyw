"""Desktop version: runs the trainer's local server and shows it in its own window.

Double-click this file (needs `pip install -r requirements.txt pywebview`),
or get the built .exe from the Releases page (built by .github/workflows/release.yml).
"""
import ctypes
import json
import socket
import sys
import threading
import time
from pathlib import Path

import uvicorn
import webview

from trainer import db, update
from trainer.server import create_app

TITLE = "Chess Trainer"
SIZE_FILE = db.DEFAULT_DB.parent / "window.json"


def already_running() -> bool:
    """True (and brings the open window forward) if the app is already open."""
    if sys.platform != "win32":
        return False
    k32, u32 = ctypes.windll.kernel32, ctypes.windll.user32
    k32.CreateMutexW(None, False, "ChessTrainerSingleInstance")  # held until this process exits
    if k32.GetLastError() != 183:  # ERROR_ALREADY_EXISTS
        return False
    if hwnd := u32.FindWindowW(None, TITLE):
        u32.ShowWindow(hwnd, 9)  # SW_RESTORE
        u32.SetForegroundWindow(hwnd)
    return True


def main():
    if already_running():
        return
    db.DEFAULT_DB.parent.mkdir(parents=True, exist_ok=True)
    with socket.socket() as s:  # let Windows pick a free port
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    app = create_app(str(db.DEFAULT_DB), autosync=True)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.1)
    else:
        sys.exit("Server did not start")

    # download a newer release in the background; it's swapped in when the window closes
    exe, pending = Path(sys.executable), {}
    def check_update():
        app.state.update_note, pending["new"] = update.download(exe)
        if pending["new"]:  # the menu bar's "Update now" closes the window and restarts
            app.state.update_now = lambda: (pending.update(restart=True), win.destroy())
    threading.Thread(target=check_update, daemon=True).start()

    try:
        size = json.loads(SIZE_FILE.read_text())
    except (OSError, ValueError):
        size = {"width": 1400, "height": 900}
    win = webview.create_window(TITLE, f"http://127.0.0.1:{port}/today",
                                width=size["width"], height=size["height"], min_size=(800, 600))

    def remember_size():
        try:
            SIZE_FILE.write_text(json.dumps({"width": win.width, "height": win.height}))
        except OSError:
            pass
    win.events.closing += remember_size
    webview.start()
    server.should_exit = True
    if pending.get("new") and pending.get("restart"):  # only installs after "Update now"
        update.swap_on_exit(pending["new"], exe, restart=True)


if __name__ == "__main__":
    main()
