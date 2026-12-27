"""Window-free regression tests using original, invented Japanese text."""
from pathlib import Path
import sys, tempfile, unittest
from unittest.mock import patch, Mock
from types import SimpleNamespace

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import gal_live as live
import gal_service as gs
import reading_jobs

def line(s,x=30,y=14,w=200,h=30):
    return dict(text=s,x=x,y=y,w=w,h=h)


class Captions(unittest.TestCase):
    def test_order_and_name(self):
        rows=[line("道だよ。」",250,47),line("「これが近",15,48),line("葉子",10,10)]
        self.assertEqual(live.dialogue(rows,560,200),("葉子","「これが近道だよ。」"))
        both=list(live.reading_order(rows))[-1]
        self.assertEqual((both['x'],both['w']),(15,435))
        self.assertIsNone(live.dialogue([line("タイトルに戻る")],560,200))

    def test_default_bottom_then_center_and_manual_region(self):
        from PIL import Image
        image=Image.new('RGB',(1000,500),'white')
        read=Mock(side_effect=[[],[line('雲はまだ乾いていた。',370)],[line('下も読める。')]])
        d=live.Detector(read)
        self.assertEqual(d.detect(image,live.DEFAULT),('','雲はまだ乾いていた。'))
        self.assertEqual(d.detect(image,live.DEFAULT),('','雲はまだ乾いていた。'))
        self.assertEqual(read.call_count,2)
        self.assertEqual(d.detect(Image.new('RGB',image.size,'red'),live.DEFAULT),('','下も読める。'))
        custom=live.Detector(Mock(return_value=[]))
        self.assertIsNone(custom.detect(image,[1,70,98,20]))
        self.assertEqual(custom.read.call_count,1)
        for v in [[0,0,False,100],[25,1,90,75],None,[0,-1,20,30]]:
            with self.assertRaises(ValueError):live.region(v)

    def test_ocr_native_handoff_and_distinct_speakers(self):
        t=live.Stable()
        t.last=('葉子','「帰りましょう。」[p]')
        self.assertIsNone(t.feed(('',"帰りましょう"),15))
        self.assertIsNone(t.feed(('',"帰りましょう"),16))
        other=('楓','「帰りましょう。」')
        self.assertIsNone(t.feed(other,17))
        self.assertEqual(t.feed(other,18),other)
        self.assertIsNone(t.feed(other,24))

    def test_repeated_typo_does_not_reappear_after_timeout(self):
        t=live.Stable()
        a=('','冬になれば、あの星を探せる。')
        b=('','冬になれば、あの星を捜せる。')
        self.assertIsNone(t.feed(a,1.0))
        self.assertEqual(t.feed(a,1.4),a)
        for i in (1.8,2.2,5,10):self.assertIsNone(t.feed(b,i))

    def test_same_installation_multiple_processes(self):
        ident=(12,'345','C:/example.exe')
        with patch('gal_timing.WindowsProbe') as probe:
            p=SimpleNamespace(key=(12,345))
            probe.return_value.snapshot.return_value=[p]
            self.assertTrue(live.sole_instance(ident))
            probe.return_value.snapshot.return_value=[p,SimpleNamespace(key=(10,12))]
            self.assertFalse(live.sole_instance(ident))
            probe.return_value.snapshot.return_value=[SimpleNamespace(key=(12,123))]
            self.assertFalse(live.sole_instance(ident))


