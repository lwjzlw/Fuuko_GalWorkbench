"""Only synthetic dialogue and internal evidence, no windows or running service."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_auto_routes as auto
import gal_route_help as helper
from gal_live_book import LiveBook


OPTIONS = ["海を見に行く", "橋を渡る"]
NEXT = ["明日を待つ", "灯りを消す"]
BACKDROP = "18f25ce4a802bd98"


class VisualRoutes(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.service = SimpleNamespace(get_game=lambda game: {}, data=folder / "resources")
        self.row = {}

    def say(self, sid, *lines):
        book = LiveBook(self.service, "a", sid)
        for text in lines:
            self.row[sid] = book.append(text, "冬")
        return self.row[sid]

    def show(self, sid, options=OPTIONS):
        return auto.capture(self.service, "a", sid, options, None, "ocr", self.row.get(sid, {}))

    def click(self, sid, index, options=OPTIONS, **evidence):
        proof = auto.visual_proof(options, index, **evidence)
        return auto.capture(self.service, "a", sid, options, index, "visual", self.row.get(sid, {}), proof)

    def route(self, action="map", **p):
        return helper.dispatch(self.service, dict(action=action, game_id="a", **p))

    def test_click_adopts_only_matching_candidate_and_receipt(self):
        self.say("A", "聞こえるか。")
        key = self.show("A")
        self.assertFalse(self.click("B", 0, candidate_key=key))
        self.assertFalse(self.click("A", 0, options=OPTIONS[::-1], candidate_key=key))
        self.assertFalse(self.route()["nodes"])
        self.say("A", "もう一度話してほしい。")
        self.assertEqual(self.click("A", 0, candidate_key=key), key)
        self.assertEqual(self.click("A", 1, candidate_key=key), key)
        view = self.route()
        self.assertEqual(view["version"], 1)
        self.assertFalse(view["pending"])
        self.assertIsNone(auto.notice(self.service, "a", "B", key))
        notice = auto.notice(self.service, "a", "A", key)
        self.assertEqual((notice["provider"], notice["confidence"], notice["index"]), ("窗口点选", "画面推断", 0))
        self.assertEqual(view["nodes"][0]["line"], 1)
        self.route("undo", version=1)
        self.click("A", 0, candidate_key=key)
        self.assertFalse(self.route()["nodes"])
        self.assertEqual(self.route()["pending"][0]["key"], key)

    def test_visual_is_internal_only(self):
        for options, index in [(OPTIONS, -1), (OPTIONS, True), (OPTIONS, 2), (["Ａ", "A"], 1)]:
            self.assertIsNone(auto.visual_proof(options, index))
        self.click("A", True)
        proof = auto.JournalChoice("1"*16, None, auto.digest(OPTIONS), 1)
        auto.capture(self.service, "a", "A", OPTIONS, 1, "visual", {}, proof)
        self.assertFalse(self.route()["nodes"])
        with self.assertRaises(ValueError):
            self.route("revisit", id=1, index=0, version=0)

    def test_anchor_cannot_be_menu_digest_or_blank(self):
        for anchor in ("0"*16, "f"*64, auto.digest(OPTIONS)[:16]):
            self.assertIsNone(auto.visual_proof(OPTIONS, 1, anchor=anchor).anchor)

    def test_no_crossing_unresolved_menu_or_reset(self):
        self.click("A", 1)
        self.show("A", NEXT)
        self.click("A", 0, ["歩く", "止まる"])
        self.assertIsNone(self.route()["nodes"][-1]["parent"])
        self.assertEqual(len(self.route()["pending"]), 1)

    def test_visual_continues_existing_confirmed_journal(self):
        key = self.show("A")
        proof = auto.JournalChoice("1"*16, None, auto.digest(OPTIONS), 1)
        self.assertEqual(auto.capture(self.service, "a", "A", OPTIONS, 1, "journal", {}, proof), key)
        self.click("A", 0, NEXT)
        node, child = self.route()["nodes"]
        self.assertEqual((child["parent"], child["via"]), (node["id"], 1))
        self.assertEqual(child["parent_event"], key)

    def test_ignored_and_manual_decisions_win(self):
        key = self.show("A")
        self.route("ignore", key=key)
        self.click("A", 1, candidate_key=key)
        self.assertFalse(self.route()["nodes"])
        key = self.show("B")
        self.route("add", source_key=key, options=OPTIONS, index=0, title="手记", version=0)
        self.click("B", 1, candidate_key=key)
        self.assertEqual(self.route()["nodes"][0]["visited"], [0])

    def test_same_choices_do_not_link_without_unique_anchor(self):
        self.click("A", 0, anchor=BACKDROP)
        self.click("B", 1, anchor=BACKDROP)  # no load
        self.click("C", 1, loaded_from="A")  # no independent evidence
        self.click("D", 1, anchor=BACKDROP, loaded_from="unknown")
        self.click("E", 1, options=OPTIONS[::-1], anchor=BACKDROP, loaded_from="A")
        self.say("A", "再び。")
        self.click("A", 0, anchor=BACKDROP)  # same backdrop used twice
        self.click("F", 1, anchor=BACKDROP, loaded_from="A")
        view = self.route()
        self.assertEqual(len(view["nodes"]), 7)
        self.assertFalse(any(n.get("replays") for n in view["nodes"]))
        self.assertFalse(view["nodes"][-1]["parent"])

    def test_conflicting_evidence_keeps_independent_nodes(self):
        first = self.say("A", "雨の夜。")
        self.click("A", 0, anchor=BACKDROP)
        self.say("A", "晴れた朝。")
        self.click("A", 0, anchor=BACKDROP[::-1])
        self.click("B", 1, anchor=BACKDROP[::-1], loaded_from="A", loaded_line=first["line"])
        self.assertEqual(len(self.route()["nodes"]), 3)

    def test_static_backdrop_cannot_override_different_dialogue(self):
        self.say("A", "約束の場所に向かっていた。", "もうすぐ彼女がやって来る。")
        self.click("A", 0, anchor=BACKDROP)
        self.say("B", "その場所は久しぶりだった。", "もう彼女はここにはいない。")
        self.click("B", 1, loaded_from="A", anchor=BACKDROP)
        self.assertEqual(len(self.route()["nodes"]), 2)

    def test_exact_historical_location_and_private_recall(self):
        a = self.say("A", "月が見えた。")
        first = self.click("A", 0)
        b = self.say("B", "別の空。")
        again = self.show("B")
        self.click("B", 1, candidate_key=again, loaded_from="A", loaded_line=a["line"])
        view = self.route()
        node, = view["nodes"]
        self.assertFalse(view["pending"])
        self.assertEqual(node["replays"][0]["matched_by"], "读档原文位置")
        self.assertIsNone(helper.live_hint(self.service, "a", "B", again))
        self.assertEqual(self.route("locate", id=1, capture_key=again)["route"], b["route"])
        self.assertEqual(self.route("locate", id=1, capture_key=first)["route"], a["route"])
        self.assertNotEqual(a["route"], b["route"])
        self.assertIsNone(auto.notice(self.service, "a", "B", first))
        self.assertEqual(auto.notice(self.service, "a", "B", again)["index"], 1)
        with self.assertRaises(ValueError):
            self.route("add", title="重复", options=OPTIONS, source_key=again, version=2)
        undo = self.route("undo", version=2)
        self.assertEqual(undo["nodes"][0]["visited"], [0])
        self.assertEqual(undo["pending"][0]["key"], again)
        self.click("B", 1, candidate_key=again, loaded_from="A", loaded_line=a["line"])
        self.assertEqual(self.route()["version"], 3)

    def test_rewind_forks_and_correction_moves_only_owned_children(self):
        first = self.click("A", 0, anchor=BACKDROP)
        self.click("A", 0, options=NEXT)
        replay = self.click("B", 1, loaded_from="A", anchor=BACKDROP)
        self.click("B", 1, options=NEXT)
        view = self.route()
        node, a, b = view["nodes"]
        self.assertEqual(node["visited"], [0, 1])
        self.assertEqual((a["parent"], a["via"], b["parent"], b["via"]), (1, 0, 1, 1))
        self.assertEqual(view["path"], [dict(id=1, index=1), dict(id=3, index=1)])
        with self.assertRaises(ValueError):
            self.route("correct_choice", version=4, id=1, capture_key="wrong", index=0)
        corrected = self.route("correct_choice", version=4, id=1, capture_key=replay, index=0)
        self.assertEqual(corrected["nodes"][0]["visited"], [0])
        self.assertEqual(corrected["nodes"][1], a)
        self.assertEqual(corrected["nodes"][2]["via"], 0)
        self.assertEqual(self.route("undo", version=5)["nodes"], view["nodes"])
        original = self.route("correct_choice", version=6, id=1, capture_key=first, index=1)
        self.assertEqual(original["nodes"][0]["visited"], [1])
        self.assertEqual(original["nodes"][1]["via"], 1)
        self.assertEqual(original["nodes"][2], b)

    def test_long_dialogue_match_only_between_loaded_sessions_no_text_stored(self):
        pair = ["ここで待つ人はもう誰もいない。", "木の葉がついに川へ流れていった。"]
        self.say("A", *pair)
        self.click("A", 0)
        self.say("B", *pair)
        self.click("B", 1, loaded_from="A")
        self.say("C", "うん。", "いいよ。")
        self.click("C", 1, loaded_from="A")
        view = self.route()
        self.assertEqual(len(view["nodes"]), 2)
        self.assertEqual(view["nodes"][0]["replays"][0]["matched_by"], "连续两句原文")
        self.assertNotIn(pair[0], json.dumps(view, ensure_ascii=False))

    def test_user_cursor_and_notes_preserved_across_load(self):
        self.click("A", 0, anchor=BACKDROP)
        self.route("edit", id=1, title="记忆", note="私有", version=1)
        personal = self.route("add", title="个人路线", kind="mark", version=2)
        self.click("B", 1, loaded_from="A", anchor=BACKDROP)
        self.click("B", 0, options=NEXT)
        view = self.route()
        self.assertEqual(view["current"], personal["current"])
        self.assertEqual(view["nodes"][0]["note"], "私有")
        self.assertEqual(view["nodes"][1], personal["nodes"][1])
        self.assertEqual(view["nodes"][-1]["via"], 1)


if __name__ == "__main__":
    unittest.main()
