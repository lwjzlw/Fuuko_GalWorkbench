import argparse
import copy
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import rating_tool as rating
import tool_paths


class PortableCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='gal-portable-')
        self.root = Path(self.temp.name) / 'current' / 'Gal'
        self.old = Path(self.temp.name) / 'old' / 'Gal'
        self.relative = 'Studio/Game'
        self.folder = self.root / self.relative
        self.folder.mkdir(parents=True)
        (self.folder / 'game.exe').write_bytes(b'not executable; never launched')
        marker = self.root / '00_tools/resources/gal_workspace.json'
        marker.parent.mkdir(parents=True)
        marker.write_text(json.dumps({'app':'gal-workbench', 'workspace_id':'test-workspace'}))
        self.marker = marker
        self.gid = 'e:\\gal::Studio/Game'
        self.entry = dict(root=str(self.old), path=self.relative, title='Game',
                          launch_exe='Studio/Game/game.exe', exe_paths=[],
                          guide_note=str(self.old / 'Studio/Game/guide.txt'),
                          save_locations=[{'path':str(self.old / 'Studio/Game/sav'), 'confirmed':True}],
                          play_sessions=[{'start':'2024-01-01T01:00:00', 'seconds':50}],
                          play_seconds=50, score=88, deleted=False)
        self.library = {'games':{self.gid:self.entry}}
        self.patcher = patch.object(tool_paths, 'ROOT_DIR', self.root)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.temp.cleanup()

    def catalog(self, library=None, scan=None):
        with patch.object(rating,'configured_roots',return_value=[self.root]), \
             patch.object(rating,'scan_exe_catalog',return_value=scan if scan is not None else {self.relative:['Studio/Game/game.exe']}), \
             patch.object(rating,'save_activity_roots',return_value=[]), \
             patch.object(rating,'should_auto_match_external_saves',return_value=False):
            return rating.build_catalog(argparse.Namespace(), library or self.library)

    def test_moved_scan_reuses_stable_id_and_resolves_operational_paths(self):
        before = copy.deepcopy(self.library)
        rows = self.catalog()
        self.assertEqual(list(rows), [self.gid])
        row = rows[self.gid]
        self.assertEqual(Path(row.root), self.root)
        self.assertEqual(rating.resolve_launch_path(row), self.folder/'game.exe')
        self.assertEqual(Path(row.guide_note), self.folder/'guide.txt')
        self.assertEqual(Path(row.save_locations[0]['path']), self.folder/'sav')
        self.assertEqual(row.play_seconds, 50)
        self.assertEqual(self.library, before)

    def test_moved_absolute_executable_is_resolved_without_touching_input(self):
        self.entry['launch_exe'] = str(self.old/'Studio/Game/game.exe')
        self.entry['exe_paths'] = [self.entry['launch_exe']]
        row = rating.row_from_library(self.gid, self.entry)
        self.assertEqual(Path(row.launch_exe), self.folder/'game.exe')
        self.assertEqual(row.exe_paths, [str(self.folder/'game.exe')])
        self.assertTrue(self.entry['launch_exe'].startswith(str(self.old)))

    def test_deleted_game_is_not_resurrected_on_new_drive(self):
        self.entry['deleted'] = True
        self.assertEqual(self.catalog(), {})

    def test_existing_other_root_remains_distinct(self):
        self.old.mkdir(parents=True)
        self.assertEqual(tool_paths.workspace_game_root(self.old,self.relative), self.old)
        rows = self.catalog()
        self.assertEqual(len(rows), 2)
        self.assertEqual(Path(rows[self.gid].root), self.old)

    def test_missing_identity_does_not_rebase(self):
        self.marker.write_text('{}')
        self.assertEqual(tool_paths.workspace_game_root(self.old,self.relative), self.old)

    def test_missing_game_and_parent_escape_do_not_rebase(self):
        self.assertEqual(tool_paths.workspace_game_root(self.old,'Studio/Missing'), self.old)
        self.assertEqual(tool_paths.workspace_game_root(self.old,'../Gal'), self.old)

    def test_external_absolute_locations_and_url_are_preserved(self):
        external = str(Path(self.temp.name)/'External/save')
        self.entry['save_locations'].append({'path':external,'confirmed':True})
        self.entry['guide_note']='https://example.invalid/guide'
        row = rating.row_from_library(self.gid,self.entry)
        self.assertEqual(row.save_locations[1]['path'], external)
        self.assertEqual(row.guide_note, self.entry['guide_note'])

    def test_ambiguous_existing_ids_do_not_create_another_scan_row(self):
        self.library['games']['another-stable-id'] = copy.deepcopy(self.entry)
        rows = self.catalog()
        self.assertEqual(set(rows), set(self.library['games']))

    def test_hand_constructed_old_row_uses_shared_path_resolver(self):
        row = rating.row_from_library(self.gid,self.entry)
        row.root = str(self.old)
        self.assertEqual(rating.resolve_row_path(row,str(self.old/'Studio/Game/sav')),self.folder/'sav')
        self.assertEqual(rating.resolve_launch_path(row),self.folder/'game.exe')

    def test_save_only_scan_also_reuses_stable_id(self):
        cache={'files':{'save':{'rel':'Studio/Game/sav/save01.dat','mtime_ns':1_000_000_000}}}
        with patch.object(rating,'configured_roots',return_value=[self.root]), \
             patch.object(rating,'scan_exe_catalog',return_value={}), \
             patch.object(rating,'save_activity_roots',return_value=[self.root]), \
             patch.object(rating,'ensure_cache',return_value=cache), \
             patch.object(rating.played,'infer_game_name',return_value=self.relative), \
             patch.object(rating,'should_auto_match_external_saves',return_value=False):
            rows=rating.build_catalog(argparse.Namespace(),self.library)
        self.assertEqual(list(rows),[self.gid])
        self.assertEqual(rows[self.gid].hits,1)


if __name__ == '__main__':
    unittest.main()
