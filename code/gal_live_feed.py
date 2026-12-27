"""Optional, read-only tails of an existing, unambiguously identified journal.

Construct once before launch, and again on resume. Never retry a lost baseline
or look up a record by game title, engine executable name or translated text.
"""
from __future__ import annotations

from contextlib import closing
from itertools import chain
import json
from pathlib import Path
import re
import sqlite3
import stat

import gal_choices
import reading_sources as sources


_UID = re.compile(r"\d+\.\d+_[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}", re.I)
_ERRORS = (OSError, ValueError, TypeError, IndexError, KeyError, sqlite3.Error, RecursionError, OverflowError)


def _file(path: Path):
    if not sources._local(path):
        raise ValueError
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise ValueError
    return info


def _unique(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError
    return obj


def _config(path: Path, limit: int):
    before = _file(path)
    if before.st_size > limit:
        raise ValueError
    with path.open("rb") as f:
        raw = f.read(limit + 1)
    after = _file(path)
    if (len(raw) != before.st_size or after.st_size != before.st_size
            or before.st_ino != after.st_ino or before.st_mtime_ns != after.st_mtime_ns):
        raise ValueError
    return json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)


def _binding(tools: Path, exe: Path):
    if not sources._local(tools) or not sources._local(exe) or exe.suffix.casefold() != ".exe":
        raise ValueError
    if len(exe.parents) >= 3:
        root = exe.parents[2]
        if exe == root / "Key/MOON/MOON_chs.exe":
            location = _config(tools / "resources/library_location.json", 65536)
            if isinstance(location, dict) and Path(location["library_root"]) == root:
                path = tools / "game_analysis/MOON/resources/journey/playthrough.sqlite3"
                if sources._local(path) and path.is_file():
                    return path, "events"

    luna = sources._luna_dir(tools)
    meta = _config(luna / "userconfig/savegamedata_5.3.1.json", 10_000_000)
    if not isinstance(meta, list) or not isinstance(meta[1], dict):
        raise ValueError
    # Compare lexically, without probing the other registered games.
    keys = [uid for uid, obj in meta[1].items() if isinstance(obj, dict)
            and isinstance(obj.get("gamepath"), str) and Path(obj["gamepath"]) == exe]
    if len(keys) != 1 or not _UID.fullmatch(keys[0]):
        raise ValueError
    folder = luna / "cache/translation_record"
    if not sources._local(folder):
        raise ValueError
    suffix = "_" + keys[0].casefold() + ".sqlite"
    matches = [p for p in folder.iterdir() if p.name.casefold().endswith(suffix)]
    if len(matches) != 1:
        raise ValueError
    return matches[0], "artificialtrans"


def _stamp(path):
    info = _file(path)
    for suffix in ("-wal", "-journal", "-shm"):
        side = path.with_name(path.name + suffix)
        try:
            if _file(side).st_size and suffix != "-shm":
                raise ValueError
        except FileNotFoundError:
            pass
    return (info.st_dev, info.st_ino, getattr(info, "st_birthtime_ns", 0)), info.st_size, info.st_mtime_ns


def _select(db, table):
    for name in (("events", "metadata") if table == "events" else (table,)):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=? "
                          "AND sql NOT LIKE 'CREATE VIRTUAL TABLE%'", (name,)).fetchone():
            raise ValueError
    fields = {r[1]: r for r in db.execute(f"PRAGMA table_info({table})")}
    if fields["id"][2].upper() != "INTEGER" or [key for key, row in fields.items() if row[5]] != ["id"]:
        raise ValueError
    if table == "events":
        if not {"kind", "payload_json", "existing_cache"} <= fields.keys():
            raise ValueError
        if db.execute("SELECT value FROM metadata WHERE key='game_id'").fetchall() != [("moon",)]:
            raise ValueError
        return ("SELECT kind,payload_json,id FROM events WHERE id>? AND id<=? AND existing_cache=0 "
                "AND kind IN ('dialogue','text','choice') ORDER BY id")
    if "source" not in fields:
        raise ValueError
    original = "COALESCE(NULLIF(origin,''),source)" if "origin" in fields else "source"
    return f"SELECT '',{original} FROM artificialtrans WHERE id>? AND id<=? ORDER BY id"


