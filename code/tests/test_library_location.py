"""Tools kept outside the game library find it through a setting plus marker."""
from __future__ import annotations

import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import tool_paths  # noqa: E402

WORKSPACE = "11111111-2222-3333-4444-555555555555"


class LibraryLocationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name)
        self.tools = self.base / "Workbench" / "GalWorkbench"
        (self.tools / "resources").mkdir(parents=True)
        self.write(self.tools / "resources" / "gal_workspace.json",
                   {"app": "gal-workbench", "workspace_id": WORKSPACE})

    def tearDown(self):
        self.temp.cleanup()

    @staticmethod
    def write(path: Path, value: dict):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8")

    def make_library(self, root: Path, workspace: str = WORKSPACE) -> Path:
        root.mkdir(parents=True, exist_ok=True)
        self.write(root / tool_paths.LIBRARY_MARKER_NAME, {"app": "gal-library", "workspace_id": workspace})
        return root

    def configure(self, library_root: Path):
        self.write(self.tools / "resources" / tool_paths.LIBRARY_LOCATION_FILE, {"library_root": str(library_root)})

    def test_legacy_layout_keeps_parent_root(self):
        legacy = self.base / "Gal" / "00_tools"
        legacy.mkdir(parents=True)
        self.assertEqual(tool_paths.library_root_for(legacy), self.base / "Gal")

    def test_without_setting_tools_dir_is_root(self):
        self.assertEqual(tool_paths.library_root_for(self.tools), self.tools)

    def test_configured_library_with_marker(self):
        library = self.make_library(self.base / "E" / "Gal")
        self.configure(library)
        self.assertEqual(tool_paths.library_root_for(self.tools), library)

    def test_changed_drive_letter_is_found_by_marker(self):
        moved = self.make_library(self.base / "G" / "Gal")
        self.configure(self.base / "E" / "Gal")
        with mock.patch.object(tool_paths, "_drive_candidates", return_value=[self.base / "F" / "Gal", moved]):
            self.assertEqual(tool_paths.library_root_for(self.tools), moved)

    def test_foreign_marker_is_ignored(self):
        other = self.make_library(self.base / "G" / "Gal", workspace="someone-else")
        configured = self.base / "E" / "Gal"
        self.configure(configured)
        with mock.patch.object(tool_paths, "_drive_candidates", return_value=[other]):
            self.assertEqual(tool_paths.library_root_for(self.tools), configured)

    def test_unplugged_library_keeps_configured_path(self):
        configured = self.base / "E" / "Gal"
        self.configure(configured)
        with mock.patch.object(tool_paths, "_drive_candidates", return_value=[]):
            self.assertEqual(tool_paths.library_root_for(self.tools), configured)


if __name__ == "__main__":
    unittest.main()
