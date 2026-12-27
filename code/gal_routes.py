"""A manually explored choice tree in each game's existing reading book.

No game scripts or dialogue are loaded. The current tree is materialized for
fast reads; an append-only journal retains the affected nodes across undos.
"""
from __future__ import annotations

from contextlib import closing
import json
import re
import sqlite3

import gal_storage
from reading_book import Book, compact, digest, now
from reading_text import field


_SCHEMA = (
    # Kept across undo, so stale UI links cannot bind to later additions.
    "CREATE TABLE IF NOT EXISTS route_node_ids(id INTEGER PRIMARY KEY)",
    """CREATE TABLE IF NOT EXISTS route_nodes(
        id INTEGER PRIMARY KEY, data TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS route_history(
        version INTEGER PRIMARY KEY, action TEXT NOT NULL, created TEXT NOT NULL,
        prior INTEGER NOT NULL, head INTEGER NOT NULL, current TEXT NOT NULL,
        before_nodes TEXT NOT NULL, after_nodes TEXT NOT NULL)""",
)
_MOVED = "路线图已有更新，请先刷新再操作。"
_INVALID_LINK = "原文位置不属于本作的这次游玩，请重新选择。"


def _text(value, label, limit, optional=False, multiline=False):
    value = field(value, label, limit, optional)
    if any((ord(c) < 32 and not (multiline and c in "\r\n\t"))
           or 127 <= ord(c) < 160 or 0xD800 <= ord(c) <= 0xDFFF for c in value):
        raise ValueError(label + "含无效字符。")
    return value.strip()


def _number(value, label):
    if type(value) is not int or not 0 < value < 2**63:
        raise ValueError(label + "应为正整数。")
    return value


def _exists(db, table):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone()


def _link(db, p):
    sid, scene, line = p.get("session_id"), p.get("scene"), p.get("line")
    if sid in (None, "") and scene is None and line is None:
        return dict(session_id=None, scene=None, line=None)
    sid = _text(sid, "游玩会话", 128)
    if not _exists(db, "live_entries"):
        raise ValueError(_INVALID_LINK)
    if scene is None and line is None:
        match = db.execute("SELECT 1 FROM live_entries WHERE session_id=? LIMIT 1", (sid,)).fetchone()
    else:
        match = db.execute("""SELECT 1 FROM live_entries e JOIN lines l ON l.id=e.line
                              WHERE e.session_id=? AND l.scene=? AND e.line=?""",
                           (sid, _number(scene, "场景"), _number(line, "行号"))).fetchone()
    if not match:
        raise ValueError(_INVALID_LINK)
    return dict(session_id=sid, scene=scene, line=line)


def _details(kind, fields):
    options = fields.get("options", [])
    if not isinstance(options, list) or len(options) > 32:
        raise ValueError("选项应为列表，最多 32 项。")
    options = [_text(item, "选项", 300) for item in options]
    if kind not in ("choice", "mark", "end") or (kind == "choice") != bool(options):
        raise ValueError("选择点须有选项，标记和结局请留空选项。")
    impact = fields.get("impact", "unknown")
    evidence = _text(fields.get("evidence", ""), "判断依据", 500, True, True)
    if impact not in ("unknown", "short", "later", "route"):
        raise ValueError("请选择有效的影响程度。")
    if kind != "choice" and (impact != "unknown" or evidence):
        raise ValueError("只有选择点能记录选项的影响。")
    save = fields.get("save", "")
    if type(save) is int and 0 <= save < 2**63:
        save = str(save)
    return dict(title=_text(fields.get("title"), "标题", 200), options=options,
                save=_text(save, "存档标记", 128, True),
                note=_text(fields.get("note", ""), "笔记", 2000, True, True),
                impact=impact, evidence=evidence)


def _get(nodes, key):
    row = nodes.get(_number(key, "节点编号"))
    if not row:
        raise ValueError("本作没有这个节点，请刷新路线图。")
    return row


def _visit(node, index):
    if index is None:
        return node
    if type(index) is not int or not 0 <= index < len(node["options"]):
        raise ValueError("请选择该节点现有的选项。")
    if index in node["visited"]:
        return node
    return dict(node, visited=[*node["visited"], index])


def _events(node):
    """The original observation and zero or more independent replays."""
    yield node
    yield from node.get("replays", ())


