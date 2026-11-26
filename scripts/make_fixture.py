"""Create a synthetic two-artboard PSD/PSB without ever allocating the full image."""

import argparse
import struct
import zlib
from pathlib import Path

import numpy as np


def pack(fmt, *values):
    return struct.pack(">" + fmt, *values)


def unicode_string(value):
    data = value.encode("utf-16-be")
    return pack("I", len(data) // 2) + data


def identifier(value):
    return pack("I", 0 if len(value) == 4 else len(value)) + value


def descriptor(class_id, fields):
    data = unicode_string("") + identifier(class_id) + pack("I", len(fields))
    return data + b"".join(identifier(key) + kind + value for key, kind, value in fields)


def tag(key, payload):
    return b"8BIM" + key + pack("I", len(payload)) + payload


def artboard(name, rect):
    left, top, right, bottom = rect
    rectangle = descriptor(b"classFloatRect", [
        (key, b"doub", pack("d", value))
        for key, value in zip((b"Top ", b"Left", b"Btom", b"Rght"), (top, left, bottom, right))
    ])
    data = pack("II", 0, 0) + b"\x00" * 4
    data += tag(b"luni", unicode_string(name))
    data += tag(b"artb", pack("I", 16) + descriptor(b"artboard", [(b"artboardRect", b"Objc", rectangle)]))
    return pack("4iH4s4sBBBBI", top, left, bottom, right, 0, b"8BIM", b"norm", 255, 0, 0, 0, len(data)) + data


def write_metadata(stream, width, height, version, compression, missing):
    gap = max(2, width // 48)
    midpoint = width // 2
    layer_info = pack("h", 2) + artboard("画板 A", (0, 0, midpoint - gap, height))
    layer_info += artboard("画板 B", (midpoint + gap, 0, width, height))
    if len(layer_info) % 2:
        layer_info += b"\x00"
    length_format = "I" if version == 1 else "Q"
    section = pack(length_format, len(layer_info)) + layer_info + pack("I", 0)
    resources = b"8BIM" + pack("H", 1057) + b"\x00\x00" + pack("IIB", 5, 1, not missing) + b"\x00"
    stream.write(pack("4sH6sHIIHHII", b"8BPS", version, b"", 3, height, width, 8, 3, 0, len(resources)))
    stream.write(resources)
    stream.write(pack(length_format, len(section)) + section + pack("H", compression))


def write_pixels(stream, width, height, compression, noise):
    columns = np.arange(width, dtype=np.int32)[None, :]
    rng = np.random.default_rng(13444)
    vertical_noise = height - int(height * noise)
    stripe = max(1, 1048576 // width)
    codec = zlib.compressobj(level=1) if compression in (2, 3) else None
    for channel in range(3):
        for top in range(0, height, stripe):
            bottom = min(top + stripe, height)
            rows = np.arange(top, bottom, dtype=np.int32)[:, None]
            check = (columns // max(1, width // 18) + rows // max(1, height // 16)) % 2
            band = (38 + channel * 47 + check * 22 + columns * 64 // width + rows * 46 // height).astype(np.uint8)
            if bottom > vertical_noise:
                first = max(0, vertical_noise - top)
                band[first:] = rng.integers(0, 256, (bottom - top - first, width), dtype=np.uint8)
            if compression == 3:
                band[:, 1:] = band[:, 1:] - band[:, :-1]
            data = band.tobytes()
            stream.write(codec.compress(data) if codec else data)
    if codec:
        stream.write(codec.flush())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", type=Path)
    parser.add_argument("--width", type=int, default=32768)
    parser.add_argument("--height", type=int, default=32768)
    parser.add_argument("--codec", choices=["raw", "zip", "prediction"], default="zip")
    parser.add_argument("--noise", type=float, default=0.125, help="fraction of rows with detail-rich random pixels")
    parser.add_argument("--missing", action="store_true")
    args = parser.parse_args()
    version = 1 if args.file.suffix.lower() == ".psd" else 2
    limit = 30_000 if version == 1 else 300_000
    if not (16 <= args.width <= limit and 1 <= args.height <= limit and 0 <= args.noise <= 1):
        parser.error("invalid dimensions or noise")
    args.file.parent.mkdir(parents=True, exist_ok=True)
    compression = {"raw": 0, "zip": 2, "prediction": 3}[args.codec]
    with args.file.open("wb") as stream:
        write_metadata(stream, args.width, args.height, version, compression, args.missing)
        if not args.missing:
            write_pixels(stream, args.width, args.height, compression, args.noise)
    print(f"{args.file} | {args.file.stat().st_size:,} bytes on disk | {args.width * args.height * 3:,} bytes of RGB")


if __name__ == "__main__":
    main()
