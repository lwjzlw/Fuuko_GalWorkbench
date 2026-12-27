"""Isolated launch regression tests: never launch a game or show a UAC prompt."""
from __future__ import annotations

from contextlib import ExitStack, redirect_stdout
import ctypes
import io
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import rating_tool
import windows_launch


def windows_error(code: int) -> OSError:
    error = OSError(f"test Windows error {code}")
    error.winerror = code
    return error


@unittest.skipUnless(sys.platform == "win32", "Windows ctypes ABI tests")
class ElevatedProcessTests(unittest.TestCase):
    def setUp(self):
        self.kernel = SimpleNamespace(
            WaitForSingleObject=Mock(return_value=windows_launch.WAIT_OBJECT_0),
            GetExitCodeProcess=Mock(return_value=True),
            CloseHandle=Mock(return_value=True),
        )
        self.shell = SimpleNamespace(ShellExecuteExW=Mock())
        self.ole = SimpleNamespace(CoInitializeEx=Mock(return_value=0), CoUninitialize=Mock())
        self.api = patch.object(windows_launch, "_windows_api", return_value=(self.shell, self.kernel, self.ole))
        self.api.start()
        self.addCleanup(self.api.stop)

    def launch(self, command=None):
        return windows_launch.run_elevated(command or [r"E:\Gal\game.exe"], r"E:\Gal")

    def test_runas_preserves_unicode_arguments_directory_and_pointer_handle(self):
        command = [r"E:\日本語 game\game.exe", "-runas", 'a "quoted" argument', "最後\\"]
        handle = 0x123456789 if ctypes.sizeof(ctypes.c_void_p) == 8 else 0x12345678

        def shell_execute(pointer):
            info = pointer._obj
            self.assertEqual(info.cbSize, ctypes.sizeof(windows_launch.SHELLEXECUTEINFOW))
            self.assertEqual(info.lpVerb, "runas")
            self.assertEqual(info.lpFile, command[0])
            self.assertEqual(info.lpParameters, subprocess.list2cmdline(command[1:]))
            self.assertEqual(info.lpDirectory, r"E:\Gal")
            self.assertTrue(info.fMask & windows_launch.SEE_MASK_NOCLOSEPROCESS)
            self.assertTrue(info.fMask & windows_launch.SEE_MASK_NOASYNC)
            info.hProcess = handle
            return True

        def exit_code(_handle, pointer):
            pointer._obj.value = 0xC0000005
            return True

        self.shell.ShellExecuteExW.side_effect = shell_execute
        self.kernel.GetExitCodeProcess.side_effect = exit_code
        self.kernel.WaitForSingleObject.side_effect = [windows_launch.WAIT_TIMEOUT, windows_launch.WAIT_OBJECT_0]
        process = self.launch(command)
        self.assertEqual(process.wait(), 0xC0000005)
        self.assertEqual(process.wait(), 0xC0000005)
        self.kernel.WaitForSingleObject.assert_called_with(handle, 250)
        self.ole.CoUninitialize.assert_called_once_with()
        process.close()
        process.close()
        self.kernel.CloseHandle.assert_called_once_with(handle)

    def test_uac_cancel_preserves_windows_error_and_com_cleanup(self):
        self.shell.ShellExecuteExW.return_value = False
        with patch.object(ctypes, "get_last_error", return_value=1223):
            with self.assertRaises(OSError) as raised:
                self.launch()
        self.assertEqual(raised.exception.winerror, 1223)
        self.ole.CoUninitialize.assert_called_once_with()
        self.kernel.CloseHandle.assert_not_called()

    def test_missing_process_handle_is_not_reported_as_waitable_launch(self):
        self.shell.ShellExecuteExW.return_value = True
        with self.assertRaisesRegex(OSError, "没有返回进程句柄"):
            self.launch()
        self.ole.CoUninitialize.assert_called_once_with()

    def test_existing_com_apartment_is_not_uninitialized(self):
        self.ole.CoInitializeEx.return_value = windows_launch.RPC_E_CHANGED_MODE
        self.shell.ShellExecuteExW.side_effect = lambda ptr: (setattr(ptr._obj, "hProcess", 123) or True)
        process = self.launch()
        process.close()
        self.ole.CoUninitialize.assert_not_called()

    def test_wait_failure_keeps_system_error(self):
        process = windows_launch.ElevatedProcess(123, self.kernel)
        self.kernel.WaitForSingleObject.return_value = windows_launch.WAIT_FAILED
        with patch.object(ctypes, "get_last_error", return_value=6):
            with self.assertRaises(OSError) as raised:
                process.wait()
        self.assertEqual(raised.exception.winerror, 6)
        process.close()
        self.kernel.CloseHandle.assert_called_once_with(123)

    def test_close_without_wait_releases_handle_only(self):
        process = windows_launch.ElevatedProcess(123, self.kernel)
        process.close()
        self.kernel.CloseHandle.assert_called_once_with(123)
        self.kernel.WaitForSingleObject.assert_not_called()


class LaunchRowTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.row = rating_tool.GameRow(
            game_id="test", root="E:/Gal", path="test", title="test", company="test",
            display_name="test", aliases=[], exe_paths=[], launch_exe="test/game.exe",
        )
        self.output = io.StringIO()
        self.stack.enter_context(redirect_stdout(self.output))
        self.stack.enter_context(patch.object(Path, "exists", return_value=True))
        self.stack.enter_context(patch.object(rating_tool.tool_paths, "load_config", return_value={}))
        self.stack.enter_context(patch.object(rating_tool, "confirm_launch_path", return_value=True))
        self.stack.enter_context(patch.object(rating_tool, "open_guide_note"))
        self.stack.enter_context(patch.object(rating_tool, "open_translator"))
        self.clock = self.stack.enter_context(patch.object(rating_tool.time, "monotonic", side_effect=[100.0, 160.0]))
        self.popen = self.stack.enter_context(patch.object(rating_tool.subprocess, "Popen"))
        self.popen.return_value.wait.return_value = 0
        self.elevate = self.stack.enter_context(patch.object(windows_launch, "run_elevated"))
        self.wait_name = self.stack.enter_context(patch.object(rating_tool, "wait_for_process_name"))

    def elevated_process(self, exit_code=0):
        process = windows_launch.ElevatedProcess(123, Mock())
        process.wait = Mock(return_value=exit_code)
        process.close = Mock()
        self.popen.side_effect = windows_error(740)
        self.elevate.return_value = process
        return process

    def test_direct_launch_records_time_without_elevation(self):
        code, seconds, session = rating_tool.launch_row(self.row)
        self.assertEqual((code, seconds), (0, 60))
        self.assertEqual(session["seconds"], 60)
        self.elevate.assert_not_called()
        self.wait_name.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "Windows elevation fallback")
    def test_740_waits_for_elevated_process_and_closes_handle(self):
        process = self.elevated_process()
        code, seconds, session = rating_tool.launch_row(self.row)
        self.assertEqual((code, seconds), (0, 60))
        self.assertIsNotNone(session)
        command = rating_tool.resolve_launch_path(self.row)
        self.elevate.assert_called_once_with([str(command)], cwd=str(command.parent))
        process.wait.assert_called_once_with()
        process.close.assert_called_once_with()

    @unittest.skipUnless(sys.platform == "win32", "Windows elevation fallback")
    def test_uac_cancel_does_not_start_clock_or_record_session(self):
        self.popen.side_effect = windows_error(740)
        self.elevate.side_effect = windows_error(1223)
        self.assertEqual(rating_tool.launch_row(self.row), (1, 0, None))
        self.clock.assert_not_called()
        self.assertIn("已取消管理员启动", self.output.getvalue())

    def test_other_launch_error_does_not_request_elevation(self):
        self.popen.side_effect = windows_error(5)
        self.assertEqual(rating_tool.launch_row(self.row), (1, 0, None))
        self.elevate.assert_not_called()
        self.clock.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "Windows elevation fallback")
    def test_no_wait_closes_elevated_handle_without_record(self):
        process = self.elevated_process()
        self.assertEqual(rating_tool.launch_row(self.row, no_wait=True), (0, 0, None))
        process.wait.assert_not_called()
        process.close.assert_called_once_with()

    def test_immediate_abnormal_exit_is_not_recorded(self):
        self.popen.return_value.wait.return_value = 0xC0000005
        self.clock.side_effect = [100.0, 103.0]
        self.assertEqual(rating_tool.launch_row(self.row), (1, 0, None))
        self.assertIn("0xC0000005", self.output.getvalue())

    def test_longer_play_before_crash_keeps_time(self):
        self.popen.return_value.wait.return_value = 1
        code, seconds, session = rating_tool.launch_row(self.row)
        self.assertEqual((code, seconds), (0, 60))
        self.assertEqual(session["seconds"], 60)
        self.assertIn("已保留退出前的游玩时间", self.output.getvalue())

    @unittest.skipUnless(sys.platform == "win32", "Windows elevation fallback")
    def test_wait_error_closes_handle_and_does_not_record(self):
        process = self.elevated_process()
        process.wait.side_effect = windows_error(6)
        self.assertEqual(rating_tool.launch_row(self.row), (1, 0, None))
        process.close.assert_called_once_with()

    @unittest.skipUnless(sys.platform == "win32", "Windows elevation fallback")
    def test_interrupted_wait_closes_handle_without_session(self):
        process = self.elevated_process()
        process.wait.side_effect = KeyboardInterrupt
        self.assertEqual(rating_tool.launch_row(self.row), (0, 0, None))
        process.close.assert_called_once_with()

    def test_locale_emulator_waits_for_game_after_success(self):
        self.row.launch_method = "locale_emulator"
        with patch.object(rating_tool, "launch_command", return_value=["LEProc.exe", "game.exe"]):
            code, seconds, _ = rating_tool.launch_row(self.row)
        self.assertEqual((code, seconds), (0, 60))
        self.wait_name.assert_called_once_with("game.exe")

    def test_locale_emulator_launch_failure_does_not_add_polling_time(self):
        self.row.launch_method = "locale_emulator"
        self.popen.return_value.wait.return_value = 1
        self.clock.side_effect = [100.0, 101.0]
        with patch.object(rating_tool, "launch_command", return_value=["LEProc.exe", "game.exe"]):
            self.assertEqual(rating_tool.launch_row(self.row), (1, 0, None))
        self.wait_name.assert_not_called()

    def test_failed_launch_never_saves_library(self):
        self.popen.side_effect = windows_error(5)
        args = SimpleNamespace(library=Path("unused.json"), query="test", company="", launchable_only=False,
                               limit=10, dry_run=False, no_wait=False)
        with patch.object(rating_tool, "load_library", return_value={"games": {}}), \
             patch.object(rating_tool, "build_catalog", return_value={"test": self.row}), \
             patch.object(rating_tool, "choose_game_for_edit", return_value=self.row), \
             patch.object(rating_tool, "save_library") as save:
            self.assertEqual(rating_tool.command_launch(args), 1)
        save.assert_not_called()


if __name__ == "__main__":
    unittest.main()
