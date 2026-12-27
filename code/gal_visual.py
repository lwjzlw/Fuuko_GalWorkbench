"""Transient game-local menu verification. Never save coordinates or pixels."""
from __future__ import annotations
import hashlib
import re
import threading
import time
import unicodedata

import gal_choices

SYSTEM = re.compile(
    r'セーブ|ロード画面|ロードします|データを読み|タイトル画面|バックログ|回想モード|'
    r'操作説明|シナリオセレクト|オプション|履歴|存档|读档|读取进度|设置|'
    r'游戏结束|退出游戏|章节选择|是否退出|返回标题|回看记录|'
    r'^(?:load|save|quit|settings|cancel|history|chapter|gallery|config|'
    r'キャンセル|はい|いいえ|いいえ、戻る|是|否|取消|关闭|返回|确定|stage\s*\d+)$',re.I)


def system_screen(lines):
    if sum(r.get('h',0)>max(28,3*r.get('w',1000)) for r in lines)>=3:
        # WinRT sometimes reads a vertical stack of NScripter system
        # commands or save slots by columns. Never store the garbled string.
        return True
    return any(SYSTEM.search(unicodedata.normalize('NFKC',r.get('text','')).strip()) for r in lines)


LOAD_KEY='load-confirmation'
_PROMPT=re.compile(r'(?:記録\d{1,3}をロードします[。.]よろしいですか\?|'
                   r'(?:この(?:セーブ)?データを)?ロードしますか\?|'
                   r'(?:确定|确认|是否)(?:要)?(?:读取|载入)(?:此|这个|该)?存档(?:吗)?\?)')


def load_dialog(lines, dx, dy, width, height):
    """Only a full prompt and two aligned, unambiguous in-game buttons."""
    if not 3<=len(lines)<=6:
        return ()
    key=lambda r:gal_choices._key(r['text'])
    yes=[r for r in lines if key(r) in ('はい','是','确定','确认')]
    no=[r for r in lines if key(r) in ('いいえ','否','取消')]
    if len(yes)!=1 or len(no)!=1:
        return ()
    a,b=yes[0],no[0]
    head=sorted((r for r in lines if r!=a and r!=b),key=lambda r:r['x'])
    if not _PROMPT.fullmatch(''.join(map(key,head))):
        return ()
    if (min(a['h'],b['h'])<9 or abs(a['y']-b['y'])>min(a['h'],b['h'])*.55
            or any(r['y']+r['h']>=min(a['y'],b['y']) for r in head)
            or max(a['x'],b['x'])-min(a['x']+a['w'],b['x']+b['w'])<10):
        return ()
    return tuple((max(0,dx+r['x']-4),max(0,dy+r['y']-3),
                  min(width,dx+r['x']+r['w']+4),min(height,dy+r['y']+r['h']+3)) for r in (a,b))


