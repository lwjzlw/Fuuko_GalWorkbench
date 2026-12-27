"""Import observed MOON choices. Optionally label them from a dated report.

The old journal records observed choices, not inferred endings or save slots.
Separate segments and gaps in the evidence start independent trees. Dialogue
is accessible only through a separate request for one observed choice.
"""
from __future__ import annotations

from contextlib import closing
from functools import lru_cache
from hashlib import sha256
import json
from pathlib import Path, PureWindowsPath
import re
import sqlite3

import gal_choices
from gal_live_feed import _config, _file, _select, _stamp, _unique
from playthrough_journal import _reset_filter, _time_number


_FOLDER = PureWindowsPath("Key/MOON")
_EXE = _FOLDER / "MOON_chs.exe"
_ERROR = "旧 MOON 记录不可用或正在更新，请稍后重试。"
_ERRORS = (OSError, ValueError, TypeError, AttributeError, IndexError, KeyError,
           sqlite3.Error, RecursionError, OverflowError)


def _bound(entry):
    # Compare registration data lexically. Never resolve a game path or
    # probe the removable drive, including when that drive is connected.
    return (isinstance(entry, dict) and not entry.get("deleted")
            and PureWindowsPath(entry.get("root") or ".") == PureWindowsPath(".")
            and PureWindowsPath(entry.get("path") or "") == _FOLDER
            and PureWindowsPath(entry.get("launch_exe") or "") == _EXE)


def _path(service, game_id):
    if not isinstance(game_id, str) or not game_id or not _bound(service.get_game(game_id)):
        raise ValueError
    games = service.library()["games"]
    if [key for key, game in games.items() if _bound(game)] != [game_id]:
        raise ValueError
    return Path(service.tools) / "game_analysis/MOON/resources/journey/playthrough.sqlite3"


def _setup(db):
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA trusted_schema=OFF")
    if hasattr(db, "setlimit"):
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 2_000_000)
    db.set_progress_handler(lambda: 1, 20_000_000)
    _select(db, "events")  # Verify table types and exact metadata.game_id.
    names = db.execute("""SELECT name FROM sqlite_master WHERE type='table'
                           AND name IN ('segments','captures')
                           AND sql NOT LIKE 'CREATE VIRTUAL TABLE%'""").fetchall()
    if len(names) != 2:
        raise ValueError
    resets = db.execute("SELECT value FROM metadata WHERE key='reset_cutoff'").fetchall()
    scope = ""
    if resets:
        if len(resets) != 1:
            raise ValueError
        cutoff = json.loads(resets[0][0], object_pairs_hook=_unique)
        if (not isinstance(cutoff, dict) or _time_number(cutoff.get("captured")) is None
                or not isinstance(cutoff.get("source_cutoffs", {}), dict)
                or not isinstance(cutoff.get("excluded_sources", {}), dict)):
            raise ValueError
        scope = [cutoff.get("generation"), cutoff.get("reset_at"), cutoff["captured"]]

    def visible(captured, source):
        return int(not resets or _reset_filter({"captured": captured}, source, cutoff) is None)

    db.create_function("post_reset", 2, visible)
    return scope


# Require both the initial and the latest observations to be in scope.
# No dialogue bodies, annotations, checkpoint snapshots or branch matches
# appear in the result. Keep eligible dialogue ordinals solely to detect gaps.
_ELIGIBLE = """
WITH observed AS (
    SELECT e.id, e.segment_id, e.ordinal, e.kind, f.source_id,
           CASE WHEN e.kind='choice' AND json_valid(e.payload_json)
                THEN CASE WHEN json_type(e.payload_json,'$.choices')='array'
                     THEN json_extract(e.payload_json,'$.choices') END END AS options
    FROM events e JOIN segments s ON s.id=e.segment_id
    JOIN captures f ON f.id=e.first_capture_id AND f.segment_id=e.segment_id
    JOIN captures l ON l.id=e.last_capture_id AND l.segment_id=e.segment_id
    WHERE e.existing_cache=0 AND e.kind IN ('dialogue','text','choice')
      AND f.status IN ('live','ready') AND l.status IN ('live','ready')
      AND post_reset(f.captured,f.source_id) AND post_reset(l.captured,l.source_id)
), valid AS (
    SELECT * FROM observed WHERE kind!='choice' OR (
        json_valid(options) AND json_type(options)='array'
        AND json_array_length(options) BETWEEN 2 AND 32
        AND NOT EXISTS (
            SELECT 1 FROM json_each(options) o WHERE CASE WHEN o.type='object' THEN
                json_type(o.value,'$.text') IS NOT 'text'
                OR length(trim(json_extract(o.value,'$.text'))) NOT BETWEEN 1 AND 300
                OR coalesce(json_type(o.value,'$.selected'),'false') NOT IN ('true','false')
            ELSE 1 END
        )
        AND (SELECT count(*) FROM json_each(options) o
             WHERE json_type(o.value,'$.selected')='true') <= 1
    )
)
"""


