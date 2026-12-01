"""Loopback-only server, folder indexing and one cancellable ZIP decoder."""

import argparse
import hashlib
import json
import os
import queue
import re
import secrets
import sqlite3
import stat
import signal
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit
from contextlib import contextmanager, nullcontext

from .cache import CacheStore, decode_document, encode_document
from .export import EXPORT_KINDS, MAX_BOARDS, ReferenceExports
from .format import FormatError, parse_document
from .library import CollectionStore
from .render import make_tile, peak_rss

STATIC = Path(__file__).resolve().with_name("static")
STATIC_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".png": "image/png",
}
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
    mtime_ns: int = None
    source_unverified: bool = False

    @property
    def spool_bytes(self):
        return self.doc.row_bytes * self.doc.height * self.doc.preview_channels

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
                return json.loads(self.status_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                pass
        return {"phase": self.phase, "message": self.error}

    def public(self):
        doc = self.doc
        result = {
            "id": self.identifier, "name": self.name, "status": self.status(),
            "boards": [],
            "modifiedAt": self.mtime_ns // 1_000_000 if self.mtime_ns is not None else None,
            "sourceUnverified": self.source_unverified,
        }
        if not doc:
            return result
        result.update(
            width=doc.width, height=doc.height, size=doc.size, depth=doc.depth,
            compression=doc.compression, version=doc.version, warning=doc.warning,
            thumbnail=bool(doc.thumbnail) and not self.source_unverified,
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
    scan_seconds: float = 0
    restored: bool = False
    changes: dict = field(default_factory=dict)
    change_files: dict = field(default_factory=dict)


def source_revision(source, info):
    stat_key = f"{info.st_dev}:{info.st_ino}:{info.st_size}:{info.st_mtime_ns}:{info.st_ctime_ns}"
    return hashlib.blake2b(os.fsencode(source) + b"\0" + stat_key.encode(), digest_size=16).hexdigest()


class Shelf:
    def __init__(self, cache_dir, cache_gib, library_data=None):
        self.store = CacheStore(cache_dir)
        self.collections = CollectionStore(library_data or cache_dir)
        self.exports = ReferenceExports(cache_dir)
        self.wheel_zoom = self.store.setting("wheel_zoom") == "on"
        self.max_disk = int(cache_gib * 1024 ** 3)
        self.catalog = Catalog()
        self.lock = threading.Lock()
        self.scan_lock = threading.Lock()
        self.job_lock = threading.Lock()
        self.scan_job = None
        self.scan_thread = None
        self.closing = threading.Event()
        self.tasks = queue.Queue()
        self.worker = None
        self.worker_entry = None
        self.wanted = frozenset()
        self.cache = OrderedDict()
        self.cache_bytes = 0
        self.in_use = Counter()
        self.tile_slots = threading.BoundedSemaphore(2)
        self.thread = threading.Thread(target=self.run_queue, daemon=True)
        self.thread.start()

    def entry_from_record(self, source, name, record):
        revision, payload, error = record
        entry = Entry(revision, name, decode_document(source, payload), error, cache_root=self.store.composites)
        doc = entry.doc
        if doc:
            entry.mtime_ns = doc.mtime_ns
        if not doc:
            entry.phase = "error"
        elif doc.problem:
            entry.phase, entry.error = "unavailable", doc.problem
        elif doc.compression in (2, 3):
            if entry.spool_bytes > self.max_disk:
                entry.phase = "limited"
                entry.error = "合成图超过磁盘预览配额"
            else:
                entry.phase = "waiting"
                try:
                    if entry.spool.stat().st_size == entry.spool_bytes:
                        entry.phase = "ready"
                except OSError:
                    pass
        return entry

    def restore(self):
        folder = self.store.setting("folder")
        if not os.path.isdir(folder):
            return
        entries = {}
        for name, record in self.store.records(folder).items():
            entry = self.entry_from_record(Path(folder) / name, name, record)
            entries[entry.identifier] = entry
        with self.lock:
            self.catalog = Catalog(folder, entries, restored=True)

    def start_scan(self, folder):
        with self.job_lock:
            if self.closing.is_set():
                raise FormatError("预览服务正在关闭")
            if self.scan_job and self.scan_job["phase"] not in ("done", "error"):
                raise FormatError("已有文件夹正在索引")
            key = secrets.token_hex(12)
            self.scan_job = {"id": key, "phase": "discovering", "total": 0, "done": 0}
            self.scan_thread = threading.Thread(target=self.run_scan, args=(key, folder), daemon=True)
            self.scan_thread.start()
            return self.scan_job.copy()

    def scan_progress(self, key):
        with self.job_lock:
            if self.scan_job and self.scan_job["id"] == key:
                return self.scan_job.copy()
        return None

    def run_scan(self, key, folder):
        def report(phase, total=None, done=None, message=None):
            with self.job_lock:
                if self.scan_job["id"] != key:
                    return
                self.scan_job["phase"] = phase
                if total is not None:
                    self.scan_job["total"] = total
                if done is not None:
                    self.scan_job["done"] = done
                if message is not None:
                    self.scan_job["message"] = message

        try:
            self.select(folder, report=report)
        except (OSError, ValueError, sqlite3.Error) as exc:
            report("error", message=str(exc))
        except Exception as exc:
            print(f"Folder indexing failed: {exc}", file=sys.stderr)
            report("error", message="无法完成画板索引")
        else:
            report("done")

    def find_sources(self, folder, scan_errors, report):
        sources = []
        for current, dirs, files in os.walk(folder, onerror=scan_errors.append):
            if self.closing.is_set():
                raise OSError("索引已停止")
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for name in sorted(files, key=str.casefold):
                source = Path(current) / name
                if source.suffix.lower() not in (".psd", ".psb"):
                    continue
                try:
                    info = source.lstat()
                except OSError as exc:
                    scan_errors.append(exc)
                    continue
                if stat.S_ISREG(info.st_mode):
                    sources.append((source, info))
                    if report and len(sources) % 32 == 0:
                        report("discovering", len(sources), 0)
        return sources

    def unread_entry(self, source, name, revision, saved, error, phase, mtime_ns=None):
        doc = decode_document(source, saved[1]) if saved else None
        return Entry(revision, name, doc, error, phase, cache_root=self.store.composites,
                     mtime_ns=mtime_ns, source_unverified=True)

    def index_source(self, source, name, revision, saved, mtime_ns):
        error = ""
        try:
            doc = parse_document(source)
        except (OSError, FormatError) as exc:
            error = str(exc)
        try:
            writing = revision != source_revision(source, source.lstat())
        except FileNotFoundError:
            writing = True
        except OSError as exc:
            writing, error = False, str(exc)
        if writing:
            entry = self.unread_entry(source, name, revision, saved, "源文件正在保存，等待重新检查", "writing", mtime_ns)
            return entry, None
        if error:
            entry = self.unread_entry(source, name, revision, saved, error, "error", mtime_ns)
            return entry, None
        record = (revision, encode_document(doc), "")
        return self.entry_from_record(source, name, record), record

    def select(self, folder, report=None):
        path = Path(folder).expanduser().resolve(strict=True)
        if not path.is_dir():
            raise FormatError("请选择文件夹")
        folder = str(path)
        started = time.monotonic()
        with self.scan_lock:
            previous = self.store.records(folder)
            with self.lock:
                active = self.catalog.entries if self.catalog.folder == folder else {}
            entries, changed, seen, scan_errors = {}, {}, set(), []
            change_files = {"added": [], "modified": [], "removed": [], "failed": []}
            sources = self.find_sources(path, scan_errors, report)
            total = len(sources)
            if report:
                report("indexing", total, 0)
            next_report = started
            for done, (source, info) in enumerate(sources, 1):
                if self.closing.is_set():
                    raise OSError("索引已停止")
                name = source.relative_to(path).as_posix()
                seen.add(name)
                revision = source_revision(source, info)
                saved = previous.get(name)
                if saved and saved[0] == revision:
                    entry = active.get(revision)
                    if entry is None or entry.source_unverified:
                        entry = self.entry_from_record(source, name, saved)
                else:
                    entry, record = self.index_source(source, name, revision, saved, info.st_mtime_ns)
                    if record:
                        changed[name] = record
                        change_files["modified" if saved else "added"].append(name)
                if entry.source_unverified:
                    change_files["failed"].append({"name": name, "message": entry.error, "phase": entry.phase})
                entries[entry.identifier] = entry
                now = time.monotonic()
                if report and now >= next_report:
                    report("indexing", total, done)
                    next_report = now + 0.15
            if not entries and scan_errors and not previous:
                raise OSError(str(scan_errors[0]))
            if self.closing.is_set():
                raise OSError("索引已停止")
            if report:
                report("saving", total, total)
            indexed_names = previous.keys() | {entry.name for entry in active.values()}
            removed = indexed_names - seen if not scan_errors else set()
            if scan_errors:
                for name in sorted(previous.keys() - seen):
                    saved = previous[name]
                    old = active.get(saved[0])
                    message = "扫描未能确认源文件，等待重新检查"
                    entry = self.unread_entry(path / name, name, saved[0], saved, message, "error",
                                              old.mtime_ns if old else None)
                    entries[entry.identifier] = entry
                    change_files["failed"].append({"name": name, "message": message, "phase": "error"})
            change_files["removed"] = sorted(removed, key=str.casefold)
            self.store.save_scan(folder, changed, removed)
            with self.lock:
                for entry in entries.values():
                    if (entry.phase == "limited" and entry.doc and entry.doc.compression in (2, 3)
                            and entry.spool_bytes <= self.max_disk):
                        entry.phase, entry.error = "waiting", ""
                self.catalog = Catalog(folder, entries, time.monotonic() - started, changes={
                    **{kind: len(files) for kind, files in change_files.items()}, "warnings": len(scan_errors),
                }, change_files=change_files)
                if self.worker_entry and entries.get(self.worker_entry.identifier) is not self.worker_entry:
                    self.worker.terminate()
                self.wanted &= entries.keys()
        if report is None:
            return self.snapshot()
        return None

    def snapshot(self):
        with self.lock:
            catalog = self.catalog
            return {
                "folder": catalog.folder, "scanSeconds": catalog.scan_seconds,
                "restored": catalog.restored, "changes": catalog.changes, "wheelZoom": self.wheel_zoom,
                "changeFiles": catalog.change_files,
                "documents": [entry.public() for entry in catalog.entries.values()],
            }

    def save_wheel_zoom(self, enabled):
        self.store.save_setting("wheel_zoom", "on" if enabled else "off")
        self.wheel_zoom = enabled

    def folder_history(self):
        return [folder for folder in self.store.folder_history() if os.path.isdir(folder)]

    def set_folder_pin(self, folder, pinned):
        if pinned:
            folder = str(Path(folder).resolve(strict=True))
            if not os.path.isdir(folder):
                raise FormatError("请选择文件夹")
        return self.store.set_folder_pin(folder, pinned)

    def project_catalog(self, project):
        with self.lock:
            catalog = self.catalog
            if not project or project != catalog.folder:
                raise FormatError("项目已切换，请重新操作")
        return catalog

    @staticmethod
    def board_target(catalog, key):
        if (not isinstance(key, list) or len(key) != 2 or not isinstance(key[0], str)
                or type(key[1]) is not int):
            raise FormatError("无效的画板")
        entry = catalog.entries.get(key[0])
        if not entry or not entry.doc or entry.source_unverified or not 0 <= key[1] < len(entry.doc.artboards):
            raise FormatError("画板已变化或暂不可读取，请重新选择")
        return entry, key[1]

    def collection_listing(self, project, catalog=None):
        catalog = catalog or self.project_catalog(project)
        return self.collections.list(project, {entry.name: entry for entry in catalog.entries.values()})

    def change_collection(self, data):
        action = data.get("action")
        if action not in ("create", "rename", "delete", "add", "remove", "relink"):
            raise FormatError("无效的集合操作")
        catalog = self.project_catalog(data.get("project"))
        project = catalog.folder
        collection, item_id = data.get("collection", 0), data.get("item")
        if type(collection) is not int or (action in ("remove", "relink") and type(item_id) is not int):
            raise FormatError("无效的集合或画板记录")
        target = self.board_target(catalog, data.get("board")) if action in ("add", "relink") else None
        documents = {entry.name: entry for entry in catalog.entries.values()}
        selected = self.collections.change(project, action, collection, data.get("name"), item_id, target, documents)
        return {"selected": 0 if collection == 0 and action != "create" else selected,
                "groups": self.collection_listing(project, catalog)}

    def create_export(self, data):
        kind, keys = data.get("kind"), data.get("boards")
        if (not isinstance(kind, str) or kind not in EXPORT_KINDS or not isinstance(keys, list)
                or not 1 <= len(keys) <= (1 if kind == "png" else MAX_BOARDS)):
            raise FormatError(f"单张 PNG 请选择一张画板，每批最多支持 {MAX_BOARDS} 张")
        project = data.get("project")
        catalog = self.project_catalog(project)
        boards, seen = [], set()
        for key in keys:
            entry, index = self.board_target(catalog, key)
            identifier = entry.identifier, index
            if identifier in seen:
                continue
            seen.add(identifier)
            boards.append((entry, index))

        def verify(entry):
            current = self.project_catalog(project)
            if current.entries.get(entry.identifier) is not entry:
                raise FormatError("画板版本已更新，请重新选择后导出")
            info = entry.doc.path.lstat()
            if not stat.S_ISREG(info.st_mode) or source_revision(entry.doc.path, info) != entry.identifier:
                raise FormatError(f"{entry.name} 已变化，请先刷新项目")

        for entry, _ in boards:
            verify(entry)
        return self.exports.create(self, kind, boards, verify)

    @contextmanager
    def pin_reference(self, entry):
        with self.lock:
            self.in_use[entry.identifier] += 1
        try:
            yield
        finally:
            with self.lock:
                self.in_use[entry.identifier] -= 1

    def statuses(self, wanted=None):
        with self.lock:
            entries = self.catalog.entries
            keys = entries if wanted is None else (key for key in wanted if key in entries)
            return {key: entries[key].status() for key in keys}

    def enqueue(self, entry):
        if entry.phase == "waiting":
            entry.phase = "queued"
            self.tasks.put(entry)

    def prepare(self, identifier):
        with self.lock:
            entry = self.catalog.entries.get(identifier)
            if entry:
                self.enqueue(entry)
                return entry.status()
        return None

    def interest(self, identifiers, target, keep=()):
        with self.lock:
            previous = self.wanted
            self.wanted = frozenset(keep) | ({target} if target else set())
            for key in previous - self.wanted:
                entry = self.catalog.entries.get(key)
                if entry and entry.phase == "queued" and not self.in_use[key]:
                    entry.phase = "waiting"
            statuses = {}
            for key in identifiers:
                entry = self.catalog.entries.get(key)
                if entry:
                    if key == target:
                        if key not in previous and entry.phase == "limited" and entry.spool_bytes <= self.max_disk:
                            entry.phase, entry.error = "waiting", ""
                        self.enqueue(entry)
                    statuses[key] = entry.status()
            return statuses

    def run_queue(self):
        while True:
            entry = self.tasks.get()
            if entry is None:
                return
            self.run_preparation(entry)

    def reserve_composite(self, entry):
        files = []
        used = 0
        for path in self.store.composites.glob("*.bin"):
            try:
                info = path.stat()
            except FileNotFoundError:
                continue
            files.append((info.st_mtime, path, info.st_size))
            used += info.st_size
        wanted = entry.spool_bytes
        free = shutil.disk_usage(self.store.composites).free
        for _, path, size in sorted(files):
            if used + wanted <= self.max_disk and wanted + 256 * MIB <= free:
                break
            key = path.stem
            if self.in_use[key] or key in self.wanted:
                continue
            path.unlink(missing_ok=True)
            used -= size
            free += size
            cached = self.catalog.entries.get(key)
            self.store.composites.joinpath(key + ".json").unlink(missing_ok=True)
            if cached and cached.phase == "ready":
                cached.phase, cached.result = "waiting", None
        return used + wanted <= self.max_disk and wanted + 256 * MIB <= free

    def run_preparation(self, entry):
        with self.lock:
            if self.catalog.entries.get(entry.identifier) is not entry or entry.phase != "queued":
                return
            doc = entry.doc
            try:
                try:
                    existing_size = entry.spool.stat().st_size
                except FileNotFoundError:
                    existing_size = -1
                if existing_size == entry.spool_bytes:
                    entry.phase = "ready"
                    return
                if not self.reserve_composite(entry):
                    entry.error = f"磁盘缓存空间不足 · 该文件需要 {entry.spool_bytes / 1024**3:.2f} GiB"
                    entry.phase = "limited"
                    return
                entry.status_path.unlink(missing_ok=True)
                command = [sys.executable]
                command += ["--prepare-zip"] if getattr(sys, "frozen", False) else ["-m", "psd_shelf.render"]
                worker = subprocess.Popen(command + [
                    str(doc.path), str(entry.spool), str(entry.status_path), str(doc.size), str(doc.mtime_ns),
                ])
            except OSError as exc:
                entry.phase, entry.error = "error", str(exc)
                return
            entry.phase = "preparing"
            self.worker, self.worker_entry = worker, entry
        code = worker.wait()
        with self.lock:
            self.worker, self.worker_entry = None, None
            for path in (entry.spool, entry.status_path):
                path.with_name(path.name + ".writing").unlink(missing_ok=True)
            if self.catalog.entries.get(entry.identifier) is not entry:
                return
            status = entry.status()
            if code or status["phase"] not in ("ready", "error"):
                status = {"phase": "error", "message": "后台解码进程提前结束"}
            entry.result, entry.phase = status, status["phase"]

    def entry(self, identifier):
        with self.lock:
            return self.catalog.entries.get(identifier)

    def preview(self, entry, board):
        item = entry.doc.artboards[board]
        level = min(8, (max(item.width, item.height) - 1).bit_length())
        return self.tile(entry, board, level, 0, 0, cached_only=entry.phase != "ready")

    def tile(self, entry, board, level, x, y, cached_only=False):
        key = (entry.identifier, board, level, x, y)
        encoded_key = "/".join(map(str, key))
        with self.lock:
            cached = self.cache.get(key)
            if cached is not None:
                self.cache.move_to_end(key)
                return cached
        with self.tile_slots:
            if not self.entry(entry.identifier):
                raise FormatError("文件夹已切换")
            try:
                result = self.store.tile(encoded_key)
            except sqlite3.Error:
                result = None
            if result is None and cached_only:
                return None
            if result is None:
                spool = entry.spool if entry.doc.compression in (2, 3) else None
                if spool:
                    with self.lock:
                        if entry.phase != "ready":
                            return None
                        self.in_use[entry.identifier] += 1
                        try:
                            if time.time() - spool.stat().st_mtime > 60:
                                spool.touch(exist_ok=True)
                        except OSError:
                            self.in_use[entry.identifier] -= 1
                            raise
                    try:
                        result = make_tile(entry.doc, entry.doc.artboards[board], level, x, y, spool)
                    finally:
                        with self.lock:
                            self.in_use[entry.identifier] -= 1
                else:
                    result = make_tile(entry.doc, entry.doc.artboards[board], level, x, y)
                try:
                    self.store.save_tile(encoded_key, result)
                except sqlite3.Error:
                    pass
        with self.lock:
            if entry.identifier in self.catalog.entries and key not in self.cache:
                self.cache[key] = result
                self.cache_bytes += len(result)
                while self.cache_bytes > TILE_CACHE_LIMIT:
                    _, evicted = self.cache.popitem(last=False)
                    self.cache_bytes -= len(evicted)
        return result

    def close(self):
        self.closing.set()
        with self.lock:
            self.catalog = Catalog()
            if self.worker:
                self.worker.terminate()
        self.tasks.put(None)
        self.thread.join(timeout=3)
        with self.job_lock:
            scan_thread = self.scan_thread
        if scan_thread:
            scan_thread.join()


class ShelfHTTPServer(ThreadingHTTPServer):
    # Drain in-flight cache requests before the temporary directory is removed.
    daemon_threads = False

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(8)
        return connection, address


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        if self.server.verbose:
            super().log_message(fmt, *args)

    def send_bytes(self, data, mime, status=200, cache="no-store", headers=None):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if self.command == "HEAD":
            return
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
        elif path == "/api/folder-history":
            self.json(self.server.shelf.folder_history())
        elif path == "/api/projects":
            shelf = self.server.shelf
            self.json({"pinned": shelf.store.pinned_folders(), "recent": shelf.folder_history()})
        elif path == "/api/collections":
            try:
                project = parse_qs(target.query).get("project", [""])[0]
                self.json(self.server.shelf.collection_listing(project))
            except (OSError, ValueError, sqlite3.Error) as exc:
                self.json({"error": str(exc)}, 422)
        elif path == "/api/scan":
            key = parse_qs(target.query).get("id", [""])[0]
            job = self.server.shelf.scan_progress(key)
            self.json(job if job else {"error": "索引任务已结束"}, 200 if job else 404)
        elif path == "/api/status":
            ids = parse_qs(target.query).get("id")
            self.json(self.server.shelf.statuses(ids))
        elif path == "/api/metrics":
            self.json({"serverPeakRss": peak_rss(), "pid": os.getpid()})
        elif path == "/assets/maomao-wait.mp4":
            self.send_scan_video()
        elif path.startswith(("/tile/", "/thumbnail/", "/preview/")):
            self.media(path.split("/")[1:])
        elif path.startswith("/download/"):
            self.download(path.removeprefix("/download/"))
        else:
            assets = {
                "/": "index.html", "/app.js": "app.js", "/style.css": "style.css",
                "/compare.js": "compare.js", "/library.js": "library.js",
                "/startup.html": "startup.html",
                "/vendor/openseadragon.min.js": "vendor/openseadragon.min.js",
                "/assets/maomao-wait.png": "assets/maomao-wait.png",
            }
            static = STATIC / assets[path] if path in assets else None
            if static and static.is_file():
                self.send_bytes(static.read_bytes(), STATIC_TYPES[static.suffix])
            else:
                self.json({"error": "找不到资源"}, 404)

    def download(self, key):
        result = self.server.shelf.exports.open(key)
        if not result:
            self.json({"error": "导出已过期，请重新生成"}, 404)
            return
        stream, name, mime = result
        with stream:
            self.send_response(200)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(os.fstat(stream.fileno()).st_size))
            self.send_header("Content-Disposition", f"attachment; filename*=UTF-8''{quote(name)}")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.end_headers()
            try:
                shutil.copyfileobj(stream, self.wfile)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                pass

    def do_HEAD(self):
        if urlsplit(self.path).path != "/assets/maomao-wait.mp4":
            self.json({"error": "找不到资源"}, 404)
        elif not self.allowed_host() or not self.desktop_session_allowed():
            self.json({"error": "预览会话无效"}, 403)
        else:
            self.send_scan_video()

    def send_scan_video(self):
        path = STATIC / "assets" / "maomao-wait.mp4"
        if not path.is_file():
            self.json({"error": "找不到动画素材"}, 404)
            return
        headers = {"Accept-Ranges": "bytes"}
        cache = "private, max-age=86400"
        requested = self.headers.get("Range")
        data = path.read_bytes()
        if not requested:
            self.send_bytes(data, "video/mp4", cache=cache, headers=headers)
            return
        size = len(data)
        span = re.fullmatch(r"bytes=([0-9]{0,16})-([0-9]{0,16})", requested)
        if span and any(span.groups()):
            first, last = span.groups()
            if first:
                start, end = int(first), min(int(last), size - 1) if last else size - 1
            else:
                start, end = max(0, size - int(last)), size - 1
            if start <= end:
                headers["Content-Range"] = f"bytes {start}-{end}/{size}"
                self.send_bytes(data[start:end + 1], "video/mp4", 206, cache, headers)
                return
        headers["Content-Range"] = f"bytes */{size}"
        self.send_bytes(b"", "video/mp4", 416, headers=headers)

    def media(self, parts):
        shelf = self.server.shelf
        try:
            kind, identifier, *coordinates = parts
            entry = shelf.entry(identifier)
            if not entry or not entry.doc or entry.source_unverified:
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
            elif kind == "preview" and len(coordinates) == 1:
                board = int(coordinates[0])
                if not 0 <= board < len(doc.artboards):
                    raise FormatError("画板不存在")
                data = shelf.preview(entry, board)
                if data:
                    self.send_bytes(data, "image/png", cache="private, max-age=86400")
                else:
                    self.json({"error": "暂无缓存预览"}, 404)
            elif kind == "tile" and len(coordinates) == 4:
                if entry.status()["phase"] != "ready":
                    self.json({"error": "预览尚未准备好"}, 409)
                    return
                board, level, x, y = map(int, coordinates)
                if not 0 <= board < len(doc.artboards):
                    raise FormatError("画板不存在")
                data = shelf.tile(entry, board, level, x, y)
                if data:
                    self.send_bytes(data, "image/png", cache="private, max-age=86400")
                else:
                    self.json({"error": "预览缓存已淘汰"}, 409)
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
            if self.path in ("/api/folder", "/api/scan", "/api/open-folder"):
                if not isinstance(data.get("folder"), str) or not data["folder"].strip():
                    raise FormatError("请输入文件夹路径")
                if self.path == "/api/scan":
                    self.json(shelf.start_scan(data["folder"]), 202)
                elif self.path == "/api/open-folder":
                    directory = Path(data["folder"]).expanduser().absolute()
                    if not os.path.isdir(directory):
                        raise FormatError("文件夹不存在或无法访问")
                    if os.name == "nt":
                        os.startfile(directory)
                    else:
                        command = ["/usr/bin/open", "-b", "com.apple.finder"] if sys.platform == "darwin" else ["xdg-open"]
                        if subprocess.run([*command, str(directory)], capture_output=True).returncode:
                            raise FormatError("系统文件管理器未能打开文件夹")
                    self.json({})
                else:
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
            elif self.path == "/api/interest":
                ids = data.get("ids")
                if not isinstance(ids, list) or len(ids) > 8 or any(not isinstance(key, str) for key in ids):
                    raise FormatError("预览范围无效")
                target = data.get("target")
                if target is not None and (not isinstance(target, str) or target not in ids):
                    raise FormatError("预览目标无效")
                keep = data.get("keep", [])
                if not isinstance(keep, list) or len(keep) > 2 or any(key not in ids for key in keep):
                    raise FormatError("对比预览范围无效")
                self.json(shelf.interest(ids, target, keep))
            elif self.path == "/api/preferences":
                wheel_zoom = data.get("wheelZoom")
                if not isinstance(wheel_zoom, bool):
                    raise FormatError("滚轮偏好无效")
                shelf.save_wheel_zoom(wheel_zoom)
                self.json({"wheelZoom": wheel_zoom})
            elif self.path == "/api/folder-pin":
                folder, pinned = data.get("folder"), data.get("pinned")
                if not isinstance(folder, str) or not Path(folder).is_absolute() or not isinstance(pinned, bool):
                    raise FormatError("无效的项目置顶请求")
                self.json({"pinned": shelf.set_folder_pin(folder, pinned)})
            elif self.path == "/api/collections":
                self.json(shelf.change_collection(data))
            elif self.path == "/api/export":
                self.json(shelf.create_export(data))
            elif self.path == "/api/source":
                key = data.get("id")
                entry = shelf.entry(key) if isinstance(key, str) else None
                if not entry or not entry.doc:
                    self.json({"error": "找不到源文件"}, 404)
                else:
                    self.json({"path": str(entry.doc.path)})
            elif self.path == "/api/prepare":
                identifier = data.get("id")
                if not isinstance(identifier, str):
                    raise FormatError("文件 ID 无效")
                status = shelf.prepare(identifier)
                self.json(status if status else {"error": "文件不存在"}, 200 if status else 404)
            else:
                self.json({"error": "找不到接口"}, 404)
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.json({"error": str(exc)}, 422)


def main():
    parser = argparse.ArgumentParser(description="PSD Shelf local preview server")
    parser.add_argument("folder", nargs="?", help="optional starting folder")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--cache-gib", type=float, default=16)
    parser.add_argument("--cache-dir", type=Path)
    parser.add_argument("--persistent-cache", type=Path)
    parser.add_argument("--library-data", type=Path, help="directory for persistent favorites and collections")
    parser.add_argument("--open", action="store_true", help="open in the default browser")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--desktop", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not 0 < args.cache_gib <= 4096:
        parser.error("--cache-gib must be between 0 and 4096")
    def terminate(_signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, terminate)
    cache = nullcontext(args.persistent_cache) if args.persistent_cache else tempfile.TemporaryDirectory(
        prefix="psd-shelf-", dir=args.cache_dir
    )
    with cache as temporary:
        shelf = Shelf(temporary, args.cache_gib, args.library_data)
        with ShelfHTTPServer(("127.0.0.1", args.port), Handler) as server:
            try:
                server.shelf = shelf
                server.verbose = args.verbose
                server.desktop_token = secrets.token_urlsafe(32) if args.desktop else None
                if args.folder:
                    shelf.select(args.folder)
                elif args.persistent_cache:
                    shelf.restore()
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
