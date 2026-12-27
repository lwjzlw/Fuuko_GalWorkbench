from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import reading_sources as src


class ReadingSourcesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.root = self.base / "Workbench" / "GalWorkbench"
        self.root.mkdir(parents=True)

    def write(self, name, text="", encoding="utf-8"):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode(encoding))
        return path

    def test_discover_only_offers_active_data_and_titled_game_records(self):
        keep = [
            self.write("game_analysis/MOON/resources/journey/playthrough.sqlite3"),
            self.write("game_analysis/kinetic/星/seen_text/main_with_offsets.tsv"),
            self.write("game_analysis/kirikiri/空/voice_text_空.csv"),
            self.write("game_analysis/siglus/雲/dbs_text/dbs_entries.tsv"),
            self.write("resources/reading/inbox/a.ks"),
        ]
        for hidden in (
            "game_analysis/MOON/resources/journey/backups/playthrough.sqlite3",
            "game_analysis/MOON/resources/journey/capture_log.jsonl",
            "game_analysis/kirikiri/manual_probe/voice_text_old.csv",
            "game_analysis/kinetic/星/seen_text/cp932_candidates_with_offsets.tsv",
            "resources/reading/inbox/notes.sqlite", "resources/reading/inbox/dir/note.txt",
        ):
            self.write(hidden)
        luna = self.base / "Translator"
        uid = "1234.55_12345678-abcd-1234-abcd-123456789abc"
        self.write("resources/config.json", json.dumps({"translator": {"path": str(luna / "LunaTranslator.exe")}}))
        self.write(luna / "userconfig/savegamedata_5.3.1.json", json.dumps([[], {
            uid: {"title": "見上げる空", "other": "unused"}, "elsewhere": {"title": "hidden"}}]))
        keep.append(self.write(luna / f"cache/translation_record/engine_x_{uid}.sqlite"))
        self.write(luna / "cache/translation_record/cache/thirdparty.sqlite")
        entries = src.discover(self.root)
        self.assertCountEqual([x["path"] for x in entries], list(map(str, keep)))
        labels = str([x["label"] for x in entries])
        self.assertIn("見上げる空", labels)
        self.assertNotIn("hidden", labels)
        self.assertNotIn("unused", labels)
        self.assertTrue(all(x["kind"] in src.SOURCE_KINDS for x in entries))

    def test_split_install_discovers_only_the_selected_inbox(self):
        old = self.write("resources/reading/inbox/old.ks", "昨日。")
        external = self.base / "AppData/GalWorkbench"
        new = self.write(external / "reading/inbox/new.txt", "明日。")
        self.write(external / "reading/inbox/nested/hidden.txt", "秘密。")
        self.write(external / "reading/inbox/unknown.sqlite")
        with patch.object(src.gal_storage, 'home', return_value=external):
            row, = src.discover(self.root)
            self.assertEqual(row["path"], str(new))
            self.assertEqual(src.load_source(new)[0]["text"], "明日。")
        row, = src.discover(self.root)
        self.assertEqual(row["path"], str(old))

    def test_pasted_brackets_plain_text_and_tabs_preserve_spaces_and_controls(self):
        rows = src.parse_text("\ufeff【鈴】「{name}、[r]待って！」  \r\n\r\n空が遠い。\n白\t %s の声\\n")
        self.assertEqual([(r["speaker"], r["text"]) for r in rows], [
            ("鈴", "「{name}、[r]待って！」  "), ("", "空が遠い。"), ("白", " %s の声\\n")
        ])
        self.assertEqual(rows[1]["locator"], "粘贴:3")
        self.assertEqual(src.parse_text("【鈴】"), [{"speaker": "", "text": "【鈴】", "scene": "", "locator": "粘贴:1"}])

    def test_pasted_tsv_quoted_fields_and_mixed_scene_rejection(self):
        row = src.parse_text('话者\t原文\n空\t"きらり、\t「鈴」"\n')[0]
        self.assertEqual(row["text"], "きらり、\t「鈴」")
        self.assertEqual(row["speaker"], "空")
        for text in (
            "speaker\ttext\troute\n空\t雲。\tA\n音\t雪。\tB",
            "speaker\ttext\tscene\n空\t雲。\t1\n音\t雪。\t2",
            "speaker\ttext\n空", 'speaker\ttext\n空\t"雲。', "空\t ", "\0",
        ):
            with self.subTest(text=text), self.assertRaises(ValueError):
                src.parse_text(text)

    def test_plain_kag_filters_commands_but_preserves_inline_tags_and_labels(self):
        ks = self.write("風.ks", "; テスト\n*ao|青\n@voice storage=x\n[r]\n"
                        "@macro name=unused\n古い台詞。\n@endmacro\n"
                        "[iscript]\nvar x = 2;\n[endscript]\n"
                        "【月】「%s、[r]またね」[p]\n*aka|赤\n今度こそ。\n", "cp932")
        a = src.load_source(ks)
        self.assertEqual([(r["scene"], r["text"]) for r in a], [("ao", "「%s、[r]またね」[p]")])
        self.assertEqual(src.load_source(ks, offset=1)[0]["scene"], "aka")

    def test_parse_upload_all_formats_without_file_access(self):
        cases = [
            ("紙.TXT", "【鈴】澄んだ空。[r]", "utf-8-sig", "紙.TXT:1"),
            ("空.ks", "*sora|空\n@voice\n【鈴】澄んだ空。[r]", "cp932", "空.ks:3"),
            ("雨.csv", "speaker,text\n鈴,澄んだ空。[r]", "utf-16", "雨.csv:2"),
            ("朝.tsv", "角色\t原文\n鈴\t澄んだ空。[r]", "utf-8", "朝.tsv:2"),
            ("雲.jsonl", '{"text":"澄んだ空。[r]","speaker":"鈴"}', "utf-8", "雲.jsonl:1"),
        ]
        with patch.object(Path, "open", side_effect=AssertionError("upload must stay in memory")):
            for name, text, encoding, locator in cases:
                with self.subTest(name=name):
                    row, = src.parse_upload(text.encode(encoding), name)
                    self.assertEqual((row["speaker"], row["text"], row["locator"]), ("鈴", "澄んだ空。[r]", locator))

    def test_parse_upload_stops_at_scene_and_route_boundaries(self):
        data = "route,scene,text\nA,1,月。\nA,1,星。\nA,2,川。\nB,2,海。".encode()
        self.assertEqual([r["text"] for r in src.parse_upload(data, "星.csv")], ["月。", "星。"])
        self.assertEqual([r["text"] for r in src.parse_upload(data, "星.csv", offset=2)], ["川。"])
        self.assertEqual(src.parse_upload(data, "星.csv", offset=3)[0]["route"], "B")
        self.assertEqual(src.parse_upload(data, "星.csv", limit=1)[0]["scene"], "1")
        self.assertEqual(len(src.parse_upload("空\n".encode() * 43, "a.txt")), 40)

    def test_parse_upload_file_and_page_limits(self):
        for name in ("..\\outside.txt", "/test.txt", "a/b.txt", "C:test.txt", "C:\\a.txt",
                     r"\\host\doc\a.txt", "text:stream.txt", "x\0.txt", "CON.txt", "x.exe",
                     "x.sqlite3", "x.sqlite", "x.txt.bak", ".txt", "", None):
            with self.subTest(name=name), self.assertRaises(ValueError):
                src.parse_upload(b"text", name)
        for body in (b"a" * (640 * 1024 + 1), "not bytes", b"test\0binary"):
            with self.assertRaises(ValueError):
                src.parse_upload(body, "a.txt")
        self.assertEqual(len(src.parse_upload(b"a\n" * (320 * 1024), "a.txt")), 40)
        for kw in ({"limit": 0}, {"limit": 501}, {"offset": -1}, {"limit": True}):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                src.parse_upload(b"text", "a.txt", **kw)

    def test_voice_report_keeps_script_boundaries_and_physical_location(self):
        path = self.write("voice_text.csv",
                          "script,voice,speaker,text,voice_line,text_line,command,encoding\r\n"
                          '青.ks,se,風,"雨、\r\n雨。",5,6,x,utf8\r\n'
                          "青.ks,se,風,また雨。,7,8,x,utf8\r\n"
                          "赤.ks,s2,風,晴れ。,2,3,x,utf8\r\n", "utf-8-sig")
        rows = src.load_source(path)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["text"], "雨、\r\n雨。")
        self.assertEqual(rows[0]["voice"], "se")
        self.assertIn("青.ks:6", rows[0]["locator"])
        self.assertEqual(src.load_source(path, offset=2)[0]["text"], "晴れ。")

    def test_kinetic_siglus_and_scn(self):
        path = self.write("main_with_offsets.tsv", "offset\ttext\n0x14\t片道。\n")
        self.assertIn("0x14", src.load_source(path)[0]["locator"])
        path = self.write("dbs_entries.tsv", "source_file\tblock_id\tmarker\tslot\ttext\n雲.dbs\t2\tm\t3\t往復。\n")
        self.assertIn("雲.dbs:2:3", src.load_source(path)[0]["locator"])
        path = self.write("星.jsonl", '\n{"speaker":"空","scene":0,"index":7,"text":"待って。"}\n'
                                      '{"scene":1,"index":1,"text":"さよなら。"}')
        rows = src.load_source(path)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["scene"], "0")
        self.assertIn("0:7", rows[0]["locator"])

    def test_moon_segment_and_selected_choice_only(self):
        path = self.root / "playthrough.sqlite3"
        events = [
            (1, 1, "dialogue", {"text": "日が沈む。"}),
            (2, 1, "choice", {"choices": [{"text": "湖へ", "selected": True}, {"text": "別の岸で"}]}),
            (3, 2, "dialogue", {"text": "雨だ。"}),
        ]
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE events(id PRIMARY KEY,segment_id,kind,payload_json)")
            db.executemany("INSERT INTO events VALUES(?,?,?,?)",
                           [(k, s, kind, json.dumps(item)) for k, s, kind, item in events])
            db.commit()
        original = path.read_bytes()
        rows = src.load_source(path)
        self.assertEqual([r["text"] for r in rows], ["日が沈む。", "湖へ"])
        self.assertIn("event=2", rows[1]["locator"])
        self.assertNotIn("別の岸", str(rows))
        self.assertEqual(src.load_source(path, offset=len(rows))[0]["scene"], "MOON · 段 2")
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(list(self.root.iterdir()), [path])

    def test_luna_origin_retained_and_private_translations_not_read(self):
        path = self.root / "雪 #100%.sqlite"
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE artificialtrans(id INTEGER PRIMARY KEY,source,machineTrans,origin)")
            db.executemany("INSERT INTO artificialtrans VALUES(?,?,?,?)", [
                (3, "もう一度。", "private", None), (2, " ", "private", ""), (1, "雪", "private", "[r]雪")
            ])
            db.commit()
        original = path.read_bytes()
        rows = src.load_source(path)
        self.assertNotIn("private", str(rows))
        self.assertEqual([r["text"] for r in rows], ["[r]雪", "もう一度。"])
        self.assertEqual(src.load_source(path, limit=1, offset=1), rows[1:])
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(list(self.root.iterdir()), [path])
        self.write("雪 #100%.sqlite-wal", "uncommitted")
        with self.assertRaisesRegex(ValueError, "日志"):
            src.load_source(path)

    def test_old_luna_schema_and_incompatible_databases(self):
        path = self.root / "cache.sqlite"
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE artificialtrans(id INTEGER PRIMARY KEY,source,machineTrans)")
            db.execute("INSERT INTO artificialtrans VALUES(1,'久しぶり。','ignore')")
            db.commit()
        self.assertEqual(src.load_source(path)[0]["text"], "久しぶり。")
        with self.assertRaises(ValueError):
            src.load_source(self.write("another.sqlite3", "not a database"))

    def test_empty_lines_offsets_and_input_validation(self):
        path = self.write("test.txt", "空\n\n水\n風\n", "utf-16")
        self.assertEqual(src.load_source(path, limit=1, offset=1)[0]["text"], "水")
        self.assertEqual(src.load_source(path, offset=3), [])
        for kw in ({"kind": "luna"}, {"limit": 0}, {"limit": 501}, {"offset": -1}, {"limit": True}):
            with self.subTest(kw=kw), self.assertRaises(ValueError):
                src.load_source(path, **kw)
        for bad in [self.write("a.txt", "\0"), self.write("b.csv", "voice\n0x42"),
                    self.write("c.jsonl", "{"), self.write("d.exe", "test"),
                    Path("rel.txt"), self.root / ".." / self.root.name / "test.txt"]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                src.load_source(bad)
        with patch.object(src, "_MAX_BYTES", 2), self.assertRaisesRegex(ValueError, "MiB"):
            src.load_source(path)
