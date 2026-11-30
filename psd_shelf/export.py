"""Create bounded reference images and portable handoff packages from saved composites."""

import io
import re
import secrets
import threading
import time
from pathlib import Path
from zipfile import ZIP_STORED, ZipFile

from PIL import Image, ImageDraw, PngImagePlugin

from .format import FormatError
from .library import board_label
from .render import TILE_SIZE

MAX_BOARDS = 24
IMAGE_LIMIT = 2048
SHEET_LIMIT = 256
EXPORT_KINDS = {
    "png": ("画板参考图.png", "image/png"),
    "zip": ("画板参考图.zip", "application/zip"),
    "grid": ("画板网格与清单.zip", "application/zip"),
    "manifest": ("交接清单.md", "text/markdown; charset=utf-8"),
}
REFERENCE_USE = "仅作视觉参考，基于源文件已保存的合成预览。"


def composed_reference(shelf, entry, index, board, limit):
    max_level = (max(board.width, board.height) - 1).bit_length()
    level = min(max_level, limit.bit_length() - 1)
    step = 1 << (max_level - level)
    width, height = (board.width + step - 1) // step, (board.height + step - 1) // step
    result = Image.new("RGBA", (width, height))
    for top in range(0, height, TILE_SIZE):
        for left in range(0, width, TILE_SIZE):
            data = shelf.tile(entry, index, level, left // TILE_SIZE, top // TILE_SIZE)
            if data is None:
                raise FormatError("合成预览暂不可用")
            with Image.open(io.BytesIO(data)) as tile:
                result.paste(tile, (left, top))
    return result


def thumbnail_reference(doc, board):
    if not doc.thumbnail:
        return None
    offset, size = doc.thumbnail
    with doc.path.open("rb") as source:
        doc.check_source(source)
        source.seek(offset)
        payload = source.read(size)
    with Image.open(io.BytesIO(payload)) as encoded:
        if encoded.width * encoded.height > 1_048_576:
            raise FormatError("内嵌缩略图尺寸超限")
        image = encoded.convert("RGBA")
    x = image.width / doc.width
    y = image.height / doc.height
    scale = min(x, y, 1, SHEET_LIMIT / max(board.width, board.height))
    dimensions = (max(1, round(board.width * scale)), max(1, round(board.height * scale)))
    region = (board.left * x, board.top * y, board.right * x, board.bottom * y)
    return image.transform(dimensions, Image.Transform.EXTENT, region, Image.Resampling.BILINEAR)


def render_reference(shelf, entry, index, board, limit, deadline):
    shelf.prepare(entry.identifier)
    while (entry.phase in ("waiting", "queued", "preparing")
           and time.monotonic() < deadline and not shelf.closing.is_set()):
        shelf.closing.wait(0.08)
    if shelf.closing.is_set():
        raise FormatError("预览服务正在关闭")
    error = ""
    if entry.phase == "ready":
        try:
            return composed_reference(shelf, entry, index, board, limit), "合成预览", ""
        except (ValueError, OSError) as exc:
            error = str(exc)
    try:
        level = min(8, (max(board.width, board.height) - 1).bit_length())
        cached = shelf.tile(entry, index, level, 0, 0, cached_only=True)
        if cached:
            with Image.open(io.BytesIO(cached)) as image:
                return image.convert("RGBA"), "低清缓存", error
        thumbnail = thumbnail_reference(entry.doc, board)
        if thumbnail:
            return thumbnail, "低清缩略图", error
    except (ValueError, OSError, Image.DecompressionBombError) as exc:
        error = str(exc)
    status = entry.status()
    return None, "不可用", error or status.get("message") or "暂无可用的合成预览"


def png_bytes(image, row):
    info = PngImagePlugin.PngInfo()
    info.add_itxt("Usage", REFERENCE_USE)
    info.add_itxt("Source quality", row["quality"])
    info.add_itxt("Cropped", "画板超出源文档范围，超出部分为透明" if row["cropped"] else "否")
    info.add_itxt("Artboard size", f'{row["width"]} × {row["height"]} px')
    data = io.BytesIO()
    image.save(data, format="PNG", pnginfo=info, compress_level=3)
    return data.getvalue()


def inline(text):
    text = str(text).replace("\r", "\\r").replace("\n", "\\n")
    fence = "`" * (1 + max((len(match) for match in re.findall(r"`+", text)), default=0))
    return f"{fence} {text} {fence}"


def handoff(rows, grid=False):
    lines = ["# PSD Shelf 交接清单", "", REFERENCE_USE,
             "源文件路径相对于项目根目录。画板序号从 1 开始，坐标以文档左上角为原点。", ""]
    if grid:
        lines += ["网格中的编号对应下列条目。LOW 表示低清，CROP 表示超出文档范围，N/A 表示无图。", ""]
    for row in rows:
        lines += [f'## {row["number"]:02d} · {inline(row["name"])}', "",
                  f'- 源文件 {inline(row["path"])}',
                  f'- 画板 {row["index"]} · {row["width"]} × {row["height"]} px · 坐标 ({row["x"]}, {row["y"]})']
        if row["file"]:
            lines.append(f'- 参考图 {inline(row["file"])} · {row["outputWidth"]} × {row["outputHeight"]} px')
        lines.append(f'- 来源画质 {row["quality"]}')
        if row["cropped"]:
            lines.append("- 画板超出文档范围，网格中的超出部分留白" if grid
                         else "- 画板超出文档范围，超出部分使用透明背景")
        if row["message"]:
            lines.append(f'- 说明 {inline(row["message"])}')
        lines.append("")
    return "\n".join(lines).encode("utf-8")


def grid_cell(sheet, image, row):
    column, line = (row["number"] - 1) % 4, (row["number"] - 1) // 4
    x, y = 12 + column * 276, 12 + line * 284
    draw = ImageDraw.Draw(sheet)
    draw.rectangle((x, y, x + 263, y + 269), fill="#ffffff", outline="#d5d2c7")
    label = f'#{row["number"]:02d}'
    if not image:
        label += "  N/A"
    elif row["quality"].startswith("低清"):
        label += "  LOW"
    if row["cropped"]:
        label += "  CROP"
    draw.text((x + 8, y + 5), label, fill="#302e29")
    if image:
        image.thumbnail((248, 244), Image.Resampling.LANCZOS)
        row.update(outputWidth=image.width, outputHeight=image.height)
        sheet.paste(image, (x + (264 - image.width) // 2, y + 18 + (248 - image.height) // 2), image)


class ReferenceExports:
    def __init__(self, directory):
        self.directory = Path(directory) / "exports"
        self.directory.mkdir(exist_ok=True)
        # Previous sessions cannot serve these files.
        for path in self.directory.glob("*.download"):
            path.unlink()
        self.ready = {}
        self.lock = threading.Lock()
        self.creation = threading.Lock()

    def prune(self, maximum):
        now = time.monotonic()
        for key, (filename, mime, created) in list(self.ready.items()):
            if len(self.ready) <= maximum and now - created < 600:
                continue
            del self.ready[key]
            (self.directory / (key + ".download")).unlink(missing_ok=True)

    def open(self, key):
        with self.lock:
            self.prune(4)
            record = self.ready.get(key)
            if record:
                return (self.directory / (key + ".download")).open("rb"), *record[:2]
        return None

    def create(self, shelf, kind, boards, verify):
        if not self.creation.acquire(blocking=False):
            raise FormatError("正在生成另一份导出，请稍后重试")
        key = secrets.token_urlsafe(18)
        path = self.directory / (key + ".download")
        try:
            with self.lock:
                self.prune(3)
            rows = self.write(path, shelf, kind, boards)
            for entry in {id(entry): entry for entry, _ in boards}.values():
                verify(entry)
            filename, mime = EXPORT_KINDS[kind]
            with self.lock:
                self.ready[key] = (filename, mime, time.monotonic())
            return {"url": "/download/" + key, "filename": filename, "items": rows}
        except Exception:
            path.unlink(missing_ok=True)
            raise
        finally:
            self.creation.release()

    def write(self, path, shelf, kind, boards):
        rows = []
        deadline = time.monotonic() + 12
        if kind == "grid":
            columns = min(4, len(boards))
            lines = (len(boards) + 3) // 4
            sheet = Image.new("RGB", (12 + columns * 276, 12 + lines * 284), "#efede5")
        archive = ZipFile(path, "w", ZIP_STORED) if kind in ("zip", "grid") else None
        try:
            for number, (entry, index) in enumerate(boards, 1):
                if shelf.closing.is_set():
                    raise FormatError("预览服务正在关闭")
                board = entry.doc.artboards[index]
                name = board_label(entry, board)
                cropped = (board.left < 0 or board.top < 0 or board.right > entry.doc.width
                           or board.bottom > entry.doc.height)
                row = {
                    "number": number, "name": name, "path": entry.name, "index": index + 1,
                    "x": board.left, "y": board.top, "width": board.width, "height": board.height,
                    "cropped": cropped, "file": None, "quality": "未导出参考图", "message": "",
                }
                rows.append(row)
                if kind == "manifest":
                    continue
                limit = SHEET_LIMIT if kind == "grid" else IMAGE_LIMIT
                with shelf.pin_reference(entry):
                    image, quality, error = render_reference(shelf, entry, index, board, limit, deadline)
                row.update(quality=quality, message=error)
                if image is not None:
                    row.update(outputWidth=image.width, outputHeight=image.height)
                    if kind == "zip":
                        safe = re.sub(r'[/\\<>:"|?*\x00-\x1f\x7f]+', "_", name).strip(" .")[:60] or "画板"
                        row["file"] = f"{number:02d}-{safe}.png"
                        archive.writestr(row["file"], png_bytes(image, row))
                    elif kind == "grid":
                        row["file"] = "网格参考图.png"
                    else:
                        path.write_bytes(png_bytes(image, row))
                elif kind == "png":
                    raise FormatError(error)
                if kind == "grid":
                    grid_cell(sheet, image, row)
            if kind == "grid":
                encoded = io.BytesIO()
                sheet.save(encoded, "PNG", compress_level=3)
                archive.writestr("网格参考图.png", encoded.getvalue())
            if archive:
                archive.writestr("交接清单.md", handoff(rows, grid=kind == "grid"))
            elif kind == "manifest":
                path.write_bytes(handoff(rows))
        finally:
            if archive:
                archive.close()
        return rows
