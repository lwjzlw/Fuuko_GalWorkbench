#!/usr/bin/env python3
"""Inspect and convert RealLive/Siglus G00 images.

The G00 layout and LZ stream used here follow the MIT-licensed GARbro
implementation by morkt.  This script is a small Python decoder for local
inspection and batch conversion; it does not require Pillow.
"""

from __future__ import annotations

import argparse
import binascii
import json
import struct
import sys
import tempfile
import zlib
from dataclasses import asdict, dataclass
from pathlib import Path


class G00Error(Exception):
    """Raised when a G00 file cannot be parsed by this lightweight decoder."""


@dataclass
class G00Info:
    path: str
    type: int
    width: int
    height: int
    bpp: int
    size: int
    variant: str


@dataclass
class DecodedImage:
    info: G00Info
    mode: str
    pixels: bytes


def u16(data: bytes | bytearray, offset: int) -> int:
    return struct.unpack_from("<H", data, offset)[0]


def i16(data: bytes | bytearray, offset: int) -> int:
    return struct.unpack_from("<h", data, offset)[0]


def u32(data: bytes | bytearray, offset: int) -> int:
    return struct.unpack_from("<I", data, offset)[0]


def i32(data: bytes | bytearray, offset: int) -> int:
    return struct.unpack_from("<i", data, offset)[0]


def require_size(data: bytes | bytearray, offset: int, size: int, what: str) -> None:
    if offset < 0 or offset + size > len(data):
        raise G00Error(f"truncated {what} at 0x{offset:x}")


def read_info(path: Path) -> G00Info:
    size = path.stat().st_size
    with path.open("rb") as handle:
        data = handle.read(13)
    if len(data) < 5:
        raise G00Error("file is too small for a G00 header")
    image_type = data[0]
    width = u16(data, 1)
    height = u16(data, 3)
    if image_type > 3:
        raise G00Error(f"unsupported G00 type byte: {image_type}")
    if not width or not height or width > 0x8000 or height > 0x8000:
        raise G00Error(f"invalid dimensions: {width}x{height}")
    if image_type in {0, 1}:
        require_size(data, 5, 8, "packed stream header")
        packed_length = u32(data, 5)
        if packed_length + 5 != size:
            raise G00Error(f"packed length mismatch: header={packed_length}, file={size}")
    elif image_type == 2:
        require_size(data, 5, 4, "tile count")
        tile_count = i32(data, 5)
        if tile_count <= 0 or tile_count > 0x1000:
            raise G00Error(f"invalid tile count: {tile_count}")
    bpp = 8 if image_type == 1 else 24 if image_type == 0 else 32 if image_type == 2 else 24
    variant = {
        0: "true-color LZ",
        1: "indexed LZ",
        2: "composite/tiled LZ",
        3: "encrypted JPEG",
    }[image_type]
    return G00Info(str(path), image_type, width, height, bpp, size, variant)


def lz_decompress(data: bytes, offset: int, min_count: int, bytes_per_pixel: int, strict: bool = True) -> tuple[bytes, int]:
    require_size(data, offset, 8, "packed stream header")
    packed_total = u32(data, offset)
    output_size = u32(data, offset + 4)
    if output_size > 256 * 1024**2:
        raise G00Error(f"invalid or oversized unpacked stream: {output_size}")
    if packed_total < 8:
        raise G00Error(f"invalid packed size: {packed_total}")
    packed_size = packed_total - 8
    src = offset + 8
    end = src + packed_size
    if end > len(data):
        raise G00Error(f"packed stream exceeds file size: 0x{end:x} > 0x{len(data):x}")
    output = bytearray(output_size)
    dst = 0
    bits = 2
    while dst < output_size and src < end:
        bits >>= 1
        if bits == 1:
            bits = data[src] | 0x100
            src += 1
        if bits & 1:
            if src + bytes_per_pixel > end or dst + bytes_per_pixel > output_size:
                raise G00Error("literal run exceeds stream bounds")
            output[dst : dst + bytes_per_pixel] = data[src : src + bytes_per_pixel]
            src += bytes_per_pixel
            dst += bytes_per_pixel
        else:
            if src + 2 > end:
                raise G00Error("copy run is missing its offset")
            code = u16(data, src)
            src += 2
            count = ((code & 0xF) + min_count) * bytes_per_pixel
            distance = (code >> 4) * bytes_per_pixel
            if distance <= 0 or dst - distance < 0:
                raise G00Error(f"invalid LZ back-reference distance: {distance}")
            for _ in range(count):
                if dst >= output_size:
                    break
                output[dst] = output[dst - distance]
                dst += 1
    if dst != output_size and strict:
        raise G00Error(f"decompressed {dst} bytes, expected {output_size}")
    return bytes(output if strict else output[:dst]), src


