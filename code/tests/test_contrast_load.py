"""Synthetic color changes during a load prompt. No real game frames."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_visual as visual


def row(text, x, y, w):
    return dict(text=text, x=x, y=y, w=w, h=18)


class HighlightedLoad(unittest.TestCase):
    def setUp(self):
        self.head = [row('記録３をロードします。', 30, 12, 180), row('よろしいですか？', 212, 12, 138)]
        self.yes, self.no = row('はい', 92, 45, 36), row('いいえ', 232, 45, 54)
        self.buttons = [self.yes, self.no]
        self.im = Image.new('RGB', (400, 100), (180, 180, 180))
        self.im.paste((130, 130, 255), (92, 45, 128, 63))
        self.im.paste('white', (232, 45, 286, 63))

    def observe(self, rows, read):
        return visual.contrast_load(rows, self.im, read, 0, 0, *self.im.size)

    def test_white_label_on_light_background(self):
        seen = self.head + [self.yes]
        self.assertFalse(visual.load_dialog(seen, 0, 0, *self.im.size))

        def recover(mask):
            self.assertEqual(mask.getpixel((100, 50)), 255)
            self.assertEqual(mask.getpixel((240, 50)), 255)
            self.assertEqual(mask.getpixel((200, 50)), 0)
            return self.buttons

        boxes = self.observe(seen, recover)
        self.assertEqual(len(boxes), 2)
        self.assertLess(boxes[0][0], boxes[1][0])

    def test_blue_hover_recovers_complete_question_and_both_buttons(self):
        seen = self.head + [row('い', 110, 45, 18)]
        read = Mock(side_effect=[self.head + [self.yes], self.buttons])
        self.assertEqual(len(self.observe(seen, read)), 2)
        self.assertEqual(read.call_count, 2)
        self.assertEqual(read.call_args_list[0].args[0].getpixel((100, 50)), 255)

    def test_wrong_prompt_ambiguous_or_moved_buttons_do_not_confirm(self):
        for second in ([self.yes], [self.no], [self.yes, self.yes], self.buttons + [self.no],
                       [dict(self.yes, x=132), self.no], [self.yes, dict(self.no, x=100)]):
            self.assertFalse(self.observe(self.head + [self.yes], Mock(return_value=second)))
        read = Mock()
        self.assertFalse(self.observe([row('記録３をセーブします。', 30, 12, 180),
                                       self.head[1], self.yes], read))
        self.assertFalse(self.observe([self.head[1], self.no], read))
        read.assert_not_called()

    def test_orange_hover_keeps_stacked_positions_without_an_assumed_order(self):
        image = Image.new('RGB', (320, 140), (30, 30, 65))
        image.paste((255, 74, 24), (131, 50, 149, 68))
        image.paste('white', (131, 70, 149, 88))
        question = [row('要读取这个存档吗？', 50, 10, 180)]
        for glyphs, first in [('是否', 50), ('否是', 70)]:
            read = Mock(return_value=[row(glyphs, 20, 20, 40)])
            boxes = visual.stacked_load(question, image, read, 0, 0)
            self.assertEqual(boxes[0][1], first)
            self.assertEqual(len(boxes), 2)
        self.assertFalse(visual.stacked_load(question, image, lambda _: [], 0, 0))

    def test_row_retry_still_requires_the_complete_prompt_and_both_answers(self):
        self.im = Image.new('RGB', (400, 140), 'white')
        seen = [row('記録３をロー下します。よろしいですか？', 30, 30, 325),
                dict(self.yes, y=90), row('しをしえ', 232, 90, 54)]
        answers = [dict(r, y=9) for r in self.buttons]
        retry = Mock(side_effect=[self.head, answers])
        boxes = self.observe(seen, retry)
        self.assertEqual(boxes, ((88, 87, 132, 111), (228, 87, 290, 111)))
        self.assertTrue(all(call.args[0].height < self.im.height for call in retry.call_args_list))
        for question, buttons in [([seen[0]], answers), (self.head, answers[:1]),
                                  (self.head, answers + [answers[0]]), (self.head[1:], answers)]:
            self.assertFalse(self.observe(seen, Mock(side_effect=[question, buttons])))


if __name__ == '__main__':
    unittest.main()
