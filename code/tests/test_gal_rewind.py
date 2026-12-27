"""Entirely synthetic playthroughs, without game processes or model calls."""
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_live_book
import gal_rewind as rw


BRIDGE = [
    ("渚", "赤い橋の下に、まだ誰にも見つかっていない瓶が眠っているよ。"),
    ("凪", "海が引いた時だけ見えるのかな。"),
    ("渚", "明日の朝、一緒に拾いに行こう。"),
]
STATION = [
    ("", "始発列車が駅の時計より先に朝を告げた。"),
    ("凪", "君の切符まで買っておいたよ。"),
    ("渚", "乗り場は五番線に変わったらしい。"),
]
AFTER = [("", f"港の倉庫には第{i}号の荷物が届いていた。") for i in range(12)]


def history(captions, sid="a", start=0):
    # Real line IDs can jump across interleaved playthroughs and manual imports.
    return [(sid, start + i * 11, *caption) for i, caption in enumerate(captions, 1)]


class Rewind(unittest.TestCase):
    def tracker(self, captions=None):
        return rw.Tracker(history(captions or BRIDGE + AFTER), "a")

    def test_wait_for_three_return_old_first_and_last_and_never_retrigger_on_replay(self):
        t = self.tracker()
        self.assertEqual(t.feed(BRIDGE[0]), dict(ready=[], pending=1, rewind=None))
        self.assertEqual(t.feed(BRIDGE[1]), dict(ready=[], pending=2, rewind=None))
        answer = t.feed(BRIDGE[2])
        self.assertEqual(answer, dict(ready=BRIDGE, pending=0,
            rewind=dict(session_id="a", line=11, through=33, matched=3, distance=14, loaded=False)))
        t.switch("b")
        for i, pair in enumerate(answer["ready"]):
            t.remember(1000 + i, pair)
        for i, pair in enumerate(AFTER + STATION):
            self.assertEqual(t.feed(pair), dict(ready=[pair], pending=0, rewind=None))
            t.remember(1100 + i, pair)

    def test_one_long_line_needs_an_explicit_completed_load(self):
        for flag in (0, 1, False, None, "menu", "load", "cancel", {"open": True}):
            t = self.tracker()
            self.assertIsNone(t.feed(BRIDGE[0], loaded=flag)["rewind"])
            self.assertEqual(t.feed(STATION[0]), dict(ready=[BRIDGE[0], STATION[0]], pending=0, rewind=None))
        answer = self.tracker().feed(BRIDGE[0], loaded=True)
        self.assertEqual(answer, dict(ready=BRIDGE[:1], pending=0,
            rewind=dict(session_id="a", line=11, through=11, matched=1, distance=14, loaded=True)))

    def test_loading_never_guesses_a_slot_from_a_common_or_nearby_line(self):
        for common in ("ただいま。", "あ、あああああああああああああああああああ。", "……", "01234567890"):
            pair = ("凪", common)
            self.assertIsNone(self.tracker([pair] + AFTER).feed(pair, loaded=True)["rewind"])
        near = self.tracker(BRIDGE)
        self.assertEqual(near.feed(BRIDGE[0], loaded=True), dict(ready=BRIDGE[:1], pending=0, rewind=None))
        for pair in BRIDGE:
            self.assertEqual(near.feed(pair)["ready"], [pair])
        # One fresh occurrence makes the old one ambiguous, even though the
        # fresh occurrence itself cannot meet the minimum rewind distance.
        self.assertIsNone(self.tracker(BRIDGE + AFTER + BRIDGE[:1]).feed(BRIDGE[0], loaded=True)["rewind"])

    def test_switch_does_not_match_foreign_history_without_explicit_load(self):
        t = rw.Tracker(history(BRIDGE + AFTER, sid="old"), "new")
        for pair in BRIDGE:
            self.assertEqual(t.feed(pair), dict(ready=[pair], pending=0, rewind=None))
        proof = t.feed(BRIDGE[0], loaded=True)["rewind"]
        self.assertEqual((proof["session_id"], proof["line"]), ("old", 11))
        self.assertFalse(t.pending)

    def test_duplicate_full_passage_in_another_session_is_ambiguous(self):
        rows = history(BRIDGE + AFTER) + history(BRIDGE, sid="b", start=500)
        t = rw.Tracker(rows, "a")
        out = []
        for i, pair in enumerate(BRIDGE):
            result = t.feed(pair, loaded=i == 0)
            self.assertIsNone(result["rewind"])
            out.extend(result["ready"])
        self.assertEqual(out + t.flush(), BRIDGE)

    def test_interleaving_does_not_create_distance_or_splice_fragments(self):
        # Large global ID jumps and lines on another session cannot turn
        # ordinary paging into a rewind.
        rows = history(BRIDGE) + history(AFTER, sid="other", start=1000)
        t = rw.Tracker(rows, "a")
        for pair in BRIDGE:
            self.assertEqual(t.feed(pair)["ready"], [pair])
        rows = history(BRIDGE[:1]) + history(BRIDGE[1:], sid="other", start=20) + history(AFTER, start=100)
        t = rw.Tracker(rows, "a")
        for pair in BRIDGE:
            self.assertIsNone(t.feed(pair)["rewind"])
        # An intervening imported scene or unrelated session does not
        # interrupt the current session's own sequence.
        rows = history(BRIDGE[:1]) + history(AFTER, "b", 50) + history(BRIDGE[1:] + AFTER, "a", 400)
        t = rw.Tracker(rows, "a")
        for pair in BRIDGE:
            output = t.feed(pair)
        self.assertEqual(output["rewind"]["through"], 422)

    def test_loaded_hint_is_one_shot_even_if_new_text_has_no_match(self):
        t = self.tracker()
        t.feed(STATION[1], loaded=True)
        self.assertIsNone(t.feed(BRIDGE[0])["rewind"])
        self.assertEqual(t.flush(), BRIDGE[:1])
        ambiguous = [(BRIDGE[0][0], BRIDGE[0][1] + str(i)) for i in range(6)]
        t = self.tracker(ambiguous + AFTER)
        for pair in ambiguous:
            self.assertEqual(t.feed(pair, loaded=True), dict(ready=[pair], pending=0, rewind=None))

    def test_in_memory_history_grows_only_after_committed_writes(self):
        t = rw.Tracker([], "a")
        for i, pair in enumerate(BRIDGE + AFTER, 1):
            answer = t.feed(pair)
            self.assertEqual(answer["ready"], [pair])
            t.remember(i, pair)
        answer = t.feed(BRIDGE[0], loaded=True)
        self.assertEqual(answer["rewind"]["line"], 1)
        self.assertFalse(t.flush())

    def test_exact_speaker_and_order_matter_no_fuzzy_substring_match(self):
        for replacement in [("別人", BRIDGE[1][1]), ("凪", "潮が引いた時だけ見えるのかな。"),
                            ("凪", "海が引いた時"), BRIDGE[2]]:
            t = self.tracker()
            seen = []
            for pair in [BRIDGE[0], replacement, BRIDGE[2]]:
                answer = t.feed(pair)
                self.assertIsNone(answer["rewind"])
                seen.extend(answer["ready"])
            self.assertEqual(seen + t.flush(), [BRIDGE[0], replacement, BRIDGE[2]])

    def test_layout_changes_do_not_alter_original_text(self):
        t = self.tracker()
        pair = ("", "【渚】「赤い橋の下に、[r]まだ誰にも見つかっていない\n瓶が眠っているよ。」[p]")
        answer = t.feed(pair, loaded=True)
        self.assertEqual(answer["rewind"]["line"], 11)
        self.assertEqual(answer["ready"], [pair])
        self.assertNotIn("赤い橋", repr(t.__dict__))
        self.assertNotIn("赤い橋", repr(answer["rewind"]))

    def test_repeated_catchphrase_counters_and_brief_recollections_do_not_split(self):
        for replay in (BRIDGE[:1], BRIDGE[:2], [AFTER[0]] * 3, AFTER[:3]):
            t = self.tracker(replay + AFTER[3:])
            out = []
            for pair in replay + [STATION[0]]:
                answer = t.feed(pair)
                self.assertIsNone(answer["rewind"])
                out.extend(answer["ready"])
            self.assertEqual(out + t.flush(), replay + [STATION[0]])

    def test_mismatch_keeps_only_a_matching_suffix(self):
        t = self.tracker(BRIDGE + STATION + AFTER)
        self.assertEqual(t.feed(BRIDGE[0])["pending"], 1)
        result = t.feed(STATION[0])
        self.assertEqual(result, dict(ready=BRIDGE[:1], pending=1, rewind=None))
        t.remember(999, result["ready"][0])
        self.assertEqual(t.feed(STATION[1])["pending"], 2)
        result = t.feed(STATION[2])
        self.assertEqual(result["ready"], STATION)
        self.assertEqual(result["rewind"]["line"], 44)

    def test_discard_and_switch_never_bridge_a_menu_or_a_manual_route_change(self):
        t = self.tracker()
        for pair in BRIDGE[:2]:
            t.feed(pair)
        t.discard()
        self.assertEqual(t.flush(), [])
        self.assertIsNone(t.feed(BRIDGE[2])["rewind"])
        t.switch("manual")
        self.assertEqual(t.flush(), [])
        self.assertFalse(t.pending)

    def test_bounded_history_and_strict_order(self):
        t = self.tracker(BRIDGE + [STATION[0]] * rw.HISTORY)
        self.assertEqual(t.feed(BRIDGE[0], loaded=True)["ready"], BRIDGE[:1])
        self.assertIsNone(t.feed(BRIDGE[0], loaded=True)["rewind"])
        with self.assertRaises(ValueError):
            rw.Tracker(history(BRIDGE)[::-1], "a")


