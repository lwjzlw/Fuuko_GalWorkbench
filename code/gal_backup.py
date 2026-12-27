"""Validated, local-only Gal data snapshots. No game/media traversal."""
from __future__ import annotations

from contextlib import closing, nullcontext
from datetime import datetime
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
from tempfile import TemporaryDirectory
import time

import gal_storage


_JSON = ("gal_workspace.json", "library_location.json", "game_library.json", "config.json", "desktop/records.json")
_LIVE = "live.json"
_LINKS = "vndb/links.json"
_SHELF = "vndb/shelf.json"
_BOOK = re.compile(r"[0-9a-f]{32}")


def _local(path):
    """Lexical checks first. Never resolve a link or probe another drive."""
    path = Path(path)
    if (not path.is_absolute() or not path.name or ".." in path.parts
            or str(path).startswith(("//", "\\\\"))
            or any(":" in part or part.endswith((" ", ".")) for part in path.parts[1:])
            or (os.name == "nt" and path.drive.casefold() not in ("d:", "c:", Path(__file__).resolve().drive.casefold()))):
        raise ValueError("备份只接受本机工作台和备份目录的规范绝对路径。")
    return path


def _present(path, *, folder=False):
    """Check each component with lstat, including symlinks and junctions."""
    for component in (*reversed(path.parents), path):
        try:
            info = component.lstat()
        except FileNotFoundError:
            return False
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError("备份路径包含符号链接、联接或重解析点，已停止。")
        if component != path or folder:
            if not stat.S_ISDIR(info.st_mode):
                raise ValueError("备份路径中的目录类型不正确。")
        elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("拒绝备份硬链接或非常规文件。")
    return True


def _unique(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("重复字段")
    return result


def _invalid_number(_):
    raise ValueError("非标准 JSON 数值")


def _validate_json(name, raw):
    try:
        obj = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique, parse_constant=_invalid_number)
        if name == "desktop/records.json":
            valid = isinstance(obj, list) and all(isinstance(entry, dict) for entry in obj)
        elif name == "game_library.json":
            valid = (isinstance(obj, dict) and isinstance(obj.get("games"), dict)
                     and all(isinstance(entry, dict) for entry in obj["games"].values()))
        elif name == _SHELF:
            import gal_shelf
            gal_shelf.validate(obj)
            valid = True
        elif name == _LINKS:
            valid = (isinstance(obj, dict) and obj.get("version") == 1
                     and isinstance(obj.get("items"), dict)
                     and all(isinstance(item, dict) and re.fullmatch(r"v[1-9][0-9]*", str(item.get("id", "")))
                             for item in obj["items"].values()))
        elif name == _LIVE:
            valid = isinstance(obj, dict) and all(isinstance(setting, dict) for setting in obj.values())
        else:
            valid = isinstance(obj, dict)
    except (ValueError, RecursionError):
        valid = False
    if not valid:
        raise ValueError(f"{name} 不是有效的工作台 JSON，未生成备份。")


def _books(reading):
    base = reading / "books"
    if _present(base, folder=True):
        # One level of opaque book IDs only. No glob, resolve or recursive walk.
        for directory in sorted(base.iterdir()):
            if not _BOOK.fullmatch(directory.name):
                if directory.name.casefold() in ("desktop.ini", "thumbs.db"):
                    continue
                raise ValueError("发现格式异常的读本目录项，未读取其内容。")
            path = directory / "reading.sqlite3"
            if _present(path):
                yield path


