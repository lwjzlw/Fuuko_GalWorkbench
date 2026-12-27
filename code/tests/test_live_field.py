"""Original, synthetic fixtures only. No running games or external folders."""
import ctypes as c
from ctypes import wintypes as w
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_engine
import gal_nvl
import gal_visual
import gal_window


class CaptureTests(unittest.TestCase):
    def test_vcl_owner_is_not_a_blanket_exception_for_popups(self):
        api = Mock()
        api.GetWindow.return_value = 2
        names = {1: 'TTVPWindowForm', 2: 'TApplication'}
        def describe(hwnd, buffer, size):
            buffer.value = names[hwnd]
            return len(buffer.value)
        api.GetClassNameW.side_effect = describe
        with patch.object(gal_window, '_owner', return_value=77) as owner:
            self.assertTrue(gal_window._game_client(api, 1, 77))
            owner.return_value = 13
            self.assertFalse(gal_window._game_client(api, 1, 77))
            owner.return_value = 77
            names[1] = '#32770'
            self.assertFalse(gal_window._game_client(api, 1, 77))
            names[1] = 'TTVPWindowForm'
            def nonempty(hwnd, rect):
                c.cast(rect, c.POINTER(w.RECT)).contents.right = 500
                return True
            api.GetClientRect.side_effect = nonempty
            self.assertFalse(gal_window._game_client(api, 1, 77))
            api.GetWindow.return_value = None
            self.assertTrue(gal_window._game_client(api, 1, 77))

    def test_scenic_nvl_only_recognizes_top_paragraphs(self):
        read = Mock(return_value=[dict(text='雨がやんだ。', x=54, y=20, w=170, h=20)])
        reader = gal_nvl.Reader(read)
        im = Image.new('RGB', (640, 480), (112, 107, 95))
        draw = ImageDraw.Draw(im)
        for i in range(8):
            draw.rectangle((54+i*23, 20, 68+i*23, 39), fill='white')
        self.assertEqual(reader.detect(im), ('', '雨がやんだ。'))
        self.assertEqual(reader.detect(im), ('', '雨がやんだ。'))
        read.assert_called_once()
        draw.rectangle((24, 22, 137, 112), fill='white')
        self.assertIsNone(reader.detect(im))
        self.assertFalse(reader.active)
        read.assert_called_once()

    def test_majiro_archive_group_not_an_arc_extension(self):
        names = ['scenario.arc', 'fastdata.arc', 'stream.arc', 'data1.arc']
        self.assertEqual(gal_engine.high_confidence([{'path':p} for p in names]), 'Majiro')
        for missing in names:
            self.assertNotEqual(gal_engine.high_confidence([{'path':p} for p in names if p!=missing]), 'Majiro')

    def test_default_bookmark_label_and_save(self):
        rows=[dict(x=24,y=11,w=480,h=17,text="しおり ２をロードします。よろしいですか？"),
              dict(x=150,y=60,w=48,h=18,text="はい"),dict(x=320,y=60,w=68,h=18,text="いいえ")]
        self.assertEqual(len(gal_visual.load_dialog(rows, 0, 0, 640, 480)), 2)
        rows[0]['text']=rows[0]['text'].replace('ロード','セーブ')
        self.assertFalse(gal_visual.load_dialog(rows, 0, 0, 640, 480))


class TransitionTests(unittest.TestCase):
    def setup_click(self, key=gal_visual.LOAD_KEY, x=50):
        self.win=SimpleNamespace(bound=(1,200,120,-1))
        self.watch=gal_visual.Watch()
        self.watch.bound=self.win.bound
        self.after=Image.new('RGB',(200,120),'black')
        item=gal_visual.Evidence(key,['yes','no'],((35,30,65,50),(135,30,165,50)),
                                 Image.new('RGB',(200,120),'white'),0)
        self.watch.evidence=item
        for i,down in enumerate([False, True, False]):
            item.sample((down,x,40),i*.1)
        return item

    def observe(self, at, blocked=False):
        with patch.object(gal_visual.time,'monotonic',return_value=at):
            return self.watch.check(self.win,self.after,[],blocked)

    def test_single_slot_frame_never_confirms_alone(self):
        item=self.setup_click()
        self.assertIsNone(self.observe(.4, True))
        self.assertIsNone(self.observe(.8))
        self.assertEqual(self.observe(1.2),(item,0))

    def test_reject_long_or_repeated_overlay_rebind_cancel_and_story_clicks(self):
        for mode in ('late','repeated','rebind','cancel','story'):
            with self.subTest(mode=mode):
                self.setup_click('choice' if mode=='story' else gal_visual.LOAD_KEY,150 if mode=='cancel' else 50)
                if mode=='rebind':
                    self.win.bound=(2,200,120,-1)
                self.assertIsNone(self.observe(1.0 if mode=='late' else .4,True))
                if mode=='repeated':
                    self.assertIsNone(self.observe(.55,True))
                self.assertIsNone(self.watch.evidence)
