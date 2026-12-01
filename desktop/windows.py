"""Windows desktop window for the bundled loopback preview service."""

import ctypes
import json
import logging
import os
import secrets
import threading
from pathlib import Path

from desktop.backend import run_zip_worker
from desktop.photoshop_windows import detect_photoshop, launch_photoshop, photoshop_in_folder
from psd_shelf.server import Handler, Shelf, ShelfHTTPServer


class DesktopActions:
    def __init__(self, webview, origin, shelf):
        self._webview = webview
        self._origin = origin
        self._shelf = shelf

    def _local_window(self):
        window = self._webview.windows[0]
        if not (window.get_current_url() or "").startswith(self._origin):
            raise ValueError("PSD Shelf 窗口尚未就绪")
        return window

    def choose_folder(self, current_folder):
        window = self._local_window()
        directory = current_folder if isinstance(current_folder, str) and os.path.isdir(current_folder) else ""
        paths = window.create_file_dialog(self._webview.FileDialog.FOLDER, directory=directory)
        return paths[0] if paths else None

    def _photoshop(self):
        manual = self._shelf.store.setting("photoshop_folder")
        executable = photoshop_in_folder(manual) if manual else detect_photoshop()
        return manual, executable

    def _photoshop_settings(self):
        manual, executable = self._photoshop()
        return {
            "manual": bool(manual),
            "directory": manual or (str(executable.parent) if executable else ""),
            "available": executable is not None,
        }

    def photoshop_settings(self):
        self._local_window()
        return self._photoshop_settings()

    def choose_photoshop_folder(self):
        current = self.photoshop_settings()
        path = self.choose_folder(current["directory"])
        if not path:
            return None
        if not photoshop_in_folder(path):
            raise ValueError("请选取包含 Photoshop.exe 的安装文件夹")
        self._shelf.store.save_setting("photoshop_folder", path)
        return self._photoshop_settings()

    def set_automatic_photoshop(self):
        self._local_window()
        self._shelf.store.save_setting("photoshop_folder", "")
        return self._photoshop_settings()

    def open_in_photoshop(self, document_id):
        self._local_window()
        entry = self._shelf.entry(document_id) if isinstance(document_id, str) else None
        if not entry or not entry.doc or entry.source_unverified:
            raise ValueError("源文件已更新，请刷新图库后再打开")
        source = entry.doc.path
        if source.suffix.lower() not in (".psd", ".psb") or not source.is_file():
            raise ValueError("源文件已移走或不可读，请先刷新图库")
        _, executable = self._photoshop()
        if not executable:
            return False
        try:
            launch_photoshop(executable, source)
        except OSError as error:
            raise ValueError(f"无法启动 Photoshop（{error.strerror}）") from error
        return True

    def _folder_dropped(self, event):
        files = (event.get("dataTransfer") or {}).get("files") or []
        if not files:
            return
        path = files[0].get("pywebviewFullPath") if len(files) == 1 else None
        try:
            window = self._local_window()
            folder = path if path and Path(path).is_absolute() and os.path.isdir(path) else ""
            window.evaluate_js(f"openDroppedFolder({json.dumps(folder)})")
        except Exception:
            logging.exception("Could not handle a folder drop")

    def _bind_folder_drop(self):
        self._local_window().dom.document.events.drop += self._folder_dropped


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
            actions = DesktopActions(webview, origin, shelf)
            window = webview.create_window("PSD Shelf", url, js_api=actions,
                                           width=1220, height=800, min_size=(640, 470))
            window.events.loaded += actions._bind_folder_drop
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
