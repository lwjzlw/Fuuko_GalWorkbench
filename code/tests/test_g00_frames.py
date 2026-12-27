"""Synthetic geometry fixtures only. No game library, game program or external decoder."""
from __future__ import annotations

import io
import struct
import sys
import tempfile
import unittest
import zlib
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]),
                                str(Path(__file__).resolve().parents[2] / "GALtest" / "tools"), *sys.path]):
    import g00_tool as g00
    import g00_workbench as workbench


def literal_stream(raw: bytes, unit=1) -> bytes:
    step = 8 * unit
    packed = b"".join(b"\xff" + raw[i:i + step] for i in range(0, len(raw), step))
    return struct.pack("<II", len(packed) + 8, len(raw)) + packed


def two_points(*, x=1, truncate=0, empty=False) -> bytes:
    # Two 1x1 points, red and half-alpha blue, with an empty entry in between.
    header = struct.pack("<BHHI", 2, 2, 1, 3)
    header += b"".join(struct.pack("<ii16x", left, 0) for left in (0, 0, x))
    frame = struct.pack("<HH112x", 1, 1) + struct.pack("<HHhHH82x", 0, 0, 0, 1, 1)
    red = frame + bytes([0, 0, 255, 255])
    blue = frame + bytes([255, 0, 0, 128])
    size = 0 if empty else len(red)
    offset = 4 + 3 * 8
    raw = struct.pack("<I6I", 3, offset, size - truncate, 0, 0, offset + len(red), size)
    return header + literal_stream(raw + red + blue)


def pixels(path: Path) -> bytes:
    data = path.read_bytes()
    if not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise AssertionError("missing PNG signature")
    cursor = 8
    while cursor + 12 <= len(data):
        size, tag = struct.unpack_from(">I4s", data, cursor)
        if tag == b"IDAT":
            scanline = zlib.decompress(data[cursor + 8:cursor + 8 + size])
            if scanline[0] != 0:
                raise AssertionError("fixture expects no PNG row filter")
            return scanline[1:]
        cursor += size + 12
    raise AssertionError("missing IDAT")


class G00FrameTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.input = self.base / "input"
        self.input.mkdir()
        self.out = self.base / "png"
        self.red = bytes([255, 0, 0, 255])
        self.blue = bytes([0, 0, 255, 128])
        self.clear = bytes(4)

    def decode(self, *options):
        args = g00.build_parser().parse_args([
            "convert", str(self.input), "--recursive", "--out", str(self.out), *options])
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            return args.func(args)

    def test_default_composite_and_independent_frames(self):
        source = self.input / "空.g00"
        source.write_bytes(two_points())
        self.assertEqual(self.decode(), 0)
        self.assertEqual(pixels(self.out / "空.png"), self.red + self.blue)
        self.assertEqual(self.decode("--all-frames", "--compress-level", "1"), 0)
        sequence = self.out / "空.frames"
        self.assertEqual(pixels(sequence / "0001.png"), self.red + self.clear)
        self.assertEqual(pixels(sequence / "0002.png"), self.clear + self.blue)
        self.assertEqual(len(list(sequence.iterdir())), 2)
        self.assertEqual(source.read_bytes(), two_points())

    def test_resume_missing_frame_and_literal_prefix(self):
        for name in ("bg[1]", "bg1"):
            (self.input / f"{name}.g00").write_bytes(two_points())
        sequence = self.out / "bg[1].frames"
        sequence.mkdir(parents=True)
        first = sequence / "0001.png"
        g00.write_png(first, 2, 1, "RGBA", self.blue + self.red)
        original = first.read_bytes()
        self.assertEqual(self.decode("--all-frames", "--resume", "--prefix", "BG[1]"), 0)
        self.assertEqual(first.read_bytes(), original)
        self.assertEqual(pixels(sequence / "0002.png"), self.clear + self.blue)
        self.assertFalse((self.out / "bg1.frames").exists())
        self.assertFalse(list(self.out.rglob("*.part")))

    def test_resume_limit_counts_pending_files_and_keeps_directory_structure(self):
        for name in ("a", "b"):
            (self.input / name).mkdir()
            (self.input / name / "dot.g00").write_bytes(two_points())
        opts = ["--skip-existing", "--limit", "1"]
        self.assertEqual(self.decode(*opts), 0)
        self.assertTrue((self.out / "a/dot.png").is_file())
        self.assertFalse((self.out / "b/dot.png").exists())
        self.assertEqual(self.decode(*opts), 0)
        self.assertEqual(pixels(self.out / "b/dot.png"), self.red + self.blue)
        with patch.object(g00, "decode_g00", side_effect=AssertionError("already complete")):
            self.assertEqual(self.decode(*opts), 0)

    def test_type_zero_and_palette_stay_single_images(self):
        (self.input / "rgb.g00").write_bytes(struct.pack("<BHH", 0, 1, 1) + literal_stream(b"\x03\x02\x01", 3))
        palette = struct.pack("<H", 1) + b"\x03\x02\x01\x80\x00"
        (self.input / "palette.g00").write_bytes(struct.pack("<BHH", 1, 1, 1) + literal_stream(palette))
        self.assertEqual(self.decode("--all-frames"), 0)
        self.assertEqual(pixels(self.out / "rgb.png"), b"\x01\x02\x03")
        self.assertEqual(pixels(self.out / "palette.png"), b"\x01\x02\x03\x80")

    def test_invalid_frame_bounds_and_incomplete_png_are_reported(self):
        source = self.input / "bad.g00"
        for options in (dict(x=2), dict(truncate=1), dict(empty=True)):
            source.write_bytes(two_points(**options))
            with self.subTest(options=options):
                self.assertEqual(self.decode("--force"), 1)
                self.assertFalse((self.out / "bad.png").exists())
        source.write_bytes(two_points())
        self.out.mkdir(exist_ok=True)
        partial = self.out / "bad.png"
        partial.write_bytes(b"not finished")
        self.assertEqual(self.decode("--skip-existing"), 1)
        self.assertEqual(partial.read_bytes(), b"not finished")
        self.assertEqual(self.decode("--prefix", "not_found"), 1)

    def test_workbench_entry_uses_local_decoder_only(self):
        (self.input / "stars.g00").write_bytes(two_points())
        parser = workbench.build_parser()
        args = parser.parse_args(["--game-root", str(self.input), "--display-name", "dots",
                                  "convert", "--all", "--out", str(self.out), "--all-frames",
                                  "--prefix", "ST", "--skip-existing", "--no-external-fallback"])
        with (patch.object(workbench, "ANALYSIS_ROOT", self.base / "logs"),
              patch.object(workbench, "run_g00lib", side_effect=AssertionError("unexpected binary")),
              redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO())):
            self.assertEqual(args.func(args), 0)
            self.assertEqual(pixels(self.out / "stars.frames/0002.png"), self.clear + self.blue)
            args.prefix = "missing"
            self.assertEqual(args.func(args), 1)
        logs = list((self.base / "logs").rglob("g00_convert_log.md"))
        self.assertEqual(len(logs), 1)
        self.assertIn("exit: `1`", logs[0].read_text(encoding="utf-8"))
