"""Reader-facing route operations. Choice suggestions never choose an answer."""
from contextlib import closing,contextmanager
import base64
import json
import hashlib
import re
import secrets
import sqlite3
from pathlib import Path

import gal_routes as routes
import gal_storage
import gal_impact as impact
from reading_book import Book, digest, compact, now
from reading_text import field

_QUEUE="""CREATE TABLE IF NOT EXISTS seen_choices(
    key TEXT PRIMARY KEY, session TEXT, suggested TEXT, ignored INTEGER DEFAULT 0)"""
_INDEX="""CREATE TABLE IF NOT EXISTS route_signals(
    id INTEGER PRIMARY KEY, created TEXT, summary TEXT)"""

def _base(service):
    return gal_storage.reading(service.data.parent)/'books'

@contextmanager
def _read(service,game):
    path=_base(service)/digest(game)[:32]/'reading.sqlite3'
    if not path.is_file():
        yield None
        return
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=4)) as db:
        db.execute('PRAGMA trusted_schema=OFF')
        db.execute('BEGIN')
        yield db

def _has(db,table):
    return db is not None and db.execute('SELECT 1 FROM sqlite_master WHERE type=? AND name=?',('table',table)).fetchone()

def capture(service,game,sid,options,index,origin,anchor):
    service.get_game(game)
    if not 2<=len(options)<=32:return None
    key=secrets.token_hex(8)
    item=dict(key=key,options=options,index=index,origin=origin,session_id=sid,
              scene=anchor.get('scene'),line=anchor.get('line'),created=now())
    with Book(_base(service),game).transaction(True) as db:
        db.execute(_QUEUE)
        last=db.execute('SELECT suggested FROM seen_choices WHERE session=? ORDER BY rowid DESC LIMIT 1',(sid,)).fetchone()
        if last:
            previous=json.loads(last[0])
            if (impact.key(previous['options'])==impact.key(options) and
                    (previous['line']==item['line'] or
                     (previous['index'] is None and index is not None and previous['origin']=='journal'))):
                if index is not None and previous['index'] is None:
                    previous.update(index=index,origin=origin)
                    db.execute('UPDATE seen_choices SET suggested=? WHERE key=?',(compact(previous),previous['key']))
                return previous['key']
        db.execute('INSERT INTO seen_choices(key,session,suggested) VALUES(?,?,?)',(key,sid,compact(item)))
        return key

def _pending(db,seen):
    if _has(db,'seen_choices'):
        for k,raw in db.execute('SELECT key,suggested FROM seen_choices WHERE ignored=0 ORDER BY rowid DESC'):
            if k not in seen:yield json.loads(raw)

def _index(db):
    if _has(db,'route_signals'):
        row=db.execute('SELECT id,created,summary FROM route_signals ORDER BY id DESC LIMIT 1').fetchone()
        if row:return row[0],row[1],json.loads(row[2])
    return 0,None,{}

def live_hint(service,game,sid,key):
    """Supply a spoiler-free hint, never the text from another session."""
    if not key:return None
    with _read(service,game) as db:
        if not _has(db,'seen_choices'):return None
        row=db.execute('SELECT suggested FROM seen_choices WHERE key=? AND session=? AND ignored=0',(key,sid)).fetchone()
        if not row:return None
        if _has(db,'route_nodes') and db.execute(
                """SELECT 1 FROM route_nodes WHERE json_extract(data,'$.source_key')=?
                   OR EXISTS (SELECT 1 FROM json_each(data,'$.replays')
                              WHERE json_extract(value,'$.source_key')=?) LIMIT 1""",(key,key)).fetchone():
            return None
        item=json.loads(row[0])
        hint=_index(db)[2].get(impact.key(item['options']),{})
        name={'route':'疑似分线','later':'后续触发','short':'短期变化'}.get(hint.get('kind'),'待判断')
        return dict(key=key,count=len(item['options']),label=name,reason=hint.get('reason','请核对选项，必要时先留档。'))

