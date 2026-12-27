"""Launch one executable through UAC while retaining a waitable process handle."""
from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import subprocess


SEE_MASK_NOCLOSEPROCESS = 0x00000040
SEE_MASK_NOASYNC = 0x00000100
SEE_MASK_FLAG_NO_UI = 0x00000400
WAIT_OBJECT_0 = 0
WAIT_TIMEOUT = 258
WAIT_FAILED = 0xFFFFFFFF
RPC_E_CHANGED_MODE = -2147417850


class SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", wintypes.ULONG),
        ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", ctypes.c_void_p),
        ("lpClass", wintypes.LPCWSTR),
        ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD),
        ("hMonitor", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
    ]


def _windows_api():
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(SHELLEXECUTEINFOW)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetExitCodeProcess.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, wintypes.DWORD]
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    return shell32, kernel32, ole32


class ElevatedProcess:
    """Own the shell's process handle; closing it never stops the process."""

    def __init__(self, handle: int, kernel32):
        self._handle = handle
        self._kernel32 = kernel32
        self.returncode: int | None = None

    def wait(self) -> int:
        if self.returncode is not None:
            return self.returncode
        if not self._handle:
            raise OSError("管理员进程句柄已关闭，无法继续等待。")
        while True:
            # Short waits keep Ctrl+C responsive without polling all system processes.
            result = self._kernel32.WaitForSingleObject(self._handle, 250)
            if result == WAIT_TIMEOUT:
                continue
            if result == WAIT_FAILED:
                raise ctypes.WinError(ctypes.get_last_error())
            if result != WAIT_OBJECT_0:
                raise OSError(f"等待管理员进程返回了未知状态：{result}")
            exit_code = wintypes.DWORD()
            if not self._kernel32.GetExitCodeProcess(self._handle, ctypes.byref(exit_code)):
                raise ctypes.WinError(ctypes.get_last_error())
            self.returncode = int(exit_code.value)
            return self.returncode

    def close(self) -> None:
        if self._handle:
            self._kernel32.CloseHandle(self._handle)
            self._handle = None


def run_elevated(command: list[str], cwd: str) -> ElevatedProcess:
    """Ask Windows to elevate only command[0], preserving its arguments and cwd."""
    if os.name != "nt":
        raise OSError("管理员启动只支持 Windows。")
    if not command:
        raise ValueError("启动命令不能为空。")
    shell32, kernel32, ole32 = _windows_api()
    initialized = ole32.CoInitializeEx(None, 2)  # COINIT_APARTMENTTHREADED
    if initialized < 0 and initialized != RPC_E_CHANGED_MODE:
        raise OSError(f"Windows Shell 初始化失败：HRESULT 0x{initialized & 0xFFFFFFFF:08X}")
    info = SHELLEXECUTEINFOW()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC | SEE_MASK_FLAG_NO_UI
    info.lpVerb = "runas"
    info.lpFile = command[0]
    info.lpParameters = subprocess.list2cmdline(command[1:]) or None
    info.lpDirectory = cwd
    info.nShow = 1  # SW_SHOWNORMAL: the game should be visible to its user.
    try:
        if not shell32.ShellExecuteExW(ctypes.byref(info)):
            error = ctypes.WinError(ctypes.get_last_error())
            if info.hProcess:
                kernel32.CloseHandle(info.hProcess)
            raise error
        if not info.hProcess:
            raise OSError("Windows 已接受启动，但没有返回进程句柄，无法确认退出或累计时间。")
        return ElevatedProcess(info.hProcess, kernel32)
    finally:
        if initialized >= 0:
            ole32.CoUninitialize()
