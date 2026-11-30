"""Bounded tile rendering from the saved composite and streaming ZIP preparation."""

import io
import json
import os
import struct
import sys
import time
import zlib
from functools import lru_cache
from pathlib import Path

import numpy as np
from PIL import Image, ImageCms

if os.name == "nt":
    import psutil
else:
    import resource

from .format import FormatError, parse_document

TILE_SIZE = 256
CHUNK_SIZE = 2 * 1024 * 1024


def peak_rss():
    if os.name == "nt":
        return psutil.Process().memory_info().peak_wset
    value = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return value if sys.platform == "darwin" else value * 1024


@lru_cache(maxsize=2)
def rle_offsets(path, size, mtime_ns, start, rows, kept_rows, version):
    width = 2 if version == 1 else 4
    with path.open("rb") as source:
        stat = os.fstat(source.fileno())
        if (stat.st_size, stat.st_mtime_ns) != (size, mtime_ns):
            raise FormatError("源文件已变化，请重新扫描文件夹")
        source.seek(start)
        data = source.read(kept_rows * width)
    if len(data) != kept_rows * width:
        raise FormatError("RLE 行表不完整")
    offsets = np.empty(kept_rows + 1, dtype=np.uint64)
    offsets[0] = start + rows * width
    lengths = np.frombuffer(data, dtype=">u2" if version == 1 else ">u4")
    np.cumsum(lengths, dtype=np.uint64, out=offsets[1:])
    offsets[1:] += offsets[0]
    if offsets[-1] > size:
        raise FormatError("RLE 行数据不完整")
    return offsets


def save_json(path, data):
    temporary = path.with_name(path.name + ".writing")
    temporary.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    # On Windows a polling request can briefly hold the previous status file open.
    for attempt in range(5):
        try:
            temporary.replace(path)
            return
        except PermissionError:
            if os.name != "nt" or attempt == 4:
                raise
            time.sleep(0.02)


def prepare_zip(source_path, output_path, status_path, expected=None):
    started = time.monotonic()
    temporary = output_path.with_name(output_path.name + ".writing")
    try:
        doc = parse_document(source_path)
        if expected is not None and (doc.size, doc.mtime_ns) != expected:
            raise FormatError("源文件已变化，请重新扫描文件夹")
        total = doc.row_bytes * doc.height * doc.channels
        retained = doc.row_bytes * doc.height * doc.preview_channels
        next_status = 0
        done = 0
        decoder = zlib.decompressobj()
        with source_path.open("rb") as source, temporary.open("wb") as out:
            doc.check_source(source)
            source.seek(doc.data_offset)
            pending = b""
            while not decoder.eof:
                if not pending:
                    pending = source.read(CHUNK_SIZE)
                    if not pending:
                        raise FormatError("ZIP 合成数据不完整")
                data = decoder.decompress(pending, CHUNK_SIZE)
                pending = decoder.unconsumed_tail
                if done + len(data) > total:
                    raise FormatError("ZIP 解压后的数据超出文档声明")
                keep = min(len(data), max(0, retained - done))
                if keep:
                    out.write(memoryview(data)[:keep])
                done += len(data)
                now = time.monotonic()
                if now >= next_status:
                    save_json(status_path, {"phase": "preparing", "progress": done / total})
                    next_status = now + 0.2
            if done != total:
                raise FormatError("ZIP 解压后的数据长度与文档不一致")
            doc.check_source(source)
        temporary.replace(output_path)
        save_json(status_path, {
            "phase": "ready",
            "seconds": time.monotonic() - started,
            "peakRss": peak_rss(),
            "decodedBytes": done,
            "diskBytes": retained,
        })
    except (OSError, ValueError, zlib.error) as exc:
        temporary.unlink(missing_ok=True)
        save_json(status_path, {"phase": "error", "message": f"合成预览生成失败 · {exc}"})


def read_exact_at(source, offset, length):
    if os.name == "nt":
        source.seek(int(offset))
        data = source.read(length)
    else:
        data = os.pread(source.fileno(), length, int(offset))
    if len(data) != length:
        raise FormatError("合成像素数据不完整")
    return data


