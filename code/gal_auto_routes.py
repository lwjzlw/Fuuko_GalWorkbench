"""Session-local observations. A menu is not evidence of a particular answer."""
from __future__ import annotations

from dataclasses import dataclass
import json
import re
import secrets

import gal_choices
import gal_impact
import gal_routes
from reading_book import Book, compact, digest, now


@dataclass(frozen=True)
class JournalChoice:
    key: str
    previous: str | None
    signature: str
    selected: int | None
    provider: str = "MOON"
    candidate_key: str | None = None
    anchor: str | None = None
    loaded_from: str | None = None
    loaded_key: str | None = None
    loaded_line: int | None = None


def visual_proof(options, index, *, candidate_key=None, anchor=None, loaded_from=None,
                 event_key=None, loaded_key=None, loaded_line=None, previous=None):
    """Internal only, after a stable menu was clicked and then disappeared.

    The caller owns click validation and must supply a fresh reading session
    on load. 'anchor' is a digest of the non-menu region, never a screenshot.
    """
    if (not isinstance(options, list) or not 2 <= len(options) <= 32
            or not gal_choices.journal([dict(text=s) for s in options])
            or type(index) is not int or not 0 <= index < len(options)
            or len({gal_impact.key([s]) for s in options}) != len(options)):
        return None
    for key in (candidate_key, previous, event_key, loaded_key):
        if key is not None and (not isinstance(key, str) or not re.fullmatch("[a-f0-9]{16}", key)):
            return None
    if (not isinstance(anchor, str) or not re.fullmatch("[a-f0-9]{16,64}", anchor)
            or re.fullmatch("0+|f+", anchor) or digest(options).startswith(anchor)
            or gal_impact.key(options).startswith(anchor)):
        anchor = None
    if not isinstance(loaded_from, str) or not 1 <= len(loaded_from) <= 128:
        loaded_from = None
    if loaded_line is not None and (type(loaded_line) is not int or not 0 < loaded_line < 2**63):
        loaded_from = loaded_line = None
    return JournalChoice(event_key or secrets.token_hex(8), previous, digest(options), index, "窗口点选",
                         candidate_key, anchor, loaded_from, loaded_key, loaded_line)


def source_name(value):
    if (not isinstance(value, str) or value in {"moon", "journal", "ocr", "manual"}
            or not re.fullmatch(r"[a-z][a-z0-9_.-]{0,47}", value)):
        raise ValueError("来源名须以小写字母开头，可含数字、点、下划线和短横线，最长 48 字。")
    return value


def push(follow, request, accepted):
    """Local tool reports one observed menu, never a click or a hover.

    Tool names are self-reported within the authenticated local API, not an
    identity guarantee. Off unless explicitly accepted per game for visits.
    """
    if request.get("active_id") != follow.id:
        raise ValueError("游玩记录已变动，请刷新。")
    source = source_name(request.get("source"))
    kind = request.get("event")
    menu = gal_choices.journal(request.get("choices"))
    if kind not in ("choice", "choice_selected") or not menu:
        raise ValueError("请提供完整的选项列表及事件类型。")
    options, selected = menu
    if kind != "choice_selected" or source != accepted:
        selected = None

    def token(event):
        if not isinstance(event, str) or not re.fullmatch(r"[a-zA-Z0-9._:-]{1,96}", event):
            raise ValueError("无效的选项事件编号。")
        return digest(["route_event", follow.game, follow.id, source, event])[:16]

    key = token(request.get("event_id"))
    parent = token(request["previous_id"]) if request.get("previous_id") is not None else None
    if key == parent:
        raise ValueError("选项事件不能连接到自身。")
    proof = JournalChoice(key, parent, digest(options), selected, source)
    receipt = follow.propose(options, selected, "adapter", proof)
    if not receipt:
        raise ValueError("未能记录选项，请检查本次随玩设置。")
    service = follow.manager.service
    saved = notice(service, follow.game, follow.id, receipt)
    return dict(ok=True, key=receipt, recorded=saved is not None, node=saved)


