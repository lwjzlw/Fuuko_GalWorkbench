"""Synthetic interaction only. Local books, no installed UI, mouse or games."""
import sys
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock
from PIL import Image
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import gal_live as live
import gal_rewind
import gal_visual as visual
import gal_route_help
from gal_window import GameWindow

MAIN=['近道を通る','大通りを歩く']
NEXT=['雨宿りをする','バスで帰る']
BOXES=((50,50,300,90),(50,105,300,145))
DIALOGUE=['図書館の窓から小さな雲が見えた。','夕方になって急に風が強くなった。','遠くで灯台の明かりが点滅している。','商店街の先に二つの道がある。']
AFTER=['もうすぐ停留所に着く。','花屋の前に小さな子がいた。','新しい手帳を開いた。','公園の中を歩き始める。','誰もいないベンチに座った。','お茶を少しずつ飲んだ。','空に星が見えた。','夜風はとても冷たかった。']

def frame(color='navy'):
    return Image.new('RGB',(360,230),color)

def tap(e,row=1):
    y=120 if row else 75
    for i,down in enumerate((False,True,False)):
        e.sample((down,175,y),3.1+.075*i)

def evidence(key='a',options=MAIN):
    return visual.Evidence(key,options,BOXES,frame(),3.)

class ClickTest(unittest.TestCase):
    def test_load_prompt_requires_question_and_both_anchors(self):
        lines=[dict(text=t,x=x,y=y,w=w,h=16) for t,x,y,w in (
            ('記録１ ８をロードします。',70,89,250),('よろしいですか？',344,89,161),
            ('いいえ',368,134,67),('はい',215,133,42))]
        detect=lambda:visual.load_dialog(lines,0,120,640,480)
        self.assertEqual(detect()[0],(211,250,261,272))
        lines[0]['text']='記録１８にセーブします。'
        self.assertEqual(detect(),())
        lines[0]['text']='このデータをロードしますか？'
        del lines[1]
        self.assertEqual(len(detect()),2)
        lines.pop()
        self.assertEqual(detect(),())

    def test_entry_from_outside_and_transition(self):
        for new in ([],NEXT):
            e=evidence()
            e.sample(None,3.02)
            tap(e,0)
            self.assertIsNone(e.frame(frame('white'),new,3.55))
            self.assertEqual(e.frame(frame('white'),new,4.01),0)
            self.assertIsNone(e.frame(frame('white'),new,4.46))

    def test_reject_hover_drag_early_down_interruption_and_second_click(self):
        for path in [[(False,85,70)],[(True,85,70),(False,85,70)],
                     [(False,85,70),(True,85,70),(False,85,130)],
                     [(False,85,70),(True,85,70),None,(False,85,70)],
                     [(False,85,70),(True,85,70),(False,85,70),(True,85,70)],
                     [(False,85,70),(True,85,12),(False,85,12)]]:
            e=evidence()
            for i,s in enumerate(path):e.sample(s,3.05*i/40+3.02)
            for t in [3.6,4.0]:self.assertIsNone(e.frame(frame('white'),[],t))

    def test_blocked_same_or_partial_menu_and_lost_context(self):
        for opt,img,blocked in [([],frame(),False),([],frame('white'),True),(MAIN,frame('white'),False),
                      ([MAIN[0],NEXT[1]],frame('white'),False),([],frame('white').resize((380,260)),False)]:
            e=evidence()
            tap(e)
            for t in [3.6,4.0]:self.assertIsNone(e.frame(img,opt,t,blocked))
        e=evidence()
        tap(e)
        self.assertIsNone(e.frame(frame('red'),[],6.05))

    def test_no_read_outside_foreground_game(self):
        w=GameWindow.__new__(GameWindow)
        w.u=Mock()
        w.u.GetForegroundWindow.return_value=91
        w.identity=SimpleNamespace(pid=44)
        w.bound=(33,720,440,1)
        self.assertIsNone(w.pointer(w.bound))
        w.u.GetCursorPos.assert_not_called()
        w.u.GetAsyncKeyState.assert_not_called()
        w.u.GetForegroundWindow.return_value=33
        with patch('gal_window._owner',return_value=99):
            self.assertIsNone(w.pointer(w.bound))
        w.u.GetCursorPos.assert_not_called()

