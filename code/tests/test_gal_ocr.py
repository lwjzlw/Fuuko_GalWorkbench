"""Synthetic-only OCR checks. No windows, live game files, or network."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import struct
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_ocr as ocr
try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    Image = None


class OcrTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='gal-ocr-tests-')
        self.addCleanup(temp.cleanup)
        work = patch.object(ocr, '_WORK', Path(temp.name))
        work.start()
        self.addCleanup(work.stop)
        self.addCleanup(ocr.close)

    @unittest.skipIf(Image is None, 'Pillow unavailable')
    def test_transform_and_clip(self):
        im = Image.new('RGB', (250, 100))
        im.putpixel((20, 20), (255, 255, 255))
        with patch.object(ocr, '_send', return_value=[
            dict(text=' 今 日 は Hello World 。 ', x=21, y=31, w=500, h=163)
        ]) as send:
            self.assertEqual(ocr.recognize(im), [dict(text='今日はHello World。', x=10, y=15, w=240, h=82)])
            data, = send.call_args.args
            self.assertEqual(struct.unpack_from('<II', data), (500, 200))
            self.assertEqual(data[8], 255)
            self.assertEqual(len(data), 8 + 500 * 200)
            self.assertEqual(ocr.recognize(Image.new('RGB', (100, 100))), [])
            self.assertEqual(send.call_count, 1)

    @unittest.skipUnless(os.name == 'nt', 'Windows-only dependency')
    def test_missing_compiler_explained(self):
        with patch.object(Path, 'is_file', return_value=False), self.assertRaisesRegex(RuntimeError, 'csc.exe'):
            ocr._start()

    def test_timeout_releases_lock(self):
        with patch.object(ocr, '_TIMEOUT', .01), patch.object(ocr, '_start'), \
                patch.object(ocr, '_exchange', return_value=None), self.assertRaisesRegex(RuntimeError, '超时'):
            ocr._send(b'')
        self.assertFalse(ocr._LOCK.locked())

    def test_parallel_requests_do_not_share_replies(self):
        active = []
        def exchange(p, data, reply):
            active.append(data)
            time.sleep(.005)
            result = active.copy()
            active.remove(data)
            reply.put(result)
        with patch.object(ocr, '_start'), patch.object(ocr, '_exchange', exchange), \
                ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(list(pool.map(ocr._send, range(8))), [[i] for i in range(8)])

    @unittest.skipUnless(os.name == 'nt' and Image and os.environ.get('GAL_TEST_JA_OCR') == '1',
                         'Set GAL_TEST_JA_OCR=1 to run Windows Japanese OCR on synthetic samples')
    def test_synthetic_japanese_windows_ocr(self):
        font = ImageFont.truetype('meiryo.ttc', 18)
        for dark in (True, False):
            im = Image.new('RGB', (720, 120), 'black' if dark else 'white')
            ImageDraw.Draw(im).text((8, 8), '昨日の空は青かった。\n明日は駅の前で会いましょう。',
                                    fill='white' if dark else 'black', font=font)
            rows = ocr.recognize(im)
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]['text'], '昨日の空は青かった。')
            self.assertIn('明日は駅の前', rows[1]['text'])
            self.assertLess(rows[0]['y'], rows[1]['y'])
            for row in rows:
                self.assertTrue(0 <= row['x'] < row['x'] + row['w'] <= im.width)
                self.assertTrue(0 <= row['y'] < row['y'] + row['h'] <= im.height)
            if dark:
                child = ocr._child
            else:
                self.assertIs(child, ocr._child)
        ocr.close()
        self.assertIsNotNone(child.poll())
        self.assertEqual(list(ocr._WORK.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
