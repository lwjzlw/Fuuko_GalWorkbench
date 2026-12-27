"""Bounded, read-only VNDB Kana requests and a separate local association cache."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import http.client
import io
import json
import math
import os
from pathlib import Path
import re
import stat
import threading
import time
import uuid


_FIELDS = ("title,alttitle,titles.title,titles.latin,developers.name,developers.original,"
           "aliases,released,rating,votecount,length,length_minutes,"
           "image.id,image.thumbnail,image.sexual,image.violence,image.votecount")
_ID = re.compile(r"v[1-9][0-9]{0,9}")
_PRODUCER = re.compile(r"p[1-9][0-9]{0,9}")
_THUMB = re.compile(r"https://t\.vndb\.org(/cv\.t/[0-9]{1,3}/([1-9][0-9]{0,9})\.jpg)")
_BAD = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]")
_COVER_LIMIT = 2 * 1024 * 1024


class VNDBError(ValueError):
    def __init__(self, message, status=None, retry_after=None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


def _delay(header):
    if not header:
        return None
    try:
        if header.isdecimal():
            return int(header)
        return max(0, math.ceil(parsedate_to_datetime(header).timestamp() - time.time()))
    except (ValueError, TypeError, OSError, OverflowError):
        return None


class _Site:
    """One serialized HTTP/1.1 connection per fixed HTTPS origin, no redirects."""
    def __init__(self, host):
        self.host = host
        self.lock = threading.Lock()
        self.connection = None
        self.last = 0

    def _close(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def request(self, path, mime, limit, body=None):
        headers = {"User-Agent": "GalWorkbench/0.7.1", "Accept": mime, "Accept-Encoding": "identity"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        with self.lock:
            if time.monotonic() - self.last > 25:
                self._close()
            try:
                if self.connection is None:
                    self.connection = http.client.HTTPSConnection(self.host, timeout=25)
                self.connection.request("GET" if body is None else "POST", path, body=body, headers=headers)
                with self.connection.getresponse() as response:
                    if response.status != 200:
                        wait = _delay(response.getheader("Retry-After"))
                        message = ("VNDB 请求过于频繁，请稍后再试。" if response.status == 429
                                   else f"VNDB 请求未完成（HTTP {response.status}）。")
                        raise VNDBError(message, response.status, wait)
                    kind = response.getheader("Content-Type", "").split(";")[0].strip().lower()
                    length = response.getheader("Content-Length")
                    if kind != mime or response.getheader("Content-Encoding", "identity").lower() != "identity":
                        raise VNDBError("VNDB 返回类型不符。")
                    if length is not None and (not re.fullmatch("[0-9]{1,10}", length) or int(length) > limit):
                        raise VNDBError("VNDB 返回内容过大或长度异常。")
                    data = response.read(limit + 1)
                    if len(data) > limit or (length is not None and len(data) != int(length)):
                        raise VNDBError("VNDB 返回内容过大或不完整。")
                    if response.will_close:
                        self._close()
                    self.last = time.monotonic()
                    return data
            except VNDBError:
                self._close()
                raise
            except (OSError, http.client.HTTPException, ValueError):
                self._close()
                raise VNDBError("VNDB 暂时连接失败，未自动重试。") from None


_API = _Site("api.vndb.org")
_IMAGES = _Site("t.vndb.org")


def _text(value, limit=512):
    if not isinstance(value, str) or len(value) > limit or _BAD.search(value):
        return ""
    return value.strip()


def _names(values, fields=()):
    names = {}
    if isinstance(values, list):
        for value in values[:128]:
            candidates = [value.get(k) for k in fields] if isinstance(value, dict) else [value]
            for name in candidates:
                if clean := _text(name):
                    names[clean] = None
    return list(names)[:128]


def _integer(value, maximum=2_000_000_000):
    return value if type(value) is int and 0 < value <= maximum else None


def _image(value):
    if not isinstance(value, dict):
        return None
    match = _THUMB.fullmatch(value.get("thumbnail")) if isinstance(value.get("thumbnail"), str) else None
    if (not match or value.get("id") != "cv" + match[2] or not _integer(value.get("votecount"))
            or any(type(value.get(k)) not in (int, float) or value[k] != 0 for k in ("sexual", "violence"))):
        return None
    return dict(id=value["id"], thumbnail=match[0], sexual=0, violence=0, votecount=value["votecount"])


def _item(data):
    if not isinstance(data, dict) or not _ID.fullmatch(_text(data.get("id"))) or not _text(data.get("title")):
        raise VNDBError("VNDB 作品编号或标题无效。")
    rating = data.get("rating")
    released = _text(data.get("released"), 10)
    return dict(id=data["id"].strip(), title=_text(data["title"]), alttitle=_text(data.get("alttitle")),
                titles=_names(data.get("titles"), ("title", "latin")),
                developers=_names(data.get("developers"), ("name", "original")),
                aliases=_names(data.get("aliases")),
                released=released if re.fullmatch(r"(?:[0-9]{4}(?:-[0-9]{2}){0,2}|tba)", released) else "",
                rating=float(rating) if type(rating) in (int, float) and 0 <= rating <= 100 else None,
                votecount=_integer(data.get("votecount")) or 0, length=_integer(data.get("length"), 5),
                length_minutes=_integer(data.get("length_minutes"), 10_000_000), image=_image(data.get("image")))


def query(terms: list[str], *, page=1) -> tuple[list[dict], bool]:
    """One Kana POST. Only explicit titles, VN IDs or a single producer ID."""
    if not isinstance(terms, list) or not 1 <= len(terms) <= 100 or not _integer(page, 10000):
        raise VNDBError("请提供 1–100 个检索词和有效页码。")
    values = []
    for term in terms:
        text = _text(term, 300)
        if not text or "\\" in text or re.match(r"^(?:/|[A-Za-z]:/|https?://)", text, re.I):
            raise VNDBError("请仅输入作品名或 VNDB 编号，不要传入路径。")
        if text not in values:
            values.append(text)
    if any(_PRODUCER.fullmatch(v) for v in values):
        if len(values) != 1:
            raise VNDBError("公司编号需要单独检索。")
        filters = ["developer", "=", ["id", "=", values[0]]]
    else:
        parts = [["id" if _ID.fullmatch(s) else "search", "=", s] for s in values]
        filters = parts[0] if len(parts) == 1 else ["or", *parts]
    body = json.dumps(dict(filters=filters, fields=_FIELDS, results=100, page=page),
                      ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    raw = _API.request("/kana/vn", "application/json", 8 * 1024 * 1024, body)
    try:
        reply = json.loads(raw.decode("utf-8"))
        rows, more = reply["results"], reply["more"]
        if not isinstance(rows, list) or len(rows) > 100 or type(more) is not bool:
            raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError):
        raise VNDBError("VNDB 返回的作品列表格式异常。") from None
    return [_item(row) for row in rows], more


def release_cover(identifier, releases):
    """Prefer a digital or front image from one official release of this VN."""
    if not isinstance(identifier, str) or not _ID.fullmatch(identifier) or not isinstance(releases, list):
        return None
    offers = []
    for row in releases:
        if not isinstance(row, dict) or row.get('official') is not True:
            continue
        vns, images = row.get('vns'), row.get('images')
        if (not isinstance(vns, list) or not isinstance(images, list) or
                not re.fullmatch(r'r[1-9][0-9]{0,9}', _text(row.get('id'))) or not any(
                    isinstance(v, dict) and v.get('id') == identifier and v.get('rtype') == 'complete' for v in vns)):
            continue
        for img in images:
            ref = _image(img)
            if (not ref or img.get('type') not in ('dig', 'pkgfront') or img.get('photo') is not False
                    or not (img.get('vn') == identifier or (img.get('vn') is None and len(vns) == 1))):
                continue
            offers.append(((img['type'] == 'dig', ref['votecount']), ref, row['id']))
    if offers:
        _, ref, rid = max(offers, key=lambda v: v[0])
        return dict(image=ref, cover_release=rid)
    return None


def alternate(identifier):
    if not isinstance(identifier, str) or not _ID.fullmatch(identifier):
        raise VNDBError('需要 VNDB 作品编号。')
    filters = ['and', ['vn', '=', ['id', '=', identifier]], ['official', '=', 1],
               ['or', ['image', '=', 'pkgfront'], ['image', '=', 'dig']]]
    fields = ('official,vns.id,vns.rtype,images.type,images.vn,images.photo,images.id,'
              'images.thumbnail,images.sexual,images.violence,images.votecount')
    body = json.dumps(dict(filters=filters, fields=fields, results=100)).encode()
    raw = _API.request('/kana/release', 'application/json', 5 * 1024 * 1024, body)
    obj = json.loads(raw)
    if not isinstance(obj, dict) or not isinstance(obj.get('results'), list):
        raise VNDBError('未取得发行版资料。')
    return release_cover(identifier, obj['results'])


def _reference(item):
    return _image(item.get("image")) if isinstance(item, dict) else None


def _jpeg(data):
    # JPEG signatures alone are insufficient. Limit dimensions before decoding
    # so a small compressed response cannot allocate a huge bitmap.
    if (not isinstance(data, bytes) or not 64 <= len(data) <= _COVER_LIMIT
            or not data.startswith(b"\xff\xd8\xff") or not data.endswith(b"\xff\xd9")):
        raise VNDBError("VNDB 缩略图不是有效的 JPEG。")
    try:
        from PIL import Image
        with Image.open(io.BytesIO(data), formats=["JPEG"]) as img:
            if img.format != "JPEG" or not (1 <= img.width <= 1024 and 1 <= img.height <= 1024):
                raise ValueError
            img.load()
    except ImportError:
        raise VNDBError("当前环境缺少 Pillow，无法校验缩略图。") from None
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise VNDBError("VNDB 缩略图尺寸或格式异常。") from None
    return data


def fetch_cover(item) -> bytes:
    ref = _reference(item)
    if not ref:
        raise VNDBError("没有符合显示条件的 VNDB 缩略图。")
    return _jpeg(_IMAGES.request(_THUMB.fullmatch(ref["thumbnail"])[1], "image/jpeg", _COVER_LIMIT))


_STORE_LOCK = threading.RLock()
_INDEX_LIMIT = 32 * 1024 * 1024


def _safe_path(root, path):
    """Do not open a linked cache directory, index or image."""
    current = root
    for part in ("", *path.relative_to(root).parts):
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            return None
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise VNDBError("VNDB 缓存路径包含链接。")
        if current == path:
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise VNDBError("VNDB 缓存文件类型异常。")
            return info.st_ino, info.st_mtime_ns, info.st_size
        if not stat.S_ISDIR(info.st_mode):
            raise VNDBError("VNDB 缓存目录异常。")
    return None


def _atomic(root, path, raw):
    _safe_path(root, path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{uuid.uuid4().hex}.tmp")
    with tmp.open("xb") as stream:
        try:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        except Exception:
            stream.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _unique(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError
    return obj


def _game(game_id):
    if not _text(game_id, 1024):
        raise VNDBError("游戏编号无效。")
    return game_id


def _record(item, timestamp, fallback="VNDB"):
    result = _item(item)
    if result['image'] and re.fullmatch(r'r[1-9][0-9]{0,9}', _text(item.get('cover_release'))):
        result['cover_release'] = item['cover_release']
    result.update(source=_text(item.get("source"), 128) or fallback,
                  source_url="https://vndb.org/" + result["id"], updated_at=timestamp)
    return result


class Store:
    """All association changes are read-modify-replace under one process lock."""
    def __init__(self, root: Path):
        self._root = Path(root)
        self.root = self._root / "vndb"
        self.path = self.root / "links.json"
        self._items = {}
        self._stamp = None
        self._verified = {}

    def _load(self):
        signature = _safe_path(self._root, self.path)
        if signature == self._stamp:
            return self._items
        records = {}
        if signature is not None:
            if signature[2] > _INDEX_LIMIT:
                raise VNDBError("VNDB 关联文件过大，未覆盖。")
            try:
                data = json.loads(self.path.read_text(encoding="utf-8-sig"), object_pairs_hook=_unique)
                if data["version"] != 1 or not isinstance(data["items"], dict):
                    raise ValueError
                for game_id, item in data["items"].items():
                    stamp = _text(item["updated_at"], 64)
                    datetime.fromisoformat(stamp)
                    records[_game(game_id)] = _record(item, stamp)
            except (ValueError, KeyError, TypeError, RecursionError):
                raise VNDBError("VNDB 关联文件无效，已保留原文件。") from None
        self._items, self._stamp = records, signature
        return records

    def items(self) -> dict:
        with _STORE_LOCK:
            return deepcopy(self._load())

    def get(self, game_id: str) -> dict | None:
        with _STORE_LOCK:
            return deepcopy(self._load().get(_game(game_id)))

    def set(self, game_id: str, item: dict | None):
        _game(game_id)
        with _STORE_LOCK:
            records = self._load().copy()
            stamp = datetime.now(timezone.utc).isoformat(timespec="microseconds")
            if item is None:
                if game_id not in records:
                    return None
                del records[game_id]
            else:
                records[game_id] = _record(item, stamp, records.get(game_id, {}).get("source", "VNDB"))
            data = dict(version=1, updated_at=stamp, items=records)
            raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
            if len(raw) > _INDEX_LIMIT:
                raise VNDBError("VNDB 关联文件过大，未覆盖。")
            _atomic(self._root, self.path, raw)
            self._items, self._stamp = records, _safe_path(self._root, self.path)
            return deepcopy(records.get(game_id))

    def save_cover(self, item, data: bytes) -> Path:
        ref = _reference(item)
        if not ref:
            raise VNDBError("没有符合显示条件的 VNDB 缩略图。")
        path = self.root / "covers" / (ref["id"] + ".jpg")
        _jpeg(data)
        with _STORE_LOCK:
            _atomic(self._root, path, data)
            self._verified[path] = _safe_path(self._root, path)
        return path

    def cover(self, item) -> Path | None:
        ref = _reference(item)
        if not ref:
            return None
        path = self.root / "covers" / (ref["id"] + ".jpg")
        with _STORE_LOCK:
            info = _safe_path(self._root, path)
            if not info or info[2] > _COVER_LIMIT:
                return None
            if self._verified.get(path) != info:
                try:
                    _jpeg(path.read_bytes())
                except VNDBError:
                    return None
                self._verified[path] = info
            return path
