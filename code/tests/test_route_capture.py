"""Synthetic play sessions and OCR geometry. No camera, process or model."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_choices
import gal_live
import gal_live_book
import gal_route_help as helper


OPTIONS = ["橋を渡る", "駅に戻る"]


class CaptureTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="gal-route-test-")
        self.addCleanup(temp.cleanup)
        tools = Path(temp.name)
        self.service = SimpleNamespace(tools=tools, data=tools / "resources", get_game=lambda gid: {})
        model = patch.object(gal_live_book.reading_models, "generate", side_effect=AssertionError("no model"))
        model.start()
        self.addCleanup(model.stop)

    def run_action(self, action="map", game="spring", **kwargs):
        return helper.dispatch(self.service, dict(game_id=game, action=action, **kwargs))

    def capture(self, anchor=None, session="one", origin="ocr", index=None, options=OPTIONS):
        return helper.capture(self.service, "spring", session, list(options), index, origin, anchor or {})

    def approve(self, key, version=0, **kwargs):
        return self.run_action("add", source_key=key, version=version, kind="choice",
                               options=list(OPTIONS), title="橋の手前", **kwargs)

    def test_accept_locate_and_undo_return_to_exact_line(self):
        self.assertEqual(self.run_action()["pending"], [])
        self.assertFalse(self.service.data.exists())
        live = gal_live_book.LiveBook(self.service, "spring", "one")
        live.append("雨が止んだ。")
        at = live.append("ここで決めよう。", "風")
        key = self.capture(at)
        self.assertEqual(key, self.capture(at))
        live.append("もう夕方だ。")
        other = gal_live_book.LiveBook(self.service, "spring", "two").append("別の道。")
        candidate, = self.run_action()["pending"]
        self.assertEqual(candidate["options"], OPTIONS)
        self.assertIsNone(candidate["index"])
        self.assertEqual(self.run_action(game="winter")["pending"], [])
        # Client parameters cannot move a captured choice into another session.
        added = self.approve(key, session_id="two", scene=other["scene"], line=other["line"])
        node, = added["nodes"]
        self.assertEqual((node["session_id"], node["line"]), ("one", at["line"]))
        self.assertEqual(node["visited"], [])
        self.assertEqual(added["pending"], [])
        self.assertEqual(self.run_action("locate", id=node["id"]),
                         dict(pos=at["pos"], scene=at["scene"], route=at["route"]))
        with self.assertRaises(ValueError):
            self.approve(key, version=added["version"])
        undone = self.run_action("undo", version=added["version"])
        self.assertEqual(undone["nodes"], [])
        self.assertEqual([p["key"] for p in undone["pending"]], [key])
        with self.assertRaises(ValueError):
            self.run_action("locate", id=node["id"])
        again, = self.approve(key, version=undone["version"], index=1)["nodes"]
        self.assertNotEqual(again["id"], node["id"])
        self.assertEqual(again["visited"], [1])
        self.assertEqual(live.history()[1], at)

    def test_skip_repeated_frame_does_not_revive_ignored_choice(self):
        key = self.capture()
        self.assertEqual(self.run_action("ignore", key=key)["pending"], [])
        self.capture()
        self.assertEqual(self.run_action()["pending"], [])
        with self.assertRaises(ValueError):
            self.approve(key)
        next_key = self.capture(session="two")
        self.assertNotEqual(key, next_key)
        self.assertEqual([p["key"] for p in self.run_action()["pending"]], [next_key])

    def test_late_journal_selection_updates_candidate_without_automatic_visit(self):
        live = gal_live_book.LiveBook(self.service, "spring", "one")
        at = live.append("どちらにしよう。")
        key = self.capture(at, origin="journal")
        self.assertEqual(key, self.capture(at, origin="journal", index=1))
        result = self.run_action()
        self.assertEqual(result["nodes"], [])
        item, = result["pending"]
        self.assertEqual((item["origin"], item["index"]), ("journal", 1))
        node, = self.approve(key, index=1)["nodes"]
        self.assertEqual(node["visited"], [1])
        self.assertNotEqual(key, self.capture(live.append("もう一度。"), origin="journal"))

    def test_no_caption_has_no_invented_location(self):
        key = self.capture()
        node, = self.approve(key)["nodes"]
        self.assertIsNone(node["line"])
        with self.assertRaises(ValueError):
            self.run_action("locate", id=node["id"])

    def test_bounds_and_cross_game_reference(self):
        for options in ([], ["一つ"], ["一つ"] * 33):
            self.assertIsNone(self.capture(options=options))
        key = self.capture()
        with self.assertRaises(ValueError):
            self.run_action("add", game="winter", version=0, source_key=key,
                            title="冬", options=OPTIONS)
        self.assertEqual(self.run_action(game="winter")["nodes"], [])


class ChoiceDetectorTests(unittest.TestCase):
    def setUp(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow required for synthetic OCR frames")
        self.frame = Image.new("RGB", (800, 600), "black")

    @staticmethod
    def lines(part, options):
        return [dict(text=t, x=part.width//2 - 70, y=part.height//2 - 40 + i*60, w=140, h=20)
                for i, t in enumerate(options)]

    def test_stable_centered_options_are_not_captions_and_cursor_is_not_a_vote(self):
        reads = []
        def recognize(part):
            reads.append(part.size)
            return self.lines(part, ["▶ " + OPTIONS[0], OPTIONS[1]]) if part.width == 800 else []
        detector = gal_live.Detector(recognize, watch_choices=True)
        stable = gal_choices.Stable()
        for when, expected in ((1, None), (1.37, OPTIONS), (1.74, None)):
            self.assertIsNone(detector.detect(self.frame, gal_live.DEFAULT))
            self.assertEqual(detector.options, OPTIONS)
            self.assertEqual(stable.feed(detector.options, when), expected)
        self.assertEqual(len(reads), 2)  # unchanged crops use the cached recognition

    def test_custom_region_rejects_menu_and_accepts_dialogue_after_options(self):
        labels = OPTIONS
        detector = gal_live.Detector(lambda part: self.lines(part, labels), watch_choices=True)
        custom = [10, 15, 80, 65]
        self.assertIsNone(detector.detect(self.frame, custom))
        self.assertEqual(detector.options, OPTIONS)
        labels = ["セーブ", "ロード"]
        self.frame.paste("white", (0, 0, 800, 600))
        self.assertIsNone(detector.detect(self.frame, custom))
        self.assertEqual(detector.options, [])
        labels = ["もうすぐ雨が降る。"]
        self.frame.paste("gray", (0, 0, 800, 600))
        self.assertEqual(detector.detect(self.frame, custom), ("", labels[0]))
        self.assertEqual(detector.options, [])


if __name__ == "__main__":
    unittest.main()
