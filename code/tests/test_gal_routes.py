"""Temporary synthetic games only. No screen, real service, model or game."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_routes
from gal_live_book import LiveBook
from reading_book import Book, digest


CHOICE = dict(kind="choice", title="駅を出る", options=["橋へ", "丘へ"], note="雨上がり", save="01")
SOURCE = "abcdef1234567890"


class Routes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name) / "resources"

        def get_game(game):
            if game not in ("east", "west"):
                raise ValueError("未收录作品")
            return {}

        self.service = SimpleNamespace(data=self.data, get_game=get_game)
        self.books = self.data / "reading/books"
        self.path = self.books / digest("east")[:32] / "reading.sqlite3"

    def call(self, action="map", **kwargs):
        return gal_routes.dispatch(self.service, {"action": action, "game_id": "east", **kwargs})

    def root(self, **kwargs):
        return self.call("add", **{"version": 0, **CHOICE, **kwargs})

    def test_empty_reads_are_noncreating_and_legacy_book_is_unchanged(self):
        empty = dict(nodes=[], current=None, path=[], version=0, can_undo=False)
        self.assertEqual(self.call(), empty)
        self.assertEqual(self.call(version=0), dict(unchanged=True, version=0))
        with self.assertRaises(ValueError):
            self.call(game_id="unknown")
        self.assertFalse(self.data.exists())
        book = Book(self.books, "east")
        book.append("共通", "入口", [dict(text="雨。")])
        original = self.path.read_bytes()
        self.assertEqual(self.call(), empty)
        self.assertEqual(self.path.read_bytes(), original)
        self.assertEqual(self.root()["current"], dict(id=1, index=None))
        self.assertEqual(book.view(1)["rows"][0]["text"], "雨。")

    def test_branch_return_visit_order_and_current_path(self):
        first = self.root(index=1, impact="later", evidence="记得回来看灯塔")
        self.assertEqual(first["nodes"][0]["visited"], [1])
        self.assertEqual(first["nodes"][0]["impact"], "later")
        second = self.call("add", parent=1, via=1, version=1, index=0, **CHOICE)
        self.assertEqual(second["path"], [{"id": 1, "index": 1}, {"id": 2, "index": 0}])
        back = self.call("choose", id=1, index=None, version=2)
        self.assertEqual(back["path"], [dict(id=1, index=None)])
        self.assertEqual(back["nodes"][0]["visited"], [1])
        self.call("choose", id=1, index=0, version=3)
        self.call("choose", id=1, index=1, version=4)
        again = self.call("choose", id=2, index=1, version=5)
        self.assertEqual(again["nodes"][0]["visited"], [1, 0])
        self.assertEqual(again["nodes"][1]["visited"], [0, 1])
        self.assertEqual(again["path"], [{"id": 1, "index": 1}, {"id": 2, "index": 1}])
        self.assertEqual(self.call(), again)
        self.assertEqual(self.call(version=6), {"version": 6, "unchanged": True})
        self.assertEqual(self.call(version=3), again)

    def test_marks_endings_and_invalid_edges(self):
        self.root()
        child = dict(parent=1, kind="mark", title="橋の下", version=1)
        for via in (None, True, -1, 2, "1"):
            with self.assertRaises(ValueError):
                self.call("add", via=via, **child)
        for parent in (None, 3, False):
            with self.assertRaises(ValueError):
                self.call("add", **dict(child, via=0, parent=parent))
        mark = self.call("add", via=0, **child)
        self.assertEqual(mark["nodes"][0]["visited"], [0])
        self.assertEqual(mark["current"], dict(id=2, index=None))
        with self.assertRaises(ValueError):
            self.call("choose", id=2, version=2, index=0)
        end = self.call("add", kind="end", parent=2, via=None, title="雨のあと", options=[], version=2)
        self.assertEqual(end["path"], [dict(id=1, index=0), dict(id=2, index=None), dict(id=3, index=None)])
        with self.assertRaises(ValueError):
            self.call("add", parent=3, title="续", kind="mark", version=3)
        self.assertEqual(self.call(), end)

    def test_edits_preserve_branch_indices_and_live_source(self):
        self.root(source_key=SOURCE)
        self.call("add", parent=1, via=1, kind="mark", title="登山道", version=1)
        for patch_ in [dict(options=["橋へ"]), dict(options=["丘へ", "橋へ"]), dict(parent=2),
                       dict(kind="mark"), dict(source_key=""), dict(line=4)]:
            with self.assertRaises(ValueError):
                self.call("edit", id=1, version=2, **patch_)
        edited = self.call("edit", id=1, version=2, title="夕暮れ", options=["橋へ", "丘へ進む", "帰る"],
                           note="判明\n同行者あり", impact="route", save=2, evidence="结局分支")
        node = edited["nodes"][0]
        self.assertEqual((node["save"], node["impact"], node["evidence"]), ("2", "route", "结局分支"))
        self.assertEqual(node["visited"], [1])
        self.assertEqual(edited["current"]["id"], 2)
        self.assertEqual(edited["nodes"][1]["via"], 1)
        self.assertEqual(node["source_key"], SOURCE)
        self.assertEqual(self.call("edit", id=1, version=3, note="")["nodes"][0]["title"], "夕暮れ")

    def test_undo_restores_nodes_parent_visits_and_all_history(self):
        root = self.root(source_key=SOURCE)
        mark = self.call("add", parent=1, via=0, kind="mark", title="古橋", version=1)
        edited = self.call("edit", id=1, impact="short", note="別のメモ", version=2)
        self.call("choose", id=1, index=1, version=3)
        for version, expected in [(4, edited), (5, mark), (6, root)]:
            self.assertEqual(self.call("undo", version=version), dict(expected, version=version + 1))
        empty = self.call("undo", version=7)
        self.assertEqual(empty, dict(version=8, nodes=[], current=None, path=[], can_undo=False))
        with self.assertRaises(ValueError):
            self.call("undo", version=8)
        added = self.root(version=8, source_key=SOURCE)
        self.assertNotEqual(added["current"]["id"], 1)
        with self.assertRaises(ValueError):
            self.call("choose", id=1, index=0, version=9)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM route_history").fetchone()[0], 9)
            self.assertIn("別のメモ", db.execute("SELECT after_nodes FROM route_history WHERE version=3").fetchone()[0])

    def test_undo_then_diverge_does_not_resurrect_abandoned_branch(self):
        self.root()
        self.call("add", kind="mark", parent=1, via=0, title="橋", version=1)
        old = self.call("undo", version=2)
        new = self.call("add", kind="mark", parent=1, via=1, title="丘", version=3)
        self.assertEqual(new["nodes"][0]["visited"], [1])
        self.assertEqual(self.call("undo", version=4), dict(old, version=5))
        self.assertFalse(self.call("undo", version=5)["nodes"])

    def test_candidates_are_unique_within_the_active_game(self):
        self.root(source_key=SOURCE)
        with self.assertRaisesRegex(ValueError, "已记录"):
            self.root(version=1, source_key=SOURCE)
        self.assertEqual(self.call(game_id="west")["nodes"], [])
        self.assertFalse((self.books / digest("west")[:32]).exists())
        other = self.root(game_id="west", source_key=SOURCE, title="西の窓")
        self.assertEqual(other["nodes"][0]["title"], "西の窓")
        self.assertEqual(self.call()["nodes"][0]["title"], CHOICE["title"])
        for version in (1, 2):
            self.root(version=version, source_key=None)
        self.assertEqual([n["source_key"] for n in self.call()["nodes"]], [SOURCE, "", ""])

    def test_live_position_checks_game_session_scene_and_line_without_reading_prose(self):
        other = LiveBook(self.service, "west", "other")
        other.append("西だけの秘密。")
        a = LiveBook(self.service, "east", "a")
        row = a.append("東だけの秘密。")
        b = LiveBook(self.service, "east", "b").append("別の道。")
        args = dict(session_id="a", scene=row["scene"], line=row["line"])
        for bad in [dict(session_id="other"), dict(session_id="b"), dict(scene=b["scene"]), dict(line=b["line"]),
                    dict(scene=True), dict(line=None), dict(session_id="")]:
            with self.assertRaises(ValueError):
                self.root(**{**args, **bad})
        original = sqlite3.connect

        def guarded(*a, **kw):
            db = original(*a, **kw)
            def authorize(operation, table, name, *_):
                if operation == sqlite3.SQLITE_READ and (table, name) in {
                        ("lines", "original"), ("live_entries", "raw"), ("revisions", "zh")}:
                    return sqlite3.SQLITE_DENY
                return sqlite3.SQLITE_OK
            db.set_authorizer(authorize)
            return db

        with patch.object(sqlite3, "connect", side_effect=guarded):
            saved = self.root(**args)
            self.assertEqual(self.call(), saved)
        self.assertNotIn("秘密", str(saved))
        self.assertEqual({k: saved["nodes"][0][k] for k in args}, args)
        linked = self.root(version=1, session_id="a")
        self.assertIsNone(linked["nodes"][1]["line"])

    def test_concurrent_requests_only_admit_one_writer_per_version(self):
        self.root()
        def choose(i):
            try:
                return self.call("choose", id=1, index=i % 2, version=1)
            except ValueError as error:
                self.assertIn("刷新", str(error))
                return None
        with ThreadPoolExecutor(max_workers=4) as threads:
            results = [r for r in threads.map(choose, range(8)) if r]
        self.assertEqual(results, [self.call()])
        self.assertEqual(self.call()["version"], 2)
        with self.assertRaises(ValueError):
            self.call("undo", version=1)

    def test_invalid_write_never_changes_version(self):
        for invalid in [dict(source_key="FF" * 8), dict(source_key="a" * 15), dict(title="\0"),
                        dict(title="z" * 201), dict(title=" "), dict(save="a" * 129),
                        dict(note="a" * 2001), dict(note="\x1b"), dict(options="abc"),
                        dict(kind="unexpected"), dict(impact="false"), dict(evidence="x" * 501),
                        dict(options=["a"] * 33), dict(options=["a" * 301]), dict(options=[]),
                        dict(options=[""]), dict(index=True), dict(version=False), dict(version=-1)]:
            with self.assertRaises(ValueError):
                self.root(**invalid)
        with self.assertRaises(ValueError):
            self.call("add", **CHOICE)
        self.assertEqual(self.call()["version"], 0)

    def moon(self, version, entries):
        return gal_routes.import_moon(self.service, "east", version, entries)

    def test_private_batch_is_atomic_deduplicated_and_undoable(self):
        root = self.root(index=1)
        records = [
            dict(**CHOICE, index=0, parent=None, via=None, source_key=SOURCE),
            dict(kind="mark", title="古い橋", options=[], index=None, parent=SOURCE, via=0, source_key="1"*16),
            dict(kind="end", title="遠くへ", options=[], index=None, parent="1"*16, via=None, source_key="2"*16),
        ]
        for action in ("import_moon", "map", "add"):
            with self.assertRaises(ValueError):
                self.call(action, entries=records, version=1)
        with self.assertRaises(ValueError):
            self.moon(1, [records[0], dict(records[1], via=3)])
        self.assertEqual(self.call(), root)
        result = self.moon(1, records + [records[0]])
        self.assertEqual((result["imported"], result["version"]), (3, 2))
        self.assertEqual(result["current"], root["current"])
        self.assertEqual(result["nodes"][0], root["nodes"][0])
        _, first, mid, last = result["nodes"]
        self.assertIsNone(first["parent"])
        self.assertEqual((mid["parent"], last["parent"]), (first["id"], mid["id"]))
        self.assertEqual(self.moon(2, records), dict(result, imported=0))
        with self.assertRaises(ValueError):
            self.moon(1, records)
        self.assertEqual(self.call("undo", version=2), dict(root, version=3))
        self.assertEqual(self.moon(3, records)["imported"], 3)

    def test_incremental_import_undo_restores_previous_choices(self):
        first = self.moon(0, [dict(**CHOICE, source_key=SOURCE)])
        self.assertEqual(first["current"], dict(id=1, index=None))
        update = self.moon(1, [dict(**CHOICE, parent=SOURCE, via=1, source_key="a"*16)])
        self.assertEqual(update["nodes"][0]["visited"], [1])
        self.assertEqual(update["current"], first["current"])
        self.assertEqual(self.call("undo", version=2)["nodes"], first["nodes"])
        manual = self.call("add", version=3, source_key="c"*16, **CHOICE)
        with self.assertRaises(ValueError):
            self.moon(4, [dict(**CHOICE, parent="c"*16, via=1, source_key="e"*16)])
        self.assertEqual(self.call(), manual)


if __name__ == "__main__":
    unittest.main()
