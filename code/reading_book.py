"""One local, append-only bilingual notebook per game. No automatic inference."""
from __future__ import annotations

from contextlib import contextmanager, closing
from datetime import datetime
from pathlib import Path
import base64
import csv
import hashlib
import io
import json
import sqlite3
import uuid
import xml.etree.ElementTree as ET

import reading_models as models
import reading_sources as sources
from reading_text import SYSTEM, KINDS, field, facts, check_pair, split_edges, parse_answer, system_for

COMMON = "共通"
SCHEMA = """
CREATE TABLE IF NOT EXISTS scenes(
 id INTEGER PRIMARY KEY, route TEXT NOT NULL, title TEXT NOT NULL, fork INTEGER NOT NULL,
 source TEXT NOT NULL, stamp TEXT NOT NULL, created TEXT NOT NULL,
 UNIQUE(route,title), UNIQUE(route,stamp));
CREATE TABLE IF NOT EXISTS lines(
 id INTEGER PRIMARY KEY, scene INTEGER NOT NULL REFERENCES scenes(id),
 speaker TEXT NOT NULL, original TEXT NOT NULL, locator TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS scene_lines ON lines(scene,id);
CREATE TABLE IF NOT EXISTS revisions(
 seq INTEGER PRIMARY KEY, line INTEGER NOT NULL REFERENCES lines(id),
 version INTEGER NOT NULL, zh TEXT NOT NULL, note TEXT NOT NULL, pun TEXT NOT NULL,
 memories TEXT NOT NULL, author TEXT NOT NULL, reason TEXT NOT NULL,
 created TEXT NOT NULL, horizon INTEGER NOT NULL, run TEXT, UNIQUE(line,version));
CREATE TABLE IF NOT EXISTS runs(
 id TEXT PRIMARY KEY, model TEXT, details TEXT, created TEXT);
CREATE TABLE IF NOT EXISTS translation_attempts(
 context TEXT PRIMARY KEY, attempts INTEGER NOT NULL);
"""


def now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def digest(value):
    return hashlib.sha256(compact(value).encode()).hexdigest()


def number(n, name="编号"):
    if type(n) is not int or n < 1:
        raise ValueError(name + "必须是正整数。")
    return n


def public_sources(root):
    return {digest(item["path"])[:24]: item for item in sources.discover(root)}


def preview(root, p):
    if sum(bool(p.get(k)) for k in ("source_id","upload","text")) != 1:
        raise ValueError("请选择一份原文来源。")
    if p.get("upload"):
        filename = field(p.get("filename"),"文件名",255)
        try:
            data = base64.b64decode(p["upload"],validate=True)
        except (TypeError, ValueError):
            raise ValueError("本机文件数据不完整。") from None
        rows = sources.parse_upload(data,filename,offset=p.get("offset",0),limit=p.get("limit",40))
        label = "本机文件 · " + filename
    elif p.get("source_id"):
        source = public_sources(root).get(p["source_id"])
        if not source:
            raise ValueError("来源已变化或不在当前工作台，请刷新。")
        rows = sources.load_source(Path(source["path"]), source["kind"],
                                   offset=p.get("offset", 0), limit=p.get("limit", 40))
        label = source["label"]
    else:
        rows = sources.parse_text(field(p.get("text"), "原文", 120000))
        label = "手工导入"
    if len(rows) > 500:
        raise ValueError("单场景上限 500 句，请按场景拆分。")
    return dict(rows=rows, source=label, stamp=digest([label, rows]))


