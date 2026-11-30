"""Seek over PSD/PSB layer pixels and index the metadata needed by the viewer."""

import io
import math
import os
import struct
from dataclasses import dataclass
from pathlib import Path


class FormatError(ValueError):
    pass


MAX_METADATA_BLOCK = 1024 * 1024
LARGE_TAGS = set(b"LMsk Lr16 Lr32 Layr Mt16 Mt32 Mtrn Alph FMsk lnk2 lnk3 lnkE "
                 b"FXid FEid FELS PxSD pths extn cinf artd".split())
ARTBOARD_TAGS = (b"artb", b"artd", b"abdd")
TAG_SIGNATURES = (b"8BIM", b"8B64")


class Reader:
    def __init__(self, stream, end):
        self.stream = stream
        self.end = end

    @property
    def pos(self):
        return self.stream.tell()

    def seek(self, position):
        if not 0 <= position <= self.end:
            raise FormatError("文件区段超出边界")
        self.stream.seek(position)

    def skip(self, size):
        self.seek(self.pos + size)

    def read(self, size):
        if size < 0 or self.pos + size > self.end:
            raise FormatError("文件区段不完整")
        value = self.stream.read(size)
        if len(value) != size:
            raise FormatError("读取时文件已截断")
        return value

    def unpack(self, fmt):
        return struct.unpack(">" + fmt, self.read(struct.calcsize(">" + fmt)))

    def number(self, fmt):
        return self.unpack(fmt)[0]

    def block(self, fmt="I"):
        size = self.number(fmt)
        end = self.pos + size
        if end > self.end:
            raise FormatError("文件区段长度无效")
        return Reader(self.stream, end)

    def text(self):
        size = self.number("I") * 2
        if size > MAX_METADATA_BLOCK:
            raise FormatError("字符串过长")
        return self.read(size).decode("utf-16-be", errors="replace").rstrip("\0")

    def identifier(self):
        size = self.number("I") or 4
        if size > 4096:
            raise FormatError("描述符键过长")
        return self.read(size)


@dataclass(frozen=True)
class Artboard:
    name: str
    left: int
    top: int
    right: int
    bottom: int
    layer_id: int = None

    @property
    def width(self):
        return self.right - self.left

    @property
    def height(self):
        return self.bottom - self.top


