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
    # Empty slots are often returned as "№ Data" or OCR fragments of it.
    labels=[r.get('text','') for r in lines]
    if sum('№' in label or bool(re.search(r'\bno\s*data\b',label,re.I)) for label in labels)>=3:
        return True
    if any(re.search(r'\b(?:scenari[o0]|illustration|characterdesign|originalstory)[:：]',
                     re.sub(r'\s+','',label),re.I) for label in labels):
        return True
    # Spaced chapter cards can look like a numbered two-line choice.
    if (len(lines)==2 and any(re.search(r'\d',s) for s in labels)
            and all(r.get('w',0)>1.5*r.get('h',0)*max(1,len(gal_choices._key(s)))
                    for r,s in zip(lines,labels))):
        return True
    if sum(r.get('h',0)>max(28,3*r.get('w',1000)) for r in lines)>=3:
        # WinRT sometimes reads a vertical stack of NScripter system
        # commands or save slots by columns. Never store the garbled string.
        return True
    return any(SYSTEM.search(unicodedata.normalize('NFKC',r.get('text','')).strip()) for r in lines)


LOAD_KEY='load-confirmation'
_PROMPT=re.compile(r'(?:(?:記録|しおり)\d{1,3}をロードします[。.]よろしいですか\?|'
                   r'(?:この(?:セーブ)?データを)?ロードしますか\?|'
                   r'(?:确定|确认|是否)(?:要)?(?:读取|载入)(?:此|这个|该)?存档(?:吗)?\?|'
                   r'要(?:读取|载入)(?:此|这个|该)?存档吗\?)')


def _value(image):
    # Orange or blue hover highlights can disappear in grayscale.
    from PIL import ImageChops
    r,g,b=image.convert('RGB').split()
    return ImageChops.lighter(ImageChops.lighter(r,g),b)


