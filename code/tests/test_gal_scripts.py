"""Invented games and metadata only. No external tools, windows or models."""
from pathlib import Path
import json
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import gal_engine
import gal_resources
import gal_scripts
import gal_service


class Scripts(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="gal-scripts-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.game = self.root / "雨"
        self.game.mkdir()
        tools = self.root / "00_tools"
        self.data = tools / "resources"
        gal_service.write_json(self.data / "game_library.json",
                               dict(games={"rain": dict(path="雨", title="雨", launch_exe="雨/game.exe")}))
        self.service = gal_service.Workbench(tools)

    def put(self, relative, data):
        path = self.game / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data if isinstance(data, bytes) else data.encode())
        return path

    def call(self, source, goal="script_preview", **fields):
        return self.service.assist(dict(goal=goal, source=source, game_id="rain", **fields))

    def test_recognition_is_metadata_only(self):
        for path in ("www/js/rpg_core.js", "www/data/Map001.json", "www/data/Actors.json",
                     "Game.exe", "lib/private.ks", "Game.dll", "readme.txt"):
            self.put(path, "metadata")
        with patch("io.open", side_effect=AssertionError("read")), patch("builtins.open", side_effect=AssertionError("read")):
            files = gal_resources.list_resources(self.game)["files"]
            report = gal_engine.analyze(files, "Unknown")
        self.assertEqual(report["identified"], "RPG Maker MV")
        self.assertEqual(report["scripts"], [{"path": "www/data/Map001.json", "size": 8, "format": "RPG Maker MV/MZ"}])
        self.assertEqual(report["engines"][0]["evidence"], ["www/js/rpg_core.js"])
        self.assertEqual(gal_engine.high_confidence(files + [{"path": "UnityPlayer.dll"}]), "")
        self.assertEqual(gal_engine.high_confidence([{"path": "system.arc"}]), "")

    def test_evidence_sets(self):
        for names, expected in [
            ("Game.ini Data/MapData/test.mps", "WOLF RPG Editor"),
            ("Pal.dll bk.pac voice.pac", "PAL / PAC"),
            ("SCR.PAZ bg.paz SYS.PAZ", "PAZ / minori"),
            ("Snow.hcb FVPLoader.exe", "FVP/FAVORITE"),
            ("Script.pak Param.pak Sysse.pak", ""),
            ("bgm.pak nw.dll", ""), ("game/js/rmmz_core.js", "RPG Maker MZ"),
            ("config.int fes.int kcs.int", "CatSystem2")]:
            self.assertEqual(gal_engine.high_confidence([{"path": f} for f in names.split()]), expected)

    def test_engine_fingerprints_in_interactive_report(self):
        for names, engine in [(["pal.dll", "bk.pac", "voice.pac"], "PAL / PAC"),
                              (["rpg_core.js", "nw.dll"], "RPG Maker MV"),
                              (["game.ini", "data.wolf"], "WOLF RPG Editor")]:
            self.assertEqual(gal_engine.high_confidence([{"path": f} for f in names]), engine)

    def test_rpg_two_branches_pages_and_import(self):
        def cmd(code, *params):
            return dict(code=code, parameters=params)
        display = cmd(101, "", 0, 0, 2, "夏")
        page = {"list": [cmd(102, ["左", "右"]), cmd(402), display, cmd(401, r"朝だ。\V[3]"),
                         cmd(401, "雨だよ。"), cmd(355, "ig_nore"), cmd(402), display, cmd(401, "違う空。")]}
        other = {"list": [cmd(105), cmd(405, "手紙の文字")]}
        source = "www/data/Map001.json"
        path = self.put(source, json.dumps(dict(events=[None, dict(pages=[page, other])])))
        result = self.call(source)
        self.assertEqual([r["text"] for r in result["rows"]], [r"朝だ。\V[3]", "雨だよ。"])
        self.assertEqual(result["next"], 2)
        self.assertEqual(result["rows"][0]["speaker"], "夏")
        self.assertEqual(self.call(source, offset=2)["next"], 3)
        self.assertEqual(self.call(source, offset=3)["rows"][0]["speaker"], "")
        self.assertFalse((self.data / "reading").exists())
        args = dict(title="空", route="左", fork=0, stamp=result["stamp"], start=1, end=1)
        first = self.call(source, "script_import", **args)
        self.assertEqual(first["route"], "左")
        self.assertTrue(self.call(source, "script_import", **args)["reused"])
        saved = self.service.reading(dict(game_id="rain", action="view", scene=first["scene"]))
        self.assertEqual([r["text"] for r in saved["rows"]], [r"朝だ。\V[3]"])
        with self.assertRaises(ValueError):
            self.call(source, "script_import", offset=2, **args)
        path.write_bytes(path.read_bytes() + b"\n")
        with self.assertRaises(ValueError):
            self.call(source, "script_import", **args)
        self.assertEqual(self.service.reading_active, 0)
        self.put("data/CommonEvents.json", json.dumps([None, other]))
        self.assertEqual(self.call("data/CommonEvents.json")["rows"][0]["text"], "手紙の文字")

    def test_text_parsers(self):
        cases = [
            ("game/main.rpy", 'label dawn:\n    python:\n        "skip"\n    n "朝だ。[name]"\nlabel dark:\n    "夜"', "朝だ。[name]", 1),
            ("0.txt", "*dawn\n【夏】朝だ。@\n*night\n夜", "朝だ。@", 1),
            ("d.ks", "*dawn\n@if exp=x\n朝だ。[p]\n@else\n夜[p]\n@endif", "朝だ。[p]", 1),
            ("d.ass", "[Events]\nFormat: Start,Name,Text\nDialogue: 0:00:00.0,夏,{\\b1}朝,だ。", r"{\b1}朝,だ。", None),
            ("d.srt", "1\n00:00:01,000 --> 00:00:05,500\n朝\nだ。\n", "朝\nだ。", None),
            ("d.vtt", "WEBVTT\n\n00:01.000 --> 00:05.500\n朝\nだ。\n", "朝\nだ。", None),
            ("d.tsv", "text\troute\n朝だ。\t雨\n夜\t月", "朝だ。", 1),
            ("d.jsonl", '{"text":"朝だ。"}', "朝だ。", None)]
        for path, data, expected, following in cases:
            with self.subTest(path=path):
                self.put(path, data)
                result = self.call(path)
                self.assertEqual([r["text"] for r in result["rows"]], [expected])
                self.assertEqual(result["next"], following)

    def test_rejects_bad_or_unlisted_sources(self):
        self.put("g.ks", b"MZ\0bin")
        self.put("lib/d.ks", "hidden")
        self.put("large.ks", b"a" * (gal_engine.MAX_SCRIPT + 1))
        self.put("data/Map001.json", "{bad")
        self.put("link.ks", "not allowed").with_name("two.ks").hardlink_to(self.game / "link.ks")
        for bad in ("../foo.ks", ":ads.ks", "main.exe", "lib/d.ks", "large.ks", "g.ks",
                    "data/Map001.json", "link.ks", "seen.txt", "data/System.json"):
            with self.subTest(source=bad), self.assertRaises(ValueError):
                self.call(bad)
        self.assertEqual(self.service.reading_active, 0)


if __name__ == "__main__":
    unittest.main()
