"""Synthetic names, G00 geometry and simulated metadata. No live library."""
from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path
import stat
import struct
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_resources as resources


def literals(raw, unit=1):
    stride = 8 * unit
    packed = b"".join(b"\xff" + raw[i:i+stride] for i in range(0, len(raw), stride))
    return struct.pack("<II", len(packed) + 8, len(raw)) + packed


def frame_fixture(height=1, parts=1):
    # An empty slot then red at x=1 and blue at x=0. A composite would include both.
    header = struct.pack("<BHHI", 2, 2, height, 3)
    header += b"".join(struct.pack("<ii16x", x, 0) for x in (0, 1, 0))
    part = struct.pack("<HH112x", 1, parts) + struct.pack("<HHhHH82x", 0, 0, 0, 1, 1)
    red = part + b"\x00\x00\xff\xff"
    blue = part + b"\xff\x00\x00\xff"
    offsets = struct.pack("<I6I", 3, 0, 0, 28, len(red), 28 + len(red), len(blue))
    return header + literals(offsets + red + blue)


class ResourceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="gal-resources-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "作品"
        self.root.mkdir()

    def file(self, relative):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        return path

    def test_picker_reads_only_metadata_and_keeps_original_contract(self):
        for name in ("Game.ExE", "logo.G00", "Data/本編.xP3", "Data/voice.PAC",
                     "Game.dll", "Extra/readme.txt", ".git/no.exe", "Runtime/skip.g00"):
            self.file(name)
        with patch("builtins.open", side_effect=AssertionError("opened file")), \
                patch("io.open", side_effect=AssertionError("opened file")):
            result = resources.list_resources(self.root)
            resources.validate_source("kinetic_extract", self.root, self.root / "Game.ExE")
        self.assertEqual(set(result), {"files", "truncated"})
        self.assertFalse(result["truncated"])
        self.assertCountEqual(result["files"], [
            dict(path="Game.ExE", ext=".exe", size=0), dict(path="logo.G00", ext=".g00", size=0),
            dict(path="Data/本編.xP3", ext=".xp3", size=0), dict(path="Data/voice.PAC", ext=".pac", size=0),
        ])

    def test_tool_accepts_only_its_declared_format(self):
        valid = {
            "g00_decode": "picture.G00", "g00_view": "picture.G00",
            "kirikiri_xp3": "text.xp3", "kirikiri_extract": "text.xp3",
            "kirikiri_parse": "text.xp3", "kinetic_extract": "Kinetic.exe",
            "crass_extract": "main.ARC",
        }
        for action, name in valid.items():
            with self.subTest(action=action):
                resources.validate_source(action, self.root, self.file(name))
                for bad in ("asset.dll", "shortcut.lnk", "image.g00.exe", "game.cmd",
                            "SiglusExtract.EXE", "KrkrExtract.exe", "setup.exe", "Tool.bat"):
                    if action == "kinetic_extract" and bad == "image.g00.exe":
                        continue  # A renamed executable still has an executable extension.
                    with self.assertRaises(ValueError, msg=bad):
                        resources.validate_source(action, self.root, self.file(bad))
        for action, bad in (("g00_decode", "text.xp3"), ("crass_extract", "image.g00"),
                            ("kirikiri_xp3", "file.dat"), ("kinetic_extract", "text.xp3"),
                            ("unknown", "text.xp3")):
            with self.assertRaises(ValueError):
                resources.validate_source(action, self.root, self.file(bad))

    def test_only_g00_conversion_accepts_directories(self):
        pictures = self.root / "g00"
        pictures.mkdir()
        for source in (self.root, pictures):
            resources.validate_source("g00_decode", self.root, source)
            for action in ("g00_view", "crass_extract", "kinetic_extract", "kirikiri_parse"):
                with self.assertRaises(ValueError):
                    resources.validate_source(action, self.root, source)

    def test_rejects_missing_relative_escape_and_stream(self):
        self.file("img.g00")
        outside = self.root.parent / "outside.g00"
        outside.touch()
        for path in (Path("img.g00"), outside, self.root / ".." / outside.name, self.root / "missing.g00",
                     self.root / "img.g00:stream.g00", self.root / "file.g00 "):
            with self.assertRaises(ValueError):
                resources.validate_source("g00_decode", self.root, path)
        with self.assertRaises(ValueError):
            resources.list_resources(self.root / "missing")
        with self.assertRaises(ValueError):
            resources.list_resources(Path("relative"))

    def test_source_and_all_ancestors_checked_before_any_link_is_followed(self):
        source = self.file("sub/picture.g00")
        real = Path.lstat
        for linked in (self.root, source.parent, source):
            def simulated(path):
                if path == linked:
                    return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400)
                if linked in path.parents:
                    self.fail("descended through a reparse point")
                return real(path)
            with self.subTest(linked=linked), patch.object(Path, "lstat", simulated):
                with self.assertRaisesRegex(ValueError, "重解析点"):
                    resources.validate_source("g00_decode", self.root, source)

    def test_metadata_skips_junctions_file_links_and_symlinks(self):
        entries = []
        for name, mode, flags in (("linked", stat.S_IFDIR, 0x400), ("image.g00", stat.S_IFREG, 0x400),
                                  ("script.xp3", stat.S_IFLNK, 0)):
            info = SimpleNamespace(st_mode=mode, st_file_attributes=flags, st_size=9)
            entries.append(SimpleNamespace(name=name, stat=Mock(return_value=info)))
        with patch.object(resources.os, "scandir", return_value=nullcontext(entries)) as scan:
            result = resources.list_resources(self.root)
            scan.assert_called_once_with(self.root)
        self.assertEqual(result, {"files": [], "truncated": False})
        for entry in entries:
            entry.stat.assert_called_once_with(follow_symlinks=False)

    def test_limits_apply_even_to_empty_directories_and_unmatched_files(self):
        for name in ("a", "b", "c"):
            (self.root / name).mkdir()
        with patch.object(resources, "MAX_DIRECTORIES", 2):
            self.assertTrue(resources.list_resources(self.root)["truncated"])
        with patch.object(resources.time, "monotonic", side_effect=[0, 0, 1, 100]):
            self.assertTrue(resources.list_resources(self.root)["truncated"])
        self.file("ignore.txt")
        with patch.object(resources, "MAX_FILES", 1):
            self.assertTrue(resources.list_resources(self.root)["truncated"])
        self.file("a.g00")
        self.file("b.g00")
        with patch.object(resources, "MAX_RESULTS", 1):
            result = resources.list_resources(self.root)
        self.assertTrue(result["truncated"])
        self.assertEqual(len(result["files"]), 1)

    def test_explicit_preview_keeps_canvas_and_first_frame_without_external_programs(self):
        samples = [
            (struct.pack("<BHH", 0, 1, 1) + literals(b"\x03\x02\x01", 3), 1, b"\x01\x02\x03"),
            (struct.pack("<BHH", 1, 1, 1) + literals(b"\x01\x00\x03\x02\x01\x80\x00"), 1,
             b"\x01\x02\x03\x80"),
            (frame_fixture(), 2, bytes(4) + b"\xff\x00\x00\xff"),
        ]
        for n, (fixture, width, expected) in enumerate(samples):
            with self.subTest(image_type=n), patch("subprocess.Popen", side_effect=AssertionError("external")):
                source = self.file("案内.G00")
                source.write_bytes(fixture)
                out = self.root.parent / "预览" / str(n)
                result = resources.convert_image(self.root, source, out)
                self.assertEqual(result, {"file": str(out / "案内.png")})
                png = Path(result["file"]).read_bytes()
                self.assertEqual(struct.unpack_from(">II", png, 16), (width, 1))
                size, tag = struct.unpack_from(">I4s", png, 33)
                self.assertEqual(tag, b"IDAT")
                self.assertEqual(zlib.decompress(png[41:41+size]), b"\x00" + expected)
                self.assertEqual(source.read_bytes(), fixture)
                self.assertEqual(len(list(out.iterdir())), 1)

    def test_preview_rejects_oversize_truncated_and_unsupported_without_output(self):
        source = self.file("test.g00")
        out = self.root.parent / "预览"
        for bad in (b"bad", struct.pack("<BHH", 3, 1, 1), struct.pack("<BHHI", 2, 1, 1, 1),
                    struct.pack("<BHH", 0, 5000, 5000) + literals(b"abc", 3),
                    struct.pack("<BHHII", 1, 1, 1, 8, resources._MAX_STREAM_BYTES + 1)):
            source.write_bytes(bad)
            with self.assertRaises(ValueError):
                resources.convert_image(self.root, source, out)
        source.write_bytes(frame_fixture())
        with patch.object(resources, "_MAX_IMAGE_BYTES", 8), \
                patch.object(resources, "_decoder", side_effect=AssertionError("read oversized file")), \
                self.assertRaises(ValueError):
            resources.convert_image(self.root, source, out)
        self.assertFalse(out.exists())

    def test_preview_bounds_per_frame_work_and_rejects_overlap(self):
        source = self.file("image.g00")
        source.write_bytes(frame_fixture(height=1024, parts=65535))
        out = self.root.parent / "target"
        with self.assertRaisesRegex(ValueError, "分块过多"):
            resources.convert_image(self.root, source, out)
        with resources._IMAGE_LOCK, self.assertRaisesRegex(ValueError, "稍后再试"):
            resources.convert_image(self.root, source, out)
        self.assertFalse(out.exists())

    def test_preview_rejects_overwrites_game_writes_and_false_success(self):
        source = self.file("one.g00")
        source.write_bytes(frame_fixture())
        out = self.root.parent / "target"
        out.mkdir()
        existing = out / "one.png"
        existing.write_bytes(b"previous")
        for dest in (out, self.root / "album"):
            with self.assertRaises(ValueError):
                resources.convert_image(self.root, source, dest)
        self.assertEqual(existing.read_bytes(), b"previous")
        self.assertFalse((self.root / "album").exists())
        with patch.object(resources._decoder(), "write_png", return_value=None), self.assertRaises(ValueError):
            resources.convert_image(self.root, source, out / "missing")
        with patch.object(resources, "_decoder", side_effect=AssertionError("invalid source was accepted")):
            for invalid in (self.root, self.file("unrelated.exe")):
                with self.assertRaises(ValueError):
                    resources.convert_image(self.root, invalid, out)


if __name__ == "__main__":
    unittest.main()