def proofs(db, baseline, ids, choices):
    """Bind new events to the exact journal identity used by MOON import.

    Only look behind within this feed's post-launch window. An ordinal gap,
    a new segment or an incomplete previous menu never implies a connection.
    """
    import gal_moon_routes as moon
    scope = moon._setup(db)
    db.set_progress_handler(lambda: 1, 1_000_000)
    rows = db.execute(moon._ELIGIBLE + """
        SELECT id,segment_id,ordinal,kind,source_id FROM valid
        WHERE id>? AND id<=? ORDER BY id DESC LIMIT 512""",
        (max(baseline, min(ids) - 256), max(ids))).fetchall()
    known = {}
    previous = None
    segment = ordinal = None
    for event, sid, pos, kind, source in reversed(rows):
        if sid != segment or ordinal is None or pos != ordinal + 1:
            previous = None
        segment, ordinal = sid, pos
        if kind == "choice":
            key = moon._node_key(scope, source, sid, event, pos)
            known[event] = (key, previous)
            previous = key
    return [JournalChoice(*known[event], digest(menu["options"]), menu["selected"])
            if event in known else None for event, menu in zip(ids, choices)]


_LINKS = """CREATE TABLE IF NOT EXISTS route_evidence(
    journal_key TEXT PRIMARY KEY, candidate TEXT UNIQUE NOT NULL, closed INTEGER NOT NULL DEFAULT 0)"""


def _find(db, sid, options, line, proof, *, fresh_display=False):
    if proof:
        match = db.execute("""SELECT q.suggested,q.ignored,e.closed FROM route_evidence e
                              JOIN seen_choices q ON q.key=e.candidate WHERE e.journal_key=?""",
                           (proof.key,)).fetchone()
        if match:
            old = json.loads(match[0])
            if old["options"] != options:
                raise ValueError("同一事件不能更换选项。")
            return old, bool(match[1] or match[2] or old.get("handled"))
        if proof.candidate_key:
            row = db.execute("""SELECT q.suggested,q.ignored,e.closed FROM seen_choices q
                                LEFT JOIN route_evidence e ON e.candidate=q.key
                                WHERE q.key=? AND q.session=?""", (proof.candidate_key, sid)).fetchone()
            if not row:
                return None, True
            old = json.loads(row[0])
            if gal_impact.key(old["options"]) != gal_impact.key(options):
                return None, True
            return old, bool(row[1] or row[2] or old.get("handled"))
    recent = db.execute("""SELECT q.suggested,q.ignored,e.journal_key,e.closed FROM seen_choices q
                           LEFT JOIN route_evidence e ON e.candidate=q.key
                           WHERE q.session=? ORDER BY q.rowid DESC LIMIT 1""", (sid,)).fetchone()
    if recent:
        old = json.loads(recent[0])
        if proof and recent[2] and proof.provider != "窗口点选" and old["origin"] != "visual":
            return None, False
        if gal_impact.key(old["options"]) == gal_impact.key(options):
            # A journal entry may be echoed by OCR after the selected line
            # itself was appended. It is not a second visit.
            echoed = (recent[2] and old["origin"] != "visual" and old["index"] is not None and line is not None
                      and line == (old["line"] or 0) + 1)
            if line == old["line"] or echoed:
                # A new stable display after a completed visual selection
                # can have the same choices with no intervening dialogue.
                # Keep late proofs, user dismissals and undone events closed.
                if (fresh_display and not proof and old["origin"] == "visual" and recent[3]
                        and not recent[1] and gal_routes._exists(db, "route_nodes")
                        and _captured_node(db, old["key"])):
                    return None, False
                return old, bool(recent[1] or recent[3] or old.get("handled"))
    return None, False


def _dialogue(db, session, line):
    if not line or not gal_routes._exists(db, "live_entries"):
        return None
    rows = db.execute("""SELECT e.line,l.speaker,l.original FROM live_entries e
                         JOIN lines l ON l.id=e.line WHERE e.session_id=? AND e.line<=?
                         ORDER BY e.line DESC LIMIT 2""", (session, line)).fetchall()
    if len(rows) != 2 or rows[0][0] != line:
        return None
    pair = [(s, re.sub(r"\s+", "", t)) for _, s, t in rows]
    if pair[0][1] == pair[1][1] or any(sum(c.isalnum() for c in t) < 9 for _, t in pair):
        return None
    return digest(pair)