def bgr_to_rgb(raw: bytes, expected_pixels: int) -> bytes:
    expected = expected_pixels * 3
    if len(raw) < expected:
        raise G00Error(f"not enough BGR data: {len(raw)} < {expected}")
    out = bytearray(expected)
    for src in range(0, expected, 3):
        dst = src
        out[dst] = raw[src + 2]
        out[dst + 1] = raw[src + 1]
        out[dst + 2] = raw[src]
    return bytes(out)


def bgra_to_rgba_into(src: bytes | bytearray, src_offset: int, dst: bytearray, dst_offset: int, pixels: int) -> None:
    for index in range(pixels):
        s = src_offset + index * 4
        d = dst_offset + index * 4
        dst[d] = src[s + 2]
        dst[d + 1] = src[s + 1]
        dst[d + 2] = src[s]
        dst[d + 3] = src[s + 3]


def decode_type0(path: Path, data: bytes, info: G00Info) -> DecodedImage:
    raw, _pos = lz_decompress(data, 5, min_count=1, bytes_per_pixel=3, strict=False)
    return DecodedImage(info, "RGB", bgr_to_rgb(raw, info.width * info.height))


def decode_type1(path: Path, data: bytes, info: G00Info) -> DecodedImage:
    raw, _pos = lz_decompress(data, 5, min_count=2, bytes_per_pixel=1)
    require_size(raw, 0, 2, "palette color count")
    colors = u16(raw, 0)
    palette_start = 2
    pixel_start = palette_start + colors * 4
    require_size(raw, palette_start, colors * 4, "palette")
    expected_pixels = info.width * info.height
    require_size(raw, pixel_start, expected_pixels, "indexed pixels")
    out = bytearray(expected_pixels * 4)
    palette = raw[palette_start:pixel_start]
    pixels = raw[pixel_start : pixel_start + expected_pixels]
    for index, color_index in enumerate(pixels):
        if color_index >= colors:
            raise G00Error(f"palette index {color_index} exceeds {colors} colors")
        p = color_index * 4
        d = index * 4
        out[d] = palette[p + 2]
        out[d + 1] = palette[p + 1]
        out[d + 2] = palette[p]
        out[d + 3] = palette[p + 3]
    return DecodedImage(info, "RGBA", bytes(out))


Tile = tuple[int, int, int, int]


def type2_tiles(data: bytes) -> tuple[bytes, list[Tile]]:
    tile_count = i32(data, 5)
    pos = 9
    tiles: list[tuple[int, int]] = []
    for _index in range(tile_count):
        require_size(data, pos, 0x18, "tile table")
        tile_x = i32(data, pos)
        tile_y = i32(data, pos + 4)
        tiles.append((tile_x, tile_y))
        pos += 0x18

    raw, _end = lz_decompress(data, pos, min_count=2, bytes_per_pixel=1)
    require_size(raw, 0, 4 + tile_count * 8, "tile offset table")
    if i32(raw, 0) != tile_count:
        raise G00Error("decompressed tile count does not match header")

    entries: list[Tile] = []
    table = 4
    for tile_x, tile_y in tiles:
        offset = u32(raw, table)
        length = i32(raw, table + 4)
        if length:
            if length < 0x74 or offset < 4 + tile_count * 8:
                raise G00Error("invalid tile offset or length")
            require_size(raw, offset, length, "tile payload")
            entries.append((tile_x, tile_y, offset, length))
        table += 8
    if not entries:
        raise G00Error("type-2 image contains no active frames")
    return raw, entries


