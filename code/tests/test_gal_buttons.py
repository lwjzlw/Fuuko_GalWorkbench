"""Synthetic color fields and mocked OCR, no game or recognizer required."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_buttons as gb

try:
    from PIL import Image, ImageDraw
except ImportError:
    Image = None


def panel(count=3, hover=None, width=1280, ys=None, color=(75, 143, 205)):
    height = round(width * .5625)
    image = Image.new("RGB", (width, height), (46, 48, 55))
    draw = ImageDraw.Draw(image)
    for i in range(count):
        y = round(height * (ys[i] if ys else .17+i/12))
        h = round(height / 18)
        fill = (184, 104, 46) if hover == i else color
        draw.rectangle((width//4, y, width*3//4, y+h-1), fill)
        draw.rectangle((width//2-h//2, y+h//4, width//2+h//2, y+h*3//4), (243, 243, 249))
    return image


def reader(*labels):
    sequence = iter(labels)
    def read(image):
        text = next(sequence, "")
        return ([dict(text=text, x=image.width//2-30, y=8, w=60, h=20)] if text else [])
    return read


@unittest.skipUnless(Image, "requires Pillow")
class Bands(unittest.TestCase):
    def test_geometry_and_hover_are_scale_independent(self):
        for width in (480, 960, 1280, 1920, 2560):
            for count in (2, 4):
                image = panel(count, hover=1, width=width)
                rects = gb.bands(image)
                self.assertEqual(len(rects), count)
                for i, (left, top, right, bottom) in enumerate(rects):
                    self.assertAlmostEqual(top/image.height, .17+i/12, delta=.009)
                    self.assertAlmostEqual((bottom-top)/image.height, 1/18, delta=.009)
                    self.assertAlmostEqual(left/width, .25, delta=.02)
                    self.assertAlmostEqual(right/width, .75, delta=.02)

    def test_non_candidates_do_not_invoke_ocr(self):
        for image in [panel(1), panel(8), panel(color=(125, 125, 125)),
                      panel(3, ys=[.15, .23, .38]), Image.new("RGB", (640, 360), (55, 141, 215))]:
            self.assertEqual(gb.bands(image), [])
            self.assertEqual(gb.read_bands(image, lambda _: self.fail("unexpected OCR")), [])

    def test_text_geometry_is_in_frame_coordinates_and_in_screen_order(self):
        image = panel(3, hover=1)
        options = ["駅へ", "Turn left!", "橋を渡る"]
        lines = gb.read_bands(image, reader(*options))
        self.assertEqual([l["text"] for l in lines], options)
        for item, (l, t, r, b) in zip(lines, gb.bands(image)):
            self.assertTrue(l <= item["x"] < item["x"]+item["w"] <= r)
            self.assertTrue(t <= item["y"] < item["y"]+item["h"] <= b)

    def test_no_partial_ambiguous_or_menu_results(self):
        image = panel()
        for labels in [("右へ", "", "", "奥へ"), ("右へ", "左へ", "右へ"),
                       ("Load", "Save", "Back"), ("右へ", "左へ", "!!!")]:
            self.assertEqual(gb.read_bands(image, reader(*labels)), [])

    def test_bright_hover_fill_and_worker_failure(self):
        image = panel(count=2)
        draw = ImageDraw.Draw(image)
        y = round(image.height*.17)
        draw.rectangle((320, y, 960, y+39), (224, 231, 240))
        draw.rectangle((620, y+10, 660, y+30), (40, 40, 40))
        self.assertEqual(len(gb.read_bands(image, reader("左へ", "右へ"))), 2)
        def failed(crop):
            raise RuntimeError("no recognizer")
        self.assertEqual(gb.read_bands(image, failed), [])

    def test_retry_missed_spaced_punctuation_uses_readers_actual_result(self):
        image = panel(count=2)
        draw = ImageDraw.Draw(image)
        for i in range(2):
            y = round(image.height*(.17+i/12))
            draw.rectangle((684, y+12, 687, y+25), "white")
        answers = iter(["Walk", "Walk!", "Wait", "Wait?"])
        def read(crop):
            label = next(answers)
            w = 78 if len(label) == 5 else 40
            return [dict(text=label, x=crop.width//2-w//2, y=8, w=w, h=20)]
        self.assertEqual([l["text"] for l in gb.read_bands(image, read)], ["Walk!", "Wait?"])


if __name__ == "__main__":
    unittest.main()
