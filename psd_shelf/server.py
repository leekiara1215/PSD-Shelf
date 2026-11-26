"""Loopback-only server, folder indexing and one cancellable ZIP decoder."""

import argparse
import hashlib
import json
import mimetypes
import os
import queue
import secrets
import signal
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .format import FormatError, parse_document
from .render import make_tile, peak_rss

STATIC = Path(__file__).resolve().with_name("static")
TILE_CACHE_LIMIT = 16 * 1024 * 1024
MIB = 1024 ** 2


@dataclass
class Entry:
    identifier: str
    name: str
    doc: object = None
    error: str = ""
    phase: str = "ready"
    cache_root: Path = None
    result: dict = None

    @property
    def spool(self):
        return self.cache_root / (self.identifier + ".bin")

    @property
    def status_path(self):
        return self.cache_root / (self.identifier + ".json")

    def status(self):
        if self.result is not None:
            return self.result
        if self.phase == "preparing":
            try:
                return json.loads(self.status_path.read_text())
            except (OSError, ValueError):
                pass
        return {"phase": self.phase, "message": self.error}

    def public(self):
        doc = self.doc
        result = {
            "id": self.identifier, "name": self.name, "status": self.status(),
            "boards": [],
        }
        if not doc:
            return result
        result.update(
            width=doc.width, height=doc.height, size=doc.size, depth=doc.depth,
            compression=doc.compression, version=doc.version, warning=doc.warning,
            thumbnail=bool(doc.thumbnail),
            boards=[{
                "name": board.name, "x": board.left, "y": board.top,
                "width": board.width, "height": board.height,
                "cropped": (
                    board.left < 0 or board.top < 0 or board.right > doc.width or board.bottom > doc.height
                ),
            } for board in doc.artboards],
        )
        return result


@dataclass
class Catalog:
    folder: str = ""
    entries: dict = field(default_factory=dict)
    cache_root: Path = None
    scan_seconds: float = 0


