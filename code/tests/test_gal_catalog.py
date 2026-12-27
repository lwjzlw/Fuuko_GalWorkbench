"""Offline companion tests, independently of the user's installation."""
from pathlib import Path
import json
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gal_catalog import Catalog
from gal_backup import snapshot


class CatalogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.app = self.root/'app'
        data = self.app/'resources'
        data.mkdir(parents=True)
        self.local = dict(title='遠い月', company='本地分类', score=77, play_seconds=123)
        self.s = SimpleNamespace(data=data, tools=self.app, lock=threading.RLock(), shutting_down=False,
                                 reading_active=0, library=lambda:dict(games=dict(g=self.local)))
        self.catalog = Catalog(self.s)
        self.q = patch('gal_vndb.query').start()
        self.addCleanup(patch.stopall)
        self.q.return_value = ([dict(id='v99', title='Moon', alttitle='遠い月', developers=['外部开发商'],
                                     titles=[], aliases=[], rating=81, image=None, votecount=90)], False)

    def request(self, action='link', **kwargs):
        return self.catalog.request(dict(game_id='g', action=action, expected='', confirmed=True, id='v99') | kwargs)

    def test_offline_state_and_untrusted_metadata(self):
        self.request(image={'id':'cv11'}, company='wrong')
        self.q.reset_mock()
        item = self.catalog.view(dict(games=[dict(self.local, id='g')]))['games'][0]
        self.q.assert_not_called()
        self.assertEqual(item['score'], 77)
        self.assertEqual(item['company'], '本地分类')
        self.assertEqual(item['vndb']['developers'], ['外部开发商'])
        self.assertNotIn('image',item['vndb'])
        self.assertNotIn('cover',item['vndb'])
        self.assertIsNone(self.catalog.picture('../other'))
        self.assertNotIn('vndb',self.local)

    def test_no_silent_replacement(self):
        self.request()
        saved = self.catalog.store.get('g')
        with self.assertRaises(ValueError):
            self.request(action='unlink')
        with self.assertRaises(ValueError):
            self.request(action='link', expected=saved['updated_at'], id='v8')
        self.assertEqual(self.catalog.store.get('g'),saved)
        self.request(action='unlink',expected=saved['updated_at'])
        self.assertFalse(self.catalog.store.items())

    def test_explicit_query_only(self):
        for args in (dict(confirmed=False),dict(id='https://test.invalid'),dict(action='upload'),
                     dict(game_id='other'),dict(action='search',term='/games/notes.txt')):
            with self.assertRaises(ValueError):
                self.request(**args)
        self.q.assert_not_called()
        self.request('search',term='https://vndb.org/v99')
        self.q.assert_called_once_with(['v99'])
        self.assertFalse(self.catalog.store.items())
        self.assertEqual(self.s.reading_active,0)

    def test_failure_keeps_record_and_releases_lock(self):
        self.request()
        saved = self.catalog.store.get('g')
        self.q.side_effect = ValueError('offline')
        with self.assertRaises(ValueError):
            self.request('refresh', expected=saved['updated_at'])
        self.assertEqual(self.s.reading_active,0)
        self.assertEqual(saved,self.catalog.store.get('g'))

    def test_damaged_optional_file_does_not_hide_library(self):
        self.request()
        self.catalog.store.path.write_text('{',encoding='utf-8')
        output = self.catalog.view(dict(games=[dict(self.local,id='g')]))
        self.assertEqual(output['games'][0]['title'],'遠い月')
        self.assertIn('vndb_error',output)
        self.assertEqual(self.catalog.store.path.read_bytes(),b'{')

    def test_snapshot_includes_links_but_no_cover_cache(self):
        self.request()
        receipt=snapshot(self.s,self.root/'backup')
        result=Path(receipt['folder'])
        self.assertEqual(self.catalog.store.path.read_bytes(),(result/'resources/vndb/links.json').read_bytes())
        self.assertEqual(receipt['count'],1)
        self.assertIn('VNDB',json.loads((result/'manifest.json').read_text(encoding='utf-8-sig'))['purpose'])