def _copy_database(source, target):
    # sqlite also opens side files. Refuse links there before opening the DB.
    if not _present(source) or source.lstat().st_size < 100:
        raise ValueError("读本数据库已移动或格式异常。")
    sidecars = [source.with_name(source.name + suffix) for suffix in ("-wal", "-shm", "-journal")]
    wal, shared, journal = map(_present, sidecars)
    if wal != shared:
        # Opening an incomplete WAL set can create new shared files at source.
        raise ValueError("读本的 WAL 附件不完整，请等待数据库正常关闭后重试。")
    before = source.lstat()
    with source.open("rb") as f:
        header = f.read(20)
    # SQLite may create empty -wal and -shm files even in mode=ro. Only a
    # checkpointed, idle WAL file may bypass locking. Detect concurrent opens
    # or replacements below. Live WAL readers must always use SQLite locking.
    idle_wal = header[18:20] == b"\x02\x02" and not (wal or shared or journal)
    uri = source.as_uri() + ("?mode=ro&immutable=1" if idle_wal else "?mode=ro")

    last_progress = time.monotonic()
    def progress(status, remaining, total):
        nonlocal last_progress
        if status == sqlite3.SQLITE_OK:
            last_progress = time.monotonic()
        elif time.monotonic() - last_progress > 15:
            raise ValueError("读本数据库持续忙碌，请稍后再备份。")

    try:
        with closing(sqlite3.connect(uri, uri=True, timeout=5)) as src:
            src.execute("PRAGMA query_only=ON")
            src.execute("PRAGMA trusted_schema=OFF")
            with closing(sqlite3.connect(target)) as out:
                src.backup(out, pages=128, progress=progress, sleep=.05)
                out.execute("PRAGMA trusted_schema=OFF")
                # Make the restored file self-contained even for a live WAL source.
                out.execute("PRAGMA journal_mode=DELETE")
        if idle_wal:
            after = source.lstat()
            if (any(_present(path) for path in sidecars) or not os.path.samestat(before, after)
                    or before.st_size != after.st_size or before.st_mtime_ns != after.st_mtime_ns):
                raise ValueError("备份时读本状态发生变化，请重新备份。")
        with closing(sqlite3.connect(target.as_uri() + "?mode=ro&immutable=1", uri=True)) as check:
            check.execute("PRAGMA trusted_schema=OFF")
            if check.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
                raise ValueError("读本副本未通过 SQLite quick_check，未生成备份。")
    except sqlite3.Error:
        raise ValueError("读本数据库无法安全复制或校验，未生成备份。") from None