def _revision_id(db):
    # Older read-only journals have no revision table. Never inspect old text
    # to establish a baseline, even when a choice is still pending.
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='event_revisions' "
                      "AND sql NOT LIKE 'CREATE VIRTUAL TABLE%'").fetchone():
        return 0
    fields = {r[1]: r for r in db.execute("PRAGMA table_info(event_revisions)")}
    if (not {"id", "reason", "event_id", "payload_json"} <= fields.keys()
            or fields["id"][2].upper() != "INTEGER" or fields["id"][5] != 1):
        raise ValueError
    return db.execute("SELECT MAX(id) FROM event_revisions").fetchone()[0] or 0


def _pairs(rows, choices=None, choice_ids=None):
    offset = 0
    for kind, value, *event in rows:
        if not isinstance(value, str):
            continue
        speaker, text = "", value
        if kind:
            obj = json.loads(value, object_pairs_hook=_unique)
            if not isinstance(obj, dict):
                continue
            if kind == "choice":
                items = obj.get("choices")
                if not isinstance(items, list):
                    continue
                group = gal_choices.journal(items)
                if choices is not None and group:
                    options, selected = group
                    choices.append(dict(offset=offset, options=options, selected=selected))
                    if choice_ids is not None:
                        choice_ids.append(event[0] if event else None)
                chosen = [item.get("text") for item in items
                          if isinstance(item, dict) and item.get("selected") is True]
                if len(chosen) != 1:
                    continue
                text = chosen[0]
            else:
                speaker, text = obj.get("speaker", ""), obj.get("text")
        elif match := sources._DIALOGUE.fullmatch(text):
            speaker, text = match.groups()
        if (isinstance(speaker, str) and len(speaker) <= 128 and isinstance(text, str)
                and text.strip() and len(text) <= 4000 and "\0" not in speaker + text):
            yield speaker, text
            offset += 1


class Feed:
    """One polling consumer. With no safe continuation, yield nothing."""

    def __init__(self, tools: Path, exe: Path):
        self._last = None
        self.choices = []
        self.proofs = []
        try:
            self._tools, self._exe = Path(tools), Path(exe)
            self._path, self._table = _binding(self._tools, self._exe)
            self._read()  # ID only, never select old payloads.
        except _ERRORS:
            self._last = None

    def _read(self):
        path = self._path
        before = _stamp(path)
        if self._last is not None and before[0] != self._identity:
            raise ValueError
        # mode=ro alone may create WAL/SHM files. Use only stable images with
        # no pending transaction, and discard results if the image changed.
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=.05)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            db.set_progress_handler(lambda: 1, 50000)
            query = _select(db, self._table)
            high = db.execute(f"SELECT MAX(id) FROM {self._table}").fetchone()[0] or 0
            revision = _revision_id(db) if self._table == "events" else 0
            result, choices, proofs = [], [], []
            if self._last is None:
                self._baseline = high
            elif high != self._last or revision != self._revision:
                if (not 0 <= high-self._last <= 64 or not 0 <= revision-self._revision <= 64
                        or _binding(self._tools, self._exe) != (path, self._table)):
                    raise ValueError
                if hasattr(db, "setlimit"):
                    db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 131072)
                revised = ()
                if revision > self._revision:
                    # MOON can finalize a pending choice in place. Only accept
                    # a new, explicitly logged confirmation on a post-baseline
                    # event already seen. New events below carry their final
                    # payload and must not be double-counted.
                    revised = db.execute("""
                        SELECT e.kind,r.payload_json,e.id FROM event_revisions r
                        JOIN events e ON e.id=r.event_id
                        WHERE r.id>? AND r.id<=? AND r.reason='choice_selected'
                          AND r.event_id>? AND r.event_id<=? AND e.kind='choice'
                          AND e.existing_cache=0 AND e.payload_json=r.payload_json
                        ORDER BY r.id""", (self._revision, revision, self._baseline, self._last))
                ids = []
                result = list(_pairs(chain(revised, db.execute(query, (self._last, high))), choices, ids))
                if ids:
                    # Legacy journals without reliable capture provenance can
                    # still suggest a menu, but cannot create a visited edge.
                    try:
                        import gal_auto_routes
                        proofs = gal_auto_routes.proofs(db, self._baseline, ids, choices)
                    except (*_ERRORS, ImportError):
                        proofs = []
        if before != _stamp(path):
            raise ValueError
        self._last, self._identity = high, before[0]
        self._revision, self.choices = revision, choices
        self.proofs = proofs
        return result

    def poll(self) -> list[tuple[str, str]]:
        """Refresh choices. Their offset counts preceding returned text pairs."""
        self.choices = []
        self.proofs = []
        if self._last is not None:
            try:
                return self._read()
            except _ERRORS:
                self._last = None
        return []
