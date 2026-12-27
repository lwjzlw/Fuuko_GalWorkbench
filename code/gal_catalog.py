"""Local VNDB companion. Reading the shelf is strictly offline."""
from __future__ import annotations
import re
import threading

import gal_storage
import gal_vndb
import gal_shelf


class Catalog:
    def __init__(self, service):
        self.service = service
        self.store = gal_vndb.Store(gal_storage.home(service.data.parent))
        self.shelf = gal_shelf.Shelf(gal_storage.home(service.data.parent))
        self.lock = threading.Lock()
        self.by_image = {}

    def view(self, values):
        """A damaged optional index must not stop the reader or game launcher."""
        try:
            rows = self.store.items()
            images = {}
            for g in values.get('games', []):
                item = rows.get(g.get('id'))
                if not item or g.get('deleted'):
                    continue
                image = item.get('image')
                # No remote URLs are accepted by a browser cover request.
                if image and self.store.cover(item):
                    images[image['id']] = item
                    item['cover'] = image['id']
                g['vndb'] = {k: x for k, x in item.items() if k != 'image'}
            self.by_image = images
        except (ValueError, OSError):
            values['vndb_error'] = '本机 VNDB 索引暂不可用，已保留原文件。'
        try:
            gal_shelf.decorate(values.get('games', []), self.shelf.items())
        except (ValueError, OSError, RecursionError):
            values['shelf_error'] = '本机版本设置不可用，暂时列出全部版本。'
        return values

    def picture(self, key):
        item = self.by_image.get(key)
        if item:
            path = self.store.cover(item)
            if path:
                return path.read_bytes()
        return None

    def request(self, body):
        service = self.service
        with service.lock:
            if service.shutting_down:
                raise ValueError('正在关闭后台。')
            service.reading_active += 1
        try:
            return self._run(body)
        finally:
            with service.lock:
                service.reading_active -= 1

    def _run(self, body):
        key = body.get('game_id')
        game = self.service.library()['games'].get(key) if isinstance(key, str) else None
        if not game or game.get('deleted'):
            raise ValueError('请先选择游戏库中可见的作品。')
        action = body.get('action')
        if action == 'edition':
            with self.lock:
                return self.shelf.change(key,body,self.service.library()['games'],self.store.items())
        if action == 'search':
            raw = body.get('term')
            if not isinstance(raw, str) or not raw.strip() or len(raw) > 160:
                raise ValueError('请输入作品名或 VNDB 编号。')
            term = raw.strip()
            url = re.fullmatch(r'https://vndb\.org/(v[1-9][0-9]{0,9})/?', term)
            if url:
                term = url[1]
            if '/' in term or re.fullmatch(r'p[0-9]+', term):
                raise ValueError('请输入作品名或 v 开头的作品编号。')
            rows, more = gal_vndb.query([term])
            def rank(item):
                names = [item['title'], item['alttitle'], *item['titles'], *item['aliases']]
                return (term.casefold() not in [t.casefold() for t in names], -item['votecount'])
            return {'items': [{k: v for k, v in row.items() if k != 'image'}
                              for row in sorted(rows, key=rank)[:40]], 'more': more or len(rows) > 40}
        if action not in ('link', 'refresh', 'unlink', 'find_cover') or body.get('confirmed') is not True:
            raise ValueError('请确认要应用的资料操作。')
        with self.lock:
            current = self.store.get(key) or {}
            if body.get('expected') != current.get('updated_at', ''):
                raise ValueError('关联已改变，请刷新再试。')
            if action == 'unlink':
                self.store.set(key, None)
                return {'ok': True}
            identifier = body.get('id') if action == 'link' else current.get('id')
            if not isinstance(identifier, str) or not re.fullmatch(r'v[1-9][0-9]{0,9}', identifier):
                raise ValueError('请选择具体的 VNDB 作品。')
            if action == 'find_cover':
                alt = gal_vndb.alternate(identifier)
                if not alt:
                    return {'ok': True, 'warning': '未找到合适的正式发行版封面，已保留现状。'}
                item = dict(current, **alt)
                if not self.store.cover(item):
                    self.store.save_cover(item, gal_vndb.fetch_cover(item))
                self.store.set(key,item)
                return {'ok': True}
            rows, _ = gal_vndb.query([identifier])
            if len(rows) != 1 or rows[0]['id'] != identifier:
                raise ValueError('VNDB 未返回所选作品，原关联不变。')
            item = rows[0]
            warning = ''
            if (identifier == current.get('id') and current.get('cover_release')
                    and self.store.cover(current)):
                item.update(image=current['image'],cover_release=current['cover_release'])
            if item['image'] and not self.store.cover(item):
                try:
                    self.store.save_cover(item, gal_vndb.fetch_cover(item))
                except (ValueError, OSError):
                    if identifier == current.get('id') and self.store.cover(current):
                        item['image'] = current['image']
                    warning = '资料已更新，封面暂未取到，可稍后再刷新。'
            if action == 'link':
                item['source'] = 'VNDB · 手动选择'
            self.store.set(key, item)
            return {'ok': True, 'warning': warning}
