"""Read one explicitly selected plaintext source into one bounded scene preview."""
from __future__ import annotations

import csv
import hashlib
import json
import os
import re
import stat

from gal_engine import format_for, MAX_SCRIPT
from gal_resources import _checked, _local
import gal_storage
from reading_book import Book, digest
from reading_sources import _row, _plain_file, _DIALOGUE


def _read(folder, relative):
    _local(folder)
    path = folder / relative
    _local(path)
    if not path.is_relative_to(folder) or path == folder or path.relative_to(folder).as_posix() != relative:
        raise ValueError("请选择清单内的一份明文。")
    before = _checked(path)
    if (not stat.S_ISREG(before.st_mode) or before.st_nlink != 1
            or not 0 < before.st_size <= MAX_SCRIPT):
        raise ValueError("仅支持非链接、非空且不超过 2 MiB 的本地明文。")
    with path.open("rb") as source:
        def verify():
            now = os.fstat(source.fileno())
            if (not os.path.samestat(before, now) or before.st_mtime_ns != now.st_mtime_ns
                    or before.st_size != now.st_size or now.st_nlink != 1):
                raise ValueError("来源发生变化，请重新选择。")
        verify()
        data = source.read(MAX_SCRIPT + 1)
        verify()
    if not os.path.samestat(before, _checked(path)) or len(data) != before.st_size:
        raise ValueError("来源发生变化，请重新选择。")
    return data


def _rpg(text, name):
    # Static display opcodes only. Never evaluate JS, conditions or jumps.
    obj = json.loads(text)
    common = name.rsplit("/", 1)[-1].casefold() == "commonevents.json"
    events = obj if common else obj.get("events", []) if isinstance(obj, dict) else []
    if not isinstance(events, list):
        raise ValueError("缺少 RPG Maker 事件表。")
    for i, event in enumerate(events):
        if not isinstance(event, dict):
            continue
        pages = [event] if common else event.get("pages")
        if not isinstance(pages, list):
            continue
        for j, page in enumerate(pages, 1):
            if not isinstance(page, dict) or not isinstance(page.get("list"), list):
                continue
            speaker, segment, expect = "", 1, None
            for k, cmd in enumerate(page["list"], 1):
                if not isinstance(cmd, dict):
                    raise ValueError("事件格式异常。")
                code, params = cmd.get("code"), cmd.get("parameters")
                if code in (101, 105) and isinstance(params, list):
                    expect = 401 if code == 101 else 405
                    speaker = params[4] if code == 101 and len(params) >= 5 else ""
                elif code in (401, 405) and code == expect and isinstance(params, list) and params:
                    if isinstance(params[0], str) and params[0].strip():
                        scene = f"事件 {i} · 页 {j} · 段 {segment}"
                        yield _row(params[0], f"{name} · {scene} · 指令 {k}", speaker, scene)
                else:
                    speaker, expect = "", None
                    segment += 1


_SAY = re.compile(r"""(?:(\w+)\s+)?(["'])((?:\\.|(?!\2)[^\\])*)\2\s*(?:#.*)?$""")


def _visual_novel(text, name, kind):
    scene, block, skip = "开头", 0, None
    previous = None
    for i, raw in enumerate(text.splitlines(), 1):
        s = raw.strip()
        if not s or s.startswith(("#", ";")):
            continue
        if kind == "Ren'Py":
            indent = len(raw) - len(raw.lstrip())
            if skip is not None and indent > skip:
                continue
            skip = None
            if re.match(r"^(?:(?:init|translate)\b.*?\s+)?(?:python|screen|style|transform|init)\b", s):
                skip = indent
                block += 1
                continue
            if s.startswith("label "):
                scene = s[6:].split(":", 1)[0][:100]
            match = _SAY.fullmatch(s)
            if not match or match[1] in {"play", "queue", "voice", "jump", "call", "return", "image", "old", "new"}:
                block += 1
                continue
            if previous is not None and indent != previous:
                block += 1
            previous = indent
            speaker, body = match[1] or "", match[3]
        else:
            if s.startswith("*"):
                scene = s[1:].split(":", 1)[0][:100]
                block += 1
                continue
            if not re.match(r"^(?:[^\x00-\x7f]|\x60)", s):
                block += 1
                continue
            line = s.removeprefix("\x60")
            match = _DIALOGUE.match(line)
            speaker, body = match.groups() if match else ("", line)
        if body.strip():
            yield _row(body, f"{name}:{i}", speaker, f"{scene} · {block + 1}")


