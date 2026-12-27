"""Read a bounded page of existing Gal reports, game journals or plain text.

Discovery is deliberately narrow. The HTTP/AI caller must match the selected
path to discover(root) before calling load_source. No game or translator runs.
"""
from __future__ import annotations

import csv
import io
import json
import re
import sqlite3
from contextlib import closing
from itertools import islice
from pathlib import Path
from typing import Iterator

import gal_storage


SOURCE_KINDS = {
    "auto": "按文件类型识别", "text": "日文文本", "kag": "KAG 明文",
    "csv": "CSV / TSV 表格", "jsonl": "JSON Lines",
    "moon": "MOON 已读记录", "luna": "LunaTranslator 原文缓存",
}
_PLAIN = {".txt": "text", ".ks": "kag", ".csv": "csv", ".tsv": "csv", ".jsonl": "jsonl"}
_KINDS = {**_PLAIN, ".sqlite3": "moon", ".sqlite": "luna"}
_MAX_BYTES = 32 * 1024 * 1024
_UPLOAD_BYTES = 640 * 1024
_DIALOGUE = re.compile(r"^【([^】\r\n]{1,64})】(.+)$")
_TAG = re.compile(r"\[[^\[\]\r\n]*\]")
_TEXT = ("text", "ja", "original", "source", "message", "原文", "日文", "正文")
_SPEAKER = ("speaker", "name", "chara", "角色", "话者", "说话人")


def _local(path: Path) -> bool:
    # Reject UNC, device paths, alternate data streams and linked parents.
    if not path.is_absolute() or path.drive.startswith("\\") or ".." in path.parts:
        return False
    for part in reversed((path, *path.parents)):
        if ":" in part.name or part.is_symlink() or getattr(part, "is_junction", lambda: False)():
            return False
    return True


def _luna_dir(root: Path) -> Path:
    config = root / "resources" / "config.json"
    try:
        if _local(config) and config.stat().st_size < 2_000_000:
            value = json.loads(config.read_text(encoding="utf-8-sig"))["translator"]["path"]
            exe = Path(value)
            if exe.name.lower() == "lunatranslator.exe" and _local(exe):
                return exe.parent
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        pass
    return root.parent.parent / "ThirdParty" / "LunaTranslator"


def _luna_titles(luna: Path) -> dict[str, str]:
    """Use only exact game UIDs. Multiple games often share one engine exe."""
    path = luna / "userconfig" / "savegamedata_5.3.1.json"
    try:
        if _local(path) and path.is_file() and path.stat().st_size < 10_000_000:
            games = json.loads(path.read_text(encoding="utf-8-sig"))[1]
            if isinstance(games, dict):
                return {uid: game["title"].strip()[:100] for uid, game in games.items()
                        if isinstance(game, dict) and isinstance(game.get("title"), str)}
    except (OSError, KeyError, IndexError, TypeError, ValueError, RecursionError):
        pass
    return {}