def render_tiles(info: G00Info, raw: bytes, entries: list[Tile]) -> DecodedImage:
    output = bytearray(info.width * info.height * 4)
    rendered_tiles = 0
    for base_x, base_y, offset, length in entries:
        end = offset + length
        require_size(raw, offset, 4, "tile payload header")
        tile_type = u16(raw, offset)
        part_count = u16(raw, offset + 2)
        if tile_type != 1:
            raise G00Error(f"unsupported type-2 tile subtype: {tile_type}")
        cursor = offset + 4 + 0x70
        for _part in range(part_count):
            if cursor + 0x5C > end:
                raise G00Error("tile part header exceeds frame")
            part_x = u16(raw, cursor) + base_x
            part_y = u16(raw, cursor + 2) + base_y
            _unknown = i16(raw, cursor + 4)
            part_width = u16(raw, cursor + 6)
            part_height = u16(raw, cursor + 8)
            cursor += 0x5C
            if part_x < 0 or part_y < 0 or part_x + part_width > info.width or part_y + part_height > info.height:
                raise G00Error(f"tile part outside canvas: {part_x},{part_y} {part_width}x{part_height}")
            stride = part_width * 4
            if cursor + stride * part_height > end:
                raise G00Error("tile pixels exceed frame")
            for row in range(part_height):
                src = cursor + row * stride
                dst = ((part_y + row) * info.width + part_x) * 4
                bgra_to_rgba_into(raw, src, output, dst, part_width)
            cursor += stride * part_height
            rendered_tiles += 1

    if rendered_tiles == 0:
        raise G00Error("type-2 image did not contain any renderable tile parts")
    return DecodedImage(info, "RGBA", bytes(output))


def decode_type2(path: Path, data: bytes, info: G00Info) -> DecodedImage:
    return render_tiles(info, *type2_tiles(data))


def _image_data(path: Path, info: G00Info) -> bytes:
    if info.type not in (0, 1, 2):
        raise G00Error("only plain G00 types 0/1/2 are supported")
    if info.width * info.height > 64 * 1024**2 or info.size > 256 * 1024**2:
        raise G00Error("image exceeds the local decoder's size budget")
    return path.read_bytes()


def decode_g00(path: Path) -> DecodedImage:
    info = read_info(path)
    data = _image_data(path, info)
    if info.type == 0:
        return decode_type0(path, data, info)
    if info.type == 1:
        return decode_type1(path, data, info)
    return decode_type2(path, data, info)


def png_chunk(kind: bytes, payload: bytes) -> bytes:
    crc = binascii.crc32(kind)
    crc = binascii.crc32(payload, crc) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", crc)


