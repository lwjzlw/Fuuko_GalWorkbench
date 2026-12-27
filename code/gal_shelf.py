"""Offline title labels and reversible edition relationships. Never rewrite the library."""
from collections import defaultdict
from datetime import datetime, timezone
import json
import re
import unicodedata

import gal_vndb as v

_TRIAL = re.compile(r'体[験驗]版|体验版|體驗版|試遊版|お試し版|试玩版|試玩版|(?:^|[\W_])(?:demo|trial)(?:$|[\W_])', re.I)
_MODES = ('auto', 'separate', 'full', 'trial')


def _norm(text):
    return ''.join(x for x in unicodedata.normalize('NFKC', text or '').casefold() if x.isalnum())


def _trial(game):
    return bool(_TRIAL.search(str(game.get('title') or '') + ' ' + str(game.get('path') or '').replace('\\','/').split('/')[-1]))


def validate(data):
    if not isinstance(data, dict) or data.get('version') != 1 or not isinstance(data.get('items'), dict):
        raise ValueError('书架资料格式不正确。')
    for key, row in data['items'].items():
        v._game(key)
        if not isinstance(row, dict) or row.get('mode', 'auto') not in _MODES:
            raise ValueError('版本关系无效。')
        for k, value in row.items():
            if k not in ('mode','parent','title','variant','binding','stamp','identified','evidence') or not v._text(value, 1024):
                raise ValueError('书架字段无效。')
        if row.get('parent') and (row.get('mode') != 'trial' or row['parent'] == key):
            raise ValueError('不能关联到自身或非体验版条目。')
    return data['items']


class Shelf:
    def __init__(self, root):
        self.root = root
        self.path = root / 'vndb' / 'shelf.json'

    def items(self):
        with v._STORE_LOCK:
            info = v._safe_path(self.root,self.path)
            if not info:
                return {}
            if info[2] > v._INDEX_LIMIT:
                raise ValueError('书架资料过大。')
            return validate(json.loads(self.path.read_text(encoding='utf-8-sig'),object_pairs_hook=v._unique))

    def save(self, rows):
        data = dict(version=1, items=rows)
        validate(data)
        raw = json.dumps(data,ensure_ascii=False,indent=1).encode('utf-8')
        if len(raw) > v._INDEX_LIMIT:
            raise ValueError('书架资料过大。')
        with v._STORE_LOCK:
            v._atomic(self.root,self.path,raw)

    def change(self, key, body, games, links):
        mode, parent = body.get('mode'), body.get('parent','')
        if mode not in _MODES or body.get('confirmed') is not True or not isinstance(parent,str):
            raise ValueError('请选择版本关系。')
        with v._STORE_LOCK:
            rows = self.items()
            row = rows.setdefault(key,{})
            if body.get('stamp') != row.get('stamp',''):
                raise ValueError('版本信息已更改，请刷新后再试。')
            if parent:
                target = games.get(parent)
                if mode != 'trial' or key == parent or not target or target.get('deleted'):
                    raise ValueError('请选择另一部在库的完整版。')
                rule = rows.get(parent,{}).get('mode','auto')
                if rule == 'trial' or (rule == 'auto' and _trial(target)):
                    raise ValueError('体验版不能作为完整版。')
                a, b = links.get(key), links.get(parent)
                if a and b and a['id'] != b['id']:
                    raise ValueError('两项 VNDB 作品不同，请先核对作品关联。')
            row.pop('parent',None)
            if parent:
                row['parent'] = parent
            row.update(mode=mode,stamp=datetime.now(timezone.utc).isoformat(timespec='microseconds'))
            self.save(rows)
        return {'ok':True}


def decorate(games, rows):
    """A repeat VN ID alone never proves that one of the releases is a trial."""
    active = {g['id']:g for g in games if g.get('id') and not g.get('deleted')}
    groups = defaultdict(list)
    for key, g in active.items():
        m = g.get('vndb') or {}
        row = rows.get(key, {})
        rule = row.get('mode','auto')
        role = ('trial' if _trial(g) else 'normal') if rule == 'auto' else rule
        if not row.get('binding') or row['binding'] == m.get('id'):
            label, variant = row.get('title'), row.get('variant')
        else:
            label = variant = None
        title = label or m.get('alttitle') or m.get('title') or g.get('title') or ''
        if not label and not variant and m and not row.get('binding'):
            # Keep obvious edition qualifiers on newly linked copies too.
            suffix = re.search(r'(?:^|[\s_（(\-])((?:Full[ _-]?)?HD(?: Edition)?|Plus|豪華版|重制版|限定版|完全版|R18|REFLECTION BLUE|EX|第[一二三四五六七八九十0-9]+[篇章])(?:[）)]|$)',g.get('title') or '',re.I)
            if suffix and _norm(suffix[1]) not in _norm(title):
                variant = suffix[1]
        if variant:
            title += ' · ' + variant
        if role == 'trial' and not _TRIAL.search(title):
            title += ' · 体验版'
        g['shelf_title'] = title
        if row.get('identified') and (not g.get('engine') or g['engine'].startswith('Unknown/') or 'or ARC-based' in g['engine']):
            g.update(registered_engine=g.get('engine',''),engine=row['identified'],file_evidence=row.get('evidence',''))
        g['edition'] = dict(mode=rule,role=role,stamp=row.get('stamp',''),parent='',trials=[],folded=False)
        if role not in ('trial','separate'):
            groups[m.get('id') or ('name', _norm(g.get('title','')), _norm(g.get('company','')))].append(key)
    for key,g in active.items():
        e = g['edition']
        if e['role'] != 'trial':
            continue
        vid = g.get('vndb',{}).get('id')
        link = rows.get(key,{}).get('parent')
        if e['mode'] == 'auto':
            name = _norm(_TRIAL.sub('',g.get('title','')))
            company = _norm(g.get('company',''))
            options = groups.get(vid or ('name',name,company),[]) if vid or (len(name)>=3 and company) else []
            explicit = [i for i in options if active[i]['edition']['role']=='full']
            candidates = explicit or options
            if len(candidates)==1:
                link = candidates[0]
        target = active.get(link)
        if not target or target['edition']['role']=='trial':
            continue
        other = target.get('vndb',{}).get('id')
        if vid and other and vid!=other:
            continue
        # Keep the trial accessible if the full copy goes missing or is not launchable.
        e.update(parent=link,folded=bool(target.get('launch_available') and target.get('available', True)))
        target['edition']['trials'].append(key)
    for g in games:
        # An explicitly hidden entry stays hidden. Only expose a count on its parent.
        if g.get('deleted') and (parent:=rows.get(g.get('id'),{}).get('parent')) in active:
            e = active[parent]['edition']
            e['hidden_trials'] = e.get('hidden_trials',0) + 1