class Book:
    def __init__(self, base, game):
        self.base = Path(base) / digest(game)[:32]
        self.base.mkdir(exist_ok=True, parents=True)
        self.path = self.base / "reading.sqlite3"
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            db.executescript(SCHEMA)

    @contextmanager
    def transaction(self, write=False):
        with closing(sqlite3.connect(self.path, timeout=5)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db

    def catalog(self, route=COMMON):
        with self.transaction() as db:
            all_routes = [r[0] for r in db.execute("SELECT DISTINCT route FROM scenes ORDER BY route")]
            scenes = [dict(r) for r in db.execute("""
                SELECT s.id,title,route,fork,source,count(*) AS total,
                count((SELECT 1 FROM revisions WHERE line=l.id LIMIT 1)) AS done
                FROM scenes s JOIN lines l ON l.scene=s.id WHERE route=? GROUP BY s.id ORDER BY s.id
                """, (route,))]
            common = [dict(r) for r in db.execute("SELECT id,title FROM scenes WHERE route=? ORDER BY id", (COMMON,))]
            return dict(routes=[COMMON]+[r for r in all_routes if r != COMMON], scenes=scenes,
                        common=common, kinds=list(KINDS), models=models.options())

    def append(self, route, title, rows, source="手工导入", fork=None):
        route = field(route, "路线", 64).strip()
        title = field(title, "场景", 150).strip()
        source = field(source, "来源", 512)
        if not isinstance(rows, list) or not 1 <= len(rows) <= 500:
            raise ValueError("一个场景需要 1 到 500 句原文。")
        data = []
        for i, r in enumerate(rows, 1):
            text = field(r["text"], "原文", 4000)
            data.append((field(r.get("speaker", ""), "话者", 128, True), text,
                         field(r.get("locator", str(i)), "来源位置", 1024)))
        if len({(str(r.get("route", "")), str(r.get("scene", ""))) for r in rows}) != 1:
            raise ValueError("包含不同路线或场景，请分段导入。")
        if rows[0].get("route") and str(rows[0]["route"]).strip() != route:
            raise ValueError("请选择与原文元数据一致的路线，不可把分支内容写入其他路线。")
        # Pasted dialogue has no stable file address. Refrains in separate
        # chapters can be identical, including every character and line number.
        stamp = digest([source, title, data] if source=="手工导入" else [source, data])
        with self.transaction(True) as db:
            # A playthrough owns its entire route. Check actual membership
            # under the same write lock as insertion, not a user-visible name.
            if (db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='live_entries'").fetchone()
                    and db.execute("""SELECT 1 FROM scenes s JOIN lines l ON l.scene=s.id
                                      JOIN live_entries e ON e.line=l.id WHERE s.route=? LIMIT 1""",
                                   (route,)).fetchone()):
                raise ValueError("随玩路线仅记录游戏中的原文。请另取新路线名，选择不继承共通篇后再导入。")
            old = db.execute("SELECT id,title,stamp FROM scenes WHERE route=? AND title=?", (route, title)).fetchone()
            if old and old["stamp"] == stamp:
                return dict(scene=old["id"], reused=True)
            if old:
                raise ValueError("同名场景已有其他原文，请另取场景名。")
            existing = db.execute("SELECT fork FROM scenes WHERE route=? LIMIT 1", (route,)).fetchone()
            if route == COMMON:
                fork = 0
            elif existing:
                if fork is not None and fork != existing[0]:
                    raise ValueError("分线起点已固定。请使用原起点或新建路线。")
                fork = existing[0]
            elif fork is None or (type(fork) is not int or fork < 0) or (fork and not db.execute(
                    "SELECT 1 FROM scenes WHERE route=? AND id=?", (COMMON, fork)).fetchone()):
                raise ValueError("新路线须明确选择继承到哪个共通场景，0 表示不继承。")
            try:
                sid = db.execute("INSERT INTO scenes(route,title,fork,source,stamp,created) VALUES(?,?,?,?,?,?)",
                                 (route, title, fork, source, stamp, now())).lastrowid
            except sqlite3.IntegrityError:
                raise ValueError("本路线已有相同来源和文本，未重复导入。") from None
            db.executemany("INSERT INTO lines(scene,speaker,original,locator) VALUES(?,?,?,?)",
                           [(sid,*x) for x in data])
            return dict(scene=sid, reused=False)

    @staticmethod
    def _visible(db, sid):
        scene = db.execute("SELECT * FROM scenes WHERE id=?", (number(sid),)).fetchone()
        if not scene:
            raise ValueError("本作没有这个场景。")
        # The database filters both route and horizon before reading ANY prose.
        rows = db.execute("""SELECT l.id,l.scene,l.speaker,l.original AS text,l.locator,
              s.title,s.route,s.source,r.seq,r.version,r.zh,r.note,r.pun,r.memories,
              r.author,r.reason,r.horizon,r.created,r.run
            FROM scenes s JOIN lines l ON l.scene=s.id
            LEFT JOIN revisions r ON r.seq=(SELECT seq FROM revisions WHERE line=l.id ORDER BY version DESC LIMIT 1)
            WHERE (s.route=? AND s.id<=?) OR (s.route=? AND s.id<=?) ORDER BY l.id""",
            (scene["route"],sid,COMMON,scene["fork"]))
        visible, last_change = [], 0
        for row in rows:
            row = dict(row)
            row["facts"] = json.loads(row.pop("memories") or "[]")
            row["version"] = row["version"] or 0
            row["stale"] = bool(row["seq"] and last_change > row["seq"] and row["author"] != "人工")
            last_change = max(last_change, row["seq"] or 0)
            visible.append(row)
        return dict(scene), visible

    @staticmethod
    def _memory(rows, before):
        known = {}
        for r in rows:
            if not r["seq"] or r["stale"] or r["horizon"] >= before or r["id"] >= before:
                continue
            for fact in r["facts"]:
                key = (fact["kind"], fact["key"])
                manual = r["author"] == "人工"
                if not manual and known.get(key, {}).get("manual"):
                    continue
                known[key] = dict(**fact, manual=manual, line=r["id"])
        return list(known.values())

    def view(self, sid, through=None):
        with self.transaction() as db:
            scene, visible = self._visible(db, sid)
            rows = [r for r in visible if r["scene"] == sid]
            if through is not None:
                if number(through) not in {r["id"] for r in rows}:
                    raise ValueError("阅读位置不在本场景。")
                rows = [r for r in rows if r["id"] <= through]
                rows = [dict(r,zh=None,note=None,pun=None,facts=[],reason=None,restricted=True)
                        if (r["horizon"] or 0)>through else r for r in rows]
            return dict(scene=scene, rows=rows, memory=self._memory(visible, rows[-1]["id"]+1))

    def history(self, sid, line):
        with self.transaction() as db:
            versions = []
            for r in db.execute("""SELECT r.* FROM revisions r JOIN lines l ON l.id=r.line
                      WHERE l.scene=? AND l.id=? ORDER BY r.version DESC""", (number(sid), number(line))):
                item = dict(r)
                item["facts"] = json.loads(item.pop("memories"))
                versions.append(item)
            return dict(versions=versions)

    @staticmethod
    def _save(db, row, item, author, reason, horizon, run=None):
        check_pair(row["text"], item["zh"])
        db.execute("""INSERT INTO revisions(line,version,zh,note,pun,memories,author,reason,created,horizon,run)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (row["id"],row["version"]+1,item["zh"],item["note"],
              item["pun"],compact(facts(item["facts"])),author,reason,now(),horizon,run))

    def revise(self, p):
        with self.transaction(True) as db:
            _, visible = self._visible(db, p["scene"])
            r = next((x for x in visible if x["id"] == number(p["line"]) and x["scene"] == p["scene"]), None)
            if not r or type(p.get("version")) is not int or r["version"] != p["version"]:
                raise ValueError("原句或版本已变化，请刷新再校订。")
            item = dict(zh=field(p["zh"], "译文", 4000), note=field(p.get("note",r["note"] or ""), "词注",800,True),
                        pun=field(p.get("pun",r["pun"] or ""), "双关",800,True),
                        facts=p.get("facts", r["facts"] if r["author"]=="人工" else []))
            self._save(db,r,item,"人工",field(p.get("reason") or "人工校订", "修订说明",500),r["horizon"] or r["id"])
            return dict(version=r["version"]+1)

    def _prepare(self, db, p):
        sid, ids = p["scene"], p["lines"]
        if not isinstance(ids,list) or not 1 <= len(ids) <= 6 or any(type(n) is not int for n in ids):
            raise ValueError("请在同一场景内选取连续 1–6 句。")
        _, visible = self._visible(db, sid)
        rows = [r for r in visible if r["scene"] == sid and r["id"] in ids]
        if ([r["id"] for r in rows] != ids or ids != list(range(ids[0], ids[0]+len(ids)))
                or sum(len(r["text"]) for r in rows)>1800):
            raise ValueError("选段应按原文顺序连续、位于本场景，合计不超过 1800 字。")
        before = ids[0]
        memory = self._memory(visible, before)
        focus = " ".join(r["speaker"]+" "+r["text"] for r in rows)
        memory.sort(key=lambda f:(f["key"] in focus, f["manual"], f["line"]), reverse=True)
        previous = [r for r in visible if r["id"]<before]
        def pair(r):
            known = not r["stale"] and r["horizon"] and r["horizon"] < before
            return dict(speaker=r["speaker"],ja=r["text"][:350],zh=(r["zh"] or "")[:350] if known else "",
                        human=r["author"]=="人工")
        corrections = [pair(r) for r in previous[:-5] if r["author"]=="人工"][-4:]
        lines = []
        for r in rows:
            _,value,_ = split_edges(r["text"])
            if not value.strip():
                raise ValueError("选段中存在只有控制符的行，请跳过该行。")
            item = dict(id=r["id"], speaker=r["speaker"], ja=value)
            if r["author"] == "人工" and r["horizon"] <= ids[-1]:
                item["approved"] = split_edges(r["zh"])[1]
            lines.append(item)
        payload = dict(memory=[], corrections=corrections, previous=[pair(r) for r in previous[-5:]], lines=lines,
                       required_count=len(lines),required_ids=ids,
                       instruction=f"请一次返回完整 {len(lines)} 句，按顺序逐个填满所有 id。不要只返回第一句。")
        model = p.get("model")
        system = system_for(model, ids)
        def too_long():
            encoded = compact(payload)
            if model == "offline-light":
                return len((system+encoded).replace("<|","＜|").encode()) > 6000
            return len(encoded)+len(system) > 12000
        # Keep current lines intact. Trim distant examples before discarding
        # approved terminology when a local short-context model is in use.
        def fit():
            for group in ("corrections","previous"):
                while payload[group] and too_long():
                    payload[group].pop(0)
        fit()
        if too_long():
            raise ValueError("选段超出当前模型的输入上限，请减少句数。")
        for fact in memory:
            payload["memory"].append(fact)
            if fact["manual"] and fact["key"] in focus:
                fit()
            if too_long():
                payload["memory"].pop()
                break
        # Optimistic concurrency: compare all relevant originals and versions after the model returns.
        stamp = digest([self.base.name,sid,ids,model,system,payload,
                        [(r["id"],r["version"]) for r in visible if r["id"]<=ids[-1]]])
        return rows, payload, stamp, len(memory)-len(payload["memory"]), system

    @staticmethod
    def _current_stamp(db, context):
        # The first preview remains compatible with the original CLI. Refresh
        # after an attempted request, even if it timed out or was interrupted.
        row = db.execute("SELECT attempts FROM translation_attempts WHERE context=?", (context,)).fetchone()
        return digest([context, row[0]]) if row else context

    @staticmethod
    def _authorize(p, rows, stamp):
        if p.get("stamp") != stamp:
            raise ValueError("上下文变化或本次翻译已提交，请重新预览。")
        model = next((m for m in models.options() if p.get("model")==m["id"]), None)
        if not model or (not model["local"] and p.get("allow_cloud") is not True):
            raise ValueError("请选择模型，云端需要逐次确认发送内容。")
        if any(r["author"] == "人工" for r in rows) and p.get("replace_reviewed") is not True:
            raise ValueError("含人工校订，请明确确认保留历史并重译。")
        return model

    def check_translation(self, p):
        """Validate before admission. The worker must recheck before sending."""
        with self.transaction() as db:
            rows, _, context, _, _ = self._prepare(db, p)
            return self._authorize(p, rows, self._current_stamp(db, context))

    def translate(self, p, preview_only=False):
        with self.transaction(write=not preview_only) as db:
            rows, payload, context, omitted, system = self._prepare(db, p)
            stamp = self._current_stamp(db, context)
            if preview_only:
                return dict(context=payload, omitted=omitted, stamp=stamp, system=system,
                            request_id=uuid.uuid4().hex)
            model = self._authorize(p, rows, stamp)
            # Consume once before inference. No transaction or job lock is held
            # across the model request, so browsing and proofreading still work.
            db.execute("""INSERT INTO translation_attempts(context,attempts) VALUES(?,1)
                          ON CONFLICT(context) DO UPDATE SET attempts=attempts+1""", (context,))
        response = dict(models.generate(model["id"],system,compact(payload)))
        raw = response.pop("text")
        try:
            items = parse_answer(raw, rows)
        except ValueError as exc:
            # Keep accounting even when prose fails validation. No rejected prose persists.
            exc.receipt = response
            raise
        with self.transaction(True) as db:
            if self._prepare(db, p)[2] != context:
                raise ValueError("翻译期间有校订，已保留原有版本，本次结果未写入。")
            run = uuid.uuid4().hex
            db.execute("INSERT INTO runs VALUES(?,?,?,?)",(run,model["id"],compact(response),now()))
            for r,item in zip(rows,items):
                self._save(db,r,item,model["id"],"局部重译" if r["version"] else "初译",rows[-1]["id"],run)
        return dict(run=run, omitted=omitted, **response)

    def review(self, sid, whole=False):
        with self.transaction() as db:
            _, visible = self._visible(db,sid)
        rows, issues, terms = [], [], {}
        for r in visible:
            if whole or r["scene"] == sid:
                rows.append(r)
                def mark(message):
                    issues.append(dict(id=r["id"],scene=r["scene"],message=message))
                if not r["zh"]:
                    mark("未译")
                else:
                    if r["stale"]:
                        mark("此前上下文已修订，请复核")
                    try:
                        check_pair(r["text"],r["zh"])
                    except ValueError as error:
                        mark(str(error))
                    for word,value in terms.items():
                        if word in r["text"] and value not in r["zh"]:
                            mark(f"核对 {word} → {value}")
            if not r["stale"]:
                for f in r["facts"]:
                    if f["kind"] in ("术语","称呼") and r["author"]=="人工":
                        terms[f["key"]] = f["value"]
        return rows,issues

    def export(self,p):
        rows,issues = self.review(p["scene"],p.get("whole") is True)
        fmt = p["format"]
        if fmt not in ("jsonl","tsv","txt","tmx"):
            raise ValueError("格式限 JSONL、TSV、TXT、TMX。")
        if fmt in ("txt","tmx") and any(not r["zh"] or r["stale"] for r in rows):
            raise ValueError("请先补全译文并复核过期版本。双语草稿可导出 JSONL / TSV。")
        for r in rows:
            if r["zh"]:
                check_pair(r["text"],r["zh"])
        folder = self.base / "exports"
        folder.mkdir(exist_ok=True)
        path = folder / f"scene-{p['scene']}-{uuid.uuid4().hex[:12]}.{fmt}"
        data = render(rows, fmt)
        with path.open("xb") as f:
            f.write(data)
        return dict(path=str(path), file=path.name, count=len(rows), issues=issues)


def render(rows,fmt):
    if fmt == "txt":
        return ("\n".join(r["zh"] for r in rows)+"\n").encode()
    if fmt == "jsonl":
        return "".join(compact(r)+"\n" for r in rows).encode()
    if fmt == "tsv":
        out = io.StringIO(newline="")
        w = csv.writer(out,delimiter="\t")
        keys = ["route","scene","title","id","speaker","text","zh","note","pun","version","author","locator","stale"]
        w.writerow(keys)
        for r in rows:
            # Spreadsheet-safe view. JSONL carries exact unmodified source strings.
            w.writerow(["'"+v if isinstance(v:=r[k],str) and v.lstrip().startswith(("=","+","-","@")) else v
                        for k in keys])
        return out.getvalue().encode("utf-8-sig")
    root = ET.Element("tmx",version="1.4")
    ET.SubElement(root,"header",creationtool="GalWorkbench",creationtoolversion="0.2.0",
                  segtype="sentence",o_tmf="GalWorkbench",adminlang="zh-CN",srclang="ja",datatype="PlainText")
    body = ET.SubElement(root,"body")
    for row in rows:
        tu = ET.SubElement(body,"tu",tuid=str(row["id"]))
        for lang, key in (("ja","text"),("zh-CN","zh")):
            pair = ET.SubElement(tu,"tuv",{"xml:lang":lang})
            ET.SubElement(pair,"seg").text = row[key]
    data = ET.tostring(root,encoding="utf-8",xml_declaration=True).replace(b"\r",b"&#13;")
    try:
        ET.fromstring(data)
    except ET.ParseError:
        raise ValueError("含 XML 不可表示的控制字符，请导出 JSONL。") from None
    return data