class ExistingBook(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.service = SimpleNamespace(data=self.base / "resources", get_game=lambda game: {})
        model = patch.object(gal_live_book.reading_models, "generate", side_effect=AssertionError("unexpected model"))
        model.start()
        self.addCleanup(model.stop)

    def test_missing_read_only_corrected_and_game_scoped(self):
        self.assertEqual(rw.recent(self.service, "rain"), [])
        self.assertFalse(self.service.data.exists())
        book = gal_live_book.LiveBook(self.service, "rain", "a")
        other = gal_live_book.LiveBook(self.service, "rain", "b")
        first = book.append("灰い雲。", "凪")
        book.correct(first["scene"], first["line"], "白い雲。")
        book.book.append("共通", "手動", [dict(text="手で書いた。")])
        middle = other.append("別の頁。")
        last = book.append("青い空。")
        gal_live_book.LiveBook(self.service, "snow", "a").append("別の作品。")
        def metadata():
            return [(p, p.stat().st_size, p.stat().st_mtime_ns) for p in self.base.rglob("*")]
        before = metadata()
        self.assertEqual(rw.recent(self.service, "rain"), [
            ("a", first["line"], "凪", "白い雲。"), ("b", middle["line"], "", "別の頁。"),
            ("a", last["line"], "", "青い空。")])
        self.assertEqual(before, metadata())
        with patch.object(rw, "HISTORY", 1):
            self.assertEqual(rw.recent(self.service, "rain"), [("a", last["line"], "", "青い空。")])
        path = book.book.path
        linked = path.with_name("linked.sqlite3")
        linked.hardlink_to(path)
        self.assertEqual(rw.recent(self.service, "rain"), [])
        linked.unlink()
        path.with_name(path.name + "-wal").write_bytes(b"synthetic")
        self.assertEqual(rw.recent(self.service, "rain"), [])

    def test_buffer_does_not_touch_old_route_or_leak_its_context(self):
        old = gal_live_book.LiveBook(self.service, "rain", "a")
        for speaker, text in BRIDGE + AFTER:
            old.append(text, speaker)
        before = old.history()
        t = rw.Tracker(rw.recent(self.service, "rain"), "a")
        current = old
        for pair in BRIDGE:
            answer = t.feed(pair)
            if answer["rewind"]:
                self.assertEqual(answer["rewind"]["through"], before[2]["line"])
                t.switch("b")
                current = gal_live_book.LiveBook(self.service, "rain", "b")
            for speaker, text in answer["ready"]:
                row = current.append(text, speaker)
                t.remember(row["line"], (speaker, text))
            self.assertEqual(old.history(), before)
        self.assertNotEqual(current.session_id, old.session_id)
        self.assertEqual([(row["speaker"], row["text"]) for row in current.history()], BRIDGE)
        last = current.history()[-1]
        context = current.book.translate(dict(scene=last["scene"], lines=[last["line"]], model="offline-light"),
                                         preview_only=True)["context"]
        self.assertEqual([row["ja"] for row in context["previous"]], [pair[1] for pair in BRIDGE[:2]])


if __name__ == "__main__":
    unittest.main()
