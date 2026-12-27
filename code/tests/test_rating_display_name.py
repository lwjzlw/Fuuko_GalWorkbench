"""Empty/custom display-name persistence without touching the installed library."""
import argparse
import copy
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import rating_tool as rating


class DisplayNameTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='gal-name-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = 'Studio/文件夹原名'
        self.gid = rating.game_id(self.root, self.path)
        self.item = {'root': str(self.root), 'path': self.path, 'title': '正式原标题',
                     'name': '旧导入别名', 'aliases': ['搜索别名'], 'display_name': '',
                     'play_seconds': 20, 'play_sessions': [{'seconds': 20}], 'custom_metadata': {'retained': True}}

    def catalog(self, item=None, *, new=False, saves=False):
        library = {'version': rating.LIBRARY_VERSION, 'games': {} if new else {self.gid: item or self.item}}
        cache = {'files': {'save': {'rel': self.path + '/sav/save.dat', 'mtime_ns': 1_000_000_000}}}
        with patch.object(rating, 'configured_roots', return_value=[self.root]), \
                patch.object(rating, 'scan_exe_catalog', return_value={} if saves else {self.path: [self.path + '/game.exe']}), \
                patch.object(rating, 'save_activity_roots', return_value=[self.root] if saves else []), \
                patch.object(rating, 'ensure_cache', return_value=cache), \
                patch.object(rating.played, 'infer_game_name', return_value=self.path), \
                patch.object(rating, 'should_auto_match_external_saves', return_value=False):
            return rating.build_catalog(argparse.Namespace(), library)

    def test_read_empty_missing_null_or_whitespace_never_uses_name_or_alias(self):
        for value in ('', None, '  \t  '):
            row = rating.row_from_library(self.gid, {**self.item, 'display_name': value})
            self.assertEqual(row.display_name, '')
            self.assertEqual(row.title, '正式原标题')
            self.assertEqual(row.aliases, ['搜索别名'])
        item = dict(self.item)
        item.pop('display_name')
        self.assertEqual(rating.row_from_library(self.gid, item).display_name, '')

    def test_exe_and_save_refresh_keep_auto_name_and_do_not_mutate_library(self):
        before = copy.deepcopy(self.item)
        for saves in (False, True):
            row = self.catalog(saves=saves)[self.gid]
            self.assertEqual(row.display_name, '')
            self.assertEqual(row.title, self.item['title'])
        self.assertEqual(self.item, before)

    def test_new_exe_and_save_rows_start_with_auto_original_name(self):
        for saves in (False, True):
            row = self.catalog(new=True, saves=saves)[self.gid]
            self.assertEqual(row.display_name, '')
            self.assertEqual(row.title, '文件夹原名')

    def test_custom_name_survives_refresh_save_and_reload(self):
        for name in ('', '手工名称'):
            for saves in (False, True):
                existing = {**self.item, 'display_name': name}
                row = self.catalog(existing, saves=saves)[self.gid]
                item = rating.library_item_from_row(row, '2026-09-15T01:00:00', existing)
                database = self.root / 'isolated-library.json'
                rating.save_library(database, {'version': rating.LIBRARY_VERSION, 'games': {self.gid: item}})
                loaded = rating.load_library(database)['games'][self.gid]
                self.assertEqual(loaded['display_name'], name)
                self.assertEqual(loaded['custom_metadata'], {'retained': True})
                self.assertEqual(loaded['play_seconds'], 20)
                self.assertEqual(self.catalog(loaded, saves=saves)[self.gid].display_name, name)

    def test_alias_is_searchable_but_not_printed_as_display_title(self):
        row = self.catalog()[self.gid]
        self.assertEqual(rating.filter_rows([row], '搜索别名', ''), [row])
        with patch('sys.stdout', new_callable=io.StringIO) as output:
            rating.print_rows([row], limit=1)
        self.assertIn('正式原标题', output.getvalue())
        self.assertNotIn('搜索别名', output.getvalue())
        self.assertEqual(row.display_name, '')

    def edit(self, current, entered=None):
        row = rating.row_from_library(self.gid, {**self.item, 'display_name': current})
        def answer(label, default=''):
            if label.startswith('显示名') and entered is not None:
                return entered
            return default
        with patch.object(rating, 'prompt', side_effect=answer), \
                patch.object(rating, 'choose_launch_exe', return_value=''), \
                patch.object(rating, 'choose_launch_method', return_value='direct'), \
                patch('sys.stdout', new_callable=io.StringIO):
            return rating.edit_game(row, argparse.Namespace(score=80))

    def test_console_unrelated_edit_does_not_fill_empty_or_clear_custom_name(self):
        for name in ('', '手工名称'):
            self.assertEqual(self.edit(name).display_name, name)

    def test_console_can_restore_auto_name_without_changing_title(self):
        row = self.edit('手工名称', '/原名')
        self.assertEqual(row.display_name, '')
        self.assertEqual(row.title, '正式原标题')
        self.assertEqual(row.aliases, ['搜索别名'])


if __name__ == '__main__':
    unittest.main()
