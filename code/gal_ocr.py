"""Offline Japanese OCR for an explicitly provided cropped image."""
from __future__ import annotations

import atexit
import json
import os
from pathlib import Path
import queue
import re
import struct
import subprocess
import tempfile
import threading
from typing import TYPE_CHECKING

import gal_storage

if TYPE_CHECKING:
    from PIL import Image

_ROOT = Path(__file__).absolute().parents[1]
_WORK = gal_storage.home(_ROOT) / 'tools' / 'ocr'
_LOCK = threading.Lock()
_child = None
_build = None
_exit_registered = False
_TIMEOUT = 5
_SPACES = re.compile(r'(?<![a-zA-Z0-9]) +| +(?![a-zA-Z0-9])')


def _start():
    global _build, _child, _exit_registered
    if _child is not None and _child.poll() is None:
        return _child
    if os.name != 'nt':
        raise RuntimeError('日语识别需要 Windows。')
    _stop()
    win = Path(os.environ['SystemRoot'])
    csc = win / 'Microsoft.NET' / 'Framework64' / 'v4.0.30319' / 'csc.exe'
    if not csc.is_file():
        raise RuntimeError('找不到 Windows .NET Framework 64 位编译器 csc.exe，无法启动日语识别。')
    meta = win / 'System32' / 'WinMetadata'
    args = [str(csc), '/nologo', '/optimize+', '/platform:x64', '/target:exe',
            '/r:System.Web.Extensions.dll', '/r:System.Runtime.WindowsRuntime.dll', '/r:System.Runtime.dll']
    args += ['/r:' + str(meta / ('Windows.' + ns + '.winmd'))
             for ns in ('Media', 'Foundation', 'Graphics', 'Globalization', 'Storage')]
    try:
        _WORK.mkdir(parents=True, exist_ok=True)
        _build = tempfile.TemporaryDirectory(prefix='worker-', dir=_WORK)
        if not _exit_registered:
            # Register after tempfile installs its own weakref finalizer so
            # Windows releases the worker image before directory cleanup.
            atexit.register(close)
            _exit_registered = True
        exe = Path(_build.name) / 'gal_ocr.exe'
        args.extend(('/out:' + str(exe), str(Path(__file__).resolve().with_suffix('.cs'))))
        result = subprocess.run(args, cwd=_build.name, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode:
            _stop()
            raise RuntimeError('无法编译文字识别组件，请检查 Windows .NET Framework 与 WinMetadata。')
        _child = subprocess.Popen([str(exe)], cwd=_build.name, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        return _child
    except (OSError, subprocess.TimeoutExpired) as exc:
        _stop()
        if isinstance(exc, subprocess.TimeoutExpired) or getattr(exc, 'filename', None) == str(csc):
            raise RuntimeError('Windows 编译器 csc.exe 未能运行或超时，无法启动日语识别。') from exc
        raise RuntimeError('无法启动本机文字识别组件。') from exc


def _stop():
    global _child, _build
    p, _child = _child, None
    if p is not None:
        if p.poll() is None:
            p.kill()
        p.wait(timeout=1)
        p.stdin.close()
        p.stdout.close()
    if _build is not None:
        _build.cleanup()
        _build = None


def close() -> None:
    with _LOCK:
        _stop()


def _exchange(child, payload, reply):
    try:
        child.stdin.write(payload)
        child.stdin.flush()
        reply.put(json.loads(child.stdout.readline(2_000_000)))
    except (ValueError, OSError) as exc:
        reply.put(exc)


def _send(payload):
    if not _LOCK.acquire(timeout=15):
        raise RuntimeError('文字识别组件繁忙，请稍后重试。')
    try:
        reply = queue.Queue(maxsize=1)
        threading.Thread(target=_exchange, args=(_start(), payload, reply), daemon=True).start()
        try:
            result = reply.get(timeout=_TIMEOUT)
        except queue.Empty:
            _stop()
            raise RuntimeError('本机文字识别超时。') from None
        if isinstance(result, dict) and result.get('error') == 'language':
            raise RuntimeError('当前 Windows 缺少中文 OCR 语言包。' if struct.unpack_from('<I',payload)[0]>8192 else '当前 Windows 缺少日语 OCR 语言包。')
        if not isinstance(result, list):
            _stop()
            raise RuntimeError('本机文字识别失败，请重新选择文字区域。')
        return result
    finally:
        _LOCK.release()


def recognize(image: Image.Image, *, chinese=False) -> list[dict]:
    """Return text and line rectangles in pixels of the supplied image."""
    try:
        from PIL import Image, ImageOps
    except ImportError as exc:
        raise RuntimeError('日语识别需要当前 Python 可加载 Pillow。') from exc
    w, h = image.size
    if min(w, h) < 1 or w * h > 20_000_000:
        raise ValueError('请选择较小的对话文字区域。')
    gray = image.convert('L')
    low, high = gray.getextrema()
    if high - low < 10:
        return []
    if gray.resize((1, 1), Image.Resampling.BOX).getpixel((0, 0)) < 128:
        gray = ImageOps.invert(gray)
    # Large HD dialogue bands lose fine strokes when overmagnified.
    scale = min(1.75 if w >= 1080 else 2, 4096 / max(w, h), (4_000_000 / (w * h)) ** .5)
    width, height = max(1, round(w * scale)), max(1, round(h * scale))
    gray = gray.resize((width, height), Image.Resampling.LANCZOS)
    rows = _send(struct.pack('<II', width + (8192 if chinese else 0), height) + gray.tobytes())
    lines = []
    for row in rows:
        text = _SPACES.sub('', row['text'].strip())
        x, y = max(0, row['x'] * w // width), max(0, row['y'] * h // height)
        right = min(w, ((row['x'] + row['w']) * w + width - 1) // width)
        bottom = min(h, ((row['y'] + row['h']) * h + height - 1) // height)
        if text and x < right and y < bottom:
            lines.append(dict(text=text, x=x, y=y, w=right - x, h=bottom - y))
    return lines
