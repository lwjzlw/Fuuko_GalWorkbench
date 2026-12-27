"""Exercise load decisions through the live loop and actual temporary SQLite books."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_live as live
import gal_live_book
import gal_visual as visual


A = '紙の船が雨の水たまりに浮かんでいた。'
NEAR = A.replace('紙', '木')
B = '帰り道で黄色い傘を見つけた。'
C = '駅の向こうに虹がかかった。'
YES, NO, IDLE, SWAP = 'yes', 'no', 'idle', 'swapped'
DARK, LOST, BLANK, WAIT = 'black', 'lost', 'blank', 'dialog pixels with new caption'
PROMPTS = (YES, NO, IDLE, SWAP)


def twice(*values):
    return [v for v in values for _ in range(2)]


def frame(value):
    if value == LOST:
        return None
    # WAIT shows B before the confirmation-button region has finished changing.
    shade = {DARK: 0, BLANK: 110, A: 140, NEAR: 160, B: 180, C: 200,
             WAIT: 180, SWAP: 32}.get(value, 30)
    image = Image.new('L', (800, 450), shade)
    if value == WAIT:
        image.paste(30, (0, 120, 800, 190))
    return image


def boxes(value):
    def line(text, x, y, w):
        return dict(text=text, x=x, y=y, w=w, h=20)
    if value in PROMPTS:
        left, right = ('いいえ', 'はい') if value == SWAP else ('はい', 'いいえ')
        return [line('ロードしますか？', 250, 50, 220), line(left, 100, 150, 80),
                line(right, 500, 150, 80)]
    if value == BLANK:
        return []
    return [line(B if value == WAIT else value, 70, 300, 620)]


class FirstAfterLoad(unittest.TestCase):
    def read(self, sequence):
        with tempfile.TemporaryDirectory() as path:
            service = SimpleNamespace(data=Path(path) / 'resources', get_game=lambda _: {})
            manager = live.Manager(service)
            follow = live.Follow(manager, 'demo', 'original', [0, 0, 100, 100], True)
            manager.active['demo'] = follow
            follow.identity = (1, 1, 'example')
            clock = SimpleNamespace(now=10., value=None)
            clock.monotonic = lambda: clock.now
            window = SimpleNamespace(bound=5, frame=lambda: frame(clock.value))
            stream = iter(sequence)
            sessions = [follow.id]

            def advance(_delay):
                self.assertNotIn('重试', follow.message)
                if sessions[-1] != follow.id:
                    sessions.append(follow.id)
                clock.now += .4
                clock.value = next(stream, None)
                return clock.value is None

            class Watch(visual.Watch):
                def arm(self, win, key, options, rects, image, valid):
                    self.cancel()
                    self.bound = win.bound
                    self.evidence = visual.Evidence(key, options, rects, image, clock.now)
                    if clock.value == IDLE:
                        return
                    x = 520 if clock.value == NO else 120
                    for step, pressed in enumerate((False, True, False), 1):
                        self.evidence.sample((pressed, x, 160), clock.now + step * .01)

            follow.menu = Watch()
            follow.stop = SimpleNamespace(wait=advance, is_set=lambda: False)
            modules = dict(gal_ocr=SimpleNamespace(recognize=lambda _: boxes(clock.value)),
                           gal_buttons=SimpleNamespace(bands=lambda _: []))
            with (patch.dict(sys.modules, modules), patch.object(live, 'time', clock),
                  patch.object(visual, 'time', clock),
                  patch.object(live.gal_window, 'GameWindow', return_value=window)):
                follow.loop()
                follow.flush()
            # Reopen on disk after both the tracker and UI cache are out of the loop.
            return [[r['text'] for r in gal_live_book.LiveBook(service, 'demo', sid).history()]
                    for sid in sessions]

    def test_same_or_nearly_same_first_caption_once(self):
        for first in (A, NEAR):
            with self.subTest(first=first):
                self.assertEqual(self.read(twice(A, YES, first, first, B)), [[A], [first, B]])

    def test_same_caption_after_two_loads_and_empty_frames(self):
        self.assertEqual(self.read(twice(A, YES, A, YES, BLANK, A)), [[A], [A], [A]])

    def test_late_confirmation_assigns_stable_caption_only_to_new_book(self):
        self.assertEqual(self.read(twice(A, YES) + [WAIT, B] + twice(C)), [[A], [B, C]])

    def test_late_confirmation_discards_one_frame_flash(self):
        self.assertEqual(self.read(twice(A, YES) + [WAIT] + twice(C)), [[A], [C]])

    def test_prompt_return_invalidates_pending_background_text(self):
        self.assertEqual(self.read(twice(A, YES, WAIT, NO, A, C)), [[A, C]])

    def test_no_or_no_click_keeps_original_history(self):
        for choice in (NO, IDLE):
            with self.subTest(choice=choice):
                self.assertEqual(self.read(twice(A, choice, A, B)), [[A, B]])

    def test_buttons_reordered_after_arming(self):
        self.assertEqual(self.read(twice(A, YES, SWAP, A, B)), [[A, B]])

    def test_flash_across_capture_interruption_is_not_stable(self):
        for gap in (LOST, DARK):
            with self.subTest(gap=gap):
                sequence = twice(A, YES, B) + [C, gap, C] + twice(A)
                self.assertEqual(self.read(sequence), [[A], [B, A]])

    def test_ordinary_hold_tolerates_minor_ocr_jitter(self):
        self.assertEqual(self.read(twice(A, NEAR, B)), [[A, B]])


if __name__ == '__main__':
    unittest.main()