def _correct_event(nodes, node, current, p):
    captures = list(_events(node))
    key = p.get("capture_key", captures[-1]["source_key"])
    event = next((e for e in captures if e["source_key"] == key), None)
    if not event:
        raise ValueError("未找到这次选择，请刷新路线图。")
    old, index = event["recorded_index"], p["index"]
    children = [n for n in nodes.values() if n["parent"] == node["id"]]
    def linked(n):
        if n.get("origin") != "auto" or n["auto_session"] != event["auto_session"]:
            return False
        return n.get("parent_event", node["source_key"]) == key
    moving = [c for c in children if linked(c)]
    if ((moving and index is None) or
            (len(captures) == 1 and len(moving) != len(children))):
        raise ValueError("该项下已有后续记录，请保留原分支，改用「记录」另走一项。")
    keep = {e["recorded_index"] for e in captures if e is not event}
    keep.update(n["via"] for n in children if not linked(n))
    keep.update(node.get("manual_visits", []))
    visited = [i for i in node["visited"] if i != old or i in keep]
    updated = _visit(dict(node, visited=visited), index)
    change = dict(recorded_index=index, corrected=True)
    if event is node:
        updated.update(change)
    else:
        updated["replays"] = [dict(e, **change) if e is event else e for e in captures[1:]]
    if (current and current["id"] == node["id"] and current["index"] == old
            and (old not in keep or event is captures[-1] and old not in node.get("manual_visits", []))):
        current = dict(id=node["id"], index=index)
    return [updated, *(dict(c, via=index) for c in moving)], current


def _edit(nodes, node, p):
    for key in ("parent", "via", "kind", "session_id", "scene", "line", "source_key"):
        if key in p and p[key] != node[key]:
            raise ValueError("更正不能移动分支、更改类型或重新绑定来源。")
    details = _details(node["kind"], {**node, **p})
    old, new = node["options"], details["options"]
    protected = set(node["visited"])
    protected.update(r["via"] for r in nodes.values() if r["parent"] == node["id"] and r["via"] is not None)
    # Correcting a spelling in place is fine. Moving an existing answer to a
    # different index would silently attach its descendants to another path.
    for i in protected:
        if i >= len(new) or (old[i] != new[i] and (old[i] in new or new[i] in old)):
            raise ValueError("已走过的选项不能删除或换位，请在原位置更正文字。")
    return {**node, **details}


def _change(db, nodes, current, p, *, import_keys=None):
    action = p["action"]
    if action != "add":
        node = _get(nodes, p.get("id"))
        if action == "edit":
            return [_edit(nodes, node, p)], current
        index = p.get("index")
        if action == "correct_choice":
            if "index" not in p:
                raise ValueError("请指定更正的选项。")
            if node.get("origin") == "auto":
                return _correct_event(nodes, node, current, p)
            if node["kind"] != "choice" or len(node["visited"]) > 1:
                raise ValueError("此处不是单次选择，不能覆盖多次游玩的记录。")
            updated = _visit(dict(node, visited=[]), index)
            children = [n for n in nodes.values() if n["parent"] == node["id"]]
            if children:
                raise ValueError("该项下已有后续记录，请保留原分支，改用「记录」另走一项。")
            if current and current["id"] == node["id"]:
                current = dict(id=node["id"], index=index)
            return [updated], current
        updated = _visit(node, index)
        if node.get("origin") == "auto" and index is not None:
            updated = dict(updated, manual_visits=sorted({*node.get("manual_visits", ()), index}))
        return [updated], dict(id=node["id"], index=index)

    parent, via = p.get("parent"), p.get("via")
    changed = []
    if parent is None:
        if via is not None:
            raise ValueError("起点没有上一个选项。")
    else:
        previous = _get(nodes, parent)
        if previous["kind"] == "end":
            raise ValueError("结局后无法追加，请回到之前的选择点。")
        if previous["kind"] == "choice" and via is None:
            raise ValueError("请指定由上一个选择点的哪项到达这里。")
        visited = _visit(previous, via)
        if visited is not previous:
            changed.append(visited)
    source_key = p.get("source_key")
    if source_key is None:
        source_key = ""
    if not isinstance(source_key, str) or (source_key and not re.fullmatch("[0-9a-f]{16}", source_key)):
        raise ValueError("选项来源标识无效。")
    if source_key and import_keys is None and any(e["source_key"] == source_key
                                                  for n in nodes.values() for e in _events(n)):
        raise ValueError("已记录这组选项，请刷新查看。")
    kind = p.get("kind", "choice" if p.get("options") else "mark")
    new_id = db.execute("INSERT INTO route_node_ids DEFAULT VALUES").lastrowid
    node = dict(id=new_id, parent=parent, via=via, kind=kind, visited=[], source_key=source_key,
                **_details(kind, p), **_link(db, p))
    if import_keys is not None:
        node["origin"] = "moon"
    index = p.get("index")
    changed.append(_visit(node, index))
    return changed, dict(id=new_id, index=index)