def write_png(path: Path, width: int, height: int, mode: str, pixels: bytes,
              compress_level: int = 9, *, overwrite: bool = True) -> None:
    if mode == "RGB":
        color_type = 2
        bytes_per_pixel = 3
    elif mode == "RGBA":
        color_type = 6
        bytes_per_pixel = 4
    else:
        raise G00Error(f"unsupported PNG output mode: {mode}")
    stride = width * bytes_per_pixel
    expected = stride * height
    if len(pixels) != expected:
        raise G00Error(f"pixel data size mismatch: {len(pixels)} != {expected}")
    rows = bytearray()
    for row in range(height):
        rows.append(0)
        start = row * stride
        rows.extend(pixels[start : start + stride])
    ihdr = struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0)
    payload = (
        b"\x89PNG\r\n\x1a\n"
        + png_chunk(b"IHDR", ihdr)
        + png_chunk(b"IDAT", zlib.compress(rows, compress_level))
        + png_chunk(b"IEND", b"")
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    # A stopped batch can resume without mistaking a partial file for a finished PNG.
    handle = tempfile.NamedTemporaryFile(dir=path.parent, suffix=".part", delete=False)
    tmp = Path(handle.name)
    try:
        with handle:
            handle.write(payload)
        if overwrite:
            tmp.replace(path)
        elif sys.platform == "win32":
            tmp.rename(path)  # exclusive on Windows, including disks without hard links
        else:
            path.hardlink_to(tmp)  # atomic creation, never replaces an existing file
    finally:
        tmp.unlink(missing_ok=True)


def collect_files(paths: list[Path], recursive: bool, limit: int) -> list[Path]:
    result: list[Path] = []
    for path in paths:
        if path.is_dir():
            iterator = path.rglob("*.g00") if recursive else path.glob("*.g00")
            root = path.resolve()
            result.extend(sorted(item for item in iterator
                                 if not item.is_symlink() and item.is_file()
                                 and item.resolve().is_relative_to(root)))
        elif path.is_file():
            result.append(path)
    if limit:
        result = result[:limit]
    return result


def output_path_for(source: Path, out_dir: Path, base: Path | None, force_flat: bool) -> Path:
    if base and not force_flat:
        try:
            rel = source.resolve().relative_to(base.resolve())
            return out_dir / rel.with_suffix(".png")
        except ValueError:
            pass
    return out_dir / source.with_suffix(".png").name


def command_info(args: argparse.Namespace) -> int:
    rows = []
    exit_code = 0
    for path in collect_files(args.paths, args.recursive, args.limit):
        try:
            info = read_info(path)
            rows.append(asdict(info))
        except Exception as exc:
            exit_code = 1
            rows.append({"path": str(path), "error": str(exc)})
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    else:
        for row in rows:
            if "error" in row:
                print(f"failed\t{row['path']}\t{row['error']}")
            else:
                print(
                    f"{row['path']}\ttype={row['type']}\t{row['width']}x{row['height']}\t"
                    f"bpp={row['bpp']}\t{row['variant']}"
                )
    return exit_code


def _pending(target: Path, args: argparse.Namespace) -> bool:
    if not target.resolve().is_relative_to(args.out.resolve()):
        raise G00Error(f"target outside PNG directory: {target}")
    if not target.exists() or args.force:
        return True
    if args.skip_existing and target.is_file():
        with target.open("rb") as handle:
            if handle.read(8) == b"\x89PNG\r\n\x1a\n":
                handle.seek(-12, 2)
                if handle.read(12) == png_chunk(b"IEND", b""):
                    print(f"skipped\t{target}")
                    return False
        raise G00Error(f"incomplete PNG, preserved without overwriting: {target}")
    raise G00Error(f"output exists; pass --force to overwrite: {target}")


def _convert_one(source: Path, target: Path, args: argparse.Namespace) -> int:
    def save(path: Path, image: DecodedImage):
        write_png(path, image.info.width, image.info.height, image.mode, image.pixels,
                  args.compress_level, overwrite=args.force)
        print(f"converted\t{source}\t{path}")

    if args.all_frames:
        info = read_info(source)
        if info.type == 2:
            raw, entries = type2_tiles(_image_data(source, info))
            converted = 0
            for index, tile in enumerate(entries, 1):
                # Keep frames separate from the composite and similarly named files.
                frame = target.with_suffix(".frames") / f"{index:04d}.png"
                if _pending(frame, args):
                    save(frame, render_tiles(info, raw, [tile]))
                    converted += 1
            return converted
    if not _pending(target, args):
        return 0
    save(target, decode_g00(source))
    return 1


def command_convert(args: argparse.Namespace) -> int:
    if args.limit < 0:
        print("--limit must be a non-negative count", file=sys.stderr)
        return 1
    files = [p for p in collect_files(args.paths, args.recursive, 0)
             if p.suffix.lower() == ".g00" and p.name.casefold().startswith(args.prefix.casefold())]
    if not files:
        print("no .g00 files found", file=sys.stderr)
        return 1
    out_dir = args.out.resolve()
    base = args.base.resolve() if args.base else None
    if base is None and len(args.paths) == 1 and args.paths[0].is_dir():
        base = args.paths[0].resolve()
    failures = converted = processed = 0
    for source in files:
        if args.limit and processed >= args.limit:
            break
        try:
            target = output_path_for(source, out_dir, base, args.flat)
            count = _convert_one(source, target, args)
            if count:
                processed += 1
                converted += count
        except Exception as exc:
            failures += 1
            print(f"failed\t{source}\t{exc}", file=sys.stderr)
    print(f"PNG written: {converted}; failed sources: {failures}")
    return 1 if failures else 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    info = subparsers.add_parser("info", help="print G00 header information")
    info.add_argument("paths", nargs="+", type=Path)
    info.add_argument("--recursive", action="store_true")
    info.add_argument("--limit", type=int, default=0)
    info.add_argument("--json", action="store_true")
    info.set_defaults(func=command_info)

    convert = subparsers.add_parser("convert", help="convert G00 files to PNG")
    convert.add_argument("paths", nargs="+", type=Path)
    convert.add_argument("--out", type=Path, required=True)
    convert.add_argument("--base", type=Path, help="base directory used to preserve relative paths")
    convert.add_argument("--recursive", action="store_true")
    convert.add_argument("--limit", type=int, default=0)
    convert.add_argument("--flat", action="store_true", help="do not preserve relative paths")
    convert.add_argument("--prefix", default="", help="literal filename prefix, ignoring case")
    convert.add_argument("--all-frames", action="store_true", help="write each active type-2 frame")
    convert.add_argument("--compress-level", type=int, choices=range(10), default=9)
    existing = convert.add_mutually_exclusive_group()
    existing.add_argument("--force", action="store_true")
    existing.add_argument("--skip-existing", "--resume", action="store_true")
    convert.set_defaults(func=command_convert)
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
