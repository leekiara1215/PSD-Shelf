"""Persistent metadata and encoded previews, keyed by a source-file revision."""

import errno
import json
import os
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from dataclasses import asdict
from pathlib import Path

if os.name == "nt":
    import msvcrt
else:
    import fcntl

from .format import Artboard, Document

PREVIEW_BYTES = 8 * 1024 ** 3


def encode_document(document):
    if document is None:
        return None
    record = asdict(document)
    record.pop("path")
    return json.dumps(record, ensure_ascii=False, separators=(",", ":"))


def decode_document(path, payload):
    if payload is None:
        return None
    record = json.loads(payload)
    record["artboards"] = [Artboard(**board) for board in record["artboards"]]
    return Document(path=path, **record)


class CacheStore:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock_file = (self.directory / "library.lock").open("a+b")
        try:
            if os.name == "nt":
                self.lock_file.seek(0)
                msvcrt.locking(self.lock_file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                fcntl.flock(self.lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.lock_file.close()
            if exc.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise OSError("图库缓存正在被另一个 PSD Shelf 进程使用") from None
            raise
        self.composites = self.directory / "composites"
        self.composites.mkdir(exist_ok=True)
        for temporary in self.composites.glob("*.writing"):
            temporary.unlink(missing_ok=True)
        self.index = self.directory / "index-v1.sqlite3"
        self.previews = self.directory / "previews-v1.sqlite3"
        with self.transaction(self.index) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("BEGIN")
            db.execute("""CREATE TABLE IF NOT EXISTS documents (
                folder TEXT, name TEXT, revision TEXT, metadata TEXT, error TEXT,
                PRIMARY KEY(folder, name)
            )""")
            db.execute("CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT)")
            db.execute("CREATE TABLE IF NOT EXISTS pinned_folders (folder TEXT NOT NULL UNIQUE)")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'folder_history'").fetchone():
                db.execute("CREATE TABLE folder_history (folder TEXT NOT NULL UNIQUE)")
                db.execute("INSERT INTO folder_history SELECT DISTINCT folder FROM documents ORDER BY folder DESC")
                db.execute("""INSERT OR REPLACE INTO folder_history
                    SELECT value FROM settings WHERE key = 'folder' AND value != ''""")
        with self.transaction(self.previews) as db:
            db.execute("PRAGMA auto_vacuum=INCREMENTAL")
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE IF NOT EXISTS tiles (key TEXT PRIMARY KEY, image BLOB, used INTEGER)")
            db.execute("CREATE INDEX IF NOT EXISTS tile_usage ON tiles(used)")
            self.tile_bytes = db.execute("SELECT COALESCE(SUM(length(image)), 0) FROM tiles").fetchone()[0]
        self.tile_lock = threading.Lock()

    @staticmethod
    @contextmanager
    def transaction(path):
        with closing(sqlite3.connect(path, timeout=8)) as db, db:
            yield db

    def setting(self, key):
        with self.transaction(self.index) as db:
            value = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return value[0] if value else ""

    def save_setting(self, key, value):
        with self.transaction(self.index) as db:
            db.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, value))

    def records(self, folder):
        with self.transaction(self.index) as db:
            records = db.execute(
                "SELECT name, revision, metadata, error FROM documents WHERE folder = ? ORDER BY rowid",
                (folder,),
            ).fetchall()
        return {name: (revision, metadata, error) for name, revision, metadata, error in records}

    def folder_history(self):
        with self.transaction(self.index) as db:
            return [folder for (folder,) in db.execute("SELECT folder FROM folder_history ORDER BY rowid DESC")]

    def pinned_folders(self):
        with self.transaction(self.index) as db:
            return [folder for (folder,) in db.execute("SELECT folder FROM pinned_folders ORDER BY rowid DESC")]

    def set_folder_pin(self, folder, pinned):
        with self.transaction(self.index) as db:
            if pinned:
                db.execute("INSERT OR IGNORE INTO pinned_folders VALUES (?)", (folder,))
            else:
                db.execute("DELETE FROM pinned_folders WHERE folder = ?", (folder,))
            return [path for (path,) in db.execute("SELECT folder FROM pinned_folders ORDER BY rowid DESC")]

    def save_scan(self, folder, changed, removed):
        with self.transaction(self.index) as db:
            db.executemany("DELETE FROM documents WHERE folder = ? AND name = ?",
                           ((folder, name) for name in removed))
            db.executemany("""INSERT INTO documents VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(folder, name) DO UPDATE SET
                revision = excluded.revision, metadata = excluded.metadata, error = excluded.error""",
                           ((folder, name, *record) for name, record in changed.items()))
            db.execute("INSERT OR REPLACE INTO settings VALUES ('folder', ?)", (folder,))
            db.execute("INSERT OR REPLACE INTO folder_history VALUES (?)", (folder,))

    def tile(self, key):
        now = int(time.time())
        with self.transaction(self.previews) as db:
            row = db.execute("SELECT image, used FROM tiles WHERE key = ?", (key,)).fetchone()
            if row and now - row[1] > 60:
                db.execute("UPDATE tiles SET used = ? WHERE key = ?", (now, key))
        return row[0] if row else None

    def save_tile(self, key, image):
        with self.tile_lock, self.transaction(self.previews) as db:
            inserted = db.execute("INSERT OR IGNORE INTO tiles VALUES (?, ?, ?)",
                                  (key, image, int(time.time())))
            if not inserted.rowcount:
                return
            added = len(image)
            if self.tile_bytes + added > PREVIEW_BYTES:
                removed = 0
                # Evict in batches to avoid pruning on every newly visited tile.
                target = PREVIEW_BYTES * 9 // 10
                while self.tile_bytes + added - removed > target:
                    rows = db.execute("SELECT key, length(image) FROM tiles ORDER BY used LIMIT 512").fetchall()
                    if not rows:
                        break
                    db.executemany("DELETE FROM tiles WHERE key = ?", ((row[0],) for row in rows))
                    removed += sum(row[1] for row in rows)
                added -= removed
            db.commit()
            self.tile_bytes += added
