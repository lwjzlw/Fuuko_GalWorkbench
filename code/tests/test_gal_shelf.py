"""Edition links, public labels, official alternate covers, local-only backups."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import threading
from unittest.mock import patch
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from gal_catalog import Catalog
from gal_backup import snapshot
import gal_shelf as s
import gal_vndb as v


class ShelfTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home=Path(tmp.name)/'app'
        self.games={'a':dict(title='海辺の家',company='波',launch_available=True),
                    'b':dict(title='海辺の家 体験版',company='波',launch_available=True)}
        self.service=SimpleNamespace(data=self.home/'resources',lock=threading.RLock(),
                                     reading_active=0,shutting_down=False,library=lambda:dict(games=self.games))
        self.service.data.mkdir(parents=True)
        self.c=Catalog(self.service)

    def view(self):
        items=[dict(g,id=k) for k,g in self.games.items()]
        return self.c.view({'games':items})['games']

    def set_version(self,key='b',mode='trial',parent='a',stamp=''):
        self.c.request(dict(action='edition',game_id=key,confirmed=True,mode=mode,parent=parent,stamp=stamp))

    def test_auto_fold_and_protect_trial(self):
        a,b=self.view()
        self.assertTrue(b['edition']['folded'])
        self.assertEqual(a['edition']['trials'],['b'])
        self.games['a']['launch_available']=False
        self.assertFalse(self.view()[1]['edition']['folded'])
        self.games['a']['deleted']=True
        self.assertFalse(self.view()[1]['edition']['parent'])
        self.assertNotIn('edition',self.games['a'])

    def test_duplicate_releases_are_not_trials(self):
        self.games['b']['title']='海辺の家 Full HD Edition'
        for k in ('a','b'): self.c.store.set(k,dict(id='v123',title='A',alttitle='海辺の家'))
        a,b=self.view()
        self.assertFalse(a['edition']['trials'] or b['edition']['folded'])
        self.assertIn('Full HD',b['shelf_title'])
        self.games['b']['title']='AB trial'
        self.assertTrue(self.view()[1]['edition']['folded'])
        self.games['b']['title']='妹と職業体験'
        self.assertFalse(self.view()[1]['edition']['folded'])

    def test_ambiguous_or_different_id(self):
        self.games['c']=self.games['a'].copy()
        self.assertFalse(self.view()[1]['edition']['folded'])
        self.set_version()
        self.assertTrue(self.view()[1]['edition']['folded'])
        self.c.store.set('a',dict(id='v123',title='A'))
        self.c.store.set('b',dict(id='v222',title='B'))
        self.assertFalse(self.view()[1]['edition']['folded'])
        with self.assertRaises(ValueError):self.set_version(stamp=self.view()[1]['edition']['stamp'])

    def test_trial_parent_cycle_and_stale_write(self):
        with self.assertRaises(ValueError):self.set_version(parent='b')
        self.set_version()
        with self.assertRaises(ValueError):self.set_version('a','trial','b')
        with self.assertRaises(ValueError):self.set_version(mode='separate',parent='')
        self.set_version(mode='separate',parent='',stamp=self.view()[1]['edition']['stamp'])
        self.assertFalse(self.view()[1]['edition']['folded'])

    def test_hidden_titles_remain_recoverable(self):
        self.set_version()
        self.games['b']['deleted']=True
        a,b=self.view()
        self.assertTrue(b['deleted'])
        self.assertEqual(a['edition']['hidden_trials'],1)
        self.assertEqual(a['edition']['trials'],[])

    def test_restore_name_and_engine_when_metadata_changes(self):
        self.games['a'].update(title='abc',display_name='自定',engine='Unknown/EXE-only')
        self.c.shelf.save({'a':dict(title='旧标题',binding='v12',identified='FVP',evidence='Snow.hcb')})
        self.c.store.set('a',dict(id='v12',title='X'))
        self.assertEqual(self.view()[0]['shelf_title'],'旧标题')
        self.c.store.set('a',dict(id='v13',title='Y',alttitle='新标题'))
        a=self.view()[0]
        self.assertEqual((a['title'],a['display_name'],a['shelf_title'],a['engine']),('abc','自定','新标题','FVP'))
        self.games['a']['engine']='MyEngine'
        self.assertEqual(self.view()[0]['engine'],'MyEngine')

    def test_invalid_bookcase_survives(self):
        self.set_version()
        self.c.shelf.path.write_text('{',encoding='utf8')
        self.assertEqual(len(self.view()),2)
        with self.assertRaises(ValueError):self.set_version()
        self.assertEqual(self.c.shelf.path.read_bytes(),b'{')

    def test_shelf_backup(self):
        self.set_version()
        folder=Path(snapshot(self.service,self.home.parent/'bak')['folder'])
        self.assertEqual(self.c.shelf.path.read_bytes(),(folder/'resources/vndb/shelf.json').read_bytes())

    def test_release_cover_guard(self):
        image=dict(id='cv3',thumbnail='https://t.vndb.org/cv.t/03/3.jpg',type='dig',photo=False,
                   sexual=0,violence=0,votecount=4,vn=None)
        good=dict(id='r55',vns=[dict(id='v123',rtype='complete')],official=True,images=[image])
        self.assertEqual(v.release_cover('v123',[good])['cover_release'],'r55')
        for patch_ in ({'sexual':.1},{'violence':.1},{'votecount':0},{'vn':'v8'},{'type':'pkgback'},{'photo':True},
                       {'thumbnail':'http://example.org/img'}):
            self.assertIsNone(v.release_cover('v123',[dict(good,images=[dict(image,**patch_)])]))
        for change in (dict(official=False),dict(vns=[dict(id='v123',rtype='trial')]),
                       dict(vns=good['vns']+[dict(id='v5',rtype='complete')])):
            self.assertIsNone(v.release_cover('v123',[dict(good,**change)]))

    def test_failed_cover_leaves_current_record(self):
        saved=self.c.store.set('a',dict(id='v12',title='X'))
        with patch('gal_vndb.alternate',return_value=None) as alt:
            res=self.c.request(dict(game_id='a',action='find_cover',confirmed=True,expected=saved['updated_at']))
            alt.assert_called_once_with('v12')
        self.assertIn('warning',res)
        self.assertEqual(saved,self.c.store.get('a'))
