"""Only temporary game names and synthetic SQLite journals."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_live_feed as live


class FeedTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.tools = self.base / "Workbench/GalWorkbench"
        self.luna = self.base / "指定目录"
        self.exe = self.base / "图书馆/作品/engine.exe"
        self.uid = "1234.55_12345678-abcd-1234-abcd-123456789abc"
        self.meta = self.luna / "userconfig/savegamedata_5.3.1.json"
        self.cache = self.luna / "cache/translation_record" / ("engine_" + self.uid + ".sqlite")
        self.cache.parent.mkdir(parents=True)
        self.write(self.tools / "resources/config.json",
                   {"translator": {"path": str(self.luna / "LunaTranslator.exe")}})
        self.register()

    def write(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding="utf-8-sig")

    def register(self, other=None):
        items = {self.uid: {"gamepath": str(self.exe), "title": "同名"}}
        if other is not None:
            items["7" + self.uid] = {"gamepath": str(other)}
        self.write(self.meta, [[], items])

    def query(self, path, sql, fields=()):
        with closing(sqlite3.connect(path)) as db:
            db.execute(sql, fields)
            db.commit()

    def luna_db(self):
        self.query(self.cache, "CREATE TABLE artificialtrans(id INTEGER PRIMARY KEY,source,origin,machineTrans)")
        self.append("旧行")

    def append(self, text, origin=None):
        self.query(self.cache, "INSERT INTO artificialtrans(source,origin,machineTrans) VALUES(?,?,?)",
                   (text, origin, "不应读取的机翻"))

    def test_baseline_queries_ids_only_no_translation_no_history_no_writes(self):
        self.luna_db()
        reads = []
        connect = sqlite3.connect
        def observe(path, **kw):
            self.assertTrue(path.endswith("?mode=ro&immutable=1"))
            db = connect(path, **kw)
            def audit(op, table, column, *rest):
                if op == sqlite3.SQLITE_READ and table == "artificialtrans" and column:
                    reads.append(column)
                return sqlite3.SQLITE_OK
            db.set_authorizer(audit)
            return db
        with patch.object(live.sqlite3, "connect", observe):
            feed = live.Feed(self.tools, self.exe)
            self.assertEqual(feed.poll(), [])
        self.assertEqual(set(reads), {"id"})
        self.append("清洗文本", "【鈴】「雨だ。」[r]")
        self.append("風が吹いた。", "")
        before = self.cache.read_bytes()
        with patch.object(live.sqlite3, "connect", observe):
            self.assertEqual(feed.poll(), [("鈴", "「雨だ。」[r]"), ("", "風が吹いた。")])
            self.assertEqual(feed.poll(), [])
        self.assertNotIn("machineTrans", reads)
        self.assertEqual(before, self.cache.read_bytes())
        self.assertEqual(list(self.cache.parent.iterdir()), [self.cache])

    def test_no_matching_by_title_engine_ambiguous_path_or_duplicate_file(self):
        self.luna_db()
        with patch.object(live.sqlite3, "connect", side_effect=AssertionError("must not open a database")):
            for exe in (self.base / "别处/engine.exe", Path("engine.exe"), self.exe.parent / "../作品/engine.exe"):
                self.assertEqual(live.Feed(self.tools, exe).poll(), [])
            self.register(self.exe)
            self.assertEqual(live.Feed(self.tools, self.exe).poll(), [])
            self.register()
            self.cache.with_name("other_" + self.uid + ".sqlite").touch()
            self.assertEqual(live.Feed(self.tools, self.exe).poll(), [])

    def test_changed_mapping_loses_baseline(self):
        self.luna_db()
        feed = live.Feed(self.tools, self.exe)
        self.register(self.exe)
        self.append("別の作品。")
        self.assertEqual(feed.poll(), [])
        self.register()
        self.assertEqual(feed.poll(), [])

    def test_absent_or_replaced_cache_does_not_replay(self):
        absent = live.Feed(self.tools, self.exe)
        self.luna_db()
        self.assertEqual(absent.poll(), [])
        feed = live.Feed(self.tools, self.exe)
        self.cache.rename(self.cache.with_suffix(".old"))
        self.luna_db()
        self.append("復元済み。")
        self.assertEqual(feed.poll(), [])

    def test_active_wal_ignored_and_never_replayed(self):
        self.luna_db()
        feed = live.Feed(self.tools, self.exe)
        with closing(sqlite3.connect(self.cache)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("INSERT INTO artificialtrans(source) VALUES('保留中')")
            db.commit()
            db.execute("INSERT INTO artificialtrans(source) VALUES('未提交')")
            active = live.Feed(self.tools, self.exe)
            self.assertEqual(feed.poll(), [])
            self.assertEqual(active.poll(), [])
            self.assertTrue(db.in_transaction)
        self.assertEqual(feed.poll(), [])
        self.assertEqual(active.poll(), [])

    def test_no_in_place_edits_or_bulk_history_reset(self):
        self.luna_db()
        feed = live.Feed(self.tools, self.exe)
        self.query(self.cache, "UPDATE artificialtrans SET source='編集済み' WHERE id=1")
        self.assertEqual(feed.poll(), [])
        self.append("本日の新しい一行。")
        self.assertEqual(feed.poll(), [("", "本日の新しい一行。")])
        self.query(self.cache, "DELETE FROM artificialtrans")
        self.assertEqual(feed.poll(), [])
        self.append("再作成した古い記録。")
        self.assertEqual(feed.poll(), [])
        feed = live.Feed(self.tools, self.exe)
        self.query(self.cache, "INSERT INTO artificialtrans(id,source) VALUES(120,'一括復元')")
        self.assertEqual(feed.poll(), [])

    def test_hardlink_or_pending_rollback_journal_stays_closed(self):
        self.luna_db()
        pending = Path(str(self.cache) + "-journal")
        pending.write_bytes(b"simulated pending transaction")
        with patch.object(live.sqlite3, "connect", side_effect=AssertionError("no SQLite open")):
            self.assertEqual(live.Feed(self.tools, self.exe).poll(), [])
            pending.unlink()
            (self.base / "linked.sqlite").hardlink_to(self.cache)
            self.assertEqual(live.Feed(self.tools, self.exe).poll(), [])

    def test_legacy_origin_fallback_and_restart_baseline(self):
        self.query(self.cache, "CREATE TABLE artificialtrans(id INTEGER PRIMARY KEY,source,machineTrans)")
        first = live.Feed(self.tools, self.exe)
        for text in ("風。", "月。"):
            self.query(self.cache, "INSERT INTO artificialtrans(source) VALUES(?)", (text,))
            self.assertEqual(first.poll(), [("", text)])
            first = live.Feed(self.tools, self.exe)
            self.assertEqual(first.poll(), [])

    def test_moon_path_metadata_and_new_events_only(self):
        library = self.base / "作品集"
        exe = library / "Key/MOON/MOON_chs.exe"
        journal = self.tools / "game_analysis/MOON/resources/journey/playthrough.sqlite3"
        journal.parent.mkdir(parents=True)
        self.write(self.tools / "resources/library_location.json", {"library_root": str(library)})
        self.query(journal, "CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT)")
        self.query(journal, "INSERT INTO metadata VALUES('game_id','other')")
        self.query(journal, "CREATE TABLE events(id INTEGER PRIMARY KEY,kind,payload_json,existing_cache)")
        def add(payload, kind="dialogue", cached=0):
            self.query(journal, "INSERT INTO events(kind,payload_json,existing_cache) VALUES(?,?,?)",
                       (kind, json.dumps(payload), cached))
        add({"text":"昨日。"})
        wrong_id = live.Feed(self.tools, exe)
        self.query(journal, "UPDATE metadata SET value='moon'")
        wrong_path = live.Feed(self.tools, self.base / "别处/Key/MOON/MOON_chs.exe")
        feed = live.Feed(self.tools, exe)
        add({"text":"过去的缓存。"}, cached=1)
        add({"speaker":"空", "text":"明日の朝。"})
        add({"choices":[{"text":"川へ", "selected":True}, {"text":"別の道"}]}, "choice")
        self.assertEqual(feed.poll(), [("空", "明日の朝。"), ("", "川へ")])
        self.assertEqual(feed.poll(), [])
        self.assertEqual(wrong_id.poll(), [])
        self.assertEqual(wrong_path.poll(), [])


if __name__ == "__main__":
    unittest.main()
