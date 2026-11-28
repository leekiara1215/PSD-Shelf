import os
import tempfile
import unittest
from pathlib import Path
from time import monotonic, sleep
from unittest.mock import patch

from psd_shelf.format import parse_document
from psd_shelf.server import Shelf
from scripts.make_fixture import write_metadata, write_pixels


def write_design(path, width=96, height=80, compression=0):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as stream:
        write_metadata(stream, width, height, 2 if path.suffix == ".psb" else 1, compression, False)
        write_pixels(stream, width, height, compression, 0)


class CatalogTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "project"
        self.cache = Path(directory.name) / "cache"
        self.shelf = Shelf(self.cache, 1)
        self.addCleanup(self.shelf.store.lock_file.close)
        self.addCleanup(self.shelf.close)

    def test_project_pins_survive_reopening_an_existing_index(self):
        file = self.root / "design.psd"
        write_design(file)
        self.shelf.select(self.root)
        path = str(self.root.resolve())
        self.assertEqual(self.shelf.set_folder_pin(path, True), [path])
        self.assertEqual(self.shelf.set_folder_pin(path, True), [path])
        self.shelf.close()
        self.shelf.store.lock_file.close()

        reopened = Shelf(self.cache, 1)
        self.addCleanup(reopened.store.lock_file.close)
        self.addCleanup(reopened.close)
        reopened.restore()
        self.assertTrue(reopened.snapshot()["restored"])
        self.assertEqual(reopened.snapshot()["documents"][0]["modifiedAt"], file.stat().st_mtime_ns // 1_000_000)
        self.assertEqual(reopened.store.pinned_folders(), [path])
        self.assertEqual(reopened.set_folder_pin(path, False), [])
        self.assertEqual(reopened.folder_history(), [path])

    def test_incremental_changes_only_reparse_changed_sources(self):
        stable = self.root / "a" / "stable.psd"
        modified = self.root / "a" / "modified.psd"
        removed = self.root / "b" / "removed.psb"
        added = self.root / "b" / "added.psb"
        for file in (stable, modified, removed):
            write_design(file)
        initial = self.shelf.select(self.root)
        stable_id = next(doc["id"] for doc in initial["documents"] if doc["name"] == "a/stable.psd")
        write_design(modified, width=104)
        removed.unlink()
        write_design(added, compression=2)
        with patch("psd_shelf.server.parse_document", wraps=parse_document) as parse:
            updated = self.shelf.select(self.root)
        self.assertEqual([call.args[0] for call in parse.call_args_list], [modified.resolve(), added.resolve()])
        self.assertEqual(updated["changeFiles"], {
            "added": ["b/added.psb"], "modified": ["a/modified.psd"], "removed": ["b/removed.psb"], "failed": [],
        })
        self.assertEqual(next(doc["id"] for doc in updated["documents"] if doc["name"] == "a/stable.psd"), stable_id)
        with patch("psd_shelf.server.parse_document") as parse:
            self.assertEqual(self.shelf.select(self.root)["changes"], {
                "added": 0, "modified": 0, "removed": 0, "failed": 0, "warnings": 0,
            })
            parse.assert_not_called()

    def test_concurrent_save_keeps_geometry_and_recovers(self):
        source = self.root / "design.psd"
        write_design(source)
        self.shelf.select(self.root)
        write_design(source, width=104)

        def save_during_scan(path):
            document = parse_document(path)
            write_design(path, width=112)
            return document

        with patch("psd_shelf.server.parse_document", side_effect=save_during_scan):
            interrupted = self.shelf.select(self.root)
        pending = interrupted["documents"][0]
        self.assertEqual(pending["status"]["phase"], "writing")
        self.assertTrue(pending["sourceUnverified"])
        self.assertEqual(pending["width"], 96)
        self.assertEqual(interrupted["changeFiles"]["failed"][0]["name"], source.name)

        recovered = self.shelf.select(self.root)
        self.assertEqual(recovered["changeFiles"]["modified"], [source.name])
        self.assertEqual(recovered["documents"][0]["width"], 112)
        self.assertEqual(recovered["documents"][0]["status"]["phase"], "ready")

    def test_truncated_raw_is_not_reported_as_a_current_preview(self):
        source = self.root / "design.psd"
        write_design(source)
        self.shelf.select(self.root)
        os.truncate(source, source.stat().st_size - 10)
        result = self.shelf.select(self.root)
        self.assertEqual(result["changes"]["failed"], 1)
        self.assertEqual(result["changeFiles"]["failed"][0]["phase"], "error")
        self.assertTrue(result["documents"][0]["sourceUnverified"])
        self.assertFalse(result["documents"][0]["thumbnail"])

    def test_comparison_can_hold_two_preview_sources(self):
        for name in ("first.psb", "second.psb"):
            write_design(self.root / name, compression=2)
        ids = [doc["id"] for doc in self.shelf.select(self.root)["documents"]]
        self.shelf.interest(ids, ids[0], keep=ids)
        self.assertEqual(self.shelf.wanted, frozenset(ids))
        self.shelf.interest(ids, ids[1], keep=ids)
        self.assertEqual(self.shelf.wanted, frozenset(ids))
        deadline = monotonic() + 5
        while monotonic() < deadline:
            statuses = self.shelf.statuses(ids)
            if all(status["phase"] in ("ready", "error", "limited") for status in statuses.values()):
                break
            sleep(0.02)
        self.assertEqual([status["phase"] for status in self.shelf.statuses(ids).values()], ["ready", "ready"])
        for identifier in ids:
            tile = self.shelf.tile(self.shelf.entry(identifier), 0, 7, 0, 0)
            self.assertTrue(tile.startswith(b"\x89PNG\r\n\x1a\n"))
        self.shelf.interest([], None)
        self.assertEqual(self.shelf.wanted, frozenset())


if __name__ == "__main__":
    unittest.main()