def text_rects(lines, options, dx, dy, width, height):
    """Conservative text-sized targets unless the actual button is delineated."""
    if not options:
        return ()
    boxes = [(r['x'],r['y'],r['w'],r['h'],gal_choices._CURSOR.sub('',r['text'].strip()))
             for r in lines if r.get('h',0)>=8 and r.get('text','').strip()]
    parts=gal_choices._bands(boxes)
    rows=[s for s in parts if s[4] in options]
    if [r[4] for r in rows]!=options:
        return ()
    return tuple((max(0,dx+x-h),max(0,dy+y-h//4),min(width,dx+x+w+h),min(height,dy+y+h+h//4))
                 for x,y,w,h,_ in rows)


def anchor(image,rects):
    """Coarse luminance signature outside every menu row. Ignore plain screens."""
    gray=image.convert('L').resize((16,12))
    values=[v//16 for i,v in enumerate(gray.tobytes())
            if i//16<10 and all(not (y0-8<=(i//16+.5)*image.height/12<=y1+8) for x0,y0,x1,y1 in rects)]
    if len(values)<24 or len(set(values))<4:
        return None
    return hashlib.sha256(bytes(values)).hexdigest()[:24]


def _samples(image,rects):
    return [image.crop(rect).resize((48,10)).convert('RGB').tobytes() for rect in rects]


def _difference(a,b):
    return sum(abs(x-y) for x,y in zip(a,b))/len(a)


class Evidence:
    """Confirm one press/release on a row, then two frames without the menu.
    Observing starts with an up sample. An interrupted drag, a second click,
    a stale frame, a modal window, or a loss of ownership invalidates the guess.
    """
    def __init__(self, key, options, rects, image, now):
        if not rects or len(rects)!=len(options):
            raise ValueError('无法确认选项位置。')
        self.key,self.options,self.rects=key,list(options),tuple(rects)
        self.before=_samples(image,rects)
        self.anchor=anchor(image,rects)
        self.size=image.size
        self.last=now
        self.up=False
        self.held=None
        self.hit=None
        self.vanished=None
        self.replaced=None
        self.done=False

    def sample(self, pointer, now):
        if self.done:return
        if pointer is None and not self.held and not self.hit:
            self.up=False
            return
        if pointer is None or now-self.last>1.65:
            self.done=True
            return
        down,x,y=pointer
        if self.hit:
            if down:self.done=True
            return
        hit=[i for i,(l,t,r,b) in enumerate(self.rects) if l<x<r and t<y<b]
        row=hit[0] if len(hit)==1 else None
        if self.held is not None:
            i,start=self.held
            if row!=i or now-start>1.25:
                self.done=True
            elif not down:
                self.hit=(i,now)
                self.held=None
        elif not down:
            self.up=True
        elif self.up and self.vanished is None:
            if row is None:self.done=True
            else:self.held=(row,now)

    def frame(self, image, options, now, blocked=False):
        if self.done:return None
        if blocked or image.size!=self.size or now-self.last>1.65:
            self.done=True
            return None
        self.last=now
        if options==self.options:
            if self.vanished is not None or self.hit and now-self.hit[1]>1.5:
                self.done=True
            return None
        if self.hit is None or now-self.hit[1]>2.6:
            self.done=True
            return None
        values=[_difference(a,b) for a,b in zip(self.before,_samples(image,self.rects))]
        if options:
            # A quiz can replace every label without hiding the buttons.
            # Require disjoint strings and multiple visibly changed rows.
            if (set(options).intersection(self.options) or sum(v>.65 for v in values)<max(2,len(values)-1)
                    or self.replaced and self.replaced!=options):
                self.done=True
                return None
            if not self.replaced:
                self.replaced=list(options)
                self.vanished=None
        elif self.replaced:
            self.done=True
            return None
        elif sum(v>6 for v in values)<max(2,len(values)-1):
            if self.vanished is not None:self.done=True
            return None
        if self.vanished is None:
            self.vanished=now
        elif now-self.vanished>=.24:
            self.done=True
            return self.hit[0]
        return None


class Watch:
    """One bounded sampler only for a confirmed menu in its foreground window."""
    def __init__(self):
        self.lock=threading.Lock()
        self.stop=threading.Event()
        self.evidence=None
        self.bound=None

    def cancel(self):
        self.stop.set()
        with self.lock:
            self.evidence=None

    def watching(self,key):
        with self.lock:
            item=self.evidence
            return bool(item and item.key==key and not item.done)

    def arm(self, window, key, options, rects, image, valid):
        self.cancel()
        binding=getattr(window,'bound',None)
        if not key or not binding or not rects or len(rects)!=len(options):
            return
        tick=threading.Event()
        item=Evidence(key,options,rects,image,time.monotonic())
        with self.lock:
            self.stop=tick
            self.bound=binding
            self.evidence=item
        def run():
            try:
                while not tick.wait(.014):
                    if not valid():break
                    state=window.pointer(binding)
                    with self.lock:
                        if tick.is_set() or self.evidence is not item or item.done:return
                        item.sample(state,time.monotonic())
            except Exception:
                pass
            with self.lock:
                if self.evidence is item:item.done=True
        threading.Thread(target=run,name='Gal menu',daemon=True).start()

    def check(self, window, image, options, blocked=False):
        with self.lock:
            item=self.evidence
            if not item:return None
            index=item.frame(image,options,time.monotonic(),blocked or getattr(window,'bound',None)!=self.bound)
            if item.done:
                self.evidence=None
                self.stop.set()
            if index is not None:
                return item,index
        return None