class Sessions(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.svc=gs.Workbench(Path(temp.name))
        gs.write_json(self.svc.library_path,dict(games=dict(g={},b={})),backup=False)
        self.m=self.svc.live
        p=patch.object(live.Follow,'start')
        self.start=p.start()
        self.addCleanup(p.stop)
        self.checkpoint=dict(session_id='playA',pid=101,creation=111)
        self.m.observe('g','not-a-game',dict(self.checkpoint,final=True))
        self.assertFalse(self.m.active)
        self.m.observe('g','not-a-game',self.checkpoint)
        self.f=self.m.active['g']

    def do(self,action,**kw):
        return self.svc.live_request(dict(action=action,game_id='g',**kw))

    def test_split_holds_old_line_and_prevents_double_click(self):
        pair=('','風が旗を揺らした。')
        self.f.commit(pair)
        self.do('split',active_id='playA')
        self.assertEqual(self.f.last,pair)
        self.assertFalse(self.do('status')['rows'])
        with self.assertRaises(ValueError):self.do('split',active_id='playA')
        self.assertFalse(self.m.status('b')['rows'])
        self.m.finish('g')
        state=self.do('status')
        self.assertFalse(state['running'])
        self.assertFalse(state['rows'])
        self.assertEqual(state['sessions'][0]['count'],1)
        self.assertEqual(self.do('status',session_id='playA')['rows'][0]['text'],pair[1])
        with self.assertRaises(ValueError):self.do('pause')

    def test_pause_resume_preferences_and_wrong_game(self):
        self.do('pause')
        self.assertTrue(self.do('status')['paused'])
        self.do('resume')
        self.assertFalse(self.do('status')['paused'])
        self.do('region',region=[4,44,90,55])
        self.do('enable',enabled=False)
        rebuilt=live.Manager(self.svc)
        self.assertEqual(rebuilt.config('g'),([4,44,90,55],False))
        self.assertTrue(rebuilt.config('b')[1])
        with self.assertRaises(ValueError):self.m.dispatch(dict(action='status',game_id='missing'))
        with self.assertRaises(ValueError):self.do('enable',enabled='yes')
        self.m.path.write_text('{',encoding='utf-8')
        self.assertFalse(live.Manager(self.svc).config('g')[1])

    def test_lookup_requires_game_session_line_and_shared_admission(self):
        self.f.commit(('','屋根に猫がいる。'))
        row=self.do('status')['rows'][0]
        locator=dict(scene=row['scene'],line=row['line'],session_id='playA')
        with self.assertRaises(ValueError):self.do('lookup',word='犬',**locator)
        with self.assertRaises(ValueError):self.do('lookup',word='猫',**dict(locator,session_id='b'))
        self.svc.jobs=[dict(kind='translation',status='running')]
        with self.assertRaisesRegex(ValueError,'查词'):self.do('lookup',word='猫',**locator)
        self.svc.jobs=[dict(kind='lookup',status='queued')]
        with self.assertRaisesRegex(ValueError,'查词'):reading_jobs.translate_now(self.svc,None,None)
        self.svc.jobs=[dict(kind='lookup',status='completed',result={'word':'猫','meaning':'cat'})]
        self.svc.persist_jobs()
        self.assertNotIn('cat',self.svc.jobs_path.read_text(encoding='utf-8'))

class ReaderSkill(unittest.TestCase):
    def test_only_requested_session_and_no_translation_or_notes(self):
        import gal_cli as cli
        def get(port,path,*args,**kw):
            if path=='/api/session':
                return dict(token='mock-private',tools=[])
            self.assertEqual(path,'/api/live')
            self.assertEqual(args[0]['action'],'status')
            return dict(running=playing,session_id='A',rows=[
                dict(line=i,scene=1,text='まだ雨だ。',zh='hidden',note='hidden') for i in (1,2)])
        with patch.object(cli,'_runtime',return_value=dict(url='http://127.0.0.1:1/')), patch.object(cli,'_http',get):
            def req(action,**kw):
                return cli.execute(dict(op='live',game_id='g',action=action,**kw))
            playing=False
            self.assertIn('lookup',cli.execute({'op':'tools'})['live'])
            self.assertNotIn('rows',req('status'))
            self.assertEqual(req('current')['rows'],[])
            self.assertEqual(len(req('recent',session_id='A')['rows']),2)
            playing=True
            self.assertEqual(req('current')['rows'],[dict(line=2,scene=1,text='まだ雨だ。')])
            with self.assertRaises(cli.ClientError):req('recent',limit=61)
            with self.assertRaises(cli.ClientError):req('float')

if __name__=='__main__':
    unittest.main()