def discover(root: Path) -> list[dict]:
    """Offer the active journal and specific reports, never recovery snapshots."""
    root = Path(root).absolute()
    if not _local(root):
        return []
    analysis = root / "game_analysis"
    inbox = gal_storage.reading(root) / "inbox"
    records = _luna_dir(root) / "cache" / "translation_record"
    result = []

    def add(path: Path, label: str):
        if _local(path) and path.is_file():
            result.append({"path": str(path), "kind": _KINDS[path.suffix.lower()], "label": label})

    add(analysis / "MOON/resources/journey/playthrough.sqlite3", "MOON · 已读历史")
    for engine, pattern, caption in (
        ("kirikiri", "voice_text*.csv", "KAG 配音台词"),
        ("kinetic", "seen_text/main_with_offsets.tsv", "Kinetic 文本候选"),
        ("siglus", "dbs_text/dbs_entries.tsv", "Siglus DBS 文本候选"),
    ):
        base = analysis / engine
        if _local(base) and base.is_dir():
            for game in sorted(base.iterdir()):
                if game.name == "manual_probe" or not _local(game) or not game.is_dir():
                    continue
                if not _local(game / Path(pattern).parent):
                    continue
                for path in sorted(game.glob(pattern)):
                    label = f"{caption} · {game.name}"
                    if engine == "kirikiri":
                        label += f" · {path.stem[-8:]}"
                    add(path, label)
    if _local(records) and records.is_dir():
        titles = _luna_titles(records.parent.parent)
        for path in sorted(records.glob("*.sqlite")):
            match = re.fullmatch(r"(.+)_(\d+\.\d+_[\da-f-]{36})", path.stem, flags=re.I)
            short = (titles.get(match[2]) or match[1]) if match else path.stem
            add(path, f"Luna · {short} · {path.stem[-8:]}（首次收录顺序，需核对路线）")
    if _local(inbox) and inbox.is_dir():
        for path in sorted(inbox.iterdir()):
            if path.suffix.lower() in _PLAIN:
                add(path, f"本地导入 · {path.name}")
    return result


def _row(text: str, locator: str, speaker: str = "", scene: str = "", **meta) -> dict:
    if not isinstance(text, str) or not isinstance(speaker, str):
        raise ValueError(f"{locator} 的正文和说话人必须是文本。")
    if ("\x00" in text + speaker or type(scene) not in (str, int)
            or type(meta.get("route", "")) not in (str, int)):
        raise ValueError(f"{locator} 的原文或场景无效。")
    return dict(text=text, speaker=speaker, scene=str(scene), locator=locator, **meta)


def _lines(text: str, label: str, kag: bool = False) -> Iterator[dict]:
    scene, end = "", ""
    for number, line in enumerate(io.StringIO(text, newline=None), 1):
        line = line.removesuffix("\n")
        stripped = line.strip()
        if not stripped:
            continue
        if kag:
            # Never run KAG. Skip code, macro definitions and standalone commands.
            command = re.match(r"^(?:@|\[)(\w+)", stripped)
            cmd = command.group(1).casefold() if command else ""
            if end:
                if cmd == end:
                    end = ""
                continue
            if cmd in ("iscript", "macro"):
                end = {"iscript": "endscript", "macro": "endmacro"}[cmd]
                if f"[{end}]" in stripped.lower():
                    end = ""
                continue
            if stripped.startswith("*"):
                scene = stripped[1:].split("|", 1)[0].strip()
                continue
            if stripped.startswith(("@", ";", "#")) or not _TAG.sub("", stripped).strip():
                continue
        speaker, body = "", line
        match = _DIALOGUE.match(line)
        if match:
            speaker, body = match.groups()
        elif not kag and "\t" in line:
            speaker, body = line.split("\t", 1)
        if not body.strip():
            raise ValueError(f"第 {number} 行没有正文。")
        yield _row(body, f"{label}:{number}", speaker, scene)


def _pick(item: dict, keys: tuple[str, ...], default=""):
    return next((item[k] for k in keys if k in item and item[k] is not None), default)


def _table(text: str, label: str, sep: str) -> Iterator[dict]:
    reader = csv.DictReader(io.StringIO(text, newline=""), delimiter=sep, strict=True)
    keys = reader.fieldnames
    if not keys or not set(keys).intersection(_TEXT) or len(keys) != len(set(keys)):
        raise ValueError("表格需要唯一的表头及 text 或原文列。")
    for item in reader:
        locator = f"{label}:{reader.line_num}"
        if None in item or None in item.values():
            raise ValueError(f"{locator} 的列数与表头不一致。")
        scene = _pick(item, ("scene", "场景", "script", "source_file"))
        if item.get("script"):
            locator += f" · {scene}:{item.get('text_line', '')}"
        elif item.get("offset"):
            locator += f" · {item['offset']}"
        elif item.get("source_file"):
            locator += f" · {item['source_file']}:{item.get('block_id', '')}:{item.get('slot', '')}"
        yield _row(_pick(item, _TEXT), locator, _pick(item, _SPEAKER), scene,
                   route=_pick(item, ("route", "路线")), voice=item.get("voice", ""))


