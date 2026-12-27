"""Observe an exact Windows game process and its same-image handoffs.

Only PROCESS_QUERY_LIMITED_INFORMATION is requested. No process is terminated,
suspended, injected into, or written to. The caller owns the launch handle.
"""
from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime, timezone
import os
from pathlib import Path
import secrets
import time

FILETIME_UNIX = 116444736000000000
QUERY_LIMITED = 0x1000
SNAP_PROCESS = 2
INVALID_HANDLE = ctypes.c_void_p(-1).value


class TargetNotObserved(ValueError):
    """The launcher returned, but no attributable exact-path game was seen."""


@dataclass(frozen=True)
class ProcessIdentity:
    pid: int
    parent_pid: int
    creation: int
    path: str

    @property
    def key(self):
        return self.pid, self.creation

    @property
    def created(self):
        return (self.creation - FILETIME_UNIX) / 10_000_000


def path_key(value):
    # No filesystem resolution/stat while polling; the registered target is
    # resolved once before launching, QueryFullProcessImageName supplies a path.
    return os.path.normcase(os.path.abspath(str(value))).removeprefix('\\\\?\\')


def _iso(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).astimezone().isoformat(timespec='milliseconds')


class _Entry(ctypes.Structure):
    _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD),
                ('pid', wintypes.DWORD), ('heap', ctypes.c_size_t),
                ('module', wintypes.DWORD), ('threads', wintypes.DWORD),
                ('parent_pid', wintypes.DWORD), ('priority', wintypes.LONG),
                ('flags', wintypes.DWORD), ('name', wintypes.WCHAR * 260)]


def _ticks(value):
    return (int(value.dwHighDateTime) << 32) | int(value.dwLowDateTime)


class _Handle:
    def __init__(self, api, value, identity, owned):
        self.api, self.value, self.identity, self.owned = api, value, identity, owned

    def state(self):
        created, ended, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not self.api.GetProcessTimes(self.value, ctypes.byref(created), ctypes.byref(ended),
                                       ctypes.byref(kernel), ctypes.byref(user)):
            raise ctypes.WinError(ctypes.get_last_error())
        end = _ticks(ended)
        code = None
        if end:
            result = wintypes.DWORD()
            if not self.api.GetExitCodeProcess(self.value, ctypes.byref(result)):
                raise ctypes.WinError(ctypes.get_last_error())
            code = int(result.value)
        return {'running': not bool(end), 'exit_code': code,
                'ended': (end - FILETIME_UNIX) / 10_000_000 if end else None}

    def close(self):
        if self.owned and self.value:
            self.api.CloseHandle(self.value)
            self.value = None