def _explain(result,signals,moon):
    inferred=impact.played(result['nodes'])
    for n in result['nodes']:
        if n['kind']!='choice':continue
        signals_for_node=[]
        if n['impact']!='unknown' or n['evidence']:
            signals_for_node.append(impact.signal(n['impact'],n['evidence'] or '按自己的游玩记录标注。','手记','个人标注'))
        script=signals.get(impact.key(n['options']))
        if script:signals_for_node.append(script)
        if n['id'] in moon:signals_for_node.append(moon[n['id']])
        if n['id'] in inferred:signals_for_node.append(inferred[n['id']])
        kinds={s['kind'] for s in signals_for_node if s['kind']!='unknown'}
        n['signals']=signals_for_node
        n['assessment']=('conflict' if len(kinds)>1 else next(iter(kinds),'unknown'))
    return result

def _decode(raw):
    if raw.startswith((b'\xff\xfe',b'\xfe\xff')):return raw.decode('utf-16')
    for codec in ('utf-8-sig','cp932','gb18030'):
        try:
            s=raw.decode(codec)
        except UnicodeDecodeError:continue
        if '\0' not in s:return s
    raise ValueError('无法识别文字编码，请选择已展开的明文 KS。')

def safe_slug(value: str) -> str:
    text = value.strip().replace("\\", "/")
    text = re.sub(r"[<>:\"/\\|?*\x00-\x1f]+", "_", text)
    text = re.sub(r"\s+", " ", text).strip(" ._")
    if not text:
        text = "game"
    digest = hashlib.sha1(value.encode("utf-8", errors="ignore")).hexdigest()[:8]
    return f"{text[:64]}_{digest}"


def _extracted(service,entry):
    from reading_sources import _local
    title=entry.get('display_name') or entry.get('title')
    if not title:return []
    base=service.tools/'game_analysis'/'kirikiri'/safe_slug(title)/'extract'
    if not _local(base) or not base.is_dir():return []
    import os
    texts=[]
    todo=[base]
    count=size=0
    while todo:
        directory=todo.pop()
        with os.scandir(directory) as files:
            for item in files:
                count+=1
                if count>5000:raise ValueError('提取目录较大，请改选单独的 KS 明文。')
                path=Path(item.path)
                if not _local(path):continue
                if item.is_dir(follow_symlinks=False):
                    if len(path.parts)-len(base.parts)<8:todo.append(path)
                elif path.suffix.lower()=='.ks' and item.is_file(follow_symlinks=False):
                    info=item.stat(follow_symlinks=False)
                    if info.st_nlink!=1:continue
                    size+=info.st_size
                    if size>8*1024*1024 or len(texts)>=256:raise ValueError('超过 8 MiB 或 256 份，请分开选取脚本。')
                    with path.open('rb') as f:raw=f.read(info.st_size+1)
                    if len(raw)!=info.st_size:raise ValueError('脚本内容变化，请重新分析。')
                    texts.append(_decode(raw))
    return texts

def _build_index(service,game,entry,p):
    if p.get('from_extracted') is True:
        texts=_extracted(service,entry)
        if not texts:raise ValueError('没找到本作已经展开的 KAG 脚本。可以选择本机 KS 明文。')
    else:
        raw=p.get('files')
        if not isinstance(raw,list) or not 1<=len(raw)<=128:raise ValueError('请选择 1–128 份 KS 明文。')
        texts=[_decode(base64.b64decode(field(s,'脚本',950000),validate=True)) for s in raw]
    mapping=impact.analyze(texts)
    if not mapping:raise ValueError('未识别到支持的 KAG 选项组。原有判断已保留。')
    with Book(_base(service),game).transaction(True) as db:
        db.execute(_INDEX)
        if p.get('index_version')!=_index(db)[0]:raise ValueError('脚本依据已更新，请刷新。')
        db.execute('INSERT INTO route_signals(created,summary) VALUES (?,?)',(now(),compact(mapping)))