def _objects(text: str, label: str) -> Iterator[dict]:
    for index, line in enumerate(io.StringIO(text, newline=None), 1):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except ValueError as exc:
            raise ValueError(f"第 {index} 行 JSON 无效。") from exc
        if not isinstance(item, dict):
            raise ValueError(f"第 {index} 行需要 JSON 对象。")
        locator = f"{label}:{index}"
        if "index" in item:
            locator += f" · {item.get('scene', '')}:{item['index']}"
        yield _row(_pick(item, _TEXT, None), locator, _pick(item, _SPEAKER),
                   _pick(item, ("scene", "场景")), route=_pick(item, ("route", "路线")))


def _plain(text: str, label: str) -> Iterator[dict]:
    header = next((line.rstrip("\r\n") for line in io.StringIO(text, newline=None) if line.strip()), "")
    if "\t" in header and set(header.split("\t")).intersection(_TEXT):
        yield from _table(text.lstrip("\r\n"), label, "\t")
    else:
        yield from _lines(text, label)


def _boundary(row: dict) -> tuple:
    return row.get("route", ""), row["scene"]


def parse_text(text: str) -> list[dict]:
    """Parse pasted lines as a single explicit scene; never silently truncate."""
    if not isinstance(text, str) or "\0" in text:
        raise ValueError("请粘贴有效的纯文本。")
    try:
        rows = [row for row in _plain(text.removeprefix("\ufeff"), "粘贴") if row["text"].strip()]
    except csv.Error as exc:
        raise ValueError("粘贴的 TSV 格式错误，请检查引号和列数。") from exc
    if rows and any(_boundary(row) != _boundary(rows[0]) for row in rows):
        raise ValueError("检测到多条路线或场景，请按单一路线和场景分批粘贴。")
    return rows


def _report(path: Path, kind: str) -> Iterator[dict]:
    with path.open("rb") as handle:
        data = handle.read(_MAX_BYTES + 1)
    if len(data) > _MAX_BYTES:
        raise ValueError("文本文件超过 32 MiB，请先按场景分开。")
    yield from _plain_file(data, path.name, kind)


def _plain_file(data: bytes, name: str, kind: str) -> Iterator[dict]:
    try:
        if data.startswith((b"\xff\xfe", b"\xfe\xff")):
            text = data.decode("utf-16")
        else:
            try:
                text = data.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = data.decode("cp932")
    except UnicodeDecodeError as exc:
        raise ValueError("无法识别编码，请使用 UTF-8、带 BOM 的 UTF-16 或 CP932。") from exc
    if "\0" in text:
        raise ValueError("文件含二进制数据，只支持明文。")
    if kind == "csv":
        yield from _table(text, name, "\t" if name.lower().endswith(".tsv") else ",")
    elif kind == "jsonl":
        yield from _objects(text, name)
    elif kind == "kag":
        yield from _lines(text, name, kag=True)
    else:
        yield from _plain(text, name)


def _stamp(path: Path) -> tuple:
    # immutable=1 cannot incorporate a pending WAL. Reject active sources, and
    # recheck after reading instead of opening sqlite in a mode that creates SHM.
    for suffix in ("-wal", "-journal"):
        sidecar = path.with_name(path.name + suffix)
        if sidecar.exists() and sidecar.stat().st_size:
            raise ValueError("原文库有未合并的日志，请正常关闭采集端后再读取。")
    stat = path.stat()
    return stat.st_ino, stat.st_size, stat.st_mtime_ns