def _batch(db, nodes, current, entries):
    # Import only a verified caller's explicit node data. Even if a source key
    # collides, a manual/OCR branch is never an eligible parent for this tree.
    work = nodes.copy()
    keys = {e["source_key"]: n["id"] for n in nodes.values() for e in _events(n) if e["source_key"]}
    aliases = set()
    if _exists(db, "route_evidence"):
        for event, candidate in db.execute("SELECT journal_key,candidate FROM route_evidence"):
            if candidate in keys:
                keys[event] = keys[candidate]
                aliases.add(event)
    changed = {}
    imported = 0
    last = None
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("旧路线节点格式无效。")
        key = entry.get("source_key")
        if not isinstance(key, str) or not re.fullmatch("[0-9a-f]{16}", key):
            raise ValueError("旧路线来源标识无效。")
        if key in keys:
            continue
        parent, via = entry.get("parent"), entry.get("via")
        if parent is not None:
            if not isinstance(parent, str) or parent not in keys:
                raise ValueError("旧路线的上级节点不存在或不属于旧记录。")
            if work[keys[parent]].get("origin") == "moon":
                parent = keys[parent]
            elif parent in aliases:
                # The preceding event was already captured while playing.
                # Never splice an import into a personal or live route.
                parent = via = None
            else:
                raise ValueError("旧路线的上级节点不存在或不属于旧记录。")
        data = {k: entry[k] for k in ("title", "options", "kind", "index", "save", "note") if k in entry}
        data.update(action="add", parent=parent, via=via, source_key=key)
        updates, last = _change(db, work, None, data, import_keys=keys)
        for node in updates:
            work[node["id"]] = changed[node["id"]] = node
        keys[key] = last["id"]
        imported += 1
    return list(changed.values()), current or last, imported


def _state(db):
    row = db.execute("SELECT version,head,current FROM route_history ORDER BY version DESC LIMIT 1").fetchone()
    return (row[0], row[1], json.loads(row[2])) if row else (0, 0, None)


def _nodes(db):
    return {key: json.loads(data) for key, data in db.execute("SELECT id,data FROM route_nodes ORDER BY id")}


def _map(nodes, version, head, current):
    path = []
    step = current
    while step:
        path.append(step)
        node = nodes[step["id"]]
        step = dict(id=node["parent"], index=node["via"]) if node["parent"] is not None else None
    return dict(nodes=list(nodes.values()), version=version, current=current,
                can_undo=bool(head), path=path[::-1])


def _read(db, known):
    if db is None or not _exists(db, "route_history"):
        version, head, current = 0, 0, None
    else:
        version, head, current = _state(db)
    if known == version:
        return dict(version=version, unchanged=True)
    return _map(_nodes(db) if version else {}, version, head, current)


def _auto_cursor(db, head):
    """An edit or correction changes data, not who selected the current path."""
    while head:
        row = db.execute("SELECT action,prior FROM route_history WHERE version=?", (head,)).fetchone()
        if not row or row[1] >= head:
            return False
        if row[0] not in ("edit", "correct_choice", "auto_background"):
            return row[0] == "auto_add"
        head = row[1]
    return False


