"""Entirely synthetic frames and transient in-memory journal snapshots."""
import json
from pathlib import Path
import sqlite3
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_choices as choices
import gal_live_feed as feed


def frame(*texts, pitch=52, mid=400, height=24, top=52):
    return [dict(x=mid-10*len(s), y=top+i*pitch, w=20*len(s), h=height, text=s)
            for i, s in enumerate(texts)]


class Candidates(unittest.TestCase):
    def test_sorted_and_no_inference_from_highlight(self):
        rows = frame("北口へ走る", "▶南口で待つ", "地図を見る")
        self.assertEqual(choices.candidates(reversed(rows), 800, 240),
                         ["北口へ走る", "南口で待つ", "地図を見る"])
        self.assertEqual(rows[1]["text"], "▶南口で待つ")
        self.assertEqual(choices.candidates(frame("どうする？", "右へ", "左へ"), 800, 240),
                         ["右へ", "左へ"])
        self.assertEqual(choices.candidates(frame("川へ", "山へ"), 800, 160), ["川へ", "山へ"])

    def test_split_word_and_two_columns(self):
        rows = frame("夜を待つ", "先に行く")
        rows[0].update(w=40, text="夜を")
        rows.append(dict(x=402, y=53, w=40, h=24, text="待つ"))
        self.assertEqual(choices.candidates(rows, 800, 180), ["夜を待つ", "先に行く"])
        rows[-1]["x"] = 585
        self.assertFalse(choices.candidates(rows, 800, 180))

    def test_cap_and_alignment(self):
        texts = ["西へ進む", "東へ進む", "北へ進む", "南へ進む", "近道を探す",
                 "花を買う", "森へ行く", "帰る", "橋を渡る"]
        self.assertEqual(choices.candidates(frame(*texts[:8]), 800, 510), texts[:8])
        self.assertFalse(choices.candidates(frame(*texts), 800, 510))
        for rows in [frame("右へ"), frame("右へ", "左へ", mid=200),
                     frame("右へ", "右へ"), frame("右へ", "左へ", pitch=29)]:
            self.assertFalse(choices.candidates(rows, 800, 200))
        rows = frame(*texts[:3])
        rows[-1]["y"] = 194
        self.assertFalse(choices.candidates(rows, 800, 240))
        rows[-1]["w"] = float("nan")
        self.assertFalse(choices.candidates(rows, 800, 240))

    def test_menus_questions_title_and_prose(self):
        for labels in [("はじめから", "続きから", "終了"), ("新しいゲーム", "設定"),
                       ("ロード", "セーブ"), ("タイトルへ戻りますか？", "はい", "いいえ"),
                       ("クイックセーブ", "バックログ"), ("主人公", "「道がないよ」"),
                       ("数分が過ぎた。", "遠くで鐘が鳴る。"), ("START", "OPTION", "LOAD")]:
            with self.subTest(labels):
                self.assertEqual(choices.candidates(frame(*labels), 800, 240), [])

    def test_stability_release_and_reentry(self):
        stable = choices.Stable()
        options = ["走る", "待つ"]
        self.assertIsNone(stable.feed(options, 1.0))
        self.assertIsNone(stable.feed(options, 1.05))
        self.assertEqual(stable.feed(options, 1.4), options)
        self.assertIsNone(stable.feed(options, 1.8))
        self.assertIsNone(stable.feed([], 2.0))
        self.assertIsNone(stable.feed(options, 2.4))
        self.assertIsNone(stable.feed(options, 2.8))
        self.assertIsNone(stable.feed([], 3.0))
        self.assertIsNone(stable.feed([], 3.4))
        self.assertIsNone(stable.feed(options, 3.8))
        self.assertEqual(stable.feed(options, 4.2), options)
        self.assertIsNone(stable.feed(["雨", "雪"], 4.6))
        self.assertIsNone(stable.feed(["風", "星"], 5.0))
        self.assertEqual(stable.feed(["風", "星"], 5.4), ["風", "星"])