def _journal(db: sqlite3.Connection, kind: str, name: str) -> Iterator[dict]:
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    table = "events" if kind == "moon" else "artificialtrans"
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
        raise ValueError("原文库缺少目标记录表。")
    if kind == "luna":
        fields = {r[1] for r in db.execute("PRAGMA table_info(artificialtrans)")}
        column = "COALESCE(NULLIF(origin,''),source)" if "origin" in fields else "source"
        for key, text in db.execute(f"SELECT id,{column} FROM artificialtrans ORDER BY id"):
            yield _row(text, f"{name} · id={key}")
        return
    for key, segment, event, payload in db.execute(
        "SELECT id,segment_id,kind,payload_json FROM events ORDER BY id"
    ):
        item = json.loads(payload)
        if not isinstance(item, dict):
            raise ValueError(f"MOON 事件 {key} 不是有效记录。")
        locator = f"{name} · event={key}"
        scene = f"MOON · 段 {segment}"
        if event == "dialogue":
            yield _row(item.get("text"), locator, item.get("speaker", ""), scene)
        elif event == "choice":
            if not isinstance(item.get("choices", []), list):
                raise ValueError(f"MOON 事件 {key} 的选项无效。")
            for n, choice in enumerate(item.get("choices", []), 1):
                if isinstance(choice, dict) and choice.get("selected") is True:
                    yield _row(choice.get("text"), f"{locator} · 选项 {n}", "", scene)


def _page(rows: Iterator[dict], limit: int, offset: int) -> list[dict]:
    if type(limit) is not int or not 1 <= limit <= 500 or type(offset) is not int or not 0 <= offset <= 10**8:
        raise ValueError("每批需 1–500 行，起点为从 0 开始的非负整数。")
    result = []
    readable = (row for row in rows if row["text"].strip())
    for row in islice(readable, offset, offset + limit):
        if result and _boundary(row) != _boundary(result[0]):
            break
        result.append(row)
    return result


def parse_upload(data: bytes, filename: str, *, limit: int = 40, offset: int = 0) -> list[dict]:
    """Parse UI-supplied bytes in memory. The filename is a label, never opened."""
    if (not isinstance(filename, str) or not 1 <= len(filename) <= 255
            or re.search(r'[\\/:*?"<>|\x00-\x1f]', filename)
            or re.fullmatch(r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", filename, re.I)):
        raise ValueError("请只提供原文文件名，不要传入路径或设备名。")
    kind = _PLAIN.get(Path(filename).suffix.lower())
    if not kind:
        raise ValueError("请选择 TXT、KS、CSV、TSV 或 JSONL 明文文件。")
    if not isinstance(data, bytes) or len(data) > _UPLOAD_BYTES:
        raise ValueError("直接选择的文件上限为 640 KiB，较大文件请使用本地导入目录。")
    try:
        return _page(_plain_file(data, filename, kind), limit, offset)
    except (csv.Error, RecursionError) as exc:
        raise ValueError("文件格式错误，请检查引号、列数或 JSON 嵌套。") from exc


def load_source(path: Path, kind: str = "auto", *, limit: int = 80, offset: int = 0) -> list[dict]:
    """Return a page of nonblank entries ending before the next explicit scene."""
    path = Path(path)
    expected = _KINDS.get(path.suffix.lower())
    if not expected or kind not in ("auto", expected):
        raise ValueError("原文格式与文件扩展名不符。")
    if not _local(path) or not path.is_file():
        raise ValueError("请选择本地普通文件的绝对路径。")
    try:
        if expected in ("moon", "luna"):
            stamp = _stamp(path)
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
                result = _page(_journal(db, expected, path.name), limit, offset)
            if stamp != _stamp(path):
                raise ValueError("原文库正在变动，请稍后重试。")
            return result
        return _page(_report(path, expected), limit, offset)
    except (OSError, csv.Error, sqlite3.Error, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("读取原文失败，请检查权限、文件格式及采集端状态。") from exc