def _subtitles(text, name, kind):
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if kind in ("SSA", "ASS"):
        events = False
        columns = []
        for i, raw in enumerate(lines, 1):
            s = raw.strip()
            if s.startswith("["):
                events = s.casefold() == "[events]"
                columns = []
            elif events and s.lower().startswith("format:"):
                columns = [c.strip().casefold() for c in s[7:].split(",")]
            elif events and s.lower().startswith("dialogue:") and columns and columns[-1] == "text":
                data = dict(zip(columns, s[9:].split(",", len(columns) - 1)))
                if data.get("text", "").strip():
                    yield _row(data["text"], f"{name}:{i} · {data.get('start', '')}",
                               data.get("name", data.get("actor", "")).strip())
    else:
        start, body = "", []
        for i, raw in enumerate([*lines, ""], 1):
            if not raw.strip():
                if start and body:
                    yield _row("\n".join(body), f"{name}:{i-len(body)} · {start}")
                start, body = "", []
            elif re.match(r"^\s*\d{1,3}:[\d:.,]+\s+-->\s+\d", raw):
                start = raw.split("-->")[0].strip()
            elif start:
                body.append(raw)


def rows(data, name):
    kind = format_for(name)
    if not kind:
        raise ValueError("不支持这种明文格式。")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        text = data.decode("utf-16")
    else:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = data.decode("cp932")
    if data.startswith((b"MZ", b"PK\x03\x04")) or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", text):
        raise ValueError("文件包含二进制内容，仅支持明文。")
    if kind == "RPG Maker MV/MZ":
        yield from _rpg(text, name)
    elif kind in ("Ren'Py", "NScripter"):
        yield from _visual_novel(text, name, kind)
    elif kind in ("SSA", "ASS", "SRT", "WebVTT"):
        yield from _subtitles(text, name, kind)
    elif kind == "KAG":
        # Reuse the reader's code/macro skipping. Split at control flow.
        block = last = 0
        lines = text.splitlines()
        for row in _plain_file(data, name, "kag"):
            line = int(row["locator"].rsplit(":", 1)[1])
            for raw in lines[last:line]:
                if raw.lstrip().startswith("*") or re.search(
                        r"(?:@|\[)(?:if|elseif|else|endif|jump|call|return|link|endlink|select|button)\b", raw, re.I):
                    block += 1
            last = line
            row["scene"] = f"{row['scene'][:100] or '开头'} · {block + 1}"
            yield row
    else:
        yield from _plain_file(data, name, "jsonl" if kind == "JSONL" else "csv")


def dispatch(service, entry, p):
    game = p["game_id"]
    name = p.get("source")
    offset, limit = p.get("offset", 0), p.get("limit", 8)
    if type(offset) is not int or not 0 <= offset <= MAX_SCRIPT or type(limit) is not int or not 1 <= limit <= 40:
        raise ValueError("一次只能预览同一场景内的 1–40 句。")
    if not isinstance(name, str) or len(name) > 480 or not format_for(name):
        raise ValueError("请选择一份受支持的明文。")
    listing = service.resource_files(game)["analysis"]
    if not any(item["path"] == name for item in listing["scripts"]):
        raise ValueError("所选文件不在本作的明文清单中，请重新列出。")
    folder = service.resolve(entry, entry.get("path", ""))
    data = _read(folder, name)
    result, following = [], None
    try:
        for index, row in enumerate(rows(data, name)):
            if index < offset:
                continue
            if result and (len(result) == limit or row.get("route") != result[0].get("route")
                           or row["scene"] != result[0]["scene"]):
                following = index
                break
            if (len(row["text"]) > 4000 or len(row["speaker"]) > 128 or len(row["scene"]) > 150
                    or len(str(row.get("route", ""))) > 64 or len(row["locator"]) > 1024):
                raise ValueError("这段超出逐句阅读的长度限制。")
            result.append({k: row[k] for k in ("text", "speaker", "locator", "scene", "route") if k in row})
        json.dumps(result, ensure_ascii=False).encode()
    except (UnicodeError, csv.Error, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("无法识别明文格式，支持 UTF-8、带 BOM 的 UTF-16 和 CP932。") from exc
    if not result:
        raise ValueError("没有找到可预览的对白，请换一个文件或使用随玩阅读。")
    stamp = digest([game, name, hashlib.sha256(data).hexdigest(), offset, limit, result])
    if p["goal"] == "script_preview":
        return dict(source=name, rows=result, stamp=stamp, format=format_for(name), next=following)
    if p["goal"] != "script_import" or p.get("stamp") != stamp:
        raise ValueError("来源或所选段落已有变化，请重新预览。")
    start, end = p.get("start", 1), p.get("end", len(result))
    if type(start) is not int or type(end) is not int or not 1 <= start <= end <= len(result):
        raise ValueError("请在预览范围内选择连续原文。")
    if type(p.get("fork")) is not int or p["fork"] != 0:
        raise ValueError("请确认不继承其他路线。")
    book = Book(gal_storage.reading(service.data.parent) / "books", game)
    route = p.get("route", "")
    record = book.append(route, p.get("title", ""), result[start-1:end], source=name, fork=0)
    return dict(record, route=route.strip(), pos=0)