def _write(db, p, entries=None, *, automatic=None):
    for statement in _SCHEMA:
        db.execute(statement)
    version, prior, current = _state(db)
    if p["version"] != version:
        raise ValueError(_MOVED)
    nodes = _nodes(db)
    version += 1
    extra = {}
    action = "auto_add" if automatic is not None else p["action"]
    if p["action"] == "undo":
        if not prior:
            raise ValueError("没有可撤销的路线修改。")
        # Follow the active edit chain. A second undo steps back again rather
        # than undoing the previous undo. The journal itself never shrinks.
        head, old, new = db.execute("""SELECT prior,before_nodes,after_nodes FROM route_history
                                      WHERE version=?""", (prior,)).fetchone()
        current = json.loads(db.execute("SELECT current FROM route_history WHERE version=?",
                                        (head,)).fetchone()[0]) if head else None
        before, after = json.loads(new), json.loads(old)
    else:
        head = version
        if entries is None:
            old_current = current
            if automatic is not None:
                automatic = dict(automatic, captured_version=version)
            revisit = automatic is not None and p["action"] == "revisit"
            if revisit:
                node = _get(nodes, p["id"])
                event = dict(automatic, **_link(db, p), source_key=p["source_key"])
                updated = _visit(node, p["index"])
                after = [dict(updated, replays=[*node.get("replays", []), event])]
                current = dict(id=node["id"], index=p["index"])
            else:
                after, current = _change(db, nodes, current, p)
            if (revisit or p["action"] == "add") and p.get("source_key") and _exists(db, "seen_choices"):
                # Once handled explicitly, undo may return the draft for a
                # human decision. A late journal update must not re-adopt it.
                captured = db.execute("SELECT suggested,ignored FROM seen_choices WHERE key=?",
                                      (p["source_key"],)).fetchone()
                if captured:
                    if captured[1]:
                        raise ValueError("此选项已被忽略，请刷新。")
                    draft = json.loads(captured[0])
                    draft["handled"] = True
                    db.execute("UPDATE seen_choices SET suggested=? WHERE key=?",
                               (compact(draft), p["source_key"]))
            if automatic is not None:
                if not revisit:
                    after[-1].update(automatic)
                # A background capture may advance its own cursor. It may
                # never move a user's manual selection to another branch.
                if old_current:
                    previous = nodes[old_current["id"]]
                    # A visual selection can be real even when there is no
                    # unique old location. Follow it as a separate path
                    # without inventing a connection to the previous one.
                    independent = automatic.get("method") == "visual" and after[-1]["parent"] is None
                    if (previous.get("origin") != "auto" or not _auto_cursor(db, prior)
                            or not (revisit or independent or previous["id"] == after[-1]["parent"])):
                        current = old_current
                        action = "auto_background"
        else:
            after, current, count = _batch(db, nodes, current, entries)
            if not count:
                return dict(_map(nodes, version - 1, prior, current), imported=0)
            extra["imported"] = count
        before = [nodes[n["id"]] for n in after if n["id"] in nodes]

    removed = {n["id"] for n in before} - {n["id"] for n in after}
    for key in removed:
        db.execute("DELETE FROM route_nodes WHERE id=?", (key,))
        del nodes[key]
    for node in after:
        nodes[node["id"]] = node
        db.execute("""INSERT INTO route_nodes(id,data) VALUES(?,?)
                      ON CONFLICT(id) DO UPDATE SET data=excluded.data""", (node["id"], compact(node)))
    db.execute("""INSERT INTO route_history(version,action,created,prior,head,current,before_nodes,after_nodes)
                  VALUES(?,?,?,?,?,?,?,?)""", (version, action,
                                              now(), prior, head, compact(current),
                                              compact(before), compact(after)))
    return dict(_map(nodes, version, head, current), **extra)


def import_moon(service, game_id, version, entries):
    """Internal adapter for the owner's verified MOON journal reader only."""
    game = field(game_id, "作品编号", 1024)
    service.get_game(game)
    if type(version) is not int or version < 0:
        raise ValueError("请先读取当前路线图版本。")
    if not isinstance(entries, list) or len(entries) > 10000:
        raise ValueError("一次最多导入 10000 条旧路线记录。")
    base = gal_storage.reading(service.data.parent) / "books"
    with Book(base, game).transaction(True) as db:
        return _write(db, dict(action="import_moon", version=version), entries)


def dispatch(service, p):
    """The sole boundary for map/add/choose/edit/undo. No client file paths."""
    if not isinstance(p, dict) or "entries" in p or p.get("action") not in ("map", "add", "choose", "edit", "undo", "correct_choice"):
        raise ValueError("未知路线操作。")
    game = field(p.get("game_id"), "作品编号", 1024)
    service.get_game(game)
    known = p.get("version")
    if p["action"] != "map" or known is not None:
        if type(known) is not int or known < 0:
            raise ValueError("请先读取当前路线图版本。")
    base = gal_storage.reading(service.data.parent) / "books"
    path = base / digest(game)[:32] / "reading.sqlite3"
    if p["action"] == "map":
        # Constructing Book creates its schema. A view, even on an existing
        # pre-route notebook, must not perform a schema migration.
        if not path.is_file():
            return _read(None, known)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("BEGIN")
            return _read(db, known)
    with Book(base, game).transaction(True) as db:
        return _write(db, p)
