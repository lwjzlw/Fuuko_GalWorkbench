"""Metadata-only resource picker, explicit tool checks and selected G00 preview."""
from __future__ import annotations

from collections import deque
from functools import lru_cache
import importlib.util
import os
from pathlib import Path
import stat
import struct
import sys
import threading
import time

import gal_discovery
import gal_engine


MAX_RESULTS = 800
MAX_FILES = 15_000
MAX_DIRECTORIES = 2_000
TIME_LIMIT = 8.0
_MAX_IMAGE_BYTES = 32 * 1024**2
_MAX_PIXELS = 16 * 1024**2
_MAX_STREAM_BYTES = 64 * 1024**2
_IMAGE_LOCK = threading.Lock()
_SKIP = {"node_modules", ".git", "__pycache__", "renpy", "lib", "runtime"}
_ARCHIVES = {".xp3", ".pak", ".arc", ".dat", ".pac", ".pck", ".int", ".npa",
             ".ypf", ".ar1", ".bin", ".cpz", ".pfs"}
_PICKER = _ARCHIVES | {".exe", ".g00", ".dbs", ".ezs", ".ks", ".tjs", ".scn", ".ksd", ".tsd"}
_SOURCES = {
    "g00_decode": {".g00"},
    "g00_view": {".g00"},
    "kirikiri_xp3": {".xp3"},
    "kirikiri_extract": {".xp3"},
    "kirikiri_parse": {".xp3"},
    "crass_extract": _ARCHIVES,
    "kinetic_extract": {".exe"},
}


def _linked(info: os.stat_result) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _local(path: Path) -> None:
    if (not path.is_absolute() or path.drive.startswith("\\")
            or any(part == ".." or ":" in part or "\0" in part or part.endswith((" ", "."))
                   for part in path.parts[1:])):
        raise ValueError("请选择游戏目录内的本地路径，不能使用网络路径、父目录或其他数据流。")


def _checked(path: Path) -> os.stat_result:
    # Check from the root down, before probing any child of a link. A prior
    # resolve() would hide junctions pointing back into the same game.
    try:
        for part in (*reversed(path.parents), path):
            info = part.lstat()
            if _linked(info):
                raise ValueError("资源路径含链接或重解析点，请选择原始文件或目录。")
        return info
    except OSError as exc:
        raise ValueError("游戏文件夹或资源不存在，或暂时无法访问。") from exc


def validate_source(action: str, folder: Path, source: Path) -> None:
    """Validate the original absolute paths, without resolving away links."""
    _local(folder)
    _local(source)
    if not source.is_relative_to(folder):
        raise ValueError("请选择该游戏文件夹内存在的资源。")
    extensions = _SOURCES.get(action)
    if not extensions:
        raise ValueError("此工具不接受资源路径。")
    if source == folder and action != "g00_decode":
        raise ValueError("请选择单个资源文件，不能把整个游戏目录交给此工具。")
    if not stat.S_ISDIR(_checked(folder).st_mode):
        raise ValueError("游戏文件夹不存在。")
    info = _checked(source)
    if stat.S_ISDIR(info.st_mode):
        if action == "g00_decode":
            return
        raise ValueError("请选择单个资源文件，此工具不接收整个目录。")
    if not stat.S_ISREG(info.st_mode) or source.suffix.casefold() not in extensions:
        if action == "crass_extract":
            raise ValueError("请选择支持的单个游戏封包，例如 .xp3、.arc、.dat 或 .pac。")
        raise ValueError(f"此工具仅接受 {'、'.join(sorted(extensions))} 文件。")
    if action == "kinetic_extract" and (gal_discovery.is_resource_helper(source.name)
            or source.name.casefold() in gal_discovery.HELPER_NAMES
            or gal_discovery.HELPER_EXE.search(source.name)):
        raise ValueError("请选择游戏本身的 EXE，不能读取安装、更新或辅助程序。")


def list_resources(folder: Path) -> dict:
    """Bound enumeration, including trees of empty folders. No content probes."""
    deadline = time.monotonic() + TIME_LIMIT
    _local(folder)
    if not stat.S_ISDIR(_checked(folder).st_mode):
        raise ValueError("游戏文件夹不存在。")
    pending = deque([folder])
    files = []
    directories = 1
    seen = 0
    truncated = False
    while pending:
        if time.monotonic() >= deadline:
            return dict(files=files, truncated=True)
        base = pending.popleft()
        try:
            # Recheck queued directories in case a link replaced one.
            if _linked(base.lstat()):
                continue
            with os.scandir(base) as entries:
                for entry in entries:
                    if time.monotonic() >= deadline:
                        return dict(files=files, truncated=True)
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        truncated = True
                        continue
                    if _linked(info):
                        continue
                    if stat.S_ISDIR(info.st_mode):
                        if entry.name.casefold() in _SKIP:
                            continue
                        if directories >= MAX_DIRECTORIES:
                            return dict(files=files, truncated=True)
                        directories += 1
                        pending.append(base / entry.name)
                    else:
                        seen += 1
                        path = base / entry.name
                        ext = path.suffix.casefold()
                        if stat.S_ISREG(info.st_mode) and (ext in _PICKER or gal_engine.relevant(entry.name)):
                            files.append(dict(path=path.relative_to(folder).as_posix(),
                                              ext=ext, size=info.st_size))
                        if len(files) >= MAX_RESULTS or seen >= MAX_FILES:
                            return dict(files=files, truncated=True)
        except OSError:
            truncated = True
    return dict(files=files, truncated=truncated)