def _match_load(db, nodes, item, proof):
    """Only a confirmed load can cross a session boundary in the graph.
    Dialogue and translations never move between the reading sessions.
    """
    sid = proof.loaded_from
    if not sid or sid == item["session_id"]:
        return None, None
    signature = gal_impact.key(item["options"])
    possible = [(n, e) for n in nodes.values() if n.get("origin") == "auto"
                and gal_impact.key(n["options"]) == signature for e in gal_routes._events(n)
                if e["auto_session"] == sid and e.get("recorded_index") is not None
                and e.get("menu_signature", signature) == signature]
    if not possible:
        return None, None
    clues = []
    if proof.loaded_key:
        clues.append(("旧选项记录", lambda e: e["source_key"] == proof.loaded_key))
    if proof.loaded_line:
        clues.append(("读档原文位置", lambda e: e["line"] == proof.loaded_line))
    if proof.anchor:
        clues.append(("菜单外画面", lambda e: e.get("visual_anchor") == proof.anchor))
    pair = _dialogue(db, item["session_id"], item["line"])
    old_pairs = {}
    if pair:
        old_pairs = {e["source_key"]: _dialogue(db, sid, e["line"]) for _, e in possible}
        clues.append(("连续两句原文", lambda e: old_pairs[e["source_key"]] == pair))
    match, reason = None, None
    for label, test in clues:
        ids = {n["id"] for n, event in possible if test(event)}
        if not ids:
            if label in ("旧选项记录", "读档原文位置"):
                return None, None
            continue
        match = ids if match is None else match & ids
        reason = reason or label
    if not match or len(match) != 1:
        return None, None
    target = nodes[next(iter(match))]
    if reason == "菜单外画面" and any(
            old_pairs.get(e["source_key"]) not in (None, pair) for n, e in possible if n is target):
        # A reusable static background is weak evidence when the dialogue
        # on both sides is legible and disagrees.
        return None, None
    if any(e["auto_session"] == item["session_id"] for e in gal_routes._events(target)):
        return None, None
    return target, reason


def _previous(db, nodes, item, proof):
    last = None
    if not proof.previous and item["origin"] == "visual":
        row = db.execute("""SELECT key,suggested FROM seen_choices WHERE session=? AND rowid <
                        (SELECT rowid FROM seen_choices WHERE key=?) ORDER BY rowid DESC LIMIT 1""",
                         (item["session_id"], item["key"])).fetchone()
        if row:
            prior = json.loads(row[1])
            if (prior["origin"] == "visual" and prior["line"] == item["line"]
                    and gal_impact.key(prior["options"]) == gal_impact.key(item["options"])):
                # Different picks on the same screen could be a fast reload
                # or a repeated prompt. Do not assume one follows the other.
                return None, None
            last = row[0]
    if proof.previous or last:
        for n in nodes.values():
            if n.get("origin") != "auto":
                continue
            for event in gal_routes._events(n):
                if (event["auto_session"] == item["session_id"] and event["recorded_index"] is not None
                        and ((proof.previous and proof.previous in (event["journal_key"], event["source_key"]))
                             or last == event["source_key"])):
                    return n, event
    return None, None


def _promote(db, item, proof):
    for statement in gal_routes._SCHEMA:
        db.execute(statement)
    nodes = gal_routes._nodes(db)
    if any(e["source_key"] in (item["key"], proof.key) for n in nodes.values() for e in gal_routes._events(n)):
        return
    shared, matched_by = _match_load(db, nodes, item, proof)
    parent, event = _previous(db, nodes, item, proof)
    version, _, _ = gal_routes._state(db)
    p = dict(action="add", version=version, kind="choice", title="随玩选择 · " + item["created"][5:16].replace("T", " "),
             options=item["options"], index=proof.selected, source_key=item["key"],
             parent=parent["id"] if parent else None, via=event["recorded_index"] if event else None,
             session_id=item["session_id"] if item["line"] else None, scene=item["scene"], line=item["line"])
    meta = dict(origin="auto", auto_session=item["session_id"], journal_key=proof.key,
                recorded_index=proof.selected, provider=proof.provider, method=item["origin"],
                confidence={"journal": "日志明确", "adapter": "工具报告", "visual": "画面推断"}[item["origin"]],
                created=item["created"], menu_signature=gal_impact.key(item["options"]))
    if proof.anchor:
        meta["visual_anchor"] = proof.anchor
    if shared and not parent:
        p.update(action="revisit", id=shared["id"])
        meta["matched_by"] = matched_by
    elif event:
        meta["parent_event"] = event["source_key"]
    gal_routes._write(db, p, automatic=meta)


