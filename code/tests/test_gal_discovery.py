import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_discovery as discovery


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "library"
        self.root.mkdir()

    def file(self, relative):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"synthetic")
        return path

    def scan(self, existing=(), cache=None):
        return discovery.discover_games(self.root, list(existing), cache)

    def changed(self, relative):
        path = self.root / relative
        info = path.stat()
        os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + 2_000_000_000))

    def test_first_scan_selects_only_playable_executable_and_stops_at_game(self):
        self.file("Brand/Title/Title.exe")
        self.file("Brand/Title/Config.exe")
        self.file("Brand/Title/Uninstall.exe")
        self.file("Brand/Title/TitleSetting.exe")
        self.file("Brand/Title/TitleSetup.exe")
        self.file("Brand/Title/LEProc.exe")
        self.file("Brand/Title/resources/Nested.exe")
        result = self.scan()
        self.assertEqual(len(result["candidates"]), 1)
        game = result["candidates"][0]
        self.assertEqual(game["path"], "Brand/Title")
        self.assertEqual(game["launch_exe"], "Brand/Title/Title.exe")
        self.assertEqual(game["exe_paths"], [game["launch_exe"]])
        self.assertNotIn("Brand/Title/resources", result["cache"]["directories"])
        json.dumps(result)

    def test_unchanged_cache_never_reenumerates_directories(self):
        self.file("Brand/Title/Game.exe")
        first = self.scan()
        with patch.object(discovery.os, "scandir", side_effect=AssertionError("unexpected scandir")):
            second = self.scan(cache=first["cache"])
        self.assertEqual(first["candidates"], second["candidates"])
        self.assertEqual(second["stats"]["directories_read"], 0)
        self.assertEqual(second["stats"]["cache_hits"], 3)

    def test_new_sibling_and_nested_game_under_unchanged_parent_are_discovered(self):
        self.file("Brand/First/First.exe")
        (self.root / "Brand/Future").mkdir()
        first = self.scan()
        self.file("Another/Second/Second.exe")
        self.file("Brand/Future/Nested/Third.exe")
        self.changed(".")
        self.changed("Brand/Future")
        second = self.scan(cache=first["cache"])
        self.assertEqual({game["path"] for game in second["candidates"]},
                         {"Brand/First", "Another/Second", "Brand/Future/Nested"})
        self.assertGreater(second["stats"]["cache_hits"], 0)

    def test_existing_and_hidden_game_subtrees_are_not_statted_or_scanned(self):
        known = self.file("Brand/Known/Game.exe").parent
        hidden = self.file("Brand/Hidden/Hidden.exe").parent
        first = self.scan(existing=[known, hidden])
        self.file("Brand/Known/savedata/nested/save.exe")
        self.file("Brand/Hidden/newfolder/not-a-new-game.exe")
        original_lstat = Path.lstat

        def guarded_lstat(path, *args, **kwargs):
            if path == known or known in path.parents or path == hidden or hidden in path.parents:
                raise AssertionError("registered game metadata must not be examined")
            return original_lstat(path, *args, **kwargs)

        with patch.object(Path, "lstat", guarded_lstat), patch.object(
                discovery.os, "scandir", side_effect=AssertionError("unchanged structural dirs")):
            second = self.scan(existing=[known, hidden], cache=first["cache"])
        self.assertEqual(second["candidates"], [])
        self.assertEqual(second["stats"]["existing_skipped"], 2)

    def test_tools_save_runtime_and_hidden_directories_are_excluded(self):
        for directory in ("00_tools", "tools", ".git", ".codex", "savedata", "runtime", "redist", "g00"):
            self.file(directory + "/nested/FakeGame.exe")
        self.file("Brand/体験版/Game.exe")
        result = self.scan()
        self.assertEqual([game["path"] for game in result["candidates"]], ["Brand/体験版"])

    def test_patch_and_helper_executables_do_not_create_game_candidates(self):
        helpers = ("AlphaROMdiE.exe", "ALPHAROMDIE.EXE", "vnt_app.exe", "VNT_APP.EXE",
                   "Titleupdate115.exe", "TitleUPDATE115.EXE", "游戏自释放安装包.exe",
                   "游戏出招表1.exe", "主题鼠标替换工具.exe", "WindowResizer.exe",
                   "pal_edit.exe", "EfzRevival.exe")
        for index, name in enumerate(helpers):
            self.file(f"Brand/Auxiliary{index}/{name}")
        self.file("Brand/Rewrite/Rewrite.exe")

        result = self.scan()

        self.assertEqual([game["path"] for game in result["candidates"]], ["Brand/Rewrite"])

    def test_helpers_beside_real_game_do_not_prevent_unique_launch_selection(self):
        self.file("Brand/Title/Title.exe")
        for name in ("AlphaROMdiE.exe", "vnt_app.exe", "Titleupdate115.exe",
                     "本体自释放.exe", "完整出招表.exe", "游戏鼠标替换.exe"):
            self.file("Brand/Title/" + name)

        result = self.scan()

        self.assertEqual(len(result["candidates"]), 1)
        candidate = result["candidates"][0]
        self.assertEqual(candidate["exe_paths"], ["Brand/Title/Title.exe"])
        self.assertEqual(candidate["launch_exe"], "Brand/Title/Title.exe")

    def test_patch_directory_names_are_skipped_without_hiding_normal_game_titles(self):
        excluded = ("Title汉化补丁v1", "作品表情包合集", "完整技能表", "Title Crack",
                    "Title crack", "Title_Patch", "Title_PATCH", "Title Patch", "Title pAtCh")
        for directory in excluded:
            self.file("Brand/" + directory + "/nested/Game.exe")
        retained = ("Rewrite", "Rewrite+", "游戏安装目录", "作品安装版", "Patchwork", "Cracker")
        for directory in retained:
            self.file("Brand/" + directory + "/Game.exe")

        result = self.scan()

        self.assertEqual({game["path"] for game in result["candidates"]},
                         {"Brand/" + directory for directory in retained})
        for directory in excluded:
            self.assertNotIn("Brand/" + directory, result["cache"]["directories"])

    def test_siglus_steam_and_sp_executable_variants_identify_engine(self):
        expected = {}
        for index, name in enumerate(("SiglusEngine_Steam.exe", "SiglusEngineSP.exe",
                                      "SIGLUSENGINE_STEAM.EXE", "siglusenginesp.exe")):
            path = f"Brand/Siglus{index}"
            self.file(path + "/" + name)
            expected[path] = path + "/" + name

        result = self.scan()

        self.assertEqual({game["path"] for game in result["candidates"]}, set(expected))
        for candidate in result["candidates"]:
            self.assertEqual(candidate["engine"], "SiglusEngine")
            self.assertEqual(candidate["launch_exe"], expected[candidate["path"]])

    def test_root_executable_never_registers_root_or_hides_child_games(self):
        self.file("RootLauncher.exe")
        self.file("Brand/First/Game.exe")
        self.file("Brand/Second/Game.exe")

        first = self.scan()
        with patch.object(discovery.os, "scandir", side_effect=AssertionError("unexpected scandir")):
            second = self.scan(cache=first["cache"])

        expected = {"Brand/First", "Brand/Second"}
        self.assertEqual({game["path"] for game in first["candidates"]}, expected)
        self.assertEqual({game["path"] for game in second["candidates"]}, expected)

    def test_new_executable_filters_apply_to_unchanged_cached_inventory(self):
        self.file("Brand/Rewrite/Rewrite.exe")
        self.file("Brand/Protection/AlphaROMdiE.exe")
        self.file("Brand/Updater/Titleupdate115.exe")
        self.file("Brand/Network/vnt_app.exe")
        self.file("Brand/Moves/游戏出招表.exe")
        # Simulate an older filter populating the structural cache.
        with patch.object(discovery, "_playable", side_effect=lambda name: name.casefold().endswith(".exe")):
            first = self.scan()
        self.assertEqual(len(first["candidates"]), 5)

        with patch.object(discovery.os, "scandir", side_effect=AssertionError("cache must not require reenumeration")):
            second = self.scan(cache=first["cache"])

        self.assertEqual([game["path"] for game in second["candidates"]], ["Brand/Rewrite"])
        self.assertEqual(second["stats"]["directories_read"], 0)
        self.assertGreater(second["stats"]["cache_hits"], 0)

    def test_new_directory_filters_apply_to_unchanged_cached_inventory(self):
        excluded = ("游戏汉化补丁", "作品表情包", "人物技能表", "Title Crack", "Title_Patch", "Title Patch")
        for directory in excluded:
            self.file("Brand/" + directory + "/Game.exe")
        self.file("Brand/Rewrite/Rewrite.exe")
        with patch.object(discovery, "_skip_directory", return_value=False):
            first = self.scan()
        self.assertEqual(len(first["candidates"]), len(excluded) + 1)

        with patch.object(discovery.os, "scandir", side_effect=AssertionError("cache must not require reenumeration")):
            second = self.scan(cache=first["cache"])

        self.assertEqual([game["path"] for game in second["candidates"]], ["Brand/Rewrite"])
        self.assertEqual(second["stats"]["directories_read"], 0)
        for directory in excluded:
            self.assertNotIn("Brand/" + directory, second["cache"]["directories"])

    def wrapper(self):
        self.file("Key/VisualArts/サヤガタリ 体験版/Start.exe")
        self.file("Key/VisualArts/サヤガタリ 体験版/StartData/StartMenu.exe")
        game = "Key/VisualArts/サヤガタリ 体験版/StartData/GameData/"
        for name in ("SiglusEngine.exe", "Gameexe.dat", "Scene.pck", "savedata/config.sav"):
            self.file(game + name)
        return "Key/VisualArts/サヤガタリ 体験版", game

    def test_siglus_wrapper_is_one_title_and_launches_actual_engine(self):
        title, inner = self.wrapper()
        result = self.scan()
        self.assertEqual(len(result["candidates"]), 1)
        game = result["candidates"][0]
        self.assertEqual(game["path"], title)
        self.assertEqual(game["title"], "サヤガタリ 体験版")
        self.assertEqual(game["engine"], "SiglusEngine")
        self.assertEqual(game["launch_exe"], inner + "SiglusEngine.exe")
        self.assertEqual(game["exe_paths"], [title + "/Start.exe", inner + "SiglusEngine.exe"])
        with patch.object(discovery.os, "scandir", side_effect=AssertionError("unexpected scan")):
            second = self.scan(cache=result["cache"])
        self.assertEqual(second["candidates"], result["candidates"])

    def test_registered_inner_wrapper_does_not_add_an_outer_duplicate(self):
        _, inner = self.wrapper()
        result = self.scan(existing=[self.root / inner])
        self.assertEqual(result["candidates"], [])
        self.assertNotIn(inner.rstrip("/"), result["cache"]["directories"])

    def test_multiple_playable_executables_require_selection(self):
        self.file("Title/Original.exe")
        self.file("Title/Chinese.exe")
        result = self.scan()
        self.assertEqual(len(result["candidates"][0]["exe_paths"]), 2)
        self.assertEqual(result["candidates"][0]["launch_exe"], "")

    def test_deleted_executable_is_not_returned_even_with_preserved_directory_mtime(self):
        exe = self.file("Title/Game.exe")
        first = self.scan()
        info = exe.parent.stat()
        exe.unlink()
        os.utime(exe.parent, ns=(info.st_atime_ns, info.st_mtime_ns))
        second = self.scan(cache=first["cache"])
        self.assertEqual(second["candidates"], [])
        self.assertEqual(second["cache"]["directories"]["Title"]["exes"], [])

    def test_deleted_directory_is_pruned_from_cache(self):
        exe = self.file("Gone/Game.exe")
        first = self.scan()
        exe.unlink()
        exe.parent.rmdir()
        self.changed(".")
        second = self.scan(cache=first["cache"])
        self.assertEqual(second["candidates"], [])
        self.assertNotIn("Gone", second["cache"]["directories"])

    def test_broken_wrapper_never_returns_a_stale_engine(self):
        _, inner = self.wrapper()
        first = self.scan()
        exe = self.root / inner / "SiglusEngine.exe"
        info = exe.parent.stat()
        exe.unlink()
        os.utime(exe.parent, ns=(info.st_atime_ns, info.st_mtime_ns))
        second = self.scan(cache=first["cache"])
        self.assertEqual(second["candidates"], [])
        self.assertTrue(second["warnings"])

    def test_cache_from_another_root_or_version_is_discarded(self):
        self.file("First/First.exe")
        first = self.scan()
        other = self.root.parent / "other"
        (other / "Second").mkdir(parents=True)
        (other / "Second/Second.exe").write_bytes(b"synthetic")
        result = discovery.discover_games(other, [], first["cache"])
        self.assertEqual([game["path"] for game in result["candidates"]], ["Second"])
        self.assertEqual(result["stats"]["cache_hits"], 0)
        first["cache"]["version"] = -1
        result = self.scan(cache=first["cache"])
        self.assertEqual(result["stats"]["cache_hits"], 0)

    def test_inaccessible_directory_is_warned_and_not_cached_as_empty(self):
        self.file("Locked/Game.exe")
        real_scandir = discovery.os.scandir

        def fake_scandir(path):
            if Path(path).name == "Locked":
                raise PermissionError("synthetic access denial")
            return real_scandir(path)

        with patch.object(discovery.os, "scandir", fake_scandir):
            first = self.scan()
        self.assertEqual(first["candidates"], [])
        self.assertTrue(first["warnings"])
        self.assertNotIn("Locked", first["cache"]["directories"])
        second = self.scan(cache=first["cache"])
        self.assertEqual(second["candidates"][0]["path"], "Locked")

    def test_symlink_to_game_is_not_followed(self):
        outside = self.root.parent / "outside"
        outside.mkdir()
        (outside / "Game.exe").write_bytes(b"synthetic")
        try:
            (self.root / "Linked").symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks require extra rights on this host")
        self.assertEqual(self.scan()["candidates"], [])

    def test_windows_reparse_directory_is_not_followed_without_link_privileges(self):
        linked = self.file("Junction/Game.exe").parent
        original_lstat = Path.lstat

        def fake_lstat(path, *args, **kwargs):
            info = original_lstat(path, *args, **kwargs)
            if path == linked:
                return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=discovery.REPARSE_POINT)
            return info

        with patch.object(Path, "lstat", fake_lstat):
            result = self.scan()
        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["stats"]["links_skipped"], 1)
        self.assertNotIn("Junction", result["cache"]["directories"])

    def test_cached_record_cannot_traverse_outside_library(self):
        first = self.scan()
        first["cache"]["directories"]["."]["children"] = ["../outside"]
        result = self.scan(cache=first["cache"])
        self.assertEqual(result["stats"]["cache_hits"], 0)
        self.assertEqual(result["candidates"], [])

    def test_directory_budget_is_bounded_and_progress_finishes(self):
        self.file("One/Two/Three/Game.exe")
        updates = []
        with patch.object(discovery, "MAX_DIRECTORIES", 2):
            result = discovery.discover_games(self.root, [], progress=updates.append)
        self.assertTrue(result["stats"]["limit_reached"])
        self.assertLessEqual(result["stats"]["directories_checked"], 2)
        self.assertTrue(updates[-1]["finished"])


if __name__ == "__main__":
    unittest.main()
