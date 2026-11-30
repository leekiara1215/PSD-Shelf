import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from PIL import Image

from psd_shelf.format import FormatError
from psd_shelf.server import Shelf
from scripts import make_fixture


def design(path, boards, *, codec=0, missing=False, thumbnail=False, width=128, height=80):
    path.parent.mkdir(parents=True, exist_ok=True)
    version = 2 if path.suffix.lower() == ".psb" else 1
    designs = iter(boards)
    original = make_fixture.artboard

    def write_board(*_):
        name, rect, layer_id = next(designs)
        layer = original(name, rect)
        if layer_id is None:
            return layer
        addition = make_fixture.tag(b"lyid", make_fixture.pack("I", layer_id))
        return layer[:30] + make_fixture.pack("I", len(layer) - 34 + len(addition)) + layer[34:] + addition

    metadata = io.BytesIO()
    with patch.object(make_fixture, "artboard", write_board):
        make_fixture.write_metadata(metadata, width, height, version, codec, missing)
    data = metadata.getvalue()
    if thumbnail:
        jpeg = io.BytesIO()
        Image.new("RGB", (32, 20), "#556caa").save(jpeg, "JPEG")
        payload = jpeg.getvalue()
        block = make_fixture.pack("6I2H", 1, 32, 20, 96, 1920, len(payload), 24, 1) + payload
        resource = (b"8BIM" + make_fixture.pack("H", 1036) + b"\0\0"
                    + make_fixture.pack("I", len(block)) + block + b"\0" * (len(block) % 2))
        size = int.from_bytes(data[30:34], "big")
        data = data[:30] + make_fixture.pack("I", size + len(resource)) + data[34:34+size] + resource + data[34+size:]
    with path.open("wb") as output:
        output.write(data)
        if not missing:
            make_fixture.write_pixels(output, width, height, codec, 0)


BOARDS = [("奖励", (-8, 0, 64, 80), 151), ("详情", (66, 0, 128, 80), 152)]


class LibraryExportTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.project = self.base / "project"
        self.library = self.base / "user-data"
        self.shelf = self.open_shelf("cache")

    def open_shelf(self, cache, budget=1):
        shelf = Shelf(self.base / cache, budget, self.library)
        self.addCleanup(shelf.store.lock_file.close)
        self.addCleanup(shelf.close)
        return shelf

    def action(self, action, **values):
        return self.shelf.change_collection({"project": str(self.project), "action": action, **values})

    def read_export(self, kind, boards):
        job = self.shelf.create_export({"project": str(self.project), "kind": kind, "boards": boards})
        stream, name, mime = self.shelf.exports.open(job["url"].rsplit("/", 1)[1])
        with stream:
            return job, stream.read(), mime

    def test_named_collections_and_favorites_survive_cache_reset_and_rename(self):
        source = self.project / "ui.psd"
        design(source, BOARDS)
        doc, = self.shelf.select(self.project)["documents"]
        board = [doc["id"], 0]
        self.assertEqual(doc["boards"][0]["name"], "奖励")
        self.action("add", board=board)
        group = self.action("create", name="待审核")["selected"]
        self.action("add", collection=group, board=board)
        repeat = self.action("add", collection=group, board=board)
        self.assertEqual(len(repeat["groups"][1]["items"]), 1)
        self.action("rename", collection=group, name="发布清单")
        self.shelf = self.open_shelf("fresh-cache")
        design(source, [BOARDS[1], ("奖励弹窗", (0, 0, 70, 80), 151)])
        doc, = self.shelf.select(self.project)["documents"]
        favorites, collection = self.shelf.collection_listing(str(self.project))
        self.assertEqual(collection["name"], "发布清单")
        for saved in [favorites["items"][0], collection["items"][0]]:
            self.assertEqual(saved["match"], {"id": doc["id"], "index": 1, "name": "奖励弹窗"})
        self.action("delete", collection=group)
        self.assertTrue(source.is_file())
        self.assertEqual(len(self.shelf.collection_listing(str(self.project))), 1)

    def test_ambiguous_matches_are_reported_and_can_be_relinked(self):
        source = self.project / "ui.psd"
        rect = (0, 0, 64, 80)
        design(source, [("同名", rect, None), ("同名", rect, None)])
        doc, = self.shelf.select(self.project)["documents"]
        self.action("add", board=[doc["id"], 1])
        design(source, [("同名", rect, None), ("同名", (1, 0, 65, 80), None)])
        doc, = self.shelf.select(self.project)["documents"]
        item, = self.shelf.collection_listing(str(self.project))[0]["items"]
        self.assertIsNone(item["match"])
        self.assertIn("同名", item["issue"])
        updated = self.action("relink", item=item["id"], board=[doc["id"], 0])
        self.assertEqual(updated["groups"][0]["items"][0]["match"]["index"], 0)
        another = self.base / "another"
        another.mkdir()
        self.shelf.select(another)
        self.assertEqual(self.shelf.collection_listing(str(another))[0]["items"], [])
        with self.assertRaises(FormatError):
            self.action("remove", item=item["id"])

    def test_zip_grid_and_manifest_link_three_drawings_and_preserve_crop(self):
        design(self.project / "a" / "ui.psd", BOARDS)
        design(self.project / "b" / "ui.psb", BOARDS, codec=2)
        design(self.project / "c" / "ui.psd", BOARDS, missing=True, thumbnail=True)
        docs = self.shelf.select(self.project)["documents"]
        boards = [[doc["id"], 0] for doc in docs]
        job, data, mime = self.read_export("zip", boards)
        self.assertEqual(mime, "application/zip")
        self.assertEqual([row["quality"] for row in job["items"]], ["合成预览", "合成预览", "低清缩略图"])
        with ZipFile(io.BytesIO(data)) as archive:
            self.assertEqual(archive.namelist(), ["01-奖励.png", "02-奖励.png", "03-奖励.png", "交接清单.md"])
            manifest = archive.read("交接清单.md").decode("utf-8")
            self.assertNotIn(str(self.project), manifest)
            for path in ("a/ui.psd", "b/ui.psb", "c/ui.psd", "低清缩略图", "坐标 (-8, 0)", "72 × 80"):
                self.assertIn(path, manifest)
            with Image.open(io.BytesIO(archive.read("01-奖励.png"))) as image:
                self.assertEqual(image.size, (72, 80))
                self.assertEqual(image.getpixel((0, 1))[3], 0)
                self.assertEqual(image.getpixel((20, 1))[3], 255)
                self.assertEqual(image.info["Source quality"], "合成预览")
        _, data, _ = self.read_export("grid", boards)
        with ZipFile(io.BytesIO(data)) as archive:
            self.assertEqual(archive.namelist(), ["网格参考图.png", "交接清单.md"])
            self.assertIn("LOW", archive.read("交接清单.md").decode("utf-8"))
            with Image.open(io.BytesIO(archive.read("网格参考图.png"))) as sheet:
                self.assertEqual(sheet.size, (840, 296))
        _, data, _ = self.read_export("manifest", boards)
        self.assertIn("c/ui.psd", data.decode("utf-8"))

    def test_single_export_bounds_and_refuses_stale_source(self):
        path = self.project / "preview.psd"
        geometry = [("长画板", (0, 0, 3000, 192), None), BOARDS[1]]
        design(path, geometry, width=3000, height=192)
        doc, = self.shelf.select(self.project)["documents"]
        key = [doc["id"], 0]
        _, data, _ = self.read_export("png", [key])
        with Image.open(io.BytesIO(data)) as image:
            self.assertLessEqual(max(image.size), 2048)
        design(path, BOARDS)
        with self.assertRaisesRegex(FormatError, "已变化"):
            self.read_export("png", [key])

    def test_unavailable_board_stays_in_handoff(self):
        design(self.project / "missing.psd", BOARDS, missing=True)
        doc, = self.shelf.select(self.project)["documents"]
        key = [doc["id"], 0]
        job, data, _ = self.read_export("zip", [key])
        self.assertEqual(job["items"][0]["quality"], "不可用")
        with ZipFile(io.BytesIO(data)) as archive:
            self.assertEqual(archive.namelist(), ["交接清单.md"])
            self.assertIn("未保存可用的合成预览", archive.read("交接清单.md").decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