def _node_key(scope, source, sid, event, ordinal):
    # Reset can reuse event and segment IDs. Keep this identical for import
    # and recall, independent of mutable labels or notes.
    identity = json.dumps(["moon", scope, source, sid, event, ordinal])
    return sha256(identity.encode()).hexdigest()[:16]


def _nodes(db, scope):
    nodes = []
    segment = previous = None
    parent = via = None
    for event, sid, ordinal, kind, source, options in db.execute(
            _ELIGIBLE + "SELECT * FROM valid ORDER BY segment_id,ordinal"):
        if sid != segment:
            segment, previous, number = sid, None, 0
        if previous is None or ordinal != previous + 1:
            parent = via = None
        previous = ordinal
        if kind != "choice":
            continue
        items = json.loads(options, object_pairs_hook=_unique)
        group = gal_choices.journal(items)
        if not group:
            raise ValueError
        labels, index = group
        number += 1
        key = _node_key(scope, source, sid, event, ordinal)
        nodes.append(dict(title=f"MOON · 片段 {sid} · 选择 {number}", kind="choice",
                          options=labels, index=index, save="", note="", source_key=key,
                          parent=parent, via=via))
        parent, via = (key, index) if index is not None else (None, None)
        if len(nodes) > 10000:
            raise ValueError
    return nodes


def _recall(db, scope, key):
    # Resolve the opaque reference from eligible identities only. A stale
    # key after a reset cannot be replaced by a label or ordinal match.
    identities = db.execute(_ELIGIBLE + """
        SELECT v.source_id,v.segment_id,v.id,v.ordinal,e.first_capture_id
        FROM valid v JOIN events e ON e.id=v.id WHERE v.kind='choice'""")
    matches = [(sid, event, ordinal, capture) for source, sid, event, ordinal, capture in identities
               if _node_key(scope, source, sid, event, ordinal) == key]
    if len(matches) != 1:
        raise ValueError
    sid, anchor, expected, ceiling = matches[0]
    rows = []
    # Walk backwards without skipping a hole. Earlier choices can only be
    # crossed when their selection was already confirmed at this point.
    prior = db.execute(_ELIGIBLE + """
        SELECT v.ordinal,v.id,v.kind,
               EXISTS(SELECT 1 FROM json_each(v.options) o
                      WHERE json_type(o.value,'$.selected')='true')
        FROM valid v JOIN events e ON e.id=v.id
        WHERE v.segment_id=? AND v.ordinal<? AND v.id<?
          AND e.first_capture_id<=e.last_capture_id AND e.last_capture_id<=?
        ORDER BY v.ordinal DESC""", (sid, expected, anchor, ceiling))
    for ordinal, event, kind, selected in prior:
        if ordinal != expected-1:
            break
        expected = ordinal
        if kind == "choice":
            if not selected:
                break
            continue
        pair = db.execute("""
            SELECT coalesce(json_extract(payload_json,'$.speaker'),''),
                   json_extract(payload_json,'$.text')
            FROM events WHERE id=? AND json_valid(payload_json)
              AND coalesce(json_extract(payload_json,'$.kind'),kind)=kind
              AND json_type(payload_json,'$.text')='text'
              AND coalesce(json_array_length(payload_json,'$.choices'),0)=0
              AND coalesce(json_extract(payload_json,'$.empty'),0)=0""", (event,)).fetchone()
        if not pair:
            break
        speaker, text = pair
        if (not isinstance(speaker,str) or len(speaker)>128 or not text.strip()
                or len(text)>4000 or re.search(r"[\x00\ud800-\udfff]",speaker+text)):
            break
        rows.append(dict(speaker=speaker, text=text))
        if len(rows) == 6:
            break
    rows.reverse()
    return dict(rows=rows, message=(f"选择前的 {len(rows)} 句原文" if rows
                                   else "这个选择前没有可确认的连续对白。"))