@lru_cache(maxsize=1)
def _decoder():
    # Load only our own Python decoder. Do not search the game's import path
    # or run the viewer, CLI, third-party converter, or any fallback.
    path = Path(__file__).resolve().parents[1] / "GALtest" / "tools" / "g00_tool.py"
    spec = importlib.util.spec_from_file_location("_gal_local_g00", path)
    if spec is None or spec.loader is None:
        raise ValueError("找不到工作台内置的 G00 解码器。")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # dataclasses need the module while loading
    try:
        spec.loader.exec_module(module)
    except (ImportError, OSError, SyntaxError) as exc:
        sys.modules.pop(spec.name, None)
        raise ValueError("工作台内置的 G00 解码器无法加载。") from exc
    return module


def _first_frame(g00, source: Path):
    info = g00.read_info(source)
    if info.type not in (0, 1, 2):
        raise ValueError("这张 G00 使用不支持的编码。当前支持普通 0、1、2 型。")
    if info.size > _MAX_IMAGE_BYTES or info.width * info.height > _MAX_PIXELS:
        raise ValueError("图片过大，单张预览限 32 MiB 和 1677 万像素。")
    with source.open("rb") as handle:
        data = handle.read(info.size + 1)
    if (len(data) != info.size or struct.unpack_from("<BHH", data) != (info.type, info.width, info.height)):
        raise ValueError("图片在读取时发生了变化，请重新选择。")
    offset = 5
    if info.type == 2:
        count = g00.i32(data, 5)
        if not 1 <= count <= 4096:
            raise ValueError("这张 G00 的帧数无效。")
        offset = 9 + 24 * count
    # Bound the declared unpacked size separately: a tiny file can still ask
    # the batch decoder to allocate a large buffer before it sees any pixels.
    if g00.u32(data, offset + 4) > _MAX_STREAM_BYTES:
        raise ValueError("图片解压后超过 64 MiB，无法预览。")
    if info.type == 2:
        raw, frames = g00.type2_tiles(data)
        # Zero-width parts can have thousands of empty rows. Bound the row
        # loops independently of the compressed and pixel memory budgets.
        parts = g00.u16(raw, frames[0][2] + 2)
        if parts * info.height > _MAX_PIXELS:
            raise ValueError("首帧分块过多，无法生成单张预览。")
        # The normal batch default composites the frames. For a preview we
        # keep only the first active frame at its original canvas position.
        return g00.render_tiles(info, raw, frames[:1])
    decode = g00.decode_type0 if info.type == 0 else g00.decode_type1
    return decode(source, data, info)


def _image_target(destination: Path, name: str) -> Path:
    for directory in (*reversed(destination.parents), destination):
        try:
            info = directory.lstat()
        except FileNotFoundError:
            directory.mkdir(exist_ok=True)
            info = directory.lstat()
        if _linked(info) or not stat.S_ISDIR(info.st_mode):
            raise ValueError("预览输出目录不可用，不能使用链接或重解析点。")
    target = destination / name
    try:
        target.lstat()
    except FileNotFoundError:
        return target
    raise ValueError("已有同名预览，未覆盖。请使用新目录。")


def convert_image(folder: Path, source: Path, destination: Path) -> dict:
    """Decode one selected G00 into a fresh PNG outside the game's directory."""
    validate_source("g00_view", folder, source)
    _local(destination)
    if destination.is_relative_to(folder):
        raise ValueError("预览不能写入游戏目录。")
    if _checked(source).st_size > _MAX_IMAGE_BYTES:
        raise ValueError("单张预览只接受 32 MiB 以内的 G00。")
    if not _IMAGE_LOCK.acquire(blocking=False):
        raise ValueError("正在生成另一张预览，请稍后再试。")
    try:
        g00 = _decoder()
        try:
            image = _first_frame(g00, source)
            width, height = image.info.width, image.info.height
            target = _image_target(destination, source.with_suffix(".png").name)
            g00.write_png(target, width, height, image.mode, image.pixels,
                          compress_level=3, overwrite=False)
            # Success requires our own freshly written file with the original
            # dimensions and a complete PNG ending, not merely a returned path.
            info = target.lstat()
            if _linked(info) or not stat.S_ISREG(info.st_mode) or info.st_size < 57:
                raise ValueError("生成的 PNG 不完整，请重新选择图片。")
            with target.open("rb") as handle:
                head = handle.read(24)
                handle.seek(-12, 2)
                if (head != b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR" + struct.pack(">II", width, height)
                        or handle.read(12) != g00.png_chunk(b"IEND", b"")):
                    raise ValueError("生成的 PNG 尺寸或文件结尾不正确。")
            return {"file": str(target)}
        except (g00.G00Error, struct.error, IndexError) as exc:
            raise ValueError("无法解码这张 G00，文件不完整或图像格式暂不支持。") from exc
        except OSError as exc:
            raise ValueError("无法读取所选图片或保存 PNG，请检查磁盘连接与输出目录。") from exc
    finally:
        _IMAGE_LOCK.release()