class Shelf:
    def __init__(self, cache_dir, cache_gib):
        self.cache_dir = cache_dir
        self.max_disk = int(cache_gib * 1024 ** 3)
        self.catalog = Catalog()
        self.lock = threading.Lock()
        self.scan_lock = threading.Lock()
        self.tasks = queue.Queue()
        self.worker = None
        self.cache = OrderedDict()
        self.cache_bytes = 0
        self.tile_slots = threading.BoundedSemaphore(2)
        self.thread = threading.Thread(target=self.run_queue, daemon=True)
        self.thread.start()

    def select(self, folder):
        path = Path(folder).expanduser().resolve(strict=True)
        if not path.is_dir():
            raise FormatError("请选择文件夹")
        started = time.monotonic()
        with self.scan_lock:
            root = Path(tempfile.mkdtemp(dir=self.cache_dir))
            catalog = Catalog(str(path), cache_root=root)
            scan_errors = []

            def on_error(error):
                scan_errors.append(str(error))

            try:
                for current, dirs, files in os.walk(path, onerror=on_error):
                    dirs[:] = sorted(d for d in dirs if not d.startswith("."))
                    for name in sorted(files, key=str.casefold):
                        source = Path(current) / name
                        if source.suffix.lower() not in (".psd", ".psb") or source.is_symlink():
                            continue
                        relative = source.relative_to(path).as_posix()
                        digest = hashlib.blake2b(os.fsencode(relative), digest_size=12).hexdigest()
                        entry = Entry(root.name + "-" + digest, relative, cache_root=root)
                        try:
                            entry.doc = parse_document(source)
                            if entry.doc.problem:
                                entry.phase = "unavailable"
                                entry.error = entry.doc.problem
                            elif entry.doc.compression in (2, 3):
                                entry.phase = "waiting"
                        except (OSError, FormatError) as exc:
                            entry.error = str(exc)
                            entry.phase = "error"
                        catalog.entries[entry.identifier] = entry
                if not catalog.entries and scan_errors:
                    raise OSError(scan_errors[0])
            except BaseException:
                shutil.rmtree(root, ignore_errors=True)
                raise
            catalog.scan_seconds = time.monotonic() - started
            with self.lock:
                previous = self.catalog.cache_root
                self.catalog = catalog
                self.cache.clear()
                self.cache_bytes = 0
                if self.worker:
                    self.worker.terminate()
                    self.worker.wait()
            if previous:
                shutil.rmtree(previous, ignore_errors=True)
        return self.snapshot()

    def snapshot(self):
        with self.lock:
            catalog = self.catalog
            return {
                "folder": catalog.folder, "scanSeconds": catalog.scan_seconds,
                "documents": [entry.public() for entry in catalog.entries.values()],
            }

    def statuses(self):
        with self.lock:
            return {key: entry.status() for key, entry in self.catalog.entries.items()}

    def prepare(self, identifier):
        with self.lock:
            entry = self.catalog.entries.get(identifier)
            if entry and entry.phase == "waiting":
                entry.phase = "queued"
                self.tasks.put(entry)
            return entry.status() if entry else None

    def run_queue(self):
        while True:
            entry = self.tasks.get()
            if entry is None:
                return
            self.run_preparation(entry)

    def run_preparation(self, entry):
        with self.lock:
            if entry.identifier not in self.catalog.entries:
                return
            doc = entry.doc
            wanted = doc.row_bytes * doc.height * doc.preview_channels
            used = sum(file.stat().st_size for file in entry.cache_root.glob("*.bin"))
            free = shutil.disk_usage(entry.cache_root).free
            if used + wanted > self.max_disk or wanted + 256 * MIB > free:
                entry.error = f"磁盘缓存空间不足 · 该文件需要 {wanted / 1024**3:.2f} GiB"
                entry.phase = "error"
                return
            try:
                command = [sys.executable]
                command += ["--prepare-zip"] if getattr(sys, "frozen", False) else ["-m", "psd_shelf.render"]
                worker = subprocess.Popen(command + [
                    str(doc.path), str(entry.spool), str(entry.status_path), str(doc.size), str(doc.mtime_ns),
                ])
            except OSError as exc:
                entry.phase = "error"
                entry.error = str(exc)
                return
            entry.phase = "preparing"
            self.worker = worker
        code = worker.wait()
        with self.lock:
            self.worker = None
            if entry.identifier not in self.catalog.entries:
                return
            status = entry.status()
            if code or status["phase"] not in ("ready", "error"):
                status = {"phase": "error", "message": "后台解码进程提前结束"}
            entry.result = status
            entry.phase = status["phase"]

    def entry(self, identifier):
        with self.lock:
            return self.catalog.entries.get(identifier)

    def tile(self, entry, board, level, x, y):
        key = (entry.identifier, board, level, x, y)
        with self.lock:
            cached = self.cache.get(key)
            if cached is not None:
                self.cache.move_to_end(key)
                return cached
        with self.tile_slots:
            if not self.entry(entry.identifier):
                raise FormatError("文件夹已切换")
            spool = entry.spool if entry.doc.compression in (2, 3) else None
            result = make_tile(entry.doc, entry.doc.artboards[board], level, x, y, spool)
        with self.lock:
            if entry.identifier in self.catalog.entries and key not in self.cache:
                self.cache[key] = result
                self.cache_bytes += len(result)
                while self.cache_bytes > TILE_CACHE_LIMIT:
                    _, evicted = self.cache.popitem(last=False)
                    self.cache_bytes -= len(evicted)
        return result

    def close(self):
        with self.lock:
            self.catalog = Catalog()
            if self.worker:
                self.worker.terminate()
        self.tasks.put(None)
        self.thread.join(timeout=3)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        if self.server.verbose:
            super().log_message(fmt, *args)

    def send_bytes(self, data, mime, status=200, cache="no-store"):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def json(self, data, status=200):
        self.send_bytes(json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8", status)

    def allowed_host(self):
        port = self.server.server_port
        return self.headers.get("Host") in (f"127.0.0.1:{port}", f"localhost:{port}")

    def desktop_session_allowed(self):
        token = self.server.desktop_token
        if token is None:
            return True
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie", ""))
            value = cookie["shelf_session"].value.encode("utf-8")
        except (CookieError, KeyError):
            return False
        return secrets.compare_digest(value, token.encode("ascii"))

    def begin_desktop_session(self, target):
        token = self.server.desktop_token
        if token is None or target.path != "/":
            return False
        value = parse_qs(target.query).get("session", [""])[0]
        if not secrets.compare_digest(value.encode("utf-8"), token.encode("ascii")):
            return False
        self.send_response(303)
        self.send_header("Location", "/")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Set-Cookie", f"shelf_session={token}; HttpOnly; SameSite=Strict; Path=/")
        self.send_header("Content-Length", "0")
        self.end_headers()
        return True

    def do_GET(self):
        if not self.allowed_host():
            self.json({"error": "仅支持本机访问"}, 403)
            return
        target = urlsplit(self.path)
        if self.begin_desktop_session(target):
            return
        if not self.desktop_session_allowed():
            self.json({"error": "桌面预览会话无效"}, 403)
            return
        path = target.path
        if path == "/api/catalog":
            self.json(self.server.shelf.snapshot())
        elif path == "/api/status":
            self.json(self.server.shelf.statuses())
        elif path == "/api/metrics":
            self.json({"serverPeakRss": peak_rss(), "pid": os.getpid()})
        elif path.startswith("/tile/") or path.startswith("/thumbnail/"):
            self.media(path.split("/")[1:])
        else:
            assets = {
                "/": "index.html", "/app.js": "app.js", "/style.css": "style.css",
                "/vendor/openseadragon.min.js": "vendor/openseadragon.min.js",
            }
            static = STATIC / assets[path] if path in assets else None
            if static and static.is_file():
                self.send_bytes(static.read_bytes(), mimetypes.guess_type(static)[0] or "application/octet-stream")
            else:
                self.json({"error": "找不到资源"}, 404)

    def media(self, parts):
        shelf = self.server.shelf
        try:
            kind, identifier, *coordinates = parts
            entry = shelf.entry(identifier)
            if not entry or not entry.doc:
                self.json({"error": "文件不存在"}, 404)
                return
            doc = entry.doc
            if kind == "thumbnail" and not coordinates and doc.thumbnail:
                with doc.path.open("rb") as source:
                    doc.check_source(source)
                    start, size = doc.thumbnail
                    source.seek(start)
                    data = source.read(size)
                self.send_bytes(data, "image/jpeg", cache="private, max-age=86400")
            elif kind == "tile" and len(coordinates) == 4:
                if entry.status()["phase"] != "ready":
                    self.json({"error": "预览尚未准备好"}, 409)
                    return
                board, level, x, y = map(int, coordinates)
                if not 0 <= board < len(doc.artboards):
                    raise FormatError("画板不存在")
                data = shelf.tile(entry, board, level, x, y)
                self.send_bytes(data, "image/png", cache="private, max-age=86400")
            else:
                self.json({"error": "找不到预览"}, 404)
        except (OSError, ValueError) as exc:
            self.json({"error": str(exc)}, 422)

    def do_POST(self):
        origin = self.headers.get("Origin")
        if not self.allowed_host() or (origin and origin != "http://" + self.headers["Host"]):
            self.json({"error": "仅支持本机同源请求"}, 403)
            return
        if not self.desktop_session_allowed():
            self.json({"error": "桌面预览会话无效"}, 403)
            return
        if self.headers.get_content_type() != "application/json":
            self.json({"error": "请求格式无效"}, 415)
            return
        shelf = self.server.shelf
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 16_384:
                raise FormatError("请求大小无效")
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise FormatError("请求格式无效")
            if self.path == "/api/folder":
                if not isinstance(data.get("folder"), str) or not data["folder"].strip():
                    raise FormatError("请输入文件夹路径")
                self.json(shelf.select(data["folder"]))
            elif self.path == "/api/folders":
                folder = data.get("folder")
                if folder is not None and not isinstance(folder, str):
                    raise FormatError("无效的文件夹路径")
                directory = Path(folder).expanduser().resolve(strict=True) if folder else Path.home()
                if not directory.is_dir():
                    raise FormatError("请选择文件夹")
                with os.scandir(directory) as items:
                    children = sorted(
                        (item.name for item in items if not item.name.startswith(".") and item.is_dir(follow_symlinks=False)),
                        key=str.casefold,
                    )
                self.json({
                    "folder": str(directory),
                    "parent": str(directory.parent) if directory != directory.parent else None,
                    "children": children,
                })
            elif self.path == "/api/prepare":
                identifier = data.get("id")
                if not isinstance(identifier, str):
                    raise FormatError("文件 ID 无效")
                status = shelf.prepare(identifier)
                self.json(status if status else {"error": "文件不存在"}, 200 if status else 404)
            else:
                self.json({"error": "找不到接口"}, 404)
        except (OSError, ValueError) as exc:
            self.json({"error": str(exc)}, 422)


def main():
    parser = argparse.ArgumentParser(description="PSD Shelf local preview server")
    parser.add_argument("folder", nargs="?", help="optional starting folder")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--cache-gib", type=float, default=16)
    parser.add_argument("--cache-dir", type=Path)
    parser.add_argument("--open", action="store_true", help="open in the default browser")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--desktop", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not 0 < args.cache_gib <= 4096:
        parser.error("--cache-gib must be between 0 and 4096")
    def terminate(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, terminate)
    with tempfile.TemporaryDirectory(prefix="psd-shelf-", dir=args.cache_dir) as temporary:
        shelf = Shelf(temporary, args.cache_gib)
        try:
            with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
                server.shelf = shelf
                server.verbose = args.verbose
                server.desktop_token = secrets.token_urlsafe(32) if args.desktop else None
                if args.folder:
                    shelf.select(args.folder)
                url = f"http://127.0.0.1:{server.server_port}/"
                start = f"{url}?session={server.desktop_token}" if server.desktop_token else url
                print(start, flush=True)
                if args.open:
                    import webbrowser

                    webbrowser.open(url)
                server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            shelf.close()


if __name__ == "__main__":
    main()