def _read(service, game_id, *, count_only, source_key=None):
    path = _path(service, game_id)
    before = _stamp(path)
    uri = path.as_uri() + "?mode=ro&immutable=1"
    with closing(sqlite3.connect(uri, uri=True, timeout=.05)) as db:
        scope = _setup(db)
        if source_key is not None:
            result = _recall(db, scope, source_key)
        elif count_only:
            result = db.execute(_ELIGIBLE + "SELECT count(*) FROM valid WHERE kind='choice'").fetchone()[0]
            if result > 10000:
                raise ValueError
        else:
            result = _nodes(db, scope)
    if _stamp(path) != before:
        raise ValueError
    return result


def preview(service, game_id) -> dict:
    """An aggregate, with no option text, before the user's import action."""
    try:
        count = _read(service, game_id, count_only=True)
    except _ERRORS:
        return dict(available=False, count=0, message=_ERROR)
    message = (f"旧 MOON 记录中有 {count} 个已见选择点。只接入已记录的选项和选择。"
               if count else "未找到可接入的 MOON 选择记录。")
    return dict(available=bool(count), count=count, message=message)


def entries(service, game_id) -> list[dict]:
    """Called only by the approved import action. Recheck binding and snapshot."""
    try:
        return _read(service, game_id, count_only=False)
    except _ERRORS:
        raise ValueError(_ERROR) from None


def recall(service, game_id, source_key) -> dict:
    """Return up to six immediately preceding lines, never an option or outcome."""
    try:
        if not isinstance(source_key, str) or not re.fullmatch("[0-9a-f]{16}", source_key):
            raise ValueError
        return _read(service, game_id, count_only=False, source_key=source_key)
    except _ERRORS:
        raise ValueError("无法确认这条旧 MOON 记录，请刷新后再试。") from None


_REPORT = "2026-09-13_choice_catalog.json"
_LIMIT = 8 * 1024 * 1024


def _report_version(path):
    info = _file(path)  # Local regular file, no linked parents or hard links.
    if not 0 < info.st_size <= _LIMIT:
        raise ValueError
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _ordered_key(labels):
    # Deliberately no whitespace folding, normalization, sorting or fuzzy
    # matching. Do not retain any unseen option text in the cached index.
    if not 2 <= len(labels) <= 32 or any(not isinstance(s, str) or not s.strip() for s in labels):
        raise ValueError
    return sha256(json.dumps(labels, ensure_ascii=False).encode()).digest()


@lru_cache(maxsize=2)
def _signal_index(path, version):
    # Treat fields holding script paths or free text as inert. Never use them
    # to open a second file or to construct any message returned to the UI.
    report = _config(path, _LIMIT)
    groups = report["groups"]
    if not isinstance(groups, list) or len(groups) > 10000:
        raise ValueError
    index = {}
    for group in groups:
        items = group["options"]
        if not isinstance(items, list):
            raise ValueError
        key = _ordered_key([item["text"] for item in items])
        if key in index:
            index[key] = None
            continue
        reason = "没有足够证据确认各选项紧接着通往哪里。"
        if group.get("classification") == "navigation":
            reason = "这是方向菜单，移动也可能触发事件。"
        elif all(type(item.get("target_offset")) is int and item["target_offset"] >= 0
                 and item.get("target_confidence") in ("verified_local_dispatch", "verified_shared_continuation")
                 for item in items):
            if len({item["target_offset"] for item in items}) == 1:
                reason = "各选项紧接着进入同一处，仍可能留下不同状态。"
            else:
                reason = "至少两个选项紧接着进入不同位置，之后仍可能汇合。"
        index[key] = "据 2026-09-13 版旧报告，" + reason + "无法据此判定长程影响。"
    if _report_version(path) != version:
        raise ValueError
    return index


def signals(service, game_id, nodes) -> dict[int, dict]:
    """Return local-dispatch clues only for unambiguous, imported MOON nodes."""
    try:
        eligible = [n for n in nodes if isinstance(n, dict) and n.get("origin") == "moon"
                    and n.get("kind", "choice") == "choice" and type(n.get("id")) is int
                    and isinstance(n.get("options"), list) and n["options"]]
        if not eligible:
            return {}
        path = _path(service, game_id).parents[2] / "reports" / _REPORT
        index = _signal_index(path, _report_version(path))
        result = {}
        for node in eligible:
            if not 2 <= len(node["options"]) <= 32:
                continue
            reason = index.get(_ordered_key(node["options"]))
            if reason:
                result[node["id"]] = dict(kind="unknown", source="MOON 旧分析",
                                          confidence="线索", reason=reason)
        return result
    except _ERRORS:
        return {}
