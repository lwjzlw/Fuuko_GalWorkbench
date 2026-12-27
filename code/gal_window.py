"""Client pixels for a window owned by the exact game that the timer adopted.

No desktop pixels, clipboard, keyboard, hooks, files or process-memory reads. Capture
is discarded if the game exits or the window changes owners during rendering.
"""
from __future__ import annotations

import ctypes as c
from ctypes import wintypes as w
from contextlib import contextmanager
import struct

import gal_timing


def _api():
    u = c.WinDLL("user32", use_last_error=True)
    g = c.WinDLL("gdi32", use_last_error=True)
    ptr = c.c_void_p
    u.GetWindowThreadProcessId.argtypes = (w.HWND, c.POINTER(w.DWORD))
    u.GetClassNameW.argtypes = w.HWND, w.LPWSTR, c.c_int
    u.GetClientRect.argtypes = (w.HWND, c.POINTER(w.RECT))
    u.IsWindowVisible.argtypes = u.IsIconic.argtypes = (w.HWND,)
    u.GetWindow.argtypes, u.GetWindow.restype = (w.HWND, w.UINT), w.HWND
    u.PrintWindow.argtypes = (w.HWND, w.HDC, w.UINT)
    u.SetThreadDpiAwarenessContext.argtypes, u.SetThreadDpiAwarenessContext.restype = (ptr,), ptr
    u.GetWindowDpiAwarenessContext.argtypes, u.GetWindowDpiAwarenessContext.restype = (w.HWND,), ptr
    u.GetForegroundWindow.restype = w.HWND
    u.GetAncestor.argtypes,u.GetAncestor.restype=(w.HWND,w.UINT),w.HWND
    u.WindowFromPoint.argtypes,u.WindowFromPoint.restype=(w.POINT,),w.HWND
    u.ScreenToClient.argtypes=(w.HWND,c.POINTER(w.POINT))
    u.GetAsyncKeyState.argtypes,u.GetAsyncKeyState.restype=(c.c_int,),c.c_short
    g.CreateCompatibleDC.argtypes, g.CreateCompatibleDC.restype = (w.HDC,), w.HDC
    g.CreateDIBSection.argtypes, g.CreateDIBSection.restype = (w.HDC,ptr,w.UINT,c.POINTER(ptr),w.HANDLE,w.DWORD), ptr
    g.SelectObject.argtypes, g.SelectObject.restype = (w.HDC, ptr), ptr
    g.DeleteObject.argtypes = (ptr,)
    g.DeleteDC.argtypes = (w.HDC,)
    return u, g


def _owner(u, hwnd):
    pid = w.DWORD()
    u.GetWindowThreadProcessId(hwnd, c.byref(pid))
    return int(pid.value)


def _game_client(u, hwnd, pid):
    owner = u.GetWindow(hwnd, 4)  # GW_OWNER
    if not owner:
        return True
    # KiriKiri's VCL shell owns the actual render window. Restrict the
    # exception to this same-process pair, never to arbitrary pop-ups.
    if _owner(u, owner) != pid:
        return False
    rect = w.RECT()
    if not u.GetClientRect(owner, c.byref(rect)) or rect.right or rect.bottom:
        return False
    buf = c.create_unicode_buffer(128)
    return bool(u.GetClassNameW(owner, buf, len(buf)) and buf.value == 'TApplication'
                and u.GetClassNameW(hwnd, buf, len(buf)) and buf.value == 'TTVPWindowForm')


def _window(u, pid):
    candidates = []
    @c.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    def visit(hwnd, _):
        if not u.IsWindowVisible(hwnd) or u.IsIconic(hwnd) or _owner(u, hwnd) != pid:
            return True
        rect = w.RECT()
        if not u.GetClientRect(hwnd, c.byref(rect)) or not _game_client(u, hwnd, pid):
            return True
        width, height = rect.right, rect.bottom
        if width >= 360 and height >= 200 and width*height <= 16_777_216:
            candidates.append((width*height, hwnd, width, height))
        return True
    u.EnumWindows(visit, 0)
    return max(candidates, default=None)


def _render(u, g, hwnd, width, height, pid):
    from PIL import Image
    dc = g.CreateCompatibleDC(None)
    if not dc:
        return
    bitmap = old = None
    data = c.c_void_p()
    try:
        hdr = struct.pack('<IiiHHIIiiII',40,width,-height,1,32,0,0,0,0,0,0)
        bitmap = g.CreateDIBSection(dc, hdr, 0, c.byref(data), None, 0)
        if not bitmap or not data.value:
            return
        old = g.SelectObject(dc,bitmap)
        if not old or _owner(u, hwnd) != pid:
            return
        if not u.PrintWindow(hwnd, dc, 3):  # CLIENTONLY | RENDERFULLCONTENT
            return
        g.GdiFlush()
        if _owner(u,hwnd) != pid or u.IsIconic(hwnd):
            return
        return Image.frombytes('RGB',(width,height),c.string_at(data,width*height*4),'raw','BGRX')
    finally:
        if old:
            g.SelectObject(dc,old)
        if bitmap:
            g.DeleteObject(bitmap)
        g.DeleteDC(dc)


class GameWindow:
    def __init__(self, pid, creation, path):
        self.identity = gal_timing.ProcessIdentity(int(pid), 0, int(creation), str(path))
        self.probe = gal_timing.WindowsProbe()
        self.u, self.g = _api()
        self.bound = None

    def pointer(self, bound):
        """Only the foreground game's client, only while a menu is armed.
        None means lost focus or an obscured/resized game. No global listeners.
        """
        if not bound or bound != self.bound:
            return None
        h, width, height, context = bound
        u = self.u
        if u.GetForegroundWindow() != h or _owner(u,h) != self.identity.pid:
            return None
        prev = u.SetThreadDpiAwarenessContext(context)
        try:
            pos, rect = w.POINT(), w.RECT()
            if (not u.GetClientRect(h,c.byref(rect)) or (rect.right,rect.bottom)!=(width,height)
                    or not u.GetCursorPos(c.byref(pos)) or u.GetAncestor(u.WindowFromPoint(pos),2)!=h
                    or not u.ScreenToClient(h,c.byref(pos))
                    or not (0<=pos.x<width and 0<=pos.y<height)):
                return None
            down = bool(u.GetAsyncKeyState(1) & 0x8000)
            if u.GetForegroundWindow()==h and _owner(u,h)==self.identity.pid and bound==self.bound:
                return down,pos.x,pos.y
        finally:
            if prev:
                u.SetThreadDpiAwarenessContext(prev)

    def frame(self):
        proc = self.probe.open(self.identity)
        if proc is None:
            return None
        prev = self.u.SetThreadDpiAwarenessContext(-4)
        try:
            window = _window(self.u, self.identity.pid)
            if not window or not proc.state()['running']:
                return None
            _, hwnd, width, height = window
            # An older DPI-unaware GDI app prints a logical bitmap even when
            # the caller normally uses physical coordinates. Match its context.
            context = self.u.GetWindowDpiAwarenessContext(hwnd) or -4
            self.u.SetThreadDpiAwarenessContext(context)
            rect=w.RECT()
            if not self.u.GetClientRect(hwnd,c.byref(rect)):
                return None
            width,height=rect.right,rect.bottom
            if width<300 or height<180 or width*height>16_777_216:
                return None
            self.bound=(hwnd,width,height,context)
            image = _render(self.u, self.g, hwnd, width, height, self.identity.pid)
            return image if proc.state()['running'] else None
        finally:
            if prev:
                self.u.SetThreadDpiAwarenessContext(prev)
            proc.close()