def capture(service, game, sid, options, index, origin, anchor, proof=None):
    """Internal capture only. The public routes endpoint cannot submit proofs."""
    import gal_route_help as helper
    service.get_game(game)
    if not isinstance(options, list) or not 2 <= len(options) <= 32:
        return None
    if (origin not in ("journal", "adapter", "visual") or not isinstance(proof, JournalChoice)
            or (origin == "visual") != (proof.provider == "窗口点选")
            or digest(options) != proof.signature or proof.selected != index
            or (index is not None and (type(index) is not int or not 0 <= index < len(options)))):
        proof = None
    if not proof:
        index = None
    with Book(helper._base(service), game).transaction(True) as db:
        db.execute(helper._QUEUE)
        db.execute(_LINKS)
        item, stop = _find(db, sid, options, anchor.get("line"), proof, fresh_display=origin == "ocr")
        if stop and item is None:
            return None
        if item is not None and (stop or item["session_id"] != sid):
            if proof and item["session_id"] == sid:
                db.execute("INSERT OR IGNORE INTO route_evidence(journal_key,candidate,closed) VALUES(?,?,1)",
                           (proof.key, item["key"]))
            return item["key"] if item["session_id"] == sid else None
        if item is None:
            key = proof.key if proof else secrets.token_hex(8)
            item = dict(key=key, session_id=sid, options=options, origin=origin, index=index,
                        scene=anchor.get("scene"), line=anchor.get("line"), created=now())
            if proof:
                item["provider"] = proof.provider
            db.execute("INSERT INTO seen_choices(key,session,suggested) VALUES(?,?,?)", (key, sid, compact(item)))
        elif proof:
            if gal_impact.key(item["options"]) != gal_impact.key(options):
                return item["key"]
            item.update(index=index, options=options, origin=origin, provider=proof.provider)
            db.execute("UPDATE seen_choices SET suggested=? WHERE key=?", (compact(item), item["key"]))
        if proof:
            db.execute("INSERT OR IGNORE INTO route_evidence(journal_key,candidate) VALUES(?,?)",
                       (proof.key, item["key"]))
            if index is not None:
                # A manual decision, an ignore, or an undo must take priority
                # over any future replay of the same journal event.
                _promote(db, item, proof)
                db.execute("UPDATE route_evidence SET closed=1 WHERE candidate=?", (item["key"],))
        return item["key"]


def _captured_node(db, key):
    return db.execute("""SELECT data FROM route_nodes WHERE json_extract(data,'$.source_key')=?
                         OR EXISTS(SELECT 1 FROM json_each(data,'$.replays')
                                   WHERE json_extract(value,'$.source_key')=?) LIMIT 1""", (key, key)).fetchone()


def notice(service, game, sid, key):
    """A short, current-session receipt. Do not expose a previous playthrough."""
    import gal_route_help as helper
    with helper._read(service, game) as db:
        if not helper._has(db, "route_nodes"):
            return None
        row = _captured_node(db, key)
        if row:
            node = json.loads(row[0])
            for event in gal_routes._events(node):
                if (event.get("auto_session") == sid and event["source_key"] == key
                        and event.get("recorded_index") is not None):
                    receipt = dict(id=node["id"], index=event["recorded_index"], count=len(node["options"]))
                    if event.get("method") == "visual":
                        receipt.update(provider=event["provider"], method="visual",
                                       confidence="已手动更正" if event.get("corrected") else event["confidence"])
                    return receipt
