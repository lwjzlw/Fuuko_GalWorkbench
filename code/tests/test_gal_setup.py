import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import UUID

import gal_service
import gal_setup
import tool_paths


class FirstRun(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tools = Path(temp.name) / "工作台"
        self.games = self.tools.parent / "小さな図書館"
        self.games.mkdir()
        self.key = gal_setup.ensure_workspace(self.tools)
        self.s = gal_service.Workbench(self.tools)
        self.marker = self.games / tool_paths.LIBRARY_MARKER_NAME
        self.enterContext(patch.object(tool_paths, "ROOT_DIR", self.tools))

    def bind(self, root, confirmed=True):
        return gal_setup.bind(self.s, dict(root=str(root), confirmed=confirmed))

    def test_bind_then_restart(self):
        self.assertEqual(UUID(self.key).version, 4)
        self.assertEqual(gal_setup.ensure_workspace(self.tools), self.key)
        self.assertFalse(self.s.disk_ready())
        self.assertTrue(self.bind(self.games)["ok"])
        first = self.marker.read_bytes()
        self.assertTrue(self.bind(self.games)["ok"])
        self.assertTrue(self.s.disk_ready())
        self.assertEqual(tool_paths.ROOT_DIR, self.games)
        other = gal_service.Workbench(self.tools)
        self.assertEqual(other.root, self.games)
        self.assertTrue(other.disk_ready())
        self.assertEqual(self.marker.read_bytes(), first)
        self.assertEqual(list(self.games.iterdir()), [self.marker])

    def test_new_copy_cannot_repoint_existing_library(self):
        self.bind(self.games)
        another = self.tools.parent / 'another'
        another.mkdir()
        with self.assertRaises(ValueError):
            self.bind(another)
        self.assertFalse((another / self.marker.name).exists())
        self.assertEqual(tool_paths.library_root_for(self.tools), self.games)

    def test_reject_unsafe_locations_and_incomplete_request(self):
        for root in (self.tools, self.tools.parent, self.s.data, self.tools.anchor,
                     'relative', '//invalid/share/dir', self.games / '..' / self.games.name):
            with self.subTest(root=root), self.assertRaises(ValueError):
                self.bind(root)
        with self.assertRaises(ValueError):
            self.bind(self.games, 1)
        self.assertFalse(self.marker.exists())

    def test_do_not_overwrite_marker(self):
        for raw in (b'broken', b'{"app":"gal-library","workspace_id":"other"}'):
            self.marker.write_bytes(raw)
            with self.assertRaises(ValueError):
                self.bind(self.games)
            self.assertEqual(self.marker.read_bytes(), raw)
            self.assertFalse(self.s.disk_ready())

    def test_do_not_regenerate_damaged_identity(self):
        path = self.s.data / 'gal_workspace.json'
        path.write_bytes(b'{}')
        with self.assertRaises(ValueError):
            gal_setup.ensure_workspace(self.tools)
        self.assertEqual(path.read_bytes(), b'{}')

    def test_can_finish_interrupted_bind(self):
        self.marker.write_text(json.dumps(dict(app="gal-library", workspace_id=self.key)), encoding="utf8")
        self.bind(self.games)
        self.assertTrue(self.s.disk_ready())
