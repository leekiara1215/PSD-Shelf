"""Project collections and revision-independent references to indexed artboards."""

import json
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path

from .format import FormatError


def board_label(entry, board):
    return Path(entry.name).name if board.name == "整张文档" else board.name


def rectangle(board):
    return [board.left, board.top, board.width, board.height]


def board_reference(entry, index):
    board = entry.doc.artboards[index]
    names = [other for other in entry.doc.artboards if other.name == board.name]
    return {
        "path": entry.name, "name": board.name, "label": board_label(entry, board),
        "rect": rectangle(board), "layerId": board.layer_id, "revision": entry.identifier, "index": index,
        "uniqueName": len(names) == 1, "uniqueRect": sum(rectangle(other) == rectangle(board) for other in names) == 1,
    }


def resolve_reference(reference, entry):
    if not entry:
        return None, "找不到原文件"
    if not entry.doc or entry.source_unverified:
        return None, "源文件暂不可读取"
    boards = entry.doc.artboards
    index = reference["index"]
    if reference["revision"] == entry.identifier and 0 <= index < len(boards):
        return index, ""
    layer_id = reference["layerId"]
    if layer_id is not None:
        matches = [i for i, board in enumerate(boards) if board.layer_id == layer_id]
        if len(matches) == 1:
            return matches[0], ""
        if not matches and any(board.layer_id is not None for board in boards):
            return None, "原画板的图层 ID 已找不到"

    names = [i for i, board in enumerate(boards) if board.name == reference["name"]]
    if len(names) == 1 and reference.get("uniqueName", True):
        return names[0], ""
    exact = [i for i in names if rectangle(boards[i]) == reference["rect"]]
    if len(exact) == 1 and reference.get("uniqueRect", True):
        return exact[0], ""
    return None, "存在同名画板，请重新关联" if names else "找不到原画板，请重新关联"


class CollectionStore:
    def __init__(self, directory):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        self.database = directory / "collections.sqlite3"
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS collections (
                id INTEGER PRIMARY KEY AUTOINCREMENT, project TEXT NOT NULL, name TEXT NOT NULL,
                UNIQUE(project, name)
            )""")
            db.execute("""CREATE TABLE IF NOT EXISTS items (
                id INTEGER PRIMARY KEY AUTOINCREMENT, collection INTEGER NOT NULL
                    REFERENCES collections(id) ON DELETE CASCADE,
                reference TEXT NOT NULL
            )""")
            db.execute("CREATE INDEX IF NOT EXISTS collection_items ON items(collection)")

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.database, timeout=8)) as db, db:
            db.execute("PRAGMA foreign_keys=ON")
            yield db

    def list(self, project, documents):
        with self.connect() as db:
            rows = db.execute("""SELECT c.id, c.name, i.id, i.reference
                FROM collections c LEFT JOIN items i ON i.collection=c.id
                WHERE c.project=? ORDER BY c.id, i.id""", (project,)).fetchall()
        groups = {0: {"id": 0, "name": "收藏", "items": []}}
        for group_id, name, item_id, payload in rows:
            key = group_id if name else 0
            if key not in groups:
                groups[key] = {"id": key, "name": name, "items": []}
            if item_id is None:
                continue
            reference = json.loads(payload)
            entry = documents.get(reference["path"])
            index, issue = resolve_reference(reference, entry)
            match = None if index is None else {
                "id": entry.identifier, "index": index, "name": board_label(entry, entry.doc.artboards[index]),
            }
            groups[key]["items"].append({"id": item_id, "reference": reference, "match": match, "issue": issue})
        return list(groups.values())

    def change(self, project, action, collection, name, item_id, target, documents):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if action == "create":
                return self.write_name(db, project, name)
            if collection == 0:
                if action in ("rename", "delete"):
                    raise FormatError("收藏是项目的内置集合")
                db.execute("INSERT OR IGNORE INTO collections(project, name) VALUES (?, '')", (project,))
                collection, = db.execute("SELECT id FROM collections WHERE project=? AND name=''", (project,)).fetchone()
            elif not db.execute("SELECT 1 FROM collections WHERE project=? AND id=?", (project, collection)).fetchone():
                raise FormatError("找不到该集合")
            if action == "rename":
                self.write_name(db, project, name, collection)
            elif action == "delete":
                db.execute("DELETE FROM collections WHERE id=?", (collection,))
                return 0
            elif action == "remove":
                if not db.execute("DELETE FROM items WHERE collection=? AND id=?", (collection, item_id)).rowcount:
                    raise FormatError("找不到该收藏记录")
            else:
                self.save_item(db, collection, item_id if action == "relink" else None, target, documents)
            return collection

    @staticmethod
    def write_name(db, project, name, collection=None):
        if not isinstance(name, str) or not (1 <= len(name.strip()) <= 60) or name.strip() == "收藏":
            raise FormatError("请输入 1–60 个字符的集合名称，不能使用「收藏」")
        try:
            if collection is None:
                return db.execute("INSERT INTO collections(project, name) VALUES (?, ?)",
                                  (project, name.strip())).lastrowid
            db.execute("UPDATE collections SET name=? WHERE id=?", (name.strip(), collection))
        except sqlite3.IntegrityError:
            raise FormatError("项目中已有同名集合") from None
        return collection

    @staticmethod
    def save_item(db, collection, item_id, target, documents):
        entry, index = target
        reference = json.dumps(board_reference(entry, index), ensure_ascii=False, separators=(",", ":"))
        for saved_id, saved in db.execute("SELECT id, reference FROM items WHERE collection=?", (collection,)):
            if saved_id == item_id:
                continue
            original = json.loads(saved)
            if original["path"] == entry.name and resolve_reference(original, documents[entry.name])[0] == index:
                if item_id is None:
                    return
                raise FormatError("这个画板已在集合中")
        if item_id is None:
            db.execute("INSERT INTO items(collection, reference) VALUES (?, ?)", (collection, reference))
        elif not db.execute("UPDATE items SET reference=? WHERE collection=? AND id=?",
                            (reference, collection, item_id)).rowcount:
            raise FormatError("找不到要重新关联的记录")
