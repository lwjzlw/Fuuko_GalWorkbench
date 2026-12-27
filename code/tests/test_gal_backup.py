"""Synthetic local data only. The real installation and registry are unused."""
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import stat
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_backup as backup


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        sandbox = tempfile.TemporaryDirectory()
        self.addCleanup(sandbox.cleanup)
        self.root = Path(sandbox.name)
        self.data = self.root / "测试工作台/resources"
        (self.data / "desktop").mkdir(parents=True)
        self.dest = self.root / "备份/GalWorkbench"
        self.service = SimpleNamespace(tools=self.data.parent, data=self.data, lock=threading.RLock())
        self.config = self.data / "config.json"
        self.book = self.data / "reading/books" / ("a"*32) / "reading.sqlite3"

    def run_snapshot(self):
        return backup.snapshot(self.service, self.dest)

    def test_external_live_preserves_bytes_and_restores_to_app_data(self):
        home = self.root / "AppData/GalWorkbench"
        home.mkdir(parents=True)
        live = home / "live.json"
        raw = '{\r\n  "私有作品": {"enabled":false,"region":[4,65,92,32],"extra": "保留"}\r\n}\r\n'.encode("utf-8-sig")
        self.config.write_bytes(b"{}")
        # The app data tree is authoritative, even if a stale portable copy exists.
        (self.data / "live.json").write_bytes(b"stale")
        (home / "live.json.tmp").write_bytes(b"pending")
        with patch.object(backup.gal_storage, "home", return_value=home):
            previous = self.run_snapshot()
            self.assertEqual(previous["count"], 1)
            live.write_bytes(raw)
            result = self.run_snapshot()
            with self.assertRaisesRegex(ValueError, "分开"):
                backup.snapshot(self.service, home / "backup")

        folder = Path(result["folder"])
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        report = Path(result["report"]).read_text(encoding="utf-8-sig")
        self.assertEqual(manifest["schema_version"], 2)
        self.assertEqual(result["count"], 2)
        entry, = [e for e in manifest["files"] if e["source"] == "live.json"]
        self.assertEqual(Path(entry["source_root"]) / entry["source"], live)
        self.assertEqual(entry["method"], "json-exact")
        self.assertEqual(entry["bytes"], len(raw))
        self.assertEqual(entry["sha256"], sha256(raw).hexdigest())
        self.assertEqual((folder / entry["backup"]).read_bytes(), raw)
        self.assertEqual(live.read_bytes(), raw)
        self.assertIn(f"{entry['backup']} → {live}", report)
        self.assertNotIn("私有作品", report + str(manifest))
        self.assertIn(f"{entry['sha256']}  {entry['backup']}",
                      (folder / "SHA256SUMS.txt").read_text(encoding="utf-8").splitlines())
        self.assertFalse((Path(previous["folder"]) / entry["backup"]).exists())

    def test_invalid_or_linked_live_cannot_publish_partial_backup(self):
        home = self.root / "AppData/GalWorkbench"
        home.mkdir(parents=True)
        live = home / "live.json"
        self.config.write_bytes(b"{}")
        with patch.object(backup.gal_storage, "home", return_value=home):
            good = self.run_snapshot()
            for raw in (b"[]", b"{", b'{"k":{}}x', b'{"k":{},"k":{}}', b'{"k":null}'):
                live.write_bytes(raw)
                with self.subTest(raw=raw), self.assertRaisesRegex(ValueError, "live.json"):
                    self.run_snapshot()
                self.assertEqual(live.read_bytes(), raw)
            live.unlink()
            unrelated = self.root / "unrelated"
            unrelated.write_bytes(b"{}")
            os.link(unrelated, live)
            with self.assertRaisesRegex(ValueError, "硬链接"):
                self.run_snapshot()
        self.assertEqual(list(self.dest.iterdir()), [Path(good["folder"])])

    def test_portable_live_keeps_version_one_relative_layout(self):
        (self.data / "live.json").write_bytes(b'{"test":{"enabled":false}}')
        folder = Path(self.run_snapshot()["folder"])
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema_version"], 1)
        entry, = manifest["files"]
        self.assertEqual(entry["source"], "resources/live.json")
        self.assertEqual(entry["source"], entry["backup"])
        self.assertEqual(entry["source_root"], str(self.data.parent))

    def test_external_books_and_local_json_have_unambiguous_restore_targets(self):
        external = self.root / "AppData/GalWorkbench"
        reading = external / "reading"
        # Neither stale in-place books nor OCR workers should enter the snapshot.
        self.book.parent.mkdir(parents=True)
        self.book.write_bytes(b"old copy")
        cache = external / "tools/ocr/cache"
        cache.parent.mkdir(parents=True)
        cache.write_bytes(b"temporary")
        for name, raw in zip(backup._JSON, (b'{"app":"gal-workbench","workspace_id":"example"}',
                b'{"library_root":"example"}', b'{"games":{}}', b'{}', b'[]'), strict=True):
            (self.data / name).write_bytes(raw)
        ids = ("a" * 32, "c" * 32)
        books = [reading / "books" / key / "reading.sqlite3" for key in ids]
        with patch.object(backup.gal_storage, 'home', return_value=external):
            for book in books:
                book.parent.mkdir(parents=True)
                with closing(sqlite3.connect(book)) as db:
                    db.execute("CREATE TABLE revisions(version INTEGER)")
                    db.execute("INSERT INTO revisions VALUES(1)")
                    db.commit()
            with closing(sqlite3.connect(books[0])) as db:
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("INSERT INTO revisions VALUES(2)")
                db.commit()
                result = self.run_snapshot()
            for base in (external, reading, reading / "books/backup"):
                with self.subTest(base=base), self.assertRaisesRegex(ValueError, "分开"):
                    backup.snapshot(self.service, base)

        folder = Path(result["folder"])
        report = Path(result["report"]).read_text(encoding="utf-8-sig")
        manifest = json.loads((folder / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema_version"], 2)
        self.assertEqual(manifest["reading_root"], str(reading))
        self.assertEqual(manifest["count"], 7)
        self.assertEqual({Path(e["source_root"]) / e["source"] for e in manifest["files"]},
                         {self.data / name for name in backup._JSON} | set(books))
        for e in manifest["files"]:
            source = Path(e["source_root"]) / e["source"]
            self.assertIn(f"{e['backup']} → {source}", report)
            self.assertFalse(Path(e["backup"]).is_absolute())
            self.assertNotIn("..", Path(e["backup"]).parts)
            copied = folder / e["backup"]
            self.assertEqual(sha256(copied.read_bytes()).hexdigest(), e["sha256"])
            if source in books:
                with closing(sqlite3.connect(copied.as_uri()+"?mode=ro&immutable=1", uri=True)) as db:
                    self.assertEqual(db.execute("SELECT version FROM revisions ORDER BY version").fetchall(),
                                     [(1,), (2,)] if source == books[0] else [(1,)])
            else:
                self.assertEqual(copied.read_bytes(), source.read_bytes())
        self.assertEqual(self.book.read_bytes(), b"old copy")

    def test_external_reparse_or_other_drive_cannot_publish_partial_snapshot(self):
        self.config.write_bytes(b'{}')
        external = self.root / "AppData"
        external.mkdir()
        original = Path.lstat
        def simulated(path):
            if path == external:
                return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            if external in path.parents or path.drive.casefold() == "e:":
                self.fail("must not follow a link or probe a different drive")
            return original(path)
        for invalid in (external / "GalWorkbench", Path("E:/never_open")):
            with self.subTest(invalid=invalid), patch.object(Path, "lstat", simulated), \
                 patch.object(backup.gal_storage, "home", return_value=invalid), self.assertRaises(ValueError):
                self.run_snapshot()
        self.assertFalse(self.dest.exists())

    def test_verified_allowlist_live_wal_preserves_json_bytes_and_revisions(self):
        self.config.write_text('{"setting":"保密设置"}\r\n', encoding="utf-8-sig")
        (self.data / "game_library.json").write_text('{"games":{"sample":{"notes":"保密"}}}', encoding="utf-8")
        (self.data / "desktop/records.json").write_bytes(b'[{"id":"private"}]')
        (self.data / "gal_workspace.json").write_bytes(b'{"app":"gal-workbench","workspace_id":"example"}')
        (self.data / "library_location.json").write_bytes(b'{"library_root":"sample"}')
        # No other application data, game or jobs should enter the snapshot.
        for name in ("desktop/runtime.json", "desktop/jobs.json", "save_archives/file",
                     "unknown/reading.sqlite3", "reading/books/"+"a"*32+"/exports/file"):
            path = self.data / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"out of scope")
        originals = {name: (self.data/name).read_bytes() for name in backup._JSON}
        with closing(sqlite3.connect(self.book)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA wal_autocheckpoint=0")
            db.execute("CREATE TABLE revisions(version INTEGER, zh TEXT, memories TEXT)")
            db.execute("INSERT INTO revisions VALUES(1,'草稿','保密记忆')")
            db.commit()
            db.execute("INSERT INTO revisions VALUES(2,'校订','保密记忆')")
            db.commit()
            self.assertTrue(Path(str(self.book)+"-wal").exists())
            db.execute("INSERT INTO revisions VALUES(3,'未提交','不应复制')")
            result = self.run_snapshot()
            self.assertTrue(db.in_transaction)
            db.rollback()
        folder = Path(result["folder"])
        self.assertEqual(folder.parent, self.dest)
        self.assertEqual(result["count"], 6)
        manifest = json.loads((folder/"manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["count"], 6)
        self.assertEqual(manifest["bytes"], result["bytes"])
        self.assertEqual(manifest["source_root"], str(self.data.parent))
        targets = {f"resources/{name}" for name in backup._JSON} | {self.book.relative_to(self.data.parent).as_posix()}
        self.assertEqual({item["backup"] for item in manifest["files"]}, targets)
        for item in manifest["files"]:
            self.assertEqual(item["source"], item["backup"])
            blob = (folder / item["backup"]).read_bytes()
            self.assertEqual(item["sha256"], sha256(blob).hexdigest())
            self.assertEqual(item["bytes"], len(blob))
        self.assertEqual(result["bytes"], sum((folder / name).stat().st_size for name in targets))
        for name, raw in originals.items():
            self.assertEqual((folder/"resources"/name).read_bytes(), raw)
            self.assertEqual((self.data/name).read_bytes(), raw)
        report = Path(result["report"]).read_text(encoding="utf-8-sig")
        self.assertIn(str(folder), report)
        self.assertNotIn("保密", str(manifest)+report)
        checks = (folder/"SHA256SUMS.txt").read_text(encoding="utf-8").splitlines()
        for line in checks:
            digest, name = line.split("  ", 1)
            self.assertEqual(sha256((folder/name).read_bytes()).hexdigest(), digest)
        self.assertEqual({p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()},
                         targets | {"REPORT.txt", "SHA256SUMS.txt", "manifest.json"})
        path = folder / self.book.relative_to(self.data.parent)
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro&immutable=1",uri=True)) as db:
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone(), ("ok",))
            self.assertEqual(db.execute("SELECT * FROM revisions ORDER BY version").fetchall(),
                             [(1, "草稿", "保密记忆"), (2, "校订", "保密记忆")])

    def test_missing_optional_files_and_fresh_folder_each_time(self):
        self.config.write_bytes(b"{}")
        first = self.run_snapshot()
        self.config.write_bytes(b'{"a":1}')
        second = self.run_snapshot()
        self.assertNotEqual(first["folder"], second["folder"])
        self.assertEqual((first["count"], first["bytes"]), (1, 2))
        self.assertEqual((Path(first["folder"])/"resources/config.json").read_bytes(), b"{}")
        self.assertEqual((Path(second["folder"])/"resources/config.json").read_bytes(), b'{"a":1}')

    def test_closed_wal_does_not_create_sidecars_at_source(self):
        self.book.parent.mkdir(parents=True)
        with closing(sqlite3.connect(self.book)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE revisions(version INTEGER)")
            db.execute("INSERT INTO revisions VALUES (42)")
            db.commit()
        before = self.book.read_bytes()
        self.assertEqual(list(self.book.parent.iterdir()), [self.book])
        result = self.run_snapshot()
        self.assertEqual(list(self.book.parent.iterdir()), [self.book])
        self.assertEqual(self.book.read_bytes(), before)
        copy = Path(result["folder"])/self.book.relative_to(self.data.parent)
        with closing(sqlite3.connect(copy)) as db:
            self.assertEqual(db.execute("SELECT version FROM revisions").fetchone(), (42,))
        Path(str(self.book)+"-wal").write_bytes(b"orphan")
        with self.assertRaisesRegex(ValueError, "WAL"):
            self.run_snapshot()
        self.assertFalse(Path(str(self.book)+"-shm").exists())

    def test_reject_empty_inputs_and_invalid_json_no_partial_output(self):
        with self.assertRaisesRegex(ValueError, "未找到"):
            self.run_snapshot()
        for name, data in (("config.json", b"{"), ("config.json", b"[{}]"),
                           ("game_library.json", b'{"games":[]}'), ("desktop/records.json", b"{}"),
                           ("config.json", b'{"a":1,"a":2}'), ("config.json", b'{"x":NaN}')):
            with self.subTest(name=name, data=data):
                path = self.data / name
                path.write_bytes(data)
                with self.assertRaisesRegex(ValueError, "JSON"):
                    self.run_snapshot()
                self.assertEqual(path.read_bytes(), data)
                self.assertEqual(list(self.dest.iterdir()), [])
                path.unlink()

    def test_corrupt_db_never_publishes_half_backup(self):
        self.config.write_bytes(b"{}")
        previous = self.run_snapshot()
        self.book.parent.mkdir(parents=True)
        self.book.write_bytes(b"bad database"*50)
        with self.assertRaisesRegex(ValueError, "数据库"):
            self.run_snapshot()
        self.assertEqual(list(self.dest.iterdir()), [Path(previous["folder"])])
        self.assertEqual(self.book.read_bytes(), b"bad database"*50)

    def test_refuse_invalid_or_overlapping_paths(self):
        self.config.write_bytes(b"{}")
        for base in (self.data, self.data / "backup", self.root, Path("local"), self.root / "a/../b"):
            with self.subTest(path=base), self.assertRaises(ValueError):
                backup.snapshot(self.service, base)
        with patch.object(Path, "lstat", side_effect=AssertionError("must not touch another drive")):
            for value in ("E:/never_open", "//invalid/host/share"):
                with self.assertRaises(ValueError):
                    backup.snapshot(self.service, Path(value))

    def test_reject_reparse_paths_before_opening_or_copying(self):
        self.config.write_bytes(b"{}")
        original = Path.lstat
        for forbidden in (self.data, self.config, self.dest.parent):
            def simulated(path):
                if path == forbidden:
                    return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
                return original(path)
            with self.subTest(forbidden=forbidden), patch.object(Path, "lstat", simulated):
                with self.assertRaisesRegex(ValueError, "重解析"):
                    self.run_snapshot()
        self.assertFalse(self.dest.exists())

    def test_hardlinks_and_sqlite_side_links_refused(self):
        external = self.root / "outside"
        external.write_bytes(b"{}")
        os.link(external, self.config)
        with self.assertRaisesRegex(ValueError, "硬链接"):
            self.run_snapshot()
        self.config.unlink()
        self.book.parent.mkdir(parents=True)
        self.book.write_bytes(b"x"*200)
        os.link(external, str(self.book)+"-wal")
        with self.assertRaisesRegex(ValueError, "硬链接"):
            self.run_snapshot()
        self.assertEqual(external.read_bytes(), b"{}")

    def test_noncanonical_book_name_rejected(self):
        (self.book.parent.parent / "unauthorized").mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, "格式异常"):
            self.run_snapshot()


if __name__ == "__main__":
    unittest.main()