def contrast_load(lines, image, read, dx, dy, width, height):
    """Recover low-contrast labels only behind a complete Japanese prompt.

    Keep the original question intact. Require a second read of BOTH buttons
    with the visible one still in the same place on this very frame.
    """
    key=lambda r:gal_choices._key(r['text'])
    labels=('はい','いいえ')
    known=[r for r in lines if key(r) in labels]
    if not 2<=len(lines)<=5:
        return ()
    if not known and any('ロードします' in key(r) or '記録' in key(r) for r in lines):
        # A hover may reduce the recognized answer to a single kana.
        # Recheck the question and a full label in this frame before proceeding.
        if any('セーブ' in key(r) for r in lines):
            return ()
        lines=read(_value(image))
        known=[r for r in lines if key(r) in labels]
        if len(known)==2:
            return load_dialog(lines,dx,dy,width,height)
    if len(known)!=1:
        return ()
    head=sorted((r for r in lines if r not in known),key=lambda r:r['x'])
    if _PROMPT.fullmatch(''.join(map(key,head))):
        gray=_value(image)
        if gray.getextrema()[1]<225:
            return ()
        bright=read(gray.point(lambda c:255 if c>=225 else 0))
    else:
        # Textured backgrounds can merge rows or split small kana. A visible
        # answer is only an anchor for a second OCR pass, never a load signal.
        y,h=known[0]['y'],known[0]['h']
        if (h<9 or y<2*h or any('セーブ' in key(r) for r in lines)
                or not any('記録' in key(r) or r['h']>3*h for r in head)):
            return ()
        def band(top,bottom,highlight):
            crop=image.crop((0,top,image.width,bottom))
            mono=_value(crop) if highlight else crop.convert('L')
            return [dict(r,y=r['y']+top) for r in read(mono.point(lambda c:255 if c>=228 else 0))]
        head=sorted(band(max(0,y-4*h),y-h//3,False),key=lambda r:r['x'])
        if not _PROMPT.fullmatch(''.join(map(key,head))):
            return ()
        bright=band(y-h//2,min(image.height,y+2*h),True)
        if len(bright)!=2:
            return ()
    buttons=[r for r in bright if key(r) in labels]
    same=[r for r in buttons if key(r)==key(known[0])]
    if (len(buttons)!=2 or len(same)!=1
            or any(abs(same[0][k]-known[0][k])>4 for k in ('x','y','w','h'))):
        return ()
    return load_dialog(head+buttons,dx,dy,width,height)


def stacked_load(lines, image, read, dx, dy):
    """Verify two stacked Chinese buttons when OCR dropped a single glyph.

    Use a complete question to locate the area, never infer Yes from a lone No.
    Require two distinct glyph bounds and reread the actual pixels side by side.
    """
    prompts=[r for r in lines if _PROMPT.fullmatch(gal_choices._key(r['text']))]
    if len(prompts)!=1 or any(re.search(r'保存|覆盖|退出|删除|返回标题',r['text']) for r in lines):
        return ()
    rects=_stacked_pixels(prompts[0],lines,image,read,dx,dy)
    if not rects and image.mode in ('RGB','RGBA'):
        rects=_stacked_pixels(prompts[0],lines,_value(image),read,dx,dy)
    return rects


def _stacked_pixels(p,lines,image,read,dx,dy):
    h=p['h']
    if not 9<=h<=min(image.height//4,image.width//8):
        return ()
    x=p['x']+p['w']//2
    top=p['y']+h+h//3
    left=max(0,x-h)
    if top+2*h>image.height or left>=image.width or x<0:
        return ()
    gray=image.crop((left,top,min(image.width,x+h),min(image.height,p['y']+5*h))).convert('L')
    lo,hi=gray.getextrema()
    if hi-lo<60:
        return ()
    background=gray.resize((1,1)).getpixel((0,0))
    if background<(hi+lo)/2:
        mask=gray.point(lambda c:255 if c>lo+.58*(hi-lo) else 0)
    else:
        mask=gray.point(lambda c:255 if c<hi-.58*(hi-lo) else 0)
    bounds=[]
    for run in re.finditer(b'\x01+',bytes(mask.getprojection()[1])):
        a,b=run.span()
        l,_,r,_=mask.crop((0,a,mask.width,b)).getbbox()
        if not (.65*h<=b-a<=1.3*h and .6*h<=r-l<=1.25*h):
            return ()
        bounds.append((l+left,a+top,r+left,b+top))
    if len(bounds)!=2:
        return ()
    a,b=bounds
    if b[1]-a[3]>h or abs(a[0]+a[2]-b[0]-b[2])>.5*h:
        return ()
    from PIL import Image
    strip=Image.new('L',(8*h,4*h),background)
    for i,(l,t,r,bottom) in enumerate(bounds):
        strip.paste(image.crop((l-3,t-1,r+3,bottom+1)).convert('L'),(h+i*round(1.25*h),h))
    glyphs=''.join(gal_choices._key(r['text']) for r in sorted(read(strip),key=lambda row:row['x']))
    if glyphs not in ('是否','否是'):
        return ()
    if glyphs=='否是':
        bounds.reverse()
    for label,(l,t,r,bottom) in zip('是否',bounds):
        seen=[row for row in lines if gal_choices._key(row['text'])==label]
        if len(seen)>1 or any(not (l<=row['x']+row['w']/2<=r and t<=row['y']+row['h']/2<=bottom)
                              for row in seen):
            return ()
    return tuple((l+dx,t+dy,r+dx,bottom+dy) for l,t,r,bottom in bounds)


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
    if len(head)==1 and key(a)=='是' and key(b)=='否':
        p=head[0]
        h=p['h']
        first,last=sorted((a,b),key=lambda row:row['y'])
        gap=last['y']-first['y']-first['h']
        if (h>=9 and .35*h<=first['y']-p['y']-h<=2*h and 1<=gap<=h
                and all(.6*h<=v<=1.3*h for r in (a,b) for v in (r['w'],r['h']))
                and all(abs(r['x']+r['w']/2-p['x']-p['w']/2)<.5*h for r in (a,b))
                and abs(a['x']+a['w']/2-b['x']-b['w']/2)<.25*h):
            return tuple((dx+r['x'],dy+r['y'],dx+r['x']+r['w'],dy+r['y']+r['h']) for r in (a,b))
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
        self.overlay_seen=False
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

    def check(self, window, image, options, blocked=False, *, load_rects=None):
        with self.lock:
            item=self.evidence
            if not item:return None
            # The normalized labels stay ['yes','no'] even when their places
            # change. A click on old hit boxes cannot prove a load in that case.
            if item.key==LOAD_KEY and load_rects:
                blocked |= (len(item.rects)!=len(load_rects) or
                            any(abs(a-b)>4 for old,new in zip(item.rects,load_rects)
                                for a,b in zip(old,new)))
            same=getattr(window,'bound',None)==self.bound
            now=time.monotonic()
            # A confirmed load can briefly uncover the slot list before
            # gameplay returns. Never count that frame as a disappearance.
            # Require a complete click and two subsequent clean frames.
            if (blocked and same and not options and not load_rects and item.key==LOAD_KEY
                    and not item.done and item.hit and item.hit[0]==0 and not item.overlay_seen
                    and item.vanished is None and image.size==item.size
                    and 0<=now-item.hit[1]<=.65 and now-item.last<1.65):
                item.overlay_seen=True
                return None
            if item.overlay_seen and load_rects:
                blocked=True
            index=item.frame(image,options,now,blocked or not same)
            if item.done:
                self.evidence=None
                self.stop.set()
            if index is not None:
                return item,index
        return None