def dispatch(service,p):
    if not isinstance(p,dict) or 'entries' in p:
        raise ValueError('路线图仅接受本机已核对的旧记录。')
    game=field(p.get('game_id'),'作品编号',1024)
    entry=service.get_game(game)
    action=p.get('action')
    if action=='locate':
        with _read(service,game) as db:
            if _has(db,'live_entries'):
                if type(p.get('id')) is not int:raise ValueError('请选择已记录的节点。')
                node=next((n for n in routes.dispatch(service,dict(action='map',game_id=game))['nodes'] if n['id']==p['id']),None)
                if node and p.get('capture_key') is not None:
                    node=next((e for e in routes._events(node) if e['source_key']==p['capture_key']),None)
                if node and node['line']:
                    match=db.execute('''SELECT e.pos,s.route FROM live_entries e JOIN lines l ON l.id=e.line
                         JOIN scenes s ON s.id=l.scene WHERE e.line=? AND l.scene=? AND e.session_id=?''',
                         (node['line'],node['scene'],node['session_id'])).fetchone()
                    if match:return dict(pos=match[0],route=match[1],scene=node['scene'])
        raise ValueError('此处没有关联到随玩原文。')
    if action=='moon_preview':
        import gal_moon_routes
        return gal_moon_routes.preview(service,game)
    if action=='moon_recall':
        import gal_moon_routes
        if type(p.get('id')) is not int:raise ValueError('请选择 MOON 旧记录节点。')
        node=next((n for n in routes.dispatch(service,dict(action='map',game_id=game))['nodes']
                   if n['id']==p['id'] and n.get('origin')=='moon'),None)
        if not node:raise ValueError('请先选择一个已接入的旧记录节点。')
        return gal_moon_routes.recall(service,game,node['source_key'])
    if action=='moon_import':
        import gal_moon_routes
        result=routes.import_moon(service,game,p.get('version'),gal_moon_routes.entries(service,game))
    elif action=='index':
        _build_index(service,game,entry,p)
        result=routes.dispatch(service,dict(action='map',game_id=game))
    elif action=='ignore':
        k=field(p.get('key'),'候选',16)
        with _read(service,game) as db:
            if not _has(db,'seen_choices'):raise ValueError('没有相应的待确认选项。')
        with Book(_base(service),game).transaction(True) as db:
            if not db.execute('UPDATE seen_choices SET ignored=1 WHERE key=?',(k,)).rowcount:
                raise ValueError('未找到候选。')
        result=routes.dispatch(service,dict(action='map',game_id=game))
    else:
        if action=='add' and p.get('source_key'):
            with _read(service,game) as db:
                item=next((i for i in _pending(db,set()) if i['key']==p['source_key']),None)
            if not item:raise ValueError('候选已失效，请刷新路线图。')
            p=dict(p,scene=item['scene'],line=item['line'],session_id=item['session_id'] if item['line'] else None)
        result=routes.dispatch(service,p)
    if result.get('unchanged'):return result
    result['auto_routes']=service.live.routes_enabled(game) if hasattr(getattr(service,'live',None),'routes_enabled') else True
    result['pending_more']=False
    with _read(service,game) as db:
        idx,date,signals=_index(db)
        result.update(index_version=idx,index_date=date)
        result['pending']=[]
        seen={e['source_key'] for n in result['nodes'] for e in routes._events(n)}
        for item in _pending(db,seen):
            if len(result['pending'])>=48:
                result['pending_more']=True
                break
            item['signal']=signals.get(impact.key(item['options']))
            result['pending'].append(item)
    moon={}
    if any(n.get('origin')=='moon' for n in result['nodes']):
        import gal_moon_routes
        moon=gal_moon_routes.signals(service,game,result['nodes'])
    return _explain(result,signals,moon)
