"""Strict load verification for vertically arranged Chinese confirmation buttons."""
import sys
from pathlib import Path
import unittest
from unittest.mock import Mock

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_visual as visual

QUESTION = '要读取这个存档吗？'


def row(text, x, y, w=18, h=18):
    return dict(text=text, x=x, y=y, w=w, h=h)


class StackedPromptTests(unittest.TestCase):
    def setUp(self):
        self.question = row(QUESTION, 50, 10, 180, 20)
        self.yes = row('是', 131, 50)
        self.no = row('否', 131, 70)
        self.image = Image.new('L', (320, 140), 30)
        for y in (50, 70):
            self.image.paste(220, (131, y, 149, y + 18))
        self.rects = ((141, 80, 159, 98), (141, 100, 159, 118))

    def direct(self, *rows):
        return visual.load_dialog(list(rows), 10, 30, 400, 200)

    def test_order_follows_labels_not_vertical_order(self):
        self.assertEqual(self.direct(self.question, self.yes, self.no), self.rects)
        self.assertEqual(self.direct(self.question, dict(self.yes, text='否'),
                                     dict(self.no, text='是')), self.rects[::-1])
        self.assertFalse(self.direct(self.question, self.yes, dict(self.no, y=67)))

    def test_recover_missing_label_only_from_explicit_pixel_reread(self):
        for labels, expected in [('是否', self.rects), ('否是', self.rects[::-1]),
                                 ('否', ()), ('是', ()), ('是是', ()), ('是否继续', ())]:
            read = Mock(return_value=[row(labels, 20, 10)])
            self.assertEqual(visual.stacked_load([self.question], self.image, read, 10, 30), expected)
        read = Mock(return_value=[row('否是', 20, 10)])
        self.assertFalse(visual.stacked_load([self.question, self.no], self.image, read, 10, 30))

    def test_missing_glyph_or_clipped_question(self):
        read = Mock()
        self.image.paste(30, (130, 45, 150, 69))
        for p in (self.question, dict(self.question, y=116)):
            self.assertFalse(visual.stacked_load([p, self.no], self.image, read, 10, 30))
        read.assert_not_called()

    def test_save_delete_and_slot_pages_never_confirm(self):
        read = Mock()
        for phrase in ('要保存到这个存档吗？', '是否覆盖存档？', '要删除这个存档吗？',
                       '读取进度', '是否返回标题？', '打开这个存档吗？'):
            head = dict(self.question, text=phrase)
            self.assertFalse(self.direct(head, self.yes, self.no))
            self.assertFalse(visual.stacked_load([head, self.no], self.image, read, 10, 30))
        read.assert_not_called()
        self.assertTrue(visual.system_screen([row('№Data', 50, y) for y in (20, 45, 70)]))
        self.assertTrue(visual.system_screen([row('S c e n a r i o：', 50, 20)]))
        self.assertFalse(visual.system_screen([row('通りを歩く。', 50, 20)]))


if __name__ == '__main__':
    unittest.main()
