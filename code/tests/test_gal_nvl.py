"""Synthetic frames and original text only. No live window or native OCR."""
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_nvl
import gal_live

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None


def line(text, y=18, x=58, w=320):
    return dict(text=text, x=x, y=y, w=w, h=24)


def frame(mark, y=18):
    image = Image.new("RGB", (640, 480))
    ImageDraw.Draw(image).rectangle((55, y, 350+mark, y+22), fill="white")
    return image


@unittest.skipUnless(Image, "requires Pillow")
class Novel(unittest.TestCase):
    def test_cumulative_pages_and_wraps_only_emit_the_new_sentence(self):
        beginning = "今朝は雲がなかった。"
        next_line = "屋根に三羽の鳥が並んでいる。"
        same_row = "もう一羽来たよ。"
        read = Mock(side_effect=[
            [line(beginning + ">")],
            [line("並んでいる。", 76, 32), line(beginning), line("屋根に三羽の鳥が", 47)],
            [line(beginning), line("屋根に三羽の鳥が", 47), line("並んでいる。" + same_row + "▶", 76, 32)],
            [line("夕方の空は赤く染まった。")],
        ])
        reader = gal_nvl.Reader(read)
        stable = gal_live.Stable()
        for i, expected in enumerate((beginning, next_line, same_row, "夕方の空は赤く染まった。")):
            image = frame(i)
            pair = reader.detect(image)
            self.assertTrue(reader.active)
            self.assertEqual(pair, ("", expected))
            self.assertIsNone(stable.feed(pair, i))
            self.assertEqual(stable.feed(reader.detect(image.copy()), i+.4), pair)
            self.assertIsNone(stable.feed(reader.detect(image.copy()), i+.8))
        self.assertEqual(read.call_count, 4)

    def test_page_start_in_the_middle_and_typewriter(self):
        read = Mock(side_effect=[
            [line("雲が流れる。橋まで走ろう。")],
            [line("雲が流れる。橋まで走ろう。"), line("日が暮れる", 47)],
            [line("雲が流れる。橋まで走ろう。"), line("日が暮れる前に。", 47)],
        ])
        reader = gal_nvl.Reader(read)
        self.assertEqual(reader.detect(frame(1)), ("", "橋まで走ろう。"))
        self.assertIsNone(reader.detect(frame(2)))
        self.assertTrue(reader.active)
        self.assertEqual(reader.detect(frame(3)), ("", "日が暮れる前に。"))

    def test_prologue_center_and_right_to_left_engine_order(self):
        read = Mock(return_value=[line("動き出した。", 212, 335, 182), line("風車がまた", 213, 115, 216)])
        reader = gal_nvl.Reader(read)
        self.assertEqual(reader.detect(frame(1, y=212)), ("", "風車がまた動き出した。"))

    def test_moving_page_icon_misread_as_kanji_requires_matching_geometry(self):
        text = "鳥の影が戻ってきた。"
        reader = gal_nvl.Reader(Mock(return_value=[line(text+"日", w=331)]))
        for y in (19, 22):
            image = frame(0)
            ImageDraw.Draw(image).polygon(
                [(369, y), (380, y), (386, y+6), (386, y+17), (369, y+17)], outline="white")
            self.assertEqual(reader.detect(image), ("", text))
        # A real next glyph after a full stop must not be removed as a cursor.
        image = frame(0)
        ImageDraw.Draw(image).rectangle((369, 20, 386, 37), outline="white")
        self.assertIsNone(reader.detect(image))
        self.assertTrue(reader.active)

    def test_normal_scene_blank_and_bottom_caption_are_left_to_the_caller(self):
        read = Mock(side_effect=AssertionError("should not invoke OCR"))
        reader = gal_nvl.Reader(read)
        for image in (Image.new("RGB", (640,480), "black"), Image.new("RGB", (640,480), "white"),
                      Image.new("RGB", (640,480), "orange"), frame(1,y=390)):
            self.assertIsNone(reader.detect(image))
            self.assertFalse(reader.active)

    def test_settings_sidebar_transient_ocr_and_unrelated_letters(self):
        for rows in [[line("タイトルに戻りますか？")],
                     [line("LOAD"), line("もう一度読み込みますか？", 47)],
                     [line("文字を入れました。", x=330, w=200)],
                     [line("Start game")], [], [line("い")]]:
            with self.subTest(count=len(rows)):
                reader = gal_nvl.Reader(Mock(return_value=rows))
                self.assertIsNone(reader.detect(frame(1)))
                self.assertFalse(reader.active)


if __name__ == "__main__":
    unittest.main()