def read_samples(source, doc, row, columns, offsets):
    sample_bytes = doc.depth // 8
    dtype = {8: np.uint8, 16: ">u2", 32: ">f4"}[doc.depth]
    full_row = doc.compression in (1, 3)
    first = 0 if full_row else int(columns[0])
    last = doc.width - 1 if full_row else int(columns[-1])
    if offsets is not None:
        length = int(offsets[row + 1] - offsets[row])
        if not 0 < length <= max(doc.row_bytes * 2, 65535):
            raise FormatError("RLE 行长度无效")
        compressed = read_exact_at(source, offsets[row], length)
        data = Image.frombytes("L", (doc.row_bytes, 1), compressed, "packbits", "L").tobytes()
    else:
        pixel_start = doc.data_offset if doc.compression == 0 else 0
        offset = pixel_start + row * doc.row_bytes + first * sample_bytes
        data = read_exact_at(source, offset, (last - first + 1) * sample_bytes)
    if doc.compression == 3:
        if doc.depth == 32:
            restored = np.cumsum(np.frombuffer(data, np.uint8), dtype=np.uint8)
            data = restored.reshape(4, doc.width).T.tobytes()
        else:
            native_dtype = np.uint8 if doc.depth == 8 else np.uint16
            return to_8bit(np.cumsum(np.frombuffer(data, dtype), dtype=native_dtype)[columns], doc.depth)
    return to_8bit(np.frombuffer(data, dtype=dtype)[columns - first], doc.depth)


def to_8bit(values, depth):
    if depth == 8:
        return values
    if depth == 16:
        return (values >> 8).astype(np.uint8)
    values = np.nan_to_num(values, nan=0.0, posinf=1.0, neginf=0.0)
    return np.round(np.clip(values, 0, 1) * 255).astype(np.uint8)


def make_tile(doc, board, level, tx, ty, spool=None):
    max_level = (max(board.width, board.height) - 1).bit_length()
    if not 0 <= level <= max_level or min(tx, ty) < 0:
        raise FormatError("瓦片坐标无效")
    step = 1 << (max_level - level)
    scaled_width = (board.width + step - 1) // step
    scaled_height = (board.height + step - 1) // step
    width = min(scaled_width - tx * TILE_SIZE, TILE_SIZE)
    height = min(scaled_height - ty * TILE_SIZE, TILE_SIZE)
    if min(width, height) <= 0:
        raise FormatError("瓦片超出画板")
    xs = board.left + np.minimum((tx * TILE_SIZE + np.arange(width)) * step + step // 2, board.width - 1)
    ys = board.top + np.minimum((ty * TILE_SIZE + np.arange(height)) * step + step // 2, board.height - 1)
    valid_x = np.flatnonzero((0 <= xs) & (xs < doc.width))
    valid_y = np.flatnonzero((0 <= ys) & (ys < doc.height))
    pixels = np.zeros((height, width, 4), dtype=np.uint8)
    if valid_x.size and valid_y.size:
        offsets = None
        if doc.compression == 1:
            offsets = rle_offsets(
                doc.path, doc.size, doc.mtime_ns, doc.data_offset,
                doc.height * doc.channels, doc.height * doc.preview_channels, doc.version,
            )
        columns = xs[valid_x]
        bands = np.empty((valid_y.size, valid_x.size, doc.preview_channels), dtype=np.uint8)
        with doc.path.open("rb") as original:
            doc.check_source(original)
            icc = read_exact_at(original, *doc.icc) if doc.icc and doc.depth != 32 else None
            if spool:
                with spool.open("rb") as prepared:
                    read_bands(prepared, doc, bands, columns, ys[valid_y], offsets)
            else:
                read_bands(original, doc, bands, columns, ys[valid_y], offsets)
        colors, alpha = preview_colors(doc, bands, icc)
        pixels[np.ix_(valid_y, valid_x, np.arange(3))] = colors
        pixels[np.ix_(valid_y, valid_x, [3])] = alpha
    result = io.BytesIO()
    Image.fromarray(pixels).save(result, format="PNG", compress_level=2)
    return result.getvalue()


def read_bands(source, doc, bands, columns, rows, offsets):
    for channel in range(doc.preview_channels):
        base = channel * doc.height
        for index, row in enumerate(rows):
            bands[index, :, channel] = read_samples(source, doc, base + int(row), columns, offsets)


def preview_colors(doc, bands, icc):
    colors = bands[:, :, :doc.color_channels]
    alpha = bands[:, :, -1:] if doc.alpha else 255
    if doc.alpha:
        # Photoshop stores the merged colors matted against white.
        opacity = alpha.astype(np.int32)
        unmatted = (colors.astype(np.int32) + opacity - 255) * 255
        colors = np.clip(unmatted // np.maximum(opacity, 1), 0, 255).astype(np.uint8)
    if icc:
        try:
            image = Image.fromarray(colors[:, :, 0] if doc.mode == 1 else colors)
            profile = ImageCms.ImageCmsProfile(io.BytesIO(icc))
            rgb = ImageCms.profileToProfile(image, profile, ImageCms.createProfile("sRGB"), outputMode="RGB")
            colors = np.asarray(rgb)
        except (OSError, ValueError, ImageCms.PyCMSError):
            pass
    return colors, alpha


if __name__ == "__main__":
    source, output, status = map(Path, sys.argv[1:4])
    prepare_zip(source, output, status, tuple(map(int, sys.argv[4:])) or None)