def group(index=None):
    return json.dumps({"choices": [{"text": "海へ", "selected": index == 0},
                                   {"text": "森へ", "selected": index == 1}],
                       "following": ["not part of the menu"]})


class Journal(unittest.TestCase):
    def test_explicit_boolean_and_incomplete_groups(self):
        self.assertEqual(choices.journal([{"text":"東へ"}, {"text":"西へ", "selected":True}]),
                         (["東へ", "西へ"], 1))
        self.assertIsNone(choices.journal([{"text":"東へ"}, {"text":"西へ", "selected":1}]))
        self.assertIsNone(choices.journal([{"text":"東へ"}, {"text":" "}]))
        self.assertIsNone(choices.journal([{"text":"東へ"}]))
        self.assertIsNone(choices.journal([{"text":"東へ\n"}, {"text":"西へ"}]))
        self.assertEqual(len(choices.journal([{"text":f"島{i}"} for i in range(9)])[0]),9)
        multiple = [{"text":"東へ","selected":True},{"text":"西へ","selected":True}]
        self.assertEqual(choices.journal(multiple), (["東へ", "西へ"], None))

    def test_offline_snapshots_skip_baseline_and_capture_logged_confirmation_once(self):
        # No game or database file. Stub both binding and stat. Each mock
        # connection is a newly built SQLite :memory: image of the current step.
        events = [(1, "choice", group(), 0)]
        revisions = []
        memory = sqlite3.connect
        def connect(url, **kwargs):
            self.assertIn("mode=ro&immutable=1", url)
            db = memory(":memory:")
            db.executescript("""
                CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT);
                INSERT INTO metadata VALUES('game_id','moon');
                CREATE TABLE events(id INTEGER PRIMARY KEY,kind,payload_json,existing_cache);
                CREATE TABLE event_revisions(id INTEGER PRIMARY KEY,event_id,reason,payload_json);
            """)
            db.executemany("INSERT INTO events VALUES(?,?,?,?)", events)
            db.executemany("INSERT INTO event_revisions VALUES(?,?,?,?)", revisions)
            db.commit()
            return db

        with (patch.object(feed, "_binding", return_value=(Path(__file__).absolute(), "events")),
              patch.object(feed, "_stamp", return_value=((1, 1, 0), 0, 0)) as stamp,
              patch.object(feed.sqlite3, "connect", connect)):
            stream = feed.Feed(Path("synthetic"), Path("invented.exe"))
            self.assertEqual(stream.choices, [])
            events[0] = (1, "choice", group(0), 0)
            revisions.append((1, 1, "choice_selected", group(0)))
            events.extend([(2, "choice", group(0), 1),
                           (3, "dialogue", json.dumps({"speaker":"文", "text":"どちらへ？"}), 0),
                           (4, "choice", group(), 0)])
            self.assertEqual(stream.poll(), [("文", "どちらへ？")])
            self.assertEqual(stream.choices, [dict(options=["海へ","森へ"], selected=None, offset=1)])
            self.assertEqual(stream.poll(), [])
            self.assertEqual(stream.choices, [])
            events[-1] = (4, "choice", group(1), 0)
            revisions.append((2, 4, "choice_selected", group(1)))
            self.assertEqual(stream.poll(), [("", "森へ")])
            self.assertEqual(stream.choices, [dict(options=["海へ","森へ"], selected=1, offset=0)])
            events.append((5, "choice", group(0), 0))
            revisions.append((3, 5, "choice_selected", group(0)))
            self.assertEqual(stream.poll(), [("", "海へ")])
            self.assertEqual(stream.choices, [dict(options=["海へ","森へ"], selected=0, offset=0)])
            events.append((6, "choice", group(1), 0))
            stamp.side_effect = [((1,1,0),0,0), ((1,1,0),1,1)]
            self.assertEqual(stream.poll(), [])
            self.assertEqual(stream.choices, [])
            self.assertEqual(stream.poll(), [])


if __name__ == "__main__":
    unittest.main()
