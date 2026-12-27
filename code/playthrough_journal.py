"""Persist observed playthroughs without treating static scripts as played events.

This module only consumes snapshots/catalog dictionaries and writes its own SQLite
database. It never accesses game processes, saves, or executable files.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import threading
import unicodedata


SCHEMA_VERSION = 1
LIMITATIONS = [
    "首次接入只能恢复当时缓存中的近100屏；更早且未采集的剧情未知。",
    "记录证明对白或选项曾出现在实际游戏历史中，不证明玩家逐字阅读，也不等于通关率。",
    "缓存回退、进程变化或无法对齐时另开片段；片段之间的路线连接和主线影响未自动推断。",
    "采集间隔内若整段缓存被相同内容完全替换且没有可区分身份，无法恢复未观测到的重复或分支。",
]
REASONS = {
    "reset_resume": "清空后开始的新记录",
    "initial_capture": "首次接入时的既有缓存",
    "process_changed": "游戏进程变化",
    "cache_rollback": "缓存缩短或回退",
    "backlog_divergence": "缓存内容发生分歧",
    "backlog_identity_changed": "缓存节点身份变化",
    "overlap_lost": "与上次缓存无法连续对齐",
}


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _canonical(text: str) -> str:
    # Keep original punctuation/full-width glyphs: NFKC can change character counts.
    return "".join(text.split())


def _characters(text: str) -> int:
    return len("".join(text.split()))


def _time_number(value: str):
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except (ValueError, TypeError, OverflowError):
        return None


def _normalize_history(snapshot: dict) -> list[dict]:
    history = snapshot.get("history", [])
    if not isinstance(history, list) or len(history) > 1000:
        raise ValueError("history 必须是至多1000项的列表。")
    result = []
    for original in history:
        if not isinstance(original, dict) or not isinstance(original.get("text", ""), str):
            raise ValueError("历史条目必须包含文本字符串。")
        item = json.loads(_json(original))
        item["text"] = item.get("text", "")
        item["kind"] = item.get("kind", "dialogue")
        if not isinstance(item["kind"], str):
            raise ValueError("历史条目的 kind 无效。")
        choices = item.get("choices", [])
        if not isinstance(choices, list):
            raise ValueError("choices 必须是列表。")
        for option in choices:
            if (not isinstance(option, dict) or not isinstance(option.get("text"), str)
                    or type(option.get("selected", False)) is not bool):
                raise ValueError("选项必须包含 text 字符串和 selected 布尔值。")
        item["choices"] = choices
        result.append(item)
    return result


def _choice_signature(item: dict):
    return tuple((choice["text"], bool(choice.get("selected"))) for choice in item.get("choices", []))


def _semantic_equal(old: dict, new: dict) -> bool:
    if old.get("kind") != new.get("kind"):
        return False
    if old.get("kind") == "choice":
        return _choice_signature(old) == _choice_signature(new)
    return old.get("text", "") == new.get("text", "")


def _compatible(old: dict, new: dict, evolving_tail: bool = False) -> bool:
    old_address, new_address = old.get("memory_address"), new.get("memory_address")
    if old_address is not None and new_address is not None and old_address != new_address:
        return False
    if _semantic_equal(old, new):
        return True
    if (evolving_tail and old.get("kind") == "dialogue"
            and not old.get("text", "") and not old.get("choices")):
        # MOON allocates an empty tail before committing the selected menu into
        # that same node. Only the previous tail may complete across these kinds;
        # changing an already selected option remains a genuine divergence.
        return (old_address is not None and old_address == new_address
                and new.get("kind") in {"dialogue", "choice"})
    if not evolving_tail or old.get("kind") != new.get("kind"):
        return False
    if old.get("kind") == "choice":
        before, after = _choice_signature(old), _choice_signature(new)
        return (len(before) == len(after) and [p[0] for p in before] == [p[0] for p in after]
                and not any(selected for _, selected in before) and any(selected for _, selected in after))
    return new.get("text", "").startswith(old.get("text", ""))


def _overlap(previous: list[dict], current: list[dict]) -> int:
    for length in range(min(len(previous), len(current)), 0, -1):
        start = len(previous) - length
        if all(_compatible(previous[start + i], current[i], start + i == len(previous) - 1)
               for i in range(length)):
            return length
    return 0


def _shared_prefix(previous: list[dict], current: list[dict], event_ids: list[int]) -> list[int]:
    """Find unambiguous earlier cache context, never a global text deduplication."""
    candidates = []
    for start in range(len(previous)):
        length = 0
        while (start + length < len(previous) and length < len(current)
               and _semantic_equal(previous[start + length], current[length])):
            length += 1
        if length:
            candidates.append((length, start))
    if not candidates:
        return []
    best = max(length for length, _ in candidates)
    winners = [start for length, start in candidates if length == best]
    if len(winners) != 1:
        return []
    start = winners[0]
    return event_ids[start:start + best]


def _content(item: dict) -> dict:
    # Ring-buffer indices and allocation metadata are evidence, not new dialogue.
    return {key: value for key, value in item.items() if key not in {
        "index", "offset", "memory_address", "empty", "source",
    }}


def _source_sequence(source_id: str):
    prefix, separator, sequence = source_id.rpartition(":")
    return (prefix, int(sequence)) if separator and sequence.isdecimal() else (None, None)


def _spool_sequence(snapshot: dict):
    path, sequence = snapshot.get("spool_path"), snapshot.get("spool_seq")
    if isinstance(path, str) and path and type(sequence) is int and sequence >= 0:
        return "spool:" + path.replace("\\", "/").rsplit("/", 1)[-1], sequence
    return None, None


def _reset_filter(snapshot: dict, source_id: str, cutoff: dict) -> str | None:
    if source_id in cutoff.get("excluded_sources", {}):
        return "before_reset_boundary"
    prefix, sequence = _source_sequence(source_id)
    sequences = cutoff.get("source_cutoffs", {})
    if prefix not in sequences:
        prefix, sequence = _spool_sequence(snapshot)
    if prefix in sequences:
        # A collector can emit several distinct records in the same millisecond.
        return "before_reset_boundary" if sequence <= sequences[prefix] else None
    captured = _time_number(snapshot.get("captured") or snapshot.get("updated"))
    if captured is None:
        return "capture_time_required_after_reset"
    return "before_reset_boundary" if captured <= _time_number(cutoff["captured"]) else None


def _baseline_completed(old: dict, new: dict) -> bool:
    """Count a newly filled allocation or a newly confirmed baseline choice."""
    if old.get("kind") == "dialogue" and not old.get("text") and not old.get("choices"):
        return bool(new.get("text") or new.get("choices"))
    return (old.get("kind") == new.get("kind") == "choice"
            and not any(option.get("selected") for option in old.get("choices", []))
            and any(option.get("selected") for option in new.get("choices", [])))


def _refs(item: dict) -> list[dict]:
    result = []
    matches = item.get("matches", [])
    if not isinstance(matches, list):
        matches = []
    for match in matches:
        if isinstance(match, dict) and match.get("script") and match.get("line_id") is not None:
            ref = {"script": str(match["script"]).upper(), "line_id": str(match["line_id"])}
            if match.get("offset") is not None:
                ref["offset"] = match["offset"]
            if ref not in result:
                result.append(ref)
    if not result and item.get("script") and item.get("line_id") is not None:
        result.append({"script": str(item["script"]).upper(), "line_id": str(item["line_id"])})
    return result


def _category(item: dict) -> str:
    labels = [unicodedata.normalize("NFKC", option["text"]).strip(" \t\r\n。.!！?？…")
              for option in item.get("choices", [])]
    direction = re.compile(r"^(?:向|往)?(?:上|下|左|右|东|西|南|北|前|后)(?:边|方|面|走|移动)?$")
    menu = {"调查", "观察", "查看", "移动", "返回", "离开", "前进", "后退", "结束调查",
            "调查周围", "调查附近", "观察周围", "看看周围", "离开这里", "结束", "不做什么"}
    if labels and all(label in menu or direction.fullmatch(label) for label in labels):
        return "navigation"
    # MOON's location menus include a compass arrow, a destination, investigation,
    # and disabled directions. Require their explicit UI syntax and a majority
    # of enabled directional entries, rather than guessing from words like 东.
    compass = re.compile(r"^\[[↑↓←→]\](?:上|下|左|右|东|西|南|北)\s*:.+$")
    disabled = re.compile(r"^\[[―—–-]\][―—–-]:[―—–-]$")
    active = [label for label in labels if not disabled.fullmatch(label)]
    directions = sum(bool(compass.fullmatch(label) or direction.fullmatch(label)) for label in active)
    supported = all(label in menu or compass.fullmatch(label) or direction.fullmatch(label) for label in active)
    return "navigation" if supported and directions >= 2 and directions * 2 > len(active) else "unknown"


class Journal:
    def __init__(self, db: Path | str, catalog: dict, game_id: str = "moon"):
        self.path = Path(db)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.game_id = str(game_id)
        self.catalog = catalog
        self.lock = threading.RLock()
        self._db = sqlite3.connect(str(self.path), timeout=30, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA foreign_keys=ON")
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA busy_timeout=30000")
        self._db.executescript("""
            CREATE TABLE IF NOT EXISTS metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS captures(
                id INTEGER PRIMARY KEY,source_id TEXT NOT NULL UNIQUE,digest TEXT NOT NULL,
                captured TEXT NOT NULL,pid TEXT,helper_pid TEXT,status TEXT NOT NULL,
                segment_id INTEGER,result_json TEXT NOT NULL DEFAULT '{}');
            CREATE TABLE IF NOT EXISTS segments(
                id INTEGER PRIMARY KEY,reason TEXT NOT NULL,parent_segment_id INTEGER,
                branch_event_id INTEGER,started_at TEXT NOT NULL,start_capture_id INTEGER NOT NULL,
                previous_segment_id INTEGER);
            CREATE TABLE IF NOT EXISTS events(
                id INTEGER PRIMARY KEY,segment_id INTEGER NOT NULL REFERENCES segments(id),
                ordinal INTEGER NOT NULL,kind TEXT NOT NULL,initial_json TEXT NOT NULL,payload_json TEXT NOT NULL,
                existing_cache INTEGER NOT NULL,first_capture_id INTEGER NOT NULL REFERENCES captures(id),
                last_capture_id INTEGER NOT NULL REFERENCES captures(id),first_observed TEXT NOT NULL,
                UNIQUE(segment_id,ordinal));
            CREATE TABLE IF NOT EXISTS event_revisions(
                id INTEGER PRIMARY KEY,event_id INTEGER NOT NULL REFERENCES events(id),
                capture_id INTEGER NOT NULL REFERENCES captures(id),reason TEXT NOT NULL,payload_json TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS annotations(
                node_id TEXT PRIMARY KEY,category TEXT,note TEXT NOT NULL DEFAULT '',
                mainline_impact TEXT NOT NULL DEFAULT 'unknown',updated TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS annotation_revisions(
                id INTEGER PRIMARY KEY,node_id TEXT NOT NULL,payload_json TEXT NOT NULL,updated TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS checkpoint(id INTEGER PRIMARY KEY CHECK(id=1),payload_json TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS event_segment_order ON events(segment_id,ordinal);
        """)
        columns = {row[1] for row in self._db.execute("PRAGMA table_info(segments)")}
        if "previous_segment_id" not in columns:
            self._db.execute("ALTER TABLE segments ADD COLUMN previous_segment_id INTEGER")
        existing = self._db.execute("SELECT value FROM metadata WHERE key='game_id'").fetchone()
        if existing and existing["value"] != self.game_id:
            self._db.close()
            raise ValueError("日志数据库属于另一游戏，不能混合导入。")
        with self._db:
            self._db.execute("INSERT OR IGNORE INTO metadata VALUES('game_id',?)", (self.game_id,))
            self._db.execute("INSERT OR IGNORE INTO metadata VALUES('schema_version',?)", (str(SCHEMA_VERSION),))
            self._db.execute("INSERT OR IGNORE INTO metadata VALUES('revision','0')")
        self._texts, self._positions = self._catalog_index(catalog)

    @staticmethod
    def _catalog_index(catalog: dict):
        texts, positions = set(), {}
        for script in catalog.get("scripts", []):
            script_id = str(script.get("id") or script.get("name") or "").upper()
            for line in script.get("lines", []):
                if line.get("kind", "dialogue") not in {"dialogue", "text"}:
                    continue
                text = _canonical(str(line.get("text", "")))
                if not text:
                    continue
                line_id = str(line.get("id") or line.get("line_id") or f"{int(line.get('offset', 0)):08x}")
                texts.add(text)
                positions[(script_id, line_id)] = text
        return texts, positions

    @contextmanager
    def _write(self):
        with self.lock, self._db:
            self._db.execute("BEGIN IMMEDIATE")
            yield

    def _revision(self) -> int:
        return int(self._db.execute("SELECT value FROM metadata WHERE key='revision'").fetchone()[0])

    def _bump_revision(self) -> int:
        self._db.execute("UPDATE metadata SET value=CAST(value AS INTEGER)+1 WHERE key='revision'")
        return self._revision()

    def _checkpoint(self):
        row = self._db.execute("SELECT payload_json FROM checkpoint WHERE id=1").fetchone()
        return json.loads(row[0]) if row else None

    def _reset_cutoff(self):
        row = self._db.execute("SELECT value FROM metadata WHERE key='reset_cutoff'").fetchone()
        return json.loads(row[0]) if row else None

    def reset(self, baseline_snapshot: dict, *, backup_path: Path | str,
              source_id: str | None = None, source_cutoffs: dict[str, int] | None = None) -> dict:
        """Back up, clear the journal, and exclude the supplied baseline persistently.

        Pause the recorder's ingestion while resetting; the chosen baseline may
        be earlier, and the game and collector need not stop. Replay persisted input:
        records newer than the boundary will be restored, older ones are ignored.
        ``source_cutoffs`` maps a source prefix (e.g. ``spool:file.events.jsonl``)
        to its last excluded sequence. The baseline's spool path/seq are automatic.
        Only this database is changed; the caller owns collector synchronization.
        """
        if not isinstance(baseline_snapshot, dict):
            raise ValueError("重置需要当前已完成的游戏快照。")
        history = _normalize_history(baseline_snapshot)
        captured = baseline_snapshot.get("captured") or baseline_snapshot.get("updated")
        if (_time_number(captured) is None or baseline_snapshot.get("status", "live") not in {"live", "ready"}
                or baseline_snapshot.get("stopped") or baseline_snapshot.get("reader_status") == "updating"
                or baseline_snapshot.get("partial_tail") or baseline_snapshot.get("snapshot_complete") is False):
            raise ValueError("重置基线必须是带有效采集时间的完整活动快照。")
        if source_id is not None and (not isinstance(source_id, str) or not source_id.strip()):
            raise ValueError("基线 source_id 必须是非空字符串。")
        sequences = dict(source_cutoffs or {})
        if any(not isinstance(key, str) or not key or type(value) is not int or value < 0
               for key, value in sequences.items()):
            raise ValueError("source_cutoffs 必须将非空来源前缀映射到非负整数序号。")
        prefix, sequence = _spool_sequence(baseline_snapshot)
        if prefix:
            if prefix in sequences and sequences[prefix] != sequence:
                raise ValueError("快照与 source_cutoffs 的采集截止序号不一致。")
            sequences[prefix] = sequence
        source_prefix, source_sequence = _source_sequence(source_id or "")
        if source_prefix:
            if source_prefix in sequences and sequences[source_prefix] != source_sequence:
                raise ValueError("基线 source_id 与采集截止序号不一致。")
            sequences[source_prefix] = source_sequence
        backup = Path(backup_path).resolve()
        if backup == self.path.resolve():
            raise ValueError("备份必须使用另一条尚不存在的路径。")
        with self._write():
            previous = self._reset_cutoff()
            if previous and _time_number(captured) < _time_number(previous["captured"]):
                raise ValueError("新的清空基线不能早于上次清空基线。")
            cutoff = {"captured": captured, "source_cutoffs": sequences, "excluded_sources": {},
                      "reset_at": _now(), "generation": (previous or {}).get("generation", 0) + 1,
                      "baseline_count": len(history), "backup_path": str(backup)}
            if previous:
                cutoff["excluded_sources"].update(previous.get("excluded_sources", {}))
                for key, value in previous.get("source_cutoffs", {}).items():
                    cutoff["source_cutoffs"][key] = max(value, cutoff["source_cutoffs"].get(key, value))
            # Retain only identities at/before the requested boundary, not later
            # captures that arrived while the user was waiting for deployment.
            for row in self._db.execute("SELECT source_id,captured FROM captures"):
                if _reset_filter({"captured": row["captured"]}, row["source_id"], cutoff):
                    cutoff["excluded_sources"][row["source_id"]] = True
            if source_id:
                cutoff["excluded_sources"][source_id] = True

            # A second read connection sees the exact committed pre-reset state
            # while BEGIN IMMEDIATE prevents another writer from moving it. Using
            # this writer connection's backup() inside its transaction would hang.
            backup.parent.mkdir(parents=True, exist_ok=True)
            with backup.open("xb"):
                pass
            source = target = None
            try:
                source = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True)
                target = sqlite3.connect(str(backup))
                source.backup(target)
                if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise RuntimeError("重置前备份完整性检查失败，原日志未清空。")
            except BaseException:
                if target:
                    target.close()
                    target = None
                backup.unlink(missing_ok=True)
                raise
            finally:
                if source:
                    source.close()
                if target:
                    target.close()

            for table in ("event_revisions", "annotation_revisions", "annotations", "events",
                          "segments", "captures", "checkpoint"):
                self._db.execute(f"DELETE FROM {table}")
            checkpoint = {"segment_id": None, "pid": str(baseline_snapshot.get("pid")),
                          "helper_pid": str(baseline_snapshot.get("helper_pid")), "captured": captured,
                          "capture_id": None, "history": history, "event_ids": [None] * len(history)}
            self._db.execute("INSERT INTO checkpoint VALUES(1,?)", (_json(checkpoint),))
            self._db.execute("INSERT INTO metadata VALUES('reset_cutoff',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                             (_json(cutoff),))
            revision = self._bump_revision()
            return {"revision": revision, "reset": {key: value for key, value in cutoff.items()
                                                       if key != "excluded_sources"},
                    "events": 0, "baseline_count": len(history), "backup_path": str(backup)}

    def _new_segment(self, reason, previous, shared, captured, capture_id):
        shared = [event_id for event_id in shared if event_id is not None]
        cursor = self._db.execute(
            "INSERT INTO segments(reason,parent_segment_id,branch_event_id,started_at,start_capture_id,previous_segment_id) VALUES(?,?,?,?,?,?)",
            (reason, previous["segment_id"] if previous and shared else None, shared[-1] if shared else None,
             captured, capture_id, previous["segment_id"] if previous else None),
        )
        return cursor.lastrowid

    def ingest(self, snapshot: dict, source_id: str) -> dict:
        if not isinstance(snapshot, dict) or not isinstance(source_id, str) or not source_id.strip():
            raise ValueError("需要快照对象与非空 source_id 证据标识。")
        current = _normalize_history(snapshot)
        digest = hashlib.sha256(_json(snapshot).encode("utf-8")).hexdigest()
        captured = str(snapshot.get("captured") or snapshot.get("updated") or _now())
        pid, helper_pid = str(snapshot.get("pid")), str(snapshot.get("helper_pid"))
        status = str(snapshot.get("status", "live"))
        with self._write():
            cutoff = self._reset_cutoff()
            ignored = _reset_filter(snapshot, source_id, cutoff) if cutoff else None
            if ignored:
                return {"revision": self._revision(), "added": 0, "updated": 0,
                        "segment_id": None, "reason": "reset_boundary", "ignored": ignored}
            seen = self._db.execute("SELECT digest,result_json FROM captures WHERE source_id=?", (source_id,)).fetchone()
            if seen:
                if seen["digest"] != digest:
                    raise ValueError("这个 source_id 已对应另一份快照，请使用原始记录的独立编号。")
                return {**json.loads(seen["result_json"]), "duplicate": True, "revision": self._revision()}
            cursor = self._db.execute(
                "INSERT INTO captures(source_id,digest,captured,pid,helper_pid,status) VALUES(?,?,?,?,?,?)",
                (source_id, digest, captured, pid, helper_pid, status),
            )
            capture_id = cursor.lastrowid
            previous = self._checkpoint()
            result = {"revision": self._revision(), "added": 0, "updated": 0,
                      "segment_id": previous["segment_id"] if previous else None, "reason": "continuous"}

            def finish():
                self._db.execute("UPDATE captures SET segment_id=?,result_json=? WHERE id=?",
                                 (result["segment_id"], _json(result), capture_id))
                return result

            if (status not in {"live", "ready"} or snapshot.get("stopped")
                    or snapshot.get("reader_status") == "updating"):
                result["ignored"] = "inactive_or_incomplete_snapshot"
                return finish()
            old_time = _time_number(previous["captured"]) if previous else None
            new_time = _time_number(captured)
            if old_time is not None and new_time is not None and new_time < old_time:
                result["ignored"] = "out_of_order_capture"
                return finish()
            if previous is None and not current:
                result["ignored"] = "initial_empty_cache"
                return finish()

            old = previous["history"] if previous else []
            old_ids = previous["event_ids"] if previous else []
            partial_tail = snapshot.get("partial_tail") is True
            if partial_tail and old and len(current) < len(old) and all(
                _compatible(old[index], item) for index, item in enumerate(current)
            ):
                # The collector intentionally withheld a changing final node. This
                # is not a rewind: retain the prior tail until a stable frame arrives.
                result["ignored"] = "temporarily_withheld_tail"
                return finish()
            shared, overlap, reason = [], 0, None
            if previous is None:
                reason = "initial_capture"
            elif pid != previous["pid"]:
                reason = "process_changed"
            elif len(current) < len(old) and not partial_tail:
                reason = "cache_rollback"
                shared = _shared_prefix(old, current, old_ids)
            elif old:
                overlap = _overlap(old, current)
                if not overlap:
                    shared = _shared_prefix(old, current, old_ids)
                    reason = ("backlog_identity_changed" if len(shared) == len(current)
                              else "backlog_divergence" if shared else "overlap_lost")

            matched = shared if reason else old_ids[-overlap:] if overlap else []
            promotions = set()
            if not reason and overlap:
                promotions = {index for index, (event_id, new) in enumerate(zip(matched, current))
                              if event_id is None and _baseline_completed(old[len(old) - overlap + index], new)}
            pending_baseline = previous is not None and previous["segment_id"] is None
            segment_id = previous["segment_id"] if previous else None
            segment_reason = reason
            if pending_baseline:
                if promotions or len(current) > len(matched):
                    segment_reason = reason or "reset_resume"
                    segment_id = self._new_segment(segment_reason, previous, shared, captured, capture_id)
            elif reason:
                segment_id = self._new_segment(reason, previous, shared, captured, capture_id)
            result["segment_id"] = segment_id
            result["reason"] = segment_reason or "continuous"
            if previous and pid == previous["pid"] and helper_pid != previous["helper_pid"]:
                result["reconnected"] = True
            event_ids = list(matched)
            ordinal = self._db.execute("SELECT COALESCE(MAX(ordinal),-1)+1 FROM events WHERE segment_id=?", (segment_id,)).fetchone()[0]

            def append_event(new, existing_cache):
                nonlocal ordinal
                payload = _json(new)
                cursor = self._db.execute(
                    "INSERT INTO events(segment_id,ordinal,kind,initial_json,payload_json,existing_cache,first_capture_id,last_capture_id,first_observed) VALUES(?,?,?,?,?,?,?,?,?)",
                    (segment_id, ordinal, new["kind"], payload, payload, int(existing_cache), capture_id, capture_id, captured),
                )
                ordinal += 1
                result["added"] += 1
                return cursor.lastrowid

            # Only stable continuity permits in-place completion of an existing tail.
            if not reason:
                for index, (event_id, new) in enumerate(zip(matched, current)):
                    if event_id is None:
                        if index in promotions:
                            event_ids[index] = append_event(new, False)
                        # Baseline text/selection was already present before reset;
                        # keep its alignment but never create an event for completion.
                        continue
                    record = self._db.execute("SELECT payload_json FROM events WHERE id=?", (event_id,)).fetchone()
                    before = json.loads(record[0])
                    if _content(before) != _content(new):
                        revision_reason = "choice_selected" if new["kind"] == "choice" else "tail_completed"
                        self._db.execute("INSERT INTO event_revisions(event_id,capture_id,reason,payload_json) VALUES(?,?,?,?)",
                                         (event_id, capture_id, revision_reason, _json(new)))
                        self._db.execute("UPDATE events SET kind=?,payload_json=?,last_capture_id=? WHERE id=?",
                                         (new["kind"], _json(new), capture_id, event_id))
                        result["updated"] += 1
            existing_cache = bool(reason or not old) and not (pending_baseline and not reason)
            for new in current[len(matched):]:
                event_ids.append(append_event(new, existing_cache))
            checkpoint = {"segment_id": segment_id, "pid": pid, "helper_pid": helper_pid,
                          "captured": captured, "capture_id": capture_id, "history": current, "event_ids": event_ids}
            self._db.execute("INSERT INTO checkpoint VALUES(1,?) ON CONFLICT(id) DO UPDATE SET payload_json=excluded.payload_json", (_json(checkpoint),))
            if reason or result["added"] or result["updated"]:
                result["revision"] = self._bump_revision()
            return finish()

    def _events(self):
        rows = self._db.execute(
            "SELECT e.*,c.source_id FROM events e JOIN captures c ON c.id=e.first_capture_id ORDER BY e.id"
        ).fetchall()
        return [{**dict(row), "payload": json.loads(row["payload_json"]),
                 "initial": json.loads(row["initial_json"])} for row in rows]

    def summary(self) -> dict:
        with self.lock:
            events = self._events()
            dialogue = [event for event in events if event["kind"] in {"dialogue", "text"} and event["payload"].get("text")]
            observed = {_canonical(event["payload"]["text"]) for event in dialogue}
            covered = observed & self._texts
            strict = set()
            for event in dialogue:
                payload = event["payload"]
                refs = _refs(payload)
                if len(refs) == 1 and payload.get("match_count", len(refs)) == 1:
                    key = (refs[0]["script"], refs[0]["line_id"])
                    if self._positions.get(key) == _canonical(payload["text"]):
                        strict.add(key)
            observed_chars, total_chars = sum(map(_characters, covered)), sum(map(_characters, self._texts))
            deduplicated = {"observed_chars": observed_chars, "total_chars": total_chars,
                            "percent": round(observed_chars / total_chars * 100, 4) if total_chars else 0.0,
                            "matched_lines": len(covered), "total_lines": len(self._texts)}
            counts, strict_counts = {}, {}
            for position, text in self._positions.items():
                counts[text] = counts.get(text, 0) + 1
                if position in strict:
                    strict_counts[text] = strict_counts.get(text, 0) + 1
            lower_counts = {text: min(counts[text], max(1, strict_counts.get(text, 0))) for text in covered}
            source_total = sum(_characters(text) * count for text, count in counts.items())
            source_observed = sum(_characters(text) * count for text, count in lower_counts.items())
            source_positions = {"observed_chars": source_observed, "total_chars": source_total,
                                "percent": round(source_observed / source_total * 100, 4) if source_total else 0.0,
                                "matched_lines": sum(lower_counts.values()), "total_lines": len(self._positions),
                                "strict_matched_lines": len(strict), "is_lower_bound": True,
                                "definition": "同文实际出现至少确认1个位置；已唯一定位更多不同来源时按该数量计下界，未知具体位置不分配source_id。"}
            segment_count = self._db.execute("SELECT COUNT(*) FROM segments").fetchone()[0]
            capture_count = self._db.execute("SELECT COUNT(*) FROM captures").fetchone()[0]
            checkpoint = self._checkpoint()
            cutoff = self._reset_cutoff()
            coverage = {**source_positions, "source_positions": source_positions, "deduplicated": deduplicated,
                        "strict_percent": round(len(strict) / len(self._positions) * 100, 4) if self._positions else 0.0,
                        "observed_unique_texts": len(covered), "total_unique_texts": len(self._texts),
                        "unmatched_unique_texts": len(observed - self._texts),
                        "denominator": "静态目录中的全部正文对白位置；排除标题、选项菜单与空白，字符数不含空格。另列同文只计一次的辅指标。",
                        "strict_definition": "仅统计实际对白唯一匹配到一个已知来源位置的下界；多处同句不分配到任意位置。"}
            return {"game_id": self.game_id, "revision": self._revision(), **coverage, "coverage": coverage,
                    "events": len(events), "dialogue_events": len(dialogue),
                    "choice_events": sum(event["kind"] == "choice" for event in events),
                    "segments": segment_count, "captures": capture_count,
                    "existing_cache_events": sum(event["existing_cache"] for event in events),
                    "first_observed": events[0]["first_observed"] if events else None,
                    "last_captured": checkpoint["captured"] if checkpoint else None,
                    "reset": {key: value for key, value in cutoff.items() if key != "excluded_sources"} if cutoff else None,
                    "limitations": LIMITATIONS, "mainline_impact": "unknown"}

    def graph(self) -> dict:
        with self.lock:
            events = self._events()
            segments = [dict(row) for row in self._db.execute("SELECT * FROM segments ORDER BY id")]
            annotations = {row["node_id"]: dict(row) for row in self._db.execute("SELECT * FROM annotations")}
            nodes, edges, event_node = [], [], {}
            branch_anchors = {segment["branch_event_id"] for segment in segments if segment["branch_event_id"] is not None}
            for segment in segments:
                segment_id = segment["id"]
                segment["name"] = f"记录片段 {segment_id}"
                segment["reason_label"] = REASONS.get(segment["reason"], segment["reason"])
                segment["transition_proven"] = False
                start_id = f"segment:{segment_id}"
                nodes.append({"id": start_id, "type": "segment", "segment_id": segment_id,
                              "text": segment["reason_label"], "timestamp": segment["started_at"],
                              "category": "unknown", "mainline_impact": "unknown", "note": "", "source_refs": []})
                rows = [event for event in events if event["segment_id"] == segment_id]
                groups = []
                for event in rows:
                    if event["kind"] == "choice":
                        groups.append([event])
                    elif groups and groups[-1][0]["kind"] != "choice" and groups[-1][-1]["id"] not in branch_anchors:
                        groups[-1].append(event)
                    else:
                        groups.append([event])
                previous_node = start_id
                previous_choice = None
                segment_nodes = []
                for group in groups:
                    first = group[0]
                    choice = first["kind"] == "choice"
                    node_id = f"{'choice' if choice else 'passage'}:{first['id']}"
                    lines = [{"event_id": event["id"], "text": event["payload"].get("text", ""),
                              "kind": event["kind"], "timestamp": event["first_observed"],
                              "existing_cache": bool(event["existing_cache"])} for event in group]
                    references = []
                    for event in group:
                        event_node[event["id"]] = node_id
                        for ref in _refs(event["payload"]):
                            if ref not in references:
                                references.append(ref)
                    node = {"id": node_id, "type": "choice" if choice else "passage", "segment_id": segment_id,
                            "text": first["payload"].get("text", "") if choice else "\n".join(line["text"] for line in lines if line["text"]),
                            "choices": first["payload"].get("choices", []) if choice else [],
                            "category": _category(first["payload"]) if choice else "unknown", "note": "",
                            "mainline_impact": "unknown", "event_ids": [event["id"] for event in group],
                            "lines": lines, "source_refs": references, "timestamp": first["first_observed"],
                            "existing_cache": all(event["existing_cache"] for event in group),
                            "observed": True, "following": [],
                            "evidence_sources": list(dict.fromkeys(event["source_id"] for event in group))}
                    if previous_choice is not None and not choice:
                        previous_choice["following"] = lines
                    label = "已观测的后续"
                    if previous_choice is not None:
                        selected = [option["text"] for option in previous_choice["choices"] if option.get("selected")]
                        if selected:
                            label = " / ".join(selected)
                    edges.append({"source": previous_node, "target": node_id, "label": label, "kind": "experienced"})
                    nodes.append(node)
                    segment_nodes.append(node)
                    previous_node, previous_choice = node_id, node if choice else None
                for index, node in enumerate(segment_nodes):
                    if node["type"] == "choice":
                        following = []
                        for later in segment_nodes[index + 1:]:
                            if later["type"] == "choice":
                                break
                            following.extend(later["lines"])
                        node["following"] = following
            for segment in segments:
                previous_segment = segment["previous_segment_id"]
                if previous_segment is not None:
                    source = event_node.get(segment["branch_event_id"], f"segment:{previous_segment}")
                    edges.append({"source": source, "target": f"segment:{segment['id']}",
                                  "label": "缓存发生变化，路线连接未确认", "kind": "unrecorded",
                                  "relation": "shared_cache_context" if segment["parent_segment_id"] else "chronological_gap"})
            for node in nodes:
                annotation = annotations.get(node["id"])
                if annotation:
                    if annotation["category"]:
                        node["category"] = annotation["category"]
                    node["note"] = annotation["note"]
                    node["mainline_impact"] = annotation["mainline_impact"]
                    node["classification_source"] = "user_annotation"
                else:
                    node["classification_source"] = "option_labels" if node["category"] == "navigation" else "unknown"
            return {"game_id": self.game_id, "revision": self._revision(), "nodes": nodes,
                    "edges": edges, "segments": segments, "limitations": LIMITATIONS}

    def history(self, offset: int = 0, limit: int = 200, segment_id: int | None = None,
                kind: str | None = None, query: str = "") -> dict:
        """Paginate all persisted events. The game's 100-screen cache is not a log limit."""
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("offset 必须非负，limit 必须为1至1000的整数。")
        if segment_id is not None and (type(segment_id) is not int or segment_id < 1):
            raise ValueError("segment_id 必须是正整数。")
        if kind is not None and not isinstance(kind, str):
            raise ValueError("kind 必须是字符串。")
        if not isinstance(query, str) or len(query) > 10000:
            raise ValueError("query 必须是至多10000字符的字符串。")
        with self.lock:
            annotations = {row["node_id"]: dict(row) for row in self._db.execute("SELECT * FROM annotations")}
            clauses, arguments = [], []
            if segment_id is not None:
                clauses.append("e.segment_id=?")
                arguments.append(segment_id)
            category_filter = kind if kind in {"navigation", "narrative", "unknown"} else None
            if category_filter:
                clauses.append("e.kind='choice'")
            elif kind:
                clauses.append("e.kind=?")
                arguments.append(kind)
            if query:
                clauses.append("instr(lower(json_extract(e.payload_json,'$.text')),lower(?))>0")
                arguments.append(query)
            where = " WHERE " + " AND ".join(clauses) if clauses else ""
            select = ("SELECT e.*,c.source_id,(SELECT COUNT(*) FROM event_revisions r WHERE r.event_id=e.id) AS revision_count "
                      "FROM events e JOIN captures c ON c.id=e.first_capture_id" + where + " ORDER BY e.id")
            if category_filter:
                rows = self._db.execute(select, arguments).fetchall()
                rows = [row for row in rows if (annotations.get(f"choice:{row['id']}", {}).get("category")
                                                or _category(json.loads(row["payload_json"]))) == category_filter]
                total, rows = len(rows), rows[offset:offset + limit]
            else:
                total = self._db.execute("SELECT COUNT(*) FROM events e" + where, arguments).fetchone()[0]
                rows = self._db.execute(select + " LIMIT ? OFFSET ?", [*arguments, limit, offset]).fetchall()
            items = []
            for row in rows:
                payload = json.loads(row["payload_json"])
                annotation = annotations.get(f"choice:{row['id']}", {})
                items.append({**payload, "id": row["id"], "event_id": row["id"], "segment_id": row["segment_id"],
                              "source_refs": _refs(payload), "timestamp": row["first_observed"],
                              "existing_cache": bool(row["existing_cache"]), "source_id": row["source_id"],
                              "revision_count": row["revision_count"], "category": annotation.get("category") or _category(payload),
                              "note": annotation.get("note", ""), "mainline_impact": annotation.get("mainline_impact", "unknown")})
            return {"game_id": self.game_id, "revision": self._revision(), "total": total, "items": items,
                    "offset": offset, "limit": limit, "has_more": offset + len(items) < total, "order": "oldest_to_newest"}

    def annotate(self, node_id: str, category: str | None = None, note: str | None = None,
                 mainline_impact: str | None = None) -> dict:
        if category == "unclassified":
            category = "unknown"
        if category is not None and category not in {"navigation", "narrative", "unknown"}:
            raise ValueError("分类必须是 navigation、narrative 或 unknown。")
        if note is not None and (not isinstance(note, str) or len(note) > 100000):
            raise ValueError("笔记必须是至多100000字符的字符串。")
        if mainline_impact is not None and mainline_impact not in {"unknown", "affects", "none"}:
            raise ValueError("主线影响只能由用户标记为 unknown、affects 或 none。")
        with self._write():
            if node_id not in {node["id"] for node in self.graph()["nodes"]}:
                raise ValueError("没有找到这个已记录节点。")
            previous = self._db.execute("SELECT * FROM annotations WHERE node_id=?", (node_id,)).fetchone()
            value = dict(previous) if previous else {"node_id": node_id, "category": None, "note": "", "mainline_impact": "unknown"}
            for key, update in (("category", category), ("note", note), ("mainline_impact", mainline_impact)):
                if update is not None:
                    value[key] = update
            value["updated"] = _now()
            self._db.execute("INSERT INTO annotations(node_id,category,note,mainline_impact,updated) VALUES(?,?,?,?,?) ON CONFLICT(node_id) DO UPDATE SET category=excluded.category,note=excluded.note,mainline_impact=excluded.mainline_impact,updated=excluded.updated",
                             (node_id, value["category"], value["note"], value["mainline_impact"], value["updated"]))
            self._db.execute("INSERT INTO annotation_revisions(node_id,payload_json,updated) VALUES(?,?,?)", (node_id, _json(value), value["updated"]))
            value["revision"] = self._bump_revision()
            return value

    def export(self) -> dict:
        with self.lock:
            events = []
            for row in self._events():
                row.pop("payload_json")
                row.pop("initial_json")
                events.append(row)
            revisions = [dict(row) for row in self._db.execute("SELECT * FROM event_revisions ORDER BY id")]
            for row in revisions:
                row["payload"] = json.loads(row.pop("payload_json"))
            return {"schema_version": SCHEMA_VERSION, "game_id": self.game_id, "exported": _now(),
                    "summary": self.summary(), "graph": self.graph(), "events": events,
                    "event_revisions": revisions,
                    "captures": [dict(row) for row in self._db.execute("SELECT id,source_id,digest,captured,pid,helper_pid,status,segment_id FROM captures ORDER BY id")],
                    "annotations": [dict(row) for row in self._db.execute("SELECT * FROM annotations ORDER BY node_id")],
                    "annotation_revisions": [dict(row) for row in self._db.execute("SELECT * FROM annotation_revisions ORDER BY id")],
                    "limitations": LIMITATIONS}

    def close(self) -> None:
        with self.lock:
            self._db.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