class WindowsProbe:
    """Toolhelp metadata plus exact image path and process creation time."""
    def __init__(self):
        if os.name != 'nt':
            raise OSError('游戏进程计时只支持 Windows。')
        self.api = ctypes.WinDLL('kernel32', use_last_error=True)
        definitions = {
            'CreateToolhelp32Snapshot': ([wintypes.DWORD, wintypes.DWORD], wintypes.HANDLE),
            'Process32FirstW': ([wintypes.HANDLE, ctypes.POINTER(_Entry)], wintypes.BOOL),
            'Process32NextW': ([wintypes.HANDLE, ctypes.POINTER(_Entry)], wintypes.BOOL),
            'OpenProcess': ([wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
            'QueryFullProcessImageNameW': ([wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)], wintypes.BOOL),
            'GetProcessId': ([wintypes.HANDLE], wintypes.DWORD),
            'GetProcessTimes': ([wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4, wintypes.BOOL),
            'GetExitCodeProcess': ([wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)], wintypes.BOOL),
            'CloseHandle': ([wintypes.HANDLE], wintypes.BOOL),
        }
        for name, (args, result) in definitions.items():
            fn = getattr(self.api, name)
            fn.argtypes, fn.restype = args, result

    def _describe(self, handle, parent_pid=0):
        path = ctypes.create_unicode_buffer(32768)
        length = wintypes.DWORD(len(path))
        if not self.api.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(length)):
            raise ctypes.WinError(ctypes.get_last_error())
        created, ended, kernel, user = (wintypes.FILETIME() for _ in range(4))
        if not self.api.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(ended), ctypes.byref(kernel), ctypes.byref(user)):
            raise ctypes.WinError(ctypes.get_last_error())
        pid = int(self.api.GetProcessId(handle))
        if not pid:
            raise ctypes.WinError(ctypes.get_last_error())
        return ProcessIdentity(pid, parent_pid, _ticks(created), path.value)

    def snapshot(self, target):
        handle = self.api.CreateToolhelp32Snapshot(SNAP_PROCESS, 0)
        if handle in (None, 0, INVALID_HANDLE):
            raise ctypes.WinError(ctypes.get_last_error())
        result = []
        try:
            entry = _Entry()
            entry.dwSize = ctypes.sizeof(entry)
            present = self.api.Process32FirstW(handle, ctypes.byref(entry))
            while present:
                if entry.name.casefold() == Path(target).name.casefold():
                    process = self.api.OpenProcess(QUERY_LIMITED, False, entry.pid)
                    if process:
                        try:
                            identity = self._describe(process, int(entry.parent_pid))
                            if path_key(identity.path) == path_key(target):
                                result.append(identity)
                        except OSError:
                            # A disappearing / inaccessible candidate is never
                            # adopted based solely on its executable basename.
                            pass
                        finally:
                            self.api.CloseHandle(process)
                present = self.api.Process32NextW(handle, ctypes.byref(entry))
            error = ctypes.get_last_error()
            if error not in (0, 18):
                raise ctypes.WinError(error)
        finally:
            self.api.CloseHandle(handle)
        return result

    def open(self, identity):
        handle = self.api.OpenProcess(QUERY_LIMITED, False, identity.pid)
        if not handle:
            return None
        try:
            current = self._describe(handle, identity.parent_pid)
            if current.key != identity.key or path_key(current.path) != path_key(identity.path):
                self.api.CloseHandle(handle)
                return None
            return _Handle(self.api, handle, current, True)
        except OSError:
            self.api.CloseHandle(handle)
            return None

    def launched(self, process):
        # Both subprocess.Popen and windows_launch.ElevatedProcess retain a
        # Windows handle, even if their short-lived bootstrap has already exited.
        handle = getattr(process, '_handle', None)
        if handle is None:
            return None
        try:
            return _Handle(self.api, int(handle), self._describe(int(handle)), False)
        except OSError:
            return None


def _union_seconds(intervals):
    end, total = None, 0.0
    for left, right in sorted(intervals):
        if right <= left:
            continue
        start = left if end is None else max(left, end)
        total += max(0, right - start)
        end = right if end is None else max(end, right)
    return total


