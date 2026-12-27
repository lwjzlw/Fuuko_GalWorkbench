"""Action entry points on isolated game directories and invented dialogue."""
from pathlib import Path
import json
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_protection
import gal_service as gs
import gal_app
import tool_paths
import test_reading_book as sample


class Actions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.tools = self.base / 'Gal' / '00_tools'
        self.data = self.tools / 'resources'
        self.game = self.base / 'Gal' / '雨'
        self.game.mkdir(parents=True)
        self.fixture = dict(path='雨', title='雨の庭', launch_exe='雨/game.exe')
        gs.write_json(self.data/'game_library.json', dict(games={'rain':self.fixture}))
        self.service = gs.Workbench(self.tools)

    def wait(self, response):
        end = time.monotonic()+5
        while time.monotonic()<end:
            job = next(j for j in self.service.jobs_view() if j['id']==response['job']['id'])
            if job['status'] not in ('queued','running'):
                self.assertEqual(job['status'],'completed',job)
                return job['result']
            time.sleep(.01)
        self.fail('job timeout')

    def test_only_matching_record_labels_and_no_book_creation(self):
        sources = [dict(label='Luna · 雨の庭 · 1234',id='1'),dict(label='Luna · 別の作品',id='2')]
        with patch.object(self.service,'reading',return_value=dict(sources=sources)):
            result = self.service.assist(dict(goal='read',game_id='rain'))
        self.assertTrue(result['needs_verification'])
        self.assertEqual(result['sources'],sources[:1])
        self.assertFalse((self.data/'reading').exists())

    def test_assistant_uses_local_line_and_reuses_version(self):
        book = sample.rb.Book(self.data/'reading/books','rain')
        scene,*_ = sample.fixture(book)
        line = book.view(scene)['rows'][0]['id']
        p = dict(game_id='rain',goal='notes',scene=scene,line=line,model='not-accepted')
        with patch.object(sample.rb.models,'generate',side_effect=sample.fake) as infer:
            reply = self.wait(self.service.assist(p))
            self.assertEqual(reply['model'],'offline-light')
            notes = self.service.assist(p)
            self.assertNotIn('zh',notes)
            self.assertEqual(notes['note'],'词')
            trans = self.service.assist({**p,'goal':'translation'})
            self.assertIn('zh',trans)
            self.assertNotIn('note',trans)
            self.assertEqual(infer.call_count,1)
        self.assertNotIn('先輩',self.service.jobs_path.read_text(encoding='utf-8'))

    def test_refuses_future_context(self):
        book = sample.rb.Book(self.data/'reading/books','rain')
        scene,*_ = sample.fixture(book)
        with patch.object(sample.rb.models,'generate',side_effect=sample.fake):
            book.translate(sample.request(book,scene)[0])
        with self.assertRaisesRegex(ValueError,'后文'):
            self.service.assist(dict(game_id='rain',scene=scene,line=book.view(scene)['rows'][0]['id'],goal='notes'))

    def test_disk_mismatch_stops_launch_scan_and_file_operations(self):
        gs.write_json(self.data/'library_location.json',{'library_root':str(self.game.parent)})
        self.service.workspace={'app':'gal-workbench','workspace_id':'our-id'}
        gs.write_json(self.game.parent/'.gal_library.json',dict(app='gal-library',workspace_id='other-id'))
        with patch.object(self.service,'exists',side_effect=AssertionError('wrong disk touched')):
            self.assertFalse(self.service.state()['games'][0]['available'])
        for call in [lambda:self.service.launch('rain'),lambda:self.service.resource_files('rain'),
                     self.service.scan_library,lambda:self.service.open_game('rain','folder')]:
            with self.assertRaisesRegex(ValueError,'标记'):
                call()
        self.assertFalse(self.service.listing)

    def test_overview_does_not_open_exe_or_start_an_external_process(self):
        for name in ['game.exe','start.ks','read.tjs','sample.g00']:
            (self.game/name).write_bytes(b'only metadata')
        with patch.object(gs.subprocess,'Popen',side_effect=AssertionError('external')):
            for action in ['analysis_snapshot','kirikiri_inspect']:
                output = self.wait(self.service.task(dict(action=action,game_id='rain')))
                text=Path(output['report']).read_text(encoding='utf-8')
                self.assertIn('read.tjs',text)
                self.assertEqual('game.exe' in text,action=='analysis_snapshot')
                self.assertNotIn('only metadata',text)

    def test_compact_poll_and_interlocks(self):
        self.service.jobs.append(dict(id='scan',kind='discovery',status='completed',result={'candidates':[1]}))
        self.assertNotIn('result',self.service.jobs_view(compact=True)[0])
        self.assertEqual(self.service.jobs_view(compact=True,scan='scan')[0]['result']['candidates'],[1])
        self.service.listing.add('rain')
        with self.assertRaises(ValueError):
            self.service.resource_files('rain')
        with self.assertRaises(ValueError):
            self.service.prepare_eject()
        self.assertTrue(gal_app._begin_stop(self.service))
        self.assertFalse(self.service.shutting_down)

    def test_reject_unexpected_config_before_content(self):
        fake = self.game/'profile.exe'
        fake.write_bytes(b'<Profile/>')
        with patch.object(tool_paths.ET,'parse',side_effect=AssertionError('unexpected read')):
            self.assertEqual(tool_paths.locale_emulator_profiles({'locale_emulator':{'config_path':str(fake)}}),[])
        marker = self.game/'.gal_library.json'
        marker.write_bytes(b'x'*65537)
        with patch.object(Path,'read_text',side_effect=AssertionError('oversized marker')):
            self.assertFalse(tool_paths.is_library_marker(self.game,'abc'))

    def test_protection_report_keeps_path_and_action_evidence(self):
        rows = [dict(record=1,event=1116,path='E:/Gal/demo.exe',detection='one'),
                dict(record=2,event=1117,path='E:/Gal/demo.exe',detection='one',action_id='2',error='0x00000000'),
                dict(record=3,event=1117,path='E:/Gal/extra.exe',detection='two',action_id='2',error='0x80070005')]
        result=gal_protection.summarize(dict(events=rows,since='2026',checked='2026'))
        self.assertFalse(result['inventory_verified'])
        self.assertEqual(result['items'][0]['label'],'处置结果待核实')
        self.assertEqual(result['items'][1]['label'],'曾隔离')
        self.assertEqual(result['items'][1]['records'],[2,1])
