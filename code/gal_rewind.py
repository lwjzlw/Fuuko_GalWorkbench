"""Conservative matching of stable OCR captions against this game's live lines.

The caller serializes operations with the Follow lock. Feed a *stable* caption
before appending it. On a rewind, switch sessions before writing any ready
captions. Call remember() only after a successful LiveBook.append. A match is
evidence of repeated reading, never proof of a save slot or a route choice.
"""
from __future__ import annotations

from collections import deque
from contextlib import closing
from dataclasses import dataclass
from hashlib import blake2b
import os
import re
import sqlite3
import unicodedata


HISTORY = 1024
RUN = 3
DISTANCE = 8
LOAD_DISTANCE = 4


def recent(service, game_id):
    """Return oldest-to-newest (session, line, speaker, corrected original).

    No Book construction here: it would create the database and its schema.
    Also exclude imported scenes, revisions, notes and the raw OCR audit.
    """
    from gal_live_book import _base
    from gal_live_feed import _stamp
    from reading_book import digest

    path = _base(service, game_id) / digest(game_id)[:32] / "reading.sqlite3"
    try:
        # Same local-only path, link and journal checks as the live reader.
        before = _stamp(path)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1",
                                     uri=True, timeout=0)) as db:
            db.execute("PRAGMA query_only=ON")
            db.execute("PRAGMA trusted_schema=OFF")
            rows = db.execute("""
                SELECT e.session_id,e.line,l.speaker,l.original
                  FROM live_entries AS e JOIN lines AS l ON l.id=e.line
                 ORDER BY e.line DESC LIMIT ?""", (HISTORY,)).fetchall()
        return rows[::-1] if _stamp(path) == before else []
    except (OSError, ValueError, sqlite3.Error):
        # A new, old-format, busy or unavailable book cannot prove a rewind.
        return []


_LAYOUT = re.compile(r"\s+|\[(?:br|r|l|p)\]|\\[nr]")
_JAPANESE = re.compile(r"[ぁ-ゖァ-ヺ一-鿿々]")
_KANA = re.compile(r"[ぁ-ゖァ-ヺ]")
_EMBEDDED = re.compile(r"^【([^】]{1,32})】")


@dataclass(frozen=True, slots=True)
class _Key:
    text: bytes
    speaker: bytes
    phrase: bytes
    length: int
    variety: int

    def matches(self, other):
        return self.text == other.text and (
            not self.speaker or not other.speaker or self.speaker == other.speaker)

    @property
    def distinctive(self):
        return self.length >= 5 and self.variety >= 4

    @property
    def long(self):
        return self.length >= 18 and self.variety >= 10


@dataclass(frozen=True, slots=True)
class _Point:
    sid: str
    line: int
    key: _Key