def _sha(path):
    digest = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _build(stage, folder, data, reading, docs, databases, created):
    split = reading != data / "reading"
    live = reading.parent / _LIVE
    entries = []
    for source in [*docs, *databases]:
        # The backup uses only relative names. Restores must honor each
        # entry's source root, since JSON and books can live on separate trees.
        external_book = split and source not in docs
        if external_book:
            root = reading
        elif split and source in (live, reading.parent / _LINKS, reading.parent / _SHELF):
            root = reading.parent
        else:
            root = data.parent
        rel = source.relative_to(root)
        archived = Path("reading") / rel if external_book else rel
        out = stage / archived
        out.parent.mkdir(parents=True, exist_ok=True)
        if source in docs:
            raw = docs[source]
            _validate_json(source.relative_to(reading.parent if source in (live, reading.parent / _LINKS, reading.parent / _SHELF) else data).as_posix(), raw)
            with out.open("xb") as f:
                f.write(raw)
            checksum = _sha(out)
            if checksum != sha256(raw).hexdigest():
                raise ValueError("JSON 副本摘要不一致，未生成备份。")
            method = "json-exact"
        else:
            _copy_database(source, out)
            checksum = _sha(out)
            method = "sqlite-backup+quick_check"
        entries.append(dict(source_root=str(root), source=rel.as_posix(), backup=archived.as_posix(),
                            bytes=out.stat().st_size, sha256=checksum, method=method))

    size = sum(e["bytes"] for e in entries)
    purpose = "恢复 Gal 工作台本地资料，包括游戏库、设置、阅读页登记及已有读本。"
    if live in docs:
        purpose += "已包含随玩阅读设置。"
    if reading.parent / _LINKS in docs:
        purpose += "已包含 VNDB 作品关联与资料，缩略图可按需重新获取。"
    if reading.parent / _SHELF in docs:
        purpose += "已包含书架名称和版本关系。"
    restore = ("先关闭工作台服务，核对 SHA256SUMS.txt，另存当前资料。按照 manifest.json 的 files 清单，"
               "逐项将 backup 恢复到该项的 source_root / source。"
               "读本整库恢复，请先移走原库及其配套日志，勿混用旧 WAL。")
    manifest = dict(schema_version=2 if split else 1, created=created, purpose=purpose,
                    source_root=str(data.parent), reading_root=str(reading),
                    count=len(entries), bytes=size, files=entries, restore=restore)
    (stage / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    report = [
        "Gal 工作台本地资料备份", created, "", purpose, f"工作台目录  {data.parent}",
        f"读本目录  {reading}", f"备份目录  {folder}",
        f"共 {len(entries)} 个数据文件，{size} 字节。JSON {len(docs)} 份，读本 {len(databases)} 本。",
        "只收录当时存在的白名单文件。每份 JSON 保留原始字节，每本 SQLite 独立快照并校验。",
        "不复制游戏、存档、MOON 采集数据、模型工作台、第三方工具或导出目录。",
        "读本包含已导入原文、译文、剧情记忆与修订。请留在本地妥善保存。",
        "", "恢复前", restore, "", "备份文件 → 恢复位置",
        *(f"{e['backup']} → {Path(e['source_root']) / e['source']}" for e in entries),
        "", "备份副本 SHA-256 与相对路径",
        *(f"{e['sha256']}  {e['backup']}" for e in entries)]
    (stage / "REPORT.txt").write_text("\n".join(report) + "\n", encoding="utf-8-sig")
    with (stage / "SHA256SUMS.txt").open("x", encoding="utf-8", newline="\n") as sums:
        for entry in entries:
            sums.write(f"{entry['sha256']}  {entry['backup']}\n")
        for name in ("manifest.json", "REPORT.txt"):
            sums.write(f"{_sha(stage / name)}  {name}\n")
    return len(entries), size


def snapshot(service, destination: Path) -> dict:
    """Called by the Workbench worker with its own trusted destination only."""
    data = _local(service.data)
    base = _local(destination)
    if data.name != "resources" or data.parent != Path(getattr(service, "tools", data.parent)):
        raise ValueError("资料位置与当前 Gal 工作台不一致。")
    reading = _local(gal_storage.reading(data.parent))
    home = _local(reading.parent)
    if any(base.is_relative_to(root) or root.is_relative_to(base) for root in (data.parent, home)):
        raise ValueError("备份目录必须与工作台和应用资料目录分开。")
    if not _present(data, folder=True):
        raise ValueError("工作台资料目录不存在。")
    _present(base, folder=True)
    started = datetime.now().astimezone()
    with getattr(service, "lock", nullcontext()):
        docs = {path: path.read_bytes() for name in _JSON if _present(path := data / name)}
    # Live preferences have their own writer. Avoid holding both locks at once.
    with getattr(getattr(service, "live", None), "lock", nullcontext()):
        live = home / _LIVE
        if _present(live):
            docs[live] = live.read_bytes()
    for path in (home / _LINKS, home / _SHELF):
        if _present(path):
            docs[path] = path.read_bytes()
    databases = list(_books(reading))
    if not docs and not databases:
        raise ValueError("未找到可备份的游戏库、设置、阅读页登记或读本。")
    base.mkdir(exist_ok=True, parents=True)
    if not _present(base, folder=True):
        raise ValueError("备份目录不可用。")
    folder = base / (started.strftime("Gal-%Y%m%d-%H%M%S-%f-") + secrets.token_hex(4))
    # Publish only after every file and report is complete. Only our private
    # staging area is discarded on failure, never old backups or original data.
    with TemporaryDirectory(dir=base, prefix=".gal-staging-") as tmp:
        stage = Path(tmp) / "snapshot"
        stage.mkdir()
        count, size = _build(stage, folder, data, reading, docs, databases, started.isoformat(timespec="seconds"))
        if _present(folder, folder=True):
            raise ValueError("目标备份已经存在，请重新执行。")
        stage.rename(folder)
    return dict(folder=str(folder), count=count, bytes=size, report=str(folder / "REPORT.txt"))
