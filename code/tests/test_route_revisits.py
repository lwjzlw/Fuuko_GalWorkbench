"""Synthetic menu redisplay and route cursor checks. No running game."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_auto_routes as auto
import gal_route_help as helper
from gal_live_book import LiveBook

FORK = ["海を見に行く", "橋を渡る"]
NEXT = ["明日を待つ", "灯りを消す"]
BACKDROP = "18f25ce4a802bd98"


class RouteRevisits(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.service = SimpleNamespace(get_game=lambda game: {}, data=folder / "resources")
        self.rows = {}

    def say(self, sid, text):
        self.rows[sid] = LiveBook(self.service, "a", sid).append(text, "冬")
        return self.rows[sid]["line"]

    def show(self, sid, options=FORK):
        return auto.capture(self.service, "a", sid, options, None, "ocr", self.rows.get(sid, {}))

    def click(self, sid, index, options=FORK, *, key=None, **evidence):
        if key is None:
            key = self.show(sid, options)
        proof = auto.visual_proof(options, index, candidate_key=key, **evidence)
        return auto.capture(self.service, "a", sid, options, index, "visual", self.rows.get(sid, {}), proof)

    def route(self, action="map", **p):
        return helper.dispatch(self.service, dict(action=action, game_id="a", **p))

    def test_unmatched_load_follows_a_separate_branch(self):
        self.click("A", 0)
        self.click("B", 1, loaded_from="A")
        self.click("B", 1, NEXT)
        view = self.route()
        first, second, last = view["nodes"]
        self.assertEqual(first["visited"], [0])
        self.assertIsNone(second["parent"])
        self.assertEqual(last["via"], 1)
        self.assertEqual(view["path"], [dict(id=2, index=1), dict(id=3, index=1)])
        self.route("undo", version=3)
        self.assertEqual(self.route("undo", version=4)["path"], [dict(id=1, index=0)])

    def test_reused_backdrop_cannot_override_verified_different_location(self):
        self.say("A", "月が見えた。")
        self.click("A", 0, anchor=BACKDROP)
        later = self.say("A", "暗い道。")
        self.say("B", "暗い道。")
        self.click("B", 1, loaded_from="A", loaded_line=later, anchor=BACKDROP)
        self.assertEqual(len(self.route()["nodes"]), 2)

    def test_note_does_not_pin_an_automatic_cursor(self):
        self.click("A", 0, anchor=BACKDROP)
        self.route("edit", id=1, title="沿岸", note="保存", version=1)
        self.click("B", 1, loaded_from="A", anchor=BACKDROP)
        self.click("B", 1, NEXT)
        view = self.route()
        self.assertEqual(view["nodes"][0]["note"], "保存")
        self.assertEqual(view["path"], [dict(id=1, index=1), dict(id=2, index=1)])

    def test_historical_correction_does_not_pin_current_pos(self):
        first = self.click("A", 0, anchor=BACKDROP)
        self.click("B", 0, loaded_from="A", anchor=BACKDROP)
        self.route("correct_choice", id=1, index=1, capture_key=first, version=2)
        self.click("B", 1, NEXT)
        view = self.route()
        self.assertEqual(view["nodes"][0]["visited"], [0, 1])
        self.assertEqual(view["path"], [dict(id=1, index=0), dict(id=2, index=1)])

    def test_manual_cursor_stays_pinned_across_multiple_autos_and_note(self):
        self.click("A", 0, anchor=BACKDROP)
        self.route("choose", id=1, index=1, version=1)
        self.route("edit", id=1, title="沿岸", note="保存", version=2)
        self.click("B", 0, loaded_from="A", anchor=BACKDROP)
        self.click("B", 1, NEXT)
        self.click("C", 0, loaded_from="B")
        self.assertEqual(self.route()["path"], [dict(id=1, index=1)])

    def test_repeated_display_preserves_both_picks_without_inventing_a_link(self):
        self.say("A", "短い休憩。")
        first = self.click("A", 0)
        again = self.show("A")
        self.assertNotEqual(first, again)
        self.assertEqual(self.show("A"), again)
        self.assertEqual([row["key"] for row in self.route()["pending"]], [again])
        self.click("A", 1, key=again)
        self.click("A", 0, key=again)
        self.click("A", 1, key=first)
        view = self.route()
        self.assertFalse(view["pending"])
        self.assertEqual([(n["parent"], n["visited"]) for n in view["nodes"]],
                         [(None, [0]), (None, [1])])
        self.assertEqual(view["path"], [dict(id=2, index=1)])
        self.assertEqual(auto.notice(self.service, "a", "A", first)["index"], 0)
        self.assertEqual(auto.notice(self.service, "a", "A", again)["index"], 1)

    def test_new_display_does_not_resurrect_undo_or_ignored_choice(self):
        first = self.click("A", 0)
        self.route("undo", version=1)
        self.assertEqual(self.show("A"), first)
        self.route("ignore", key=first)
        self.assertEqual(self.show("A"), first)
        self.click("A", 1, key=first)
        self.assertFalse(self.route()["nodes"])
        self.assertFalse(self.route()["pending"])