class Tracker:
    """Bounded per-game state. Only up to two undecided captions retain text."""

    def __init__(self, history, session_id, *, chinese=False):
        self._salt = os.urandom(16)
        self._chinese = chinese
        self._history = deque(maxlen=HISTORY)
        self._buffer = []
        self._loaded = False
        self.session_id = session_id
        for sid, line, speaker, text in deque(history, maxlen=HISTORY):
            self._record(sid, line, (speaker, text))

    def _hash(self, value):
        return blake2b(value.encode(), digest_size=16, key=self._salt).digest()

    def _key(self, pair):
        speaker, text = pair
        text = _LAYOUT.sub("", unicodedata.normalize("NFKC", text))
        if m := _EMBEDDED.match(text):
            speaker = speaker or m[1]
            text = text[m.end():]
        text = text.strip("「」『』“”\"")
        speaker = "".join(unicodedata.normalize("NFKC", speaker).split())
        # Digits, punctuation and formatting must not turn repeated grunts,
        # counters or alternate spellings of one catchphrase into a run.
        letters = "".join(_JAPANESE.findall(text)) if self._chinese or _KANA.search(text) else ""
        return _Key(self._hash(text), self._hash(speaker) if speaker else b"",
                    self._hash(letters), len(letters), len(set(letters)))

    def _record(self, sid, line, pair):
        if (not isinstance(sid, str) or not sid or type(line) is not int or line < 1
                or (self._history and line <= self._history[-1].line)):
            raise ValueError("回退定位需要按行号递增的游玩记录。")
        self._history.append(_Point(sid, line, self._key(pair)))

    def remember(self, line, pair):
        self._record(self.session_id, line, pair)

    def advance(self, match, pair):
        """Move the old location only along an uninterrupted exact replay."""
        key = self._key(pair)
        for point in self._history:
            if point.sid == match["session_id"] and point.line > match["through"]:
                if point.key.matches(key):
                    return dict(match, through=point.line)
                break
        return None

    def switch(self, session_id):
        """Keep fingerprint evidence for explicit loads, never inherit context."""
        self.discard()
        self.session_id = session_id

    @property
    def pending(self):
        return len(self._buffer)

    def discard(self):
        self._buffer.clear()
        self._loaded = False

    def flush(self):
        """Release an inconclusive short prefix on an ordinary end of reading."""
        ready = [pair for pair, _ in self._buffer]
        self.discard()
        return ready

    def _candidates(self, keys):
        """Match consecutive lines within one session, even across scene cuts.

        Count ambiguity in *all* sessions and at *all* distances before testing
        eligibility. A nearby duplicate must not turn into a distant anchor.
        """
        by_session = {}
        for point in self._history:
            by_session.setdefault(point.sid, []).append(point)
        for sid, points in by_session.items():
            for pos in range(len(points) - len(keys) + 1):
                if not keys[0].matches(points[pos].key):
                    continue
                if not all(key.matches(points[pos+i].key) for i, key in enumerate(keys[1:], 1)):
                    continue
                distance = len(points) - pos - 1
                allowed = (distance >= LOAD_DISTANCE if self._loaded
                           else sid == self.session_id and distance >= DISTANCE)
                yield allowed, dict(session_id=sid, line=points[pos].line,
                                    through=points[pos+len(keys)-1].line, matched=len(keys),
                                    distance=distance, loaded=self._loaded)

    def _judge(self):
        keys = [key for _, key in self._buffer]
        if not keys[0].distinctive or not self._history:
            return False, None
        # A routine greeting or repeated status message should not continually
        # delay normal reading. Changed counters or punctuation do not make a
        # recurring phrase a unique one-line anchor.
        frequency = sum(p.key.phrase == keys[0].phrase for p in self._history)
        if not frequency or frequency > 3:
            return False, None
        matches = list(self._candidates(keys))
        if not any(allowed for allowed, _ in matches):
            return False, None
        if self._loaded and len(keys) == 1 and keys[0].long and frequency == 1 and len(matches) == 1:
            return False, matches[0][1]
        if not all(k.distinctive for k in keys) or len({k.phrase for k in keys}) != len(keys):
            return False, None
        if len(keys) < RUN:
            return True, None
        if len(matches) == 1 and sum(k.length for k in keys) >= 30:
            return False, matches[0][1]
        return False, None

    def feed(self, pair, loaded=False):
        """Return ready captions and, on a unique match, a text-free old anchor.

        loaded=True is a one-shot *completed* load signal on the first stable
        caption, never the appearance/disappearance of a menu. Stop feeding
        captions while in backlog, replay, settings or slot-selection screens.
        Do not let an interrupted, undecided prefix bridge a confirmed load.
        """
        if loaded is True:
            self.discard()
            self._loaded = True
        self._buffer.append((pair, self._key(pair)))
        ready = []
        rewind = None
        while self._buffer:
            hold, rewind = self._judge()
            if hold:
                break
            if rewind:
                ready = self.flush()
                break
            # A miss can still end with the beginning of a different replay.
            ready.append(self._buffer.pop(0)[0])
            self._loaded = False
        return dict(ready=ready, pending=self.pending, rewind=rewind)
