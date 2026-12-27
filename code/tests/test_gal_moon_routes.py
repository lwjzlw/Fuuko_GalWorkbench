"""Synthetic MOON journals. No installed library or game is opened."""
import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_moon_routes as moon
import gal_routes


class Library:
    def __init__(self):
        self.tools = Path(__file__).absolute().parent / "mock-workbench"
        self.games = dict(sample=dict(root=".", path="Key/MOON", launch_exe="Key/MOON/MOON_chs.exe"))

    def get_game(self, key):
        return self.games[key]

    def library(self):
        return dict(games=self.games)


class Import(unittest.TestCase):
    def setUp(self):
        self.service = Library()
        memory = self.memory = sqlite3.connect
        db = self.db = memory(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE metadata(key TEXT PRIMARY KEY, value TEXT);
            INSERT INTO metadata VALUES('game_id','moon');
            CREATE TABLE captures(id INTEGER PRIMARY KEY, source_id TEXT, captured TEXT, status TEXT, segment_id INTEGER);
            CREATE TABLE segments(id INTEGER PRIMARY KEY, previous_segment_id INTEGER, branch_event_id INTEGER);
            INSERT INTO segments VALUES(1,NULL,NULL),(2,1,3);
            CREATE TABLE events(id INTEGER PRIMARY KEY, segment_id INTEGER, ordinal INTEGER, kind TEXT,
                payload_json TEXT, existing_cache INTEGER, first_capture_id INTEGER, last_capture_id INTEGER);
            CREATE TABLE annotations(node_id,note);
            INSERT INTO annotations VALUES('choice:1','private annotation');
            CREATE TABLE checkpoint(payload_json);
            INSERT INTO checkpoint VALUES('not yet read');
        """)
        self.reads = set()

        def snapshot(url, **kw):
            self.assertTrue(url.endswith("/game_analysis/MOON/resources/journey/playthrough.sqlite3?mode=ro&immutable=1"))
            self.assertTrue(kw.get("uri"))
            image = memory(":memory:")
            db.commit()
            db.backup(image)
            def audit(op, table, column, *_):
                if op == sqlite3.SQLITE_READ:
                    self.reads.add(table)
                return sqlite3.SQLITE_OK
            image.set_authorizer(audit)
            return image
        self.stamp = self.enterContext(patch.object(moon, "_stamp", return_value=((1, 1, 1), 12, 0)))
        self.open = self.enterContext(patch.object(moon.sqlite3, "connect", side_effect=snapshot))

    def add(self, number, index=0, *, segment=1, cache=0, kind="choice",
            source=None, captured="2021-03-20T12:00:00Z", ordinal=None, options=None):
        if options is None:
            options = [dict(text=label, selected=index == i) for i, label in enumerate(["庭へ行く", "鐘を鳴らす"])]
        payload = json.dumps(dict(choices=options, text="not yet read", matches=["not yet read"]))
        self.db.execute("INSERT INTO captures VALUES(?,?,?,?,?)",
                        (number,source or f"capture:{number}",captured,"live",segment))
        self.db.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?,?)",
                        (number,segment,number-1 if ordinal is None else ordinal,kind,payload,cache,number,number))

    def entries(self):
        return moon.entries(self.service,"sample")

    def line(self, number, *, speaker="", kind="dialogue", **kw):
        self.add(number, kind=kind, options=[], **kw)
        payload = dict(text=f"朝の鐘 {number}。",kind=kind,choices=[],following="spoiler",
                       explanation="spoiler",matches=["spoiler"])
        if speaker:
            payload["speaker"] = speaker
        self.db.execute("UPDATE events SET payload_json=? WHERE id=?",(json.dumps(payload),number))

    def recall(self, node):
        return moon.recall(self.service,"sample",node["source_key"])

    def test_recall_stops_at_anchor_with_six_lines_in_original_order(self):
        for n in range(1,9):
            self.line(n,speaker="鈴" if n==6 else "",kind="text" if n==8 else "dialogue")
        self.add(9,1)
        self.line(10)
        self.add(11)
        first,later = self.entries()
        data = self.recall(first)
        self.assertEqual(data["rows"],[dict(speaker="鈴" if n==6 else "", text=f"朝の鐘 {n}。")
                                      for n in range(3,9)])
        self.assertNotIn("spoiler",str(data))
        self.assertEqual([r["text"] for r in self.recall(later)["rows"]],
                         [f"朝の鐘 {n}。" for n in [4,5,6,7,8,10]])
        self.assertFalse({"annotations","checkpoint"} & self.reads)

    def test_recall_stops_at_unconfirmed_branch_cache_segment_and_late_update(self):
        self.add(1)
        self.line(2)
        self.add(3,None)
        self.line(4)
        self.add(5)
        self.line(6,cache=1)
        self.add(7)
        self.line(8)
        self.add(9,segment=2,ordinal=0)
        self.line(10,segment=2,ordinal=1)
        self.add(11,segment=2,ordinal=2)
        self.line(12,segment=2,ordinal=3)
        self.db.execute("UPDATE events SET last_capture_id=12 WHERE id=10")
        start,unselected,after,cached,other,late = self.entries()
        for node in (start,cached,other,late):
            self.assertEqual(self.recall(node)["rows"],[])
        self.assertEqual(self.recall(unselected)["rows"],[dict(speaker="", text="朝の鐘 2。")])
        self.assertEqual(self.recall(after)["rows"],[dict(speaker="",text="朝の鐘 4。")])

    def test_recall_reset_cutoff_stale_identity_and_invalid_game(self):
        self.line(1,captured="2021-02-01T12:00:00Z")
        self.line(2)
        self.add(3)
        original = self.entries()[0]
        self.db.execute("INSERT INTO metadata VALUES('reset_cutoff',?)",
                        (json.dumps(dict(captured="2021-03-01T00:00:00Z",generation=1)),))
        current = self.entries()[0]
        self.assertEqual(self.recall(current)["rows"],[dict(speaker="",text="朝の鐘 2。")])
        with self.assertRaises(ValueError):
            self.recall(original)
        for key in ("",None,[], "not an id","0"*16):
            with self.assertRaises(ValueError):
                moon.recall(self.service,"sample",key)
        self.service.games["sample"]["path"] = "Other/MOON"
        with self.assertRaises(ValueError):
            self.recall(current)

    def test_unique_registration_required_before_opening(self):
        original = self.service.games["sample"].copy()
        for change in (dict(path="Other/MOON"), dict(launch_exe="unrelated.exe"),
                       dict(root="../another"), dict(deleted=True), dict(path="Key/../Key/MOON")):
            self.service.games["sample"] = dict(original, **change)
            self.assertFalse(moon.preview(self.service,"sample")["available"])
            with self.assertRaises(ValueError):
                self.entries()
        self.service.games.update(sample=original,extra=original)
        with self.assertRaises(ValueError):
            self.entries()
        with self.assertRaises(ValueError):
            moon.entries(self.service,"missing")
        self.open.assert_not_called()
        self.stamp.assert_not_called()

    def test_only_observed_options_and_verified_same_segment_links(self):
        self.add(1,1)
        self.add(2,kind="dialogue")
        self.add(3,0)
        self.add(4,None)
        self.add(5,1)
        self.add(6,segment=2,ordinal=0)
        self.add(7,segment=2,ordinal=1,cache=1)
        self.add(8,segment=2,ordinal=2)
        preview = moon.preview(self.service,"sample")
        self.assertEqual(preview["count"], 6)
        self.assertNotIn("庭へ",str(preview))
        a,b,c,d,e,f = self.entries()
        self.assertEqual((a["parent"],a["via"]), (None,None))
        self.assertEqual((b["parent"],b["via"]), (a["source_key"],1))
        self.assertEqual((c["parent"],c["via"],c["index"]), (b["source_key"],0,None))
        for root in d,e,f:
            self.assertIsNone(root["parent"])
            self.assertIsNone(root["via"])
        again = self.entries()
        self.assertEqual([a,b,c,d,e,f], again)
        for node in again:
            self.assertRegex(node["source_key"], r"^[0-9a-f]{16}$")
            self.assertEqual(node["options"],["庭へ行く","鐘を鳴らす"])
        self.assertNotIn("not yet read",str(again))
        self.assertFalse({"checkpoint","annotations"} & self.reads)

    def test_reset_boundaries_and_stable_source_identity(self):
        self.add(1,source="excluded")
        self.add(2,captured="2021-01-01T00:00:00Z")
        self.add(3,source="journal:8")
        self.add(4,source="journal:9",captured="2021-03-10T00:00:00Z")
        self.add(5)
        cutoff = dict(captured="2021-03-10T00:00:00Z", generation=1,
                      source_cutoffs={"journal":8},excluded_sources={"excluded":True})
        self.db.execute("INSERT INTO metadata VALUES('reset_cutoff',?)",(json.dumps(cutoff),))
        first,second = self.entries()
        self.assertEqual(first["source_key"],second["parent"])
        self.db.execute("UPDATE metadata SET value=? WHERE key='reset_cutoff'",
                        (json.dumps(dict(cutoff, generation=2)),))
        self.assertNotEqual(first["source_key"],self.entries()[0]["source_key"])

    def test_malformed_choices_and_gaps_do_not_guess(self):
        self.add(1)
        self.add(2,options=[dict(text="空",selected=True),dict(text="月",selected=True)])
        self.add(3,options=[dict(text="空",selected=1),dict(text="月")])
        self.add(4,options=[dict(text="空"),dict(text=" ")])
        self.add(5,options=[dict(text="道へ"),dict(text="道へ",selected=True)])
        self.add(6,ordinal=7)
        self.assertEqual(moon.preview(self.service,"sample")["count"],3)
        a,b,c = self.entries()
        self.assertEqual((b["options"],b["index"]),(["道へ","道へ"],1))
        self.assertTrue(all(n["parent"] is None for n in [a,b,c]))

    def test_unavailable_or_changed_journal_never_returns_partial_data(self):
        self.add(1)
        self.db.execute("UPDATE metadata SET value='other' WHERE key='game_id'")
        self.assertFalse(moon.preview(self.service,"sample")["available"])
        with self.assertRaises(ValueError):
            self.entries()
        self.db.execute("UPDATE metadata SET value='moon' WHERE key='game_id'")
        self.stamp.side_effect = [((1,1,1),12,0), ((1,1,1),13,0)]
        with self.assertRaises(ValueError):
            self.entries()

    def test_integrates_with_route_tree_as_one_undoable_batch(self):
        self.add(1,1)
        self.add(2,0)
        self.add(3,None)
        self.add(4,1)
        nodes = self.entries()
        db = self.memory(":memory:")
        self.addCleanup(db.close)
        step = gal_routes._write(db, dict(action="import_moon",version=0), nodes)
        self.assertEqual((step["imported"],step["version"]), (4,1))
        first,second,third,last = step["nodes"]
        self.assertEqual(first["visited"],[1])
        self.assertEqual((second["parent"],second["via"]), (first["id"],1))
        self.assertEqual(third["visited"],[])
        self.assertIsNone(last["parent"])
        again = gal_routes._write(db, dict(action="import_moon",version=1), self.entries())
        self.assertEqual((again["version"],again["imported"]),(1,0))
        undone = gal_routes._write(db, dict(action="undo",version=1))
        self.assertEqual(undone["nodes"],[])


class Report(unittest.TestCase):
    def setUp(self):
        self.service = Library()
        self.version = SimpleNamespace(st_dev=1,st_ino=2,st_size=903,st_mtime_ns=3,st_ctime_ns=4)
        self.file = self.enterContext(patch.object(moon, "_file", return_value=self.version))
        self.groups = []
        self.load = self.enterContext(patch.object(moon, "_config", return_value=dict(groups=self.groups)))
        moon._signal_index.cache_clear()
        self.addCleanup(moon._signal_index.cache_clear)

    def group(self, number, targets, kind="ordinary_choice", confidence="verified_local_dispatch"):
        words = ["青い戸"+str(number),"赤い戸"+str(number)]
        options = [dict(text=s, target_offset=t, target_confidence=confidence,
                        target_note="spoiler", index=i+1) for i,(s,t) in enumerate(zip(words,targets))]
        self.groups.append(dict(options=options, classification=kind, source="spoiler"))
        return dict(id=number,kind="choice",origin="moon",options=words)

    def signals(self, nodes):
        return moon.signals(self.service, "sample", nodes)

    def test_local_targets_never_claim_long_range(self):
        nodes = [self.group(1,[10,20]),self.group(2,[10,10],confidence="verified_shared_continuation"),
                 self.group(3,[20,10],"navigation"), self.group(4,[10,None]),
                 self.group(5,[10,20],confidence="unknown")]
        result = self.signals(nodes)
        self.assertEqual(set(result),{1,2,3,4,5})
        for n, label in enumerate(["不同位置","同一处","方向菜单","没有足够证据","没有足够证据"],1):
            clue = result[n]
            self.assertIn(label,clue["reason"])
            self.assertIn("2026-09-13",clue["reason"])
            self.assertEqual((clue["kind"],clue["source"],clue["confidence"]),
                             ("unknown","MOON 旧分析","线索"))
        for secret in ("spoiler","青い戸","赤い戸","target_offset"):
            self.assertNotIn(secret,str(result))
        self.assertEqual(self.load.call_args.args[0],self.service.tools / "game_analysis/MOON/reports/2026-09-13_choice_catalog.json")

    def test_no_partial_guesses_or_unrelated_nodes(self):
        good = self.group(1,[1,2])
        duplicate = self.group(2,[1,2])
        self.group(2,[1,2])
        self.assertEqual(self.signals([dict(good,origin="ocr")]),{})
        self.file.assert_not_called()
        self.assertEqual(self.signals([duplicate,dict(good,options=good["options"][::-1]),
                                       dict(good,options=[good["options"][0]+" ",good["options"][1]])]),{})
        self.service.games["sample"]["path"] = "Other/MOON"
        self.assertEqual(self.signals([good]),{})

    def test_recheck_metadata_and_reject_missing_or_oversized_report(self):
        good = self.group(1,[1,2])
        self.assertTrue(self.signals([good]))
        self.assertTrue(self.signals([good]))
        self.load.assert_called_once()
        self.version.st_mtime_ns += 1
        self.groups.clear()
        self.assertEqual(self.signals([good]),{})
        self.assertEqual(self.load.call_count,2)
        self.version.st_size = 9*1024*1024
        self.assertEqual(self.signals([good]),{})
        self.file.side_effect = FileNotFoundError()
        self.assertEqual(self.signals([good]),{})
        self.assertEqual(self.load.call_count,2)


if __name__ == "__main__":
    unittest.main()