@dataclass
class Document:
    path: Path
    size: int
    mtime_ns: int
    version: int
    width: int
    height: int
    channels: int
    depth: int
    mode: int
    compression: int
    data_offset: int
    alpha: bool
    artboards: list
    thumbnail: tuple
    icc: tuple
    problem: str
    warning: str

    @property
    def row_bytes(self):
        return self.width * (self.depth // 8)

    @property
    def color_channels(self):
        return 3 if self.mode == 3 else 1

    @property
    def preview_channels(self):
        return self.color_channels + self.alpha

    def check_source(self, source):
        stat = os.fstat(source.fileno())
        if stat.st_size != self.size or stat.st_mtime_ns != self.mtime_ns:
            raise FormatError("源文件已变化，请重新扫描文件夹")


def tags(reader, version, padding):
    while reader.end - reader.pos >= 12:
        signature, key = reader.unpack("4s4s")
        if signature not in TAG_SIGNATURES:
            return
        long_length = version == 2 and (signature == b"8B64" or key in LARGE_TAGS)
        data = reader.block("Q" if long_length else "I")
        size = data.end - data.pos
        yield key, data, size
        reader.seek(data.end)
        if padding == 4:
            gap = (-size) % 4
            if gap and reader.pos + gap <= reader.end:
                reader.skip(gap)
        elif size % 2 and reader.pos + 4 <= reader.end:
            position = reader.pos
            signature = reader.read(4)
            zero_padding = signature.startswith(b"\x008B")
            reader.seek(position + int(zero_padding))


def descriptor(reader, depth=0, find_rectangle=False):
    if depth > 12:
        raise FormatError("画板描述符嵌套过深")
    reader.text()
    reader.identifier()
    count = reader.number("I")
    if count > 4096:
        raise FormatError("画板描述符项目过多")
    fields = {}
    for _ in range(count):
        key = reader.identifier()
        kind = reader.read(4)
        value = descriptor_value(reader, kind, depth)
        if find_rectangle and key == b"artboardRect" and isinstance(value, dict):
            return value
        if key in (b"Top ", b"Left", b"Btom", b"Rght"):
            fields[key] = value
    return fields


def descriptor_value(reader, kind, depth):
    if depth > 12:
        raise FormatError("画板描述符嵌套过深")
    if kind in (b"Objc", b"GlbO"):
        return descriptor(reader, depth + 1)
    if kind == b"VlLs":
        count = reader.number("I")
        if count > 4096:
            raise FormatError("画板描述符列表过长")
        for _ in range(count):
            descriptor_value(reader, reader.read(4), depth + 1)
    elif kind == b"doub":
        return reader.number("d")
    elif kind == b"long":
        return reader.number("i")
    elif kind == b"comp":
        return reader.number("q")
    elif kind in (b"UntF", b"UnFl"):
        reader.skip(4)
        return reader.number("d" if kind == b"UntF" else "f")
    elif kind == b"bool":
        reader.skip(1)
    elif kind == b"TEXT":
        reader.text()
    elif kind == b"enum":
        reader.identifier()
        reader.identifier()
    elif kind in (b"tdta", b"alis", b"Pth "):
        reader.skip(reader.number("I"))
    else:
        raise FormatError("无法读取画板描述符类型 " + repr(kind))
    return None


def read_rectangle(reader):
    if reader.number("I") != 16:
        raise FormatError("无法识别画板描述符版本")
    fields = descriptor(reader, find_rectangle=True)
    coordinates = [fields.get(k) for k in (b"Left", b"Top ", b"Rght", b"Btom")]
    if any(not isinstance(value, (int, float)) or not math.isfinite(value)
           or abs(value) > 10_000_000 for value in coordinates):
        raise FormatError("画板坐标无效")
    left, top = map(math.floor, coordinates[:2])
    right, bottom = map(math.ceil, coordinates[2:])
    if not (0 < right - left <= 300_000 and 0 < bottom - top <= 300_000):
        raise FormatError("画板尺寸无效")
    return left, top, right, bottom


def read_layers(reader, version):
    if reader.end - reader.pos < 2:
        return [], False, 0
    count = reader.number("h")
    boards = []
    failed = 0
    for _ in range(abs(count)):
        reader.skip(16)
        channels = reader.number("H")
        if channels > 64:
            raise FormatError("图层通道数无效")
        reader.skip(channels * (6 if version == 1 else 10) + 12)
        extra = reader.block()
        for _ in range(2):
            extra.seek(extra.block().end)
        length = extra.number("B")
        name = extra.read(length).decode("mac_roman", errors="replace")
        extra.skip((-(length + 1)) % 4)
        rectangle = None
        layer_id = None
        malformed = False
        for key, data, size in tags(extra, version, padding=1):
            if key == b"luni" and size <= MAX_METADATA_BLOCK:
                try:
                    name = data.text() or name
                except FormatError:
                    pass
            if key == b"lyid" and size == 4:
                layer_id = data.number("I") or None
            if key in ARTBOARD_TAGS and rectangle is None:
                try:
                    rectangle = read_rectangle(data)
                except FormatError:
                    malformed = True
        if rectangle:
            boards.append(Artboard(name or "未命名画板", *rectangle, layer_id))
        elif malformed:
            failed += 1
        reader.seek(extra.end)
    return boards, count < 0, failed


def image_resources(reader):
    real_merged = None
    thumbnail = None
    icc = None
    while reader.end - reader.pos >= 12:
        signature, key, length = reader.unpack("4sHB")
        if signature not in (b"8BIM", b"MeSa"):
            break
        reader.skip(length + (-(length + 1)) % 2)
        resource = reader.block()
        start = resource.pos
        size = resource.end - start
        if key == 1057 and size >= 5:
            resource.skip(4)
            real_merged = bool(resource.number("B"))
        if key == 1039 and 0 < size <= MAX_METADATA_BLOCK:
            icc = (start, size)
        if key in (1033, 1036) and 28 < size <= MAX_METADATA_BLOCK:
            fmt, width, height, _, _, jpeg_size, _, _ = resource.unpack("6I2H")
            if fmt == 1 and 0 < jpeg_size <= size - 28 and 0 < width * height <= 1_048_576:
                thumbnail = start + 28, jpeg_size
        reader.seek(resource.end + size % 2)
    return real_merged, thumbnail, icc


def parse_document(path):
    with path.open("rb") as stream:
        stat = os.fstat(stream.fileno())
        reader = Reader(stream, stat.st_size)
        magic, version, _, channels, height, width, depth, mode = reader.unpack("4sH6sHIIHH")
        limit = 30_000 if version == 1 else 300_000
        if (magic != b"8BPS" or version not in (1, 2) or not 1 <= channels <= 56
                or not (0 < width <= limit and 0 < height <= limit)):
            raise FormatError("PSD／PSB 文件头无效")
        reader.seek(reader.block().end)
        resources = reader.block()
        real_merged, thumbnail, icc = image_resources(resources)
        reader.seek(resources.end)
        length_format = "I" if version == 1 else "Q"
        section = reader.block(length_format)
        boards = []
        alpha = False
        failed = 0
        if section.end - section.pos >= struct.calcsize(">" + length_format):
            layers = section.block(length_format)
            boards, alpha, failed = read_layers(layers, version)
            section.seek(layers.end)
            if section.end - section.pos >= 4:
                section.seek(section.block().end)
            for key, data, _ in tags(section, version, padding=4):
                if key in (b"Mtrn", b"Mt16", b"Mt32"):
                    alpha = True
                if key in (b"Layr", b"Lr16", b"Lr32") and not boards:
                    boards, layer_alpha, extra_failed = read_layers(data, version)
                    alpha |= layer_alpha
                    failed += extra_failed
        reader.seek(section.end)
        compression = reader.number("H") if reader.end - reader.pos >= 2 else -1
        problem = ""
        if real_merged is False or compression == -1:
            problem = "文件未保存可用的合成预览"
        elif compression not in (0, 1, 2, 3):
            problem = "无法识别合成预览的压缩方式"
        elif mode not in (1, 3) or depth not in (8, 16, 32) or channels < (3 if mode == 3 else 1):
            problem = "此版本支持 8／16／32 位 RGB 和灰度合成预览"
        elif compression == 0 and reader.end - reader.pos < (width * depth // 8) * height * channels:
            raise FormatError("RAW 合成图数据不完整")
        elif compression == 1 and reader.end - reader.pos < (2 if version == 1 else 4) * height * channels:
            raise FormatError("RLE 合成图行索引不完整")
        if failed and not boards and not problem:
            problem = "没有可读取的画板坐标"
        warning = f"{failed} 个画板的坐标无法读取" if failed and boards else ""
        if not boards and not failed:
            boards = [Artboard("整张文档", 0, 0, width, height)]
        color_channels = 3 if mode == 3 else 1
        return Document(
            path, stat.st_size, stat.st_mtime_ns, version, width, height, channels, depth, mode,
            compression, reader.pos, alpha and channels > color_channels, boards, thumbnail, icc, problem, warning,
        )