class IntegratedRead(unittest.TestCase):
    def setUp(self):
        home=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.service=SimpleNamespace(data=home/'resources',get_game=lambda game:{})
        self.m=live.Manager(self.service)
        self.f=self.m.active['g']=live.Follow(self.m,'g','session0',live.DEFAULT,True)
        self.f.rewind=gal_rewind.Tracker([],self.f.id)

    def choose(self,options,row):
        key=self.f.propose(options,None,'ocr')
        e=evidence(key,options)
        tap(e,row)
        e.frame(frame('white'),[],3.6)
        detected=e.frame(frame('white'),[],4.)
        self.assertEqual(detected,row)
        self.f.confirm(e,detected)
        self.assertEqual(self.m.status('g')['route_notice']['index'],row)

    def say(self,texts):
        for t in texts:self.f.observe_text(('',t))

    def graph(self):
        return gal_route_help.dispatch(self.service,dict(action='map',game_id='g'))

    def test_rewind_before_fork_and_continuation(self):
        self.say(DIALOGUE)
        self.choose(MAIN,0)
        self.say(AFTER[:2])
        self.choose(NEXT,1)
        self.say(AFTER[2:])
        self.say(DIALOGUE[:2])
        self.assertEqual(self.f.id,'session0')
        self.assertEqual(len(self.f.book.history()),12)
        self.say(DIALOGUE[2:])
        now=self.m.status('g')
        self.assertNotEqual(now['session_id'],'session0')
        self.assertEqual(now['rewind_notice']['matched'],3)
        self.assertEqual([r['text'] for r in now['rows']],DIALOGUE)
        self.assertEqual(self.f.rejoined['through'],4)
        self.choose(MAIN,1)
        self.say(['大通りには人があふれていた。'])
        self.choose(NEXT,0)
        node,old,new=self.graph()['nodes']
        self.assertEqual(node['visited'],[0,1])
        self.assertEqual((old['parent'],old['via'],new['parent'],new['via']),(node['id'],0,node['id'],1))
        old=self.m.status('g','session0')
        self.assertFalse(old['rewind_notice'])
        self.assertEqual([r['text'] for r in old['rows']],DIALOGUE+AFTER)

    def test_replay_location_cannot_survive_a_mismatch(self):
        self.say(DIALOGUE+AFTER+DIALOGUE[:3])
        self.assertTrue(self.f.rejoined)
        self.say(['夕立の中で駆け出す。'])
        self.assertFalse(self.f.rejoined)

    def test_direct_load_before_same_menu_requires_positive_answer_and_anchor(self):
        self.say(DIALOGUE)
        key=self.f.propose(MAIN,None,'ocr')
        item=evidence(key)
        item.anchor='a78bf914d43baf32'
        self.f.confirm(item,0)
        old=self.f.id
        prompt=evidence(visual.LOAD_KEY,['yes','no'])
        self.f.confirm(prompt,1)
        self.assertEqual(self.f.id,old)
        self.f.confirm(prompt,0)
        self.assertNotEqual(self.f.id,old)
        now=self.m.status('g')
        self.assertTrue(now['rewind_notice']['loaded'])
        self.assertFalse(now['rows'])
        item.key=self.f.propose(MAIN,None,'ocr')
        self.f.confirm(item,1)
        self.assertEqual([n['visited'] for n in self.graph()['nodes']],[[0,1]])
        self.f.confirm(prompt,0)
        self.choose(MAIN,0)
        self.assertEqual(len(self.graph()['nodes']),2)

    def test_pause_and_disabled_history(self):
        key=self.f.propose(MAIN,None,'ocr')
        self.m.dispatch(dict(action='auto_routes',game_id='g',enabled=False))
        self.f.confirm(evidence(key),0)
        self.assertFalse(self.graph()['nodes'])
        self.assertFalse(self.m.status('g')['auto_routes'])
        self.assertFalse(self.f.propose(NEXT,None,'ocr'))
        self.m.dispatch(dict(action='ocr_language',game_id='g',language='zh'))
        self.assertEqual(live.Manager(self.service).language('g'),'zh')
        self.assertEqual(self.m.language('other'),'ja')
        with self.assertRaises(ValueError):
            self.m.dispatch(dict(action='ocr_language',game_id='g',language='invalid'))

    def test_chinese_rewind_requires_chinese_mode(self):
        cn=['书店的玻璃窗里映着一片晚霞。','远处传来了放学的铃声。','他想起早上落在教室的雨伞。']
        for mode in [False,True]:
            self.f.id='cn'+str(int(mode))
            self.f.book=None
            self.f.rewind=gal_rewind.Tracker([],self.f.id,chinese=mode)
            self.say(cn+AFTER+cn)
            self.assertEqual(bool(self.f.rewind_notice),mode)