def monitor(command, exe_path, launch_callback, on_checkpoint, *, session_id=None,
            checkpoint_interval=5.0, poll_interval=.25, startup_timeout=15.0,
            handoff_grace=1.0, _probe=None, _clock=None):
    """Launch once, then count observed exact-path lifetimes, excluding UAC.

    launch_callback() returns Popen / ElevatedProcess; the caller retains its
    ownership. on_checkpoint(dict) must durably store the absolute accumulated
    `seconds` under `session_id` (never blindly add each checkpoint). A restart
    can settle that last checkpoint once without estimating offline time.

    Checkpoints: session_id, start, last_seen, seconds, pid, creation (string),
    processes, target_observed, final. The final result additionally has end and
    exit_code. An unobserved target raises TargetNotObserved and emits no record.
    Test injection is limited to _probe and _clock; production uses Windows APIs.
    """
    if not command:
        raise ValueError('启动命令不能为空。')
    if not 0 < poll_interval <= checkpoint_interval or startup_timeout <= 0 or handoff_grace < 0:
        raise ValueError('进程计时采样参数无效。')
    target = str(Path(exe_path).resolve())
    probe, clock = _probe or WindowsProbe(), _clock or time
    before = {identity.key for identity in probe.snapshot(target)}
    requested_wall = clock.time()
    process = launch_callback()
    launch_mono, launch_wall = clock.monotonic(), clock.time()
    session_id = session_id or secrets.token_hex(16)
    launched = probe.launched(process)
    launcher_pid = launched.identity.pid if launched else getattr(process, 'pid', None)
    tracked, timeline, states = {}, {}, {}
    confirmed = None
    last_checkpoint = None
    vacant_since = None
    latest_wall = None
    latest_mono = None

    def adopt(handle, mono, wall):
        identity = handle.identity
        tracked[identity.key] = handle
        left = max(launch_mono, mono - max(0.0, wall - identity.created))
        timeline[identity.key] = [left, None]

    if (launched and path_key(launched.identity.path) == path_key(target)
            and launched.identity.key not in before):
        adopt(launched, launch_mono, launch_wall)

    def checkpoint(final=False):
        first = min(timeline, key=lambda key: timeline[key][0])
        recent = max(timeline, key=lambda key: timeline[key][0])
        elapsed = _union_seconds([(left, right if right is not None else latest_mono)
                                  for left, right in timeline.values()])
        return dict(session_id=session_id, start=_iso(launch_wall + timeline[first][0] - launch_mono),
                    last_seen=_iso(latest_wall), seconds=max(0, int(elapsed)),
                    pid=recent[0], creation=str(recent[1]), target_observed=True, final=final,
                    processes=[dict(pid=key[0], creation=str(key[1])) for key in timeline])

    try:
        while True:
            mono, wall = clock.monotonic(), clock.time()
            candidates = [item for item in probe.snapshot(target)
                          if item.key not in before and item.key not in tracked
                          and path_key(item.path) == path_key(target)
                          and item.created >= requested_wall - .001]
            # Descendant links are retained after a parent exits. A unique new
            # exact-path process can also be started via an elevation broker;
            # that fallback is only allowed before any target was observed.
            parents = {handle.identity.pid: handle for handle in tracked.values()}
            if launcher_pid:
                parents.setdefault(launcher_pid, launched)
            def is_descendant(item):
                parent = parents.get(item.parent_pid)
                if parent is None or item.creation < parent.identity.creation:
                    return False
                state = parent.state()
                # Parent PID alone is not identity: a later process may reuse
                # it after the observed parent died. A real child was created
                # during that exact parent's lifetime.
                return state['running'] or item.created <= state['ended'] + .001
            while candidates:
                related = [item for item in candidates if is_descendant(item)]
                if not related and not tracked and len(candidates) == 1:
                    related = candidates[:]
                if not related:
                    break
                for identity in related:
                    candidates.remove(identity)
                    handle = probe.open(identity)
                    if handle is not None:
                        adopt(handle, mono, wall)
                        parents[identity.pid] = handle

            active = []
            for key, handle in tracked.items():
                if timeline[key][1] is not None:
                    continue
                state = handle.state()
                states[key] = state
                if state['running']:
                    active.append(key)
                else:
                    # End at the actual exit, never include the successor grace
                    # period or an unsuccessful launcher's startup timeout.
                    ended = state.get('ended')
                    right = mono - max(0, wall - ended) if ended is not None else mono
                    timeline[key][1] = max(timeline[key][0], right)

            if tracked:
                if confirmed is None:
                    confirmed = mono
                observed_end = mono if active else max(value[1] for value in timeline.values())
                latest_mono = max(latest_mono or launch_mono, observed_end)
                latest_wall = launch_wall + latest_mono - launch_mono
                if last_checkpoint is None or mono - last_checkpoint >= checkpoint_interval:
                    on_checkpoint(checkpoint())
                    last_checkpoint = mono
                if active:
                    vacant_since = None
                else:
                    vacant_since = mono if vacant_since is None else vacant_since
                    if mono - vacant_since >= handoff_grace:
                        final = checkpoint(True)
                        last = max(timeline, key=lambda key: timeline[key][1])
                        final.update(end=final['last_seen'], exit_code=states[last].get('exit_code'))
                        on_checkpoint(dict(final))
                        return final
            elif mono - launch_mono >= startup_timeout:
                state = launched.state() if launched else {}
                raise TargetNotObserved('启动器已返回，但没有确认目标游戏进程；本次未累计时间。'
                                        + (' 启动器退出码：' + str(state['exit_code']) if state.get('exit_code') is not None else ''))
            clock.sleep(poll_interval)
    finally:
        for handle in tracked.values():
            handle.close()  # borrowed launch handles remain owned by the caller
