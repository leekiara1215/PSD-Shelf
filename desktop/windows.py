"""Windows desktop window for the bundled loopback preview service."""

import ctypes
import logging
import os
import secrets
import threading
from pathlib import Path

from desktop.backend import run_zip_worker
from psd_shelf.server import Handler, Shelf, ShelfHTTPServer


class DesktopActions:
    def __init__(self, webview, origin):
        self._webview = webview
        self._origin = origin

    def choose_folder(self, current_folder):
        window = self._webview.windows[0]
        if not (window.get_current_url() or "").startswith(self._origin):
            return None
        directory = ""
        if isinstance(current_folder, str) and os.path.isdir(current_folder):
            directory = current_folder
        paths = window.create_file_dialog(
            self._webview.FileDialog.FOLDER, directory=directory,
        )
        return paths[0] if paths else None


def main(storage):
    import webview

    shelf = Shelf(storage / "Cache", 16, storage / "Library")
    try:
        shelf.restore()
        with ShelfHTTPServer(("127.0.0.1", 0), Handler) as server:
            server.shelf = shelf
            server.verbose = False
            server.desktop_token = secrets.token_urlsafe(32)
            origin = f"http://127.0.0.1:{server.server_port}/"
            url = f"{origin}?session={server.desktop_token}"
            webview.settings["ALLOW_DOWNLOADS"] = True
            webview.create_window("PSD Shelf", url, js_api=DesktopActions(webview, origin),
                                  width=1220, height=800, min_size=(640, 470))
            worker = threading.Thread(target=server.serve_forever, daemon=True)
            worker.start()
            try:
                webview.start(gui="edgechromium", private_mode=True)
            finally:
                shelf.closing.set()
                server.shutdown()
                worker.join()
    finally:
        shelf.close()


if __name__ == "__main__" and not run_zip_worker():
    storage = Path(os.environ["LOCALAPPDATA"]) / "PSD Shelf"
    try:
        storage.mkdir(parents=True, exist_ok=True)
        logging.basicConfig(filename=storage / "startup.log", filemode="w", encoding="utf-8")
        main(storage)
    except Exception as exc:
        logging.exception("PSD Shelf could not start")
        ctypes.windll.user32.MessageBoxW(None, str(exc), "PSD Shelf", 0x10)
        raise
