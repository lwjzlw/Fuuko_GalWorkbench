"""Opt-out, local-only dialogue from an attributed game window, never the desktop."""
from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
import unicodedata
from difflib import SequenceMatcher
from pathlib import Path

import gal_live_book
import gal_storage
import gal_window

DEFAULT = [4, 65, 92, 32]
CENTER = [0, 25, 100, 40]
_KANA = re.compile(r'[ぁ-ゖァ-ヺ]')
_KANJI = re.compile(r'[一-鿿々]')
_CONTROLS = re.compile(r'クイック(?:ロード|セーブ)|タイトルに戻|ゲームを終了|ゲーム終了|オートモード|メッセージ速度|音量設定|セーブデータ|バックログ|環境設定|ロードしますか|体験版です|テキスト速度|セーブしますか|システム設定|はじめから|つづきから|コンフィグ|ロード画面|ウィンドウモード')
_SPACE = re.compile(r'[\s、。「」『』！？…・!?]+')

def region(value):
    if (not isinstance(value,list) or len(value)!=4 or any(type(k) is not int or k<0 or k>100 for k in value)
            or value[2]<10 or value[3]<5 or value[0]+value[2]>100 or value[1]+value[3]>100):
        raise ValueError('请在游戏画面内选择文字范围。')
    return list(value)

def crop(image, box):
    x,y,w,h=box
    return image.crop((image.width*x//100,image.height*y//100,
                       image.width*(x+w)//100,image.height*(y+h)//100))

def reading_order(lines):
    # WinRT can return halves of a single line with a 1 px height difference.
    # Group by vertical overlap first, then read each band from the left.
    bands=[]
    for line in sorted(lines,key=lambda l:l['y']+l['h']/2):
        if bands:
            prev=bands[-1][0]
            overlap=min(prev['y']+prev['h'],line['y']+line['h'])-max(prev['y'],line['y'])
            if overlap>=.55*min(prev['h'],line['h']):
                bands[-1].append(line)
                continue
        bands.append([line])
    for group in bands:
        order=sorted(group,key=lambda l:l['x'])
        right=max(l['x']+l['w'] for l in order)
        yield dict(order[0],w=right-order[0]['x'],text=''.join(l['text'] for l in order))

def dialogue(lines,width,height,*,chinese=False):
    """Extract horizontal dialogue, keeping a separate leading name plate."""
    chosen=[]
    for l in reading_order(lines):
        s=l['text'].strip()
        if not s or l['h'] < 8 or len(s)>220:
            continue
        if _CONTROLS.search(s) or s.strip() in ('スタート','ロード','セーブ','メニュー','おまけ','終了','オプション'):
            return None
        if _KANA.search(s) or _KANJI.search(s):
            chosen.append((s,l))
    if not chosen or len(chosen)>8:
        return None
    speaker=''
    if len(chosen)>1:
        first,box=chosen[0]
        second=chosen[1][0]
        if (len(first)<=10 and not re.search('[、。！？「」…]',first)
                and box['x'] < width*.5 and box['y']<chosen[1][1]['y']
                and (second.startswith(('「','『','（','“')) or first.startswith('【'))):
            speaker=first.strip('【】 ')
            chosen=chosen[1:]
    text=''.join(s for s,_ in chosen).strip()
    matches=re.match(r'^【([^】]{1,20})】(.+)',text)
    if matches:
        speaker,text=matches.groups()
    if (not (_KANJI.search(text) if chinese else _KANA.search(text)) or len(text)<3 or len(text)>700
            or len(_KANA.findall(text))+len(_KANJI.findall(text)) < max(2,len(text)*.38)):
        return None
    return speaker,text


class Detector:
    """The default follows bottom captions and falls back to centered narration."""
    def __init__(self, read, *, watch_choices=False, chinese=False):
        self.read=read
        self.watch_choices=watch_choices
        self.cache={}
        self.options=[]
        self.rects=()
        self.blocked=False
        self.chinese=chinese
        self.bands=None
        self.load_rects=()
        from gal_nvl import Reader
        self.nvl=Reader(read)

    def _part(self,image,box,center):
        part=crop(image,box)
        key=(image.size,tuple(box),part.convert('L').resize((260,72)).tobytes())
        old=self.cache.get(center)
        if old and old[0]==key:
            if old[2]:
                self.options,self.rects=old[2:4]
            self.blocked |= old[4]
            if old[5]:self.load_rects=old[5]
            return old[1]
        lines=self.read(part)
        if box==DEFAULT:
            # Small, permanent ADV shortcut labels are not a quit dialog.
            lines=[r for r in lines if not (r['h']<.09*part.height and
                   re.fullmatch(r'(?:QUIT|AUTO|SKIP|TITLE|LOAD|SAVE|LOG|CONFIG)',r['text'].strip(),re.I))]
        import gal_visual
        load=()
        if self.watch_choices and (center or box!=DEFAULT):
            load=gal_visual.load_dialog(lines,box[0]*image.width//100,box[1]*image.height//100,*image.size)
            if not load and self.chinese:
                load=gal_visual.stacked_load(lines,part,self.read,box[0]*image.width//100,box[1]*image.height//100)
            elif not load:
                load=gal_visual.contrast_load(lines,part,self.read,box[0]*image.width//100,box[1]*image.height//100,*image.size)
            if load:self.load_rects=load
        blocked=bool(load) or gal_visual.system_screen(lines)
        self.blocked |= blocked
        options,rects=[],()
        if self.watch_choices and (center or box!=DEFAULT):
            import gal_choices
            options=gal_choices.candidates(lines,*part.size)
            if options:
                rects=gal_visual.text_rects(lines,options,round(box[0]*image.width/100),round(box[1]*image.height/100),*image.size)
                self.options,self.rects=options,rects
        pair=dialogue(lines,*part.size,chinese=self.chinese)
        if center and pair:
            # A centered prologue often uses a single line on a plain frame.
            # Reject side menus and logos when searching outside the text box.
            language=_KANJI if self.chinese else _KANA
            clean=[r for r in reading_order(lines) if language.search(r['text'])]
            if (len(clean)>3 or not clean or len(language.findall(pair[1]))<3
                    or len(clean)>1 and len(set(r["text"] for r in clean))==1
                    or not any(.26 < (r['x']+r['w']/2)/part.width < .74 for r in clean)
                    or len(pair[1])<6):
                pair=None
        self.cache[center]=(key,pair,options,rects,blocked,load)
        return pair

    def detect(self,image,box):
        self.options,self.rects,self.blocked=[],(),False
        self.load_rects=()
        if self.watch_choices:
            import gal_buttons,gal_visual
            bounds=gal_buttons.bands(image)
            if bounds:
                signature=tuple(image.crop(r).convert('L').resize((128,18)).tobytes() for r in bounds)
                if not self.bands or self.bands[0]!=signature:
                    self.bands=(signature,gal_buttons.read_bands(image,self.read))
                rows=self.bands[1]
                self.blocked=not rows or gal_visual.system_screen(rows)
                if not self.blocked:
                    self.options=[r['text'] for r in rows]
                    self.rects=tuple(bounds)
                return None
        if box==DEFAULT and not self.chinese:
            pair=self.nvl.detect(image)
            if pair or self.nvl.active:
                return pair
        pair=self._part(image,box,False)
        if box==DEFAULT and (not pair or self.watch_choices):
            middle=self._part(image,CENTER,True)
            if not pair:
                pair=None if self.options else middle
        elif self.options:
            pair=None
        if self.blocked:
            self.options,self.rects=[],()
            return None
        return pair

def visible_text(text):
    # For matching only. Never change the captured original or its tokens.
    text=re.sub(r'(?:\[(?:r|l|p|br)\]|\\[nr])+', '',text)
    text=re.sub(r'^【[^】]{1,20}】','',text)
    return _SPACE.sub('',unicodedata.normalize('NFKC',text))

def same_caption(a,b):
    return bool(a and b and (not a[0] or not b[0] or a[0]==b[0])
                and visible_text(a[1])==visible_text(b[1]))

def sole_instance(identity):
    # An external journal belongs to an installation, not a process.
    import gal_timing
    pid,created,path=identity
    found=gal_timing.WindowsProbe().snapshot(path)
    return len(found)==1 and found[0].key==(pid,int(created))

class Stable:
    def __init__(self):
        self.last=None
        self.current=None
        self.seen=0
        self.changed=0.0
        self.saved_at=0
        self.ignored=None

    def feed(self, pair, when):
        if not pair:
            self.current=None
            self.seen=0
            return
        if self.current!=pair:
            self.current=pair
            self.ignored=None
            self.changed=when
            self.seen=1
            return
        self.seen+=1
        if when-self.changed<.34 or self.seen<2 or pair==self.ignored or same_caption(pair,self.last):
            return
        if self.last and pair[0]==self.last[0]:
            a,b=(visible_text(x[1]) for x in (self.last,pair))
            if (min(len(a),len(b))>=9 and when-self.saved_at<2.2 and
                        SequenceMatcher(None,a,b,autojunk=False).ratio()>=.9):
                self.ignored=pair
                return
        self.last=pair
        self.saved_at=when
        return pair

class Follow:
    def __init__(self,manager,game,session,box,enabled):
        self.manager=manager
        self.game=game
        self.id=session
        self.box=box
        self.enabled=enabled
        self.paused=False
        self.generation=0
        self.identity=None
        self.stop=threading.Event()
        self.thread=None
        self.book=None
        self.feed=None
        self.last=None
        self.last_from_feed=False
        self.pending_key=None
        self.last_menu=None
        self.split_menu=None
        self.route_error=''
        self.rewind=None
        self.rewind_notice=None
        self.rejoined=None
        from gal_visual import Watch
        self.menu=Watch()
        self.message='正在等待游戏画面。'

    def change(self):
        self.menu.cancel()
        self.rejoined=None
        if self.rewind:
            self.rewind.discard()
        self.generation+=1

    def start(self):
        self.thread=threading.Thread(target=self.loop,daemon=True,name='Gal window reader')
        self.thread.start()

    def loop(self):
        import gal_ocr, gal_choices, gal_visual
        reset=-1
        # A load click may take several observations to prove. Keep only the
        # frames since the dialog disappeared, not a decision made on the old book.
        pending=[]
        wait=.05
        while not self.stop.wait(wait):
            wait=.37
            with self.manager.lock:
                if self.paused or not self.enabled or not self.identity:
                    continue
                if reset!=self.generation:
                    reset=self.generation
                    pending.clear()
                    window=None
                    enabled_routes=self.manager.routes_enabled(self.game)
                    chinese=self.manager.language(self.game)=='zh'
                    read=(lambda im:gal_ocr.recognize(im,chinese=True)) if chinese else gal_ocr.recognize
                    detector=Detector(read,watch_choices=enabled_routes,chinese=chinese)
                    if enabled_routes:
                        import gal_rewind
                        self.rewind=gal_rewind.Tracker(gal_rewind.recent(self.manager.service,self.game),self.id,chinese=chinese)
                    else:
                        self.rewind=None
                    choices=gal_choices.Stable()
                    dialogs=gal_choices.Stable()
                    tracker=Stable()
                    tracker.last=self.last
                    if reset>1 and self.enabled:
                        self.feed=self.manager.new_feed(self.identity[2])
                    last_native=0.0
                    self.message='正在等待原文。'
                box=self.box
                identity=self.identity
            try:
                if self.feed:
                    try:
                        fresh=self.feed.poll()
                        native_choices=getattr(self.feed,'choices',[])
                        if (fresh or native_choices) and not sole_instance(identity):
                            self.feed=None
                            fresh=[]
                            native_choices=[]
                    except Exception:
                        fresh=[]
                        native_choices=[]
                        self.feed=None
                    with self.manager.lock:
                        if self.stop.is_set() or reset!=self.generation:
                            continue
                        for offset in range(len(fresh)+1):
                            if offset==0 and (fresh or native_choices):
                                self.menu.cancel()
                                pending.clear()
                                self.flush()
                            for number,proposal in enumerate(native_choices):
                                if proposal['offset']==offset:
                                    proofs=getattr(self.feed,'proofs',[])
                                    self.propose(proposal['options'],proposal.get('selected'),'journal',
                                                 proofs[number] if number<len(proofs) else None)
                            if offset==len(fresh):
                                break
                            speaker,text=fresh[offset]
                            if not _KANA.search(text) or len(text)>4000:
                                continue
                            pair=(speaker,text)
                            if self.last_from_feed or not same_caption(self.last,pair):
                                self.commit(pair,native=True)
                            self.message='已从本机游戏记录取得原文。'
                            tracker=Stable()
                            tracker.last=pair
                            last_native=time.monotonic()
                            tracker.saved_at=last_native
                    if last_native and time.monotonic()-last_native<2:
                        continue
                if window is None:
                    window=gal_window.GameWindow(*identity)
                image=window.frame()
                if image is None:
                    self.menu.cancel()
                    pending.clear()
                    tracker.feed(None,time.monotonic())
                    self.message='等待游戏窗口，请保持游戏打开并取消最小化。'
                    wait=.65
                    continue
                if image.resize((48,24)).convert('L').getextrema()[1]<9:
                    self.menu.cancel()
                    pending.clear()
                    tracker.feed(None,time.monotonic())
                    self.message='暂时读不到游戏画面，若一直黑屏请改用窗口模式。'
                    wait=.65
                    continue
                pair=detector.detect(image,box)
                suggestion=choices.feed(detector.options,time.monotonic())
                # A load prompt is not a narrative choice. Neither opening
                # it nor selecting No can trigger a new reading session.
                answers=['yes','no'] if detector.load_rects else []
                prompt=dialogs.feed(answers,time.monotonic())
                observed_at=time.monotonic()
                with self.manager.lock:
                    if self.stop.is_set() or reset!=self.generation:
                        continue
                    if not detector.options and choices.empty>=2:
                        self.split_menu=self.last_menu=None
                    observing_load=self.menu.watching(gal_visual.LOAD_KEY)
                    # A dialog that reappears breaks the tentative sequence.
                    # Do not replay captions from behind it into either book.
                    if detector.blocked:
                        pending.clear()
                    selected=self.menu.check(window,image,answers if observing_load else detector.options,
                                              detector.blocked and not (observing_load and answers),
                                              load_rects=detector.load_rects)
                    if selected:
                        previous=self.id
                        self.confirm(*selected)
                        if previous!=self.id:
                            tracker=Stable()
                    elif observing_load and not answers and self.menu.watching(gal_visual.LOAD_KEY):
                        # Evidence.frame limits a live click to 2.6 seconds.
                        pending.append((pair,observed_at))
                        if suggestion:
                            choices.last=()  # allow a still-visible menu to be proposed again
                        continue
                # Fuzzy comparison can be expensive. Replay at capture times
                # outside the manager lock, then fence any concurrent changes.
                pending.append((pair,observed_at))
                values=[v for sample,when in pending if (v:=tracker.feed(sample,when))]
                pending.clear()
                with self.manager.lock:
                    if self.stop.is_set() or reset!=self.generation:
                        continue
                    if prompt:
                        self.menu.arm(window,gal_visual.LOAD_KEY,prompt,detector.load_rects,image,
                                      lambda generation=reset: not self.stop.is_set() and generation==self.generation)
                    if detector.blocked and self.rewind:
                        self.rewind.discard()
                    if values:
                        for value in values:
                            self.observe_text(value)
                        self.message='正在跟随游戏，原文保存在本机。'
                    elif self.book is None and self.last and same_caption(pair,self.last):
                        self.message='等待下一句，上一条路线的文字不会带过来。'
                    elif not pair:
                        self.message='等待原文。若已有文字，请调整识别范围。'
                    elif pair==tracker.last:
                        self.message='正在跟随游戏，原文已记入本机。'
                    # Bind a menu and the caption first visible on the same
                    # frame to one line before a journal confirmation arrives.
                    if suggestion and suggestion!=self.split_menu:
                        self.split_menu=None
                        self.flush()
                        key=self.propose(suggestion,None,'ocr')
                        self.menu.arm(window,key,suggestion,detector.rects,image,
                                      lambda generation=reset: not self.stop.is_set() and generation==self.generation)
            except Exception as exc:
                self.menu.cancel()
                pending.clear()
                # Diagnostic messages never contain pixels or recognized dialogue.
                self.message=(str(exc) if isinstance(exc,RuntimeError) and len(str(exc))<90 else
                              '暂时无法识别或保存，正在重试。')
                window=None
                tracker=Stable()
                tracker.last=self.last
                wait=2

    def propose(self,options,index,origin,proof=None):
        if (not self.enabled or self.paused or self.stop.is_set()
                or not self.manager.routes_enabled(self.game)):
            return
        import gal_auto_routes
        self.last_menu=options
        try:
            history=self.book.history() if self.book else []
            self.pending_key=gal_auto_routes.capture(
                self.manager.service,self.game,self.id,options,index,origin,history[-1] if history else {},proof)
            self.route_error=''
            return self.pending_key
        except Exception:
            if origin=='adapter':
                raise
            # A route write must not interrupt the associated dialogue stream.
            self.pending_key=None
            self.route_error='此次选项未能记录，请手动补记。'

    def confirm(self,item,index):
        from gal_visual import LOAD_KEY
        if item.key==LOAD_KEY:
            if (index==0 and self.rewind and self.enabled and not self.paused
                    and not self.stop.is_set() and self.manager.routes_enabled(self.game)):
                self.new_route(dict(session_id=self.id, matched=0, distance=None, loaded=True))
            return
        if item.key!=self.pending_key or not self.manager.routes_enabled(self.game):
            return
        import gal_auto_routes
        old=self.rejoined or {}
        proof=gal_auto_routes.visual_proof(item.options,index,candidate_key=item.key,anchor=item.anchor,
              loaded_from=old.get('session_id'),loaded_line=old.get('through'))
        if proof:
            self.propose(item.options,index,'visual',proof)
        self.rejoined=None

    def flush(self):
        if self.rewind:
            for pair in self.rewind.flush():
                self.commit(pair)

    def new_route(self,match):
        self.menu.cancel()
        self.id=secrets.token_hex(8)
        self.rewind.switch(self.id)
        self.rejoined=match
        self.rewind_notice={k:match[k] for k in ('matched','distance','loaded')}
        self.pending_key=self.last_menu=self.split_menu=self.book=None
        self.last=None
        self.route_error=''
        if self.feed and self.identity:
            self.feed=self.manager.new_feed(self.identity[2])

    def observe_text(self,pair):
        if not self.rewind:
            self.commit(pair)
            return
        change=self.rewind.feed(pair)
        match=change['rewind']
        if match:
            self.new_route(match)
        for ready in change['ready']:
            if not match and self.rejoined and self.rejoined.get('through'):
                self.rejoined=self.rewind.advance(self.rejoined,ready)
            self.commit(ready)

    def commit(self,pair,native=False):
        speaker,text=pair
        if self.book is None:
            self.book=gal_live_book.LiveBook(self.manager.service,self.game,self.id)
        row=self.book.append(text,speaker)
        if self.rewind:
            self.rewind.remember(row['line'],pair)
        self.last=pair
        self.last_from_feed=native

class Manager:
    def __init__(self, service):
        self.service=service
        self.lock=threading.RLock()
        self.path=gal_storage.home(service.data.parent)/'live.json'
        self.active={}
        self.ended={}
        self.children={}
        self.port=None
        self.error=''
        try:
            self.settings=json.loads(self.path.read_text(encoding='utf-8-sig')) if self.path.is_file() else {}
            if not isinstance(self.settings,dict):
                raise ValueError()
            for setting in self.settings.values():
                region(setting.get('region',DEFAULT))
        except (OSError,ValueError,AttributeError):
            self.settings={}
            self.error='随玩设置暂时无法读取，未开始采集。'

    def config(self,game):
        cfg=self.settings.get(game,{})
        return (cfg.get('region',DEFAULT),cfg.get('enabled',True) is True and not self.error)

    def routes_enabled(self,game):
        return not self.error and self.settings.get(game,{}).get('auto_routes',True) is True

    def language(self,game):
        return 'zh' if self.settings.get(game,{}).get('ocr_language')=='zh' else 'ja'

    def new_feed(self,exe):
        try:
            from gal_live_feed import Feed
            return Feed(self.service.tools,Path(exe))
        except Exception:
            return None

    def observe(self,game,exe,value,feed=None):
        if value.get('final') or not value.get('pid') or not value.get('creation'):
            return
        with self.lock:
            f=self.active.get(game)
            if f is None:
                f=Follow(self,game,value['session_id'],*self.config(game))
                f.feed=feed
                self.active[game]=f
            identity=(value['pid'],value['creation'],str(exe))
            if f.identity!=identity:
                f.identity=identity
                f.change()
            if f.thread is None and f.enabled:
                f.start()

    def finish(self,game):
        with self.lock:
            f=self.active.pop(game,None)
            if f:
                f.stop.set()
                f.menu.cancel()
                try:
                    f.flush()
                except Exception:
                    f.route_error='游玩结束时有未决原文未能保存。'
                self.ended[game]=f.id
        if f and f.thread:
            f.thread.join(1.5)
        with self.lock:
            if not self.active and 'gal_ocr' in sys.modules:
                sys.modules['gal_ocr'].close()

    def status(self,game,selected=None):
        with self.lock:
            f=self.active.get(game)
            box,enabled=self.config(game)
            available=gal_live_book.sessions(self.service,game)
            last=self.ended.get(game)
            recent=available[0]['session_id'] if available else None
            sid=selected or (f.id if f else recent if not last or recent==last else None)
            book=self.book(game,sid,available) if sid else None
            hint=notice=None
            if f and sid==f.id and f.pending_key:
                import gal_route_help, gal_auto_routes
                hint=gal_route_help.live_hint(self.service,game,sid,f.pending_key)
                if hint:
                    hint=dict(hint,watching=f.menu.watching(f.pending_key))
                if not hint:
                    notice=gal_auto_routes.notice(self.service,game,sid,f.pending_key)
            msg=(self.error or ('已关闭自动阅读。' if not enabled else '已暂停。' if f and f.paused
                 else f.message if f else '上次游玩已结束。' if available else '从工作台启动游戏后自动识别原文。'))
            return dict(running=f is not None,paused=bool(f and f.paused),enabled=enabled,
                        message=msg,session_id=sid,active_id=f.id if f else None,
                        pending_key=hint['key'] if hint else None,choice_hint=hint,
                        auto_routes=self.routes_enabled(game),route_notice=notice,
                        ocr_language=self.language(game),rewind_notice=f.rewind_notice if f and sid==f.id else None,
                        route_source=self.settings.get(game,{}).get('route_source',''),
                        route_error=f.route_error if f and sid==f.id else '',
                        rows=book.history() if book else [],sessions=available,region=box)

    def book(self,game,sid,available=None):
        f=self.active.get(game)
        if f and f.id==sid:
            return f.book
        if available is None:
            available=gal_live_book.sessions(self.service,game)
        if not any(s['session_id']==sid for s in available):
            raise ValueError('本次记录不可用，请重新选择。')
        return gal_live_book.LiveBook(self.service,game,sid)

    def dispatch(self,p):
        action,game=p.get('action'),p.get('game_id')
        self.service.get_game(game)
        if action=='status':
            return self.status(game,p.get('session_id'))
        with self.lock:
            f=self.active.get(game)
            if action=='route_event':
                if not f or f.stop.is_set() or not f.enabled or f.paused or not self.routes_enabled(game):
                    raise ValueError('本次游玩没有开启选项记录。')
                import gal_auto_routes
                return gal_auto_routes.push(f,p,self.settings.get(game,{}).get('route_source',''))
            if action in ('enable','region','auto_routes','route_source','ocr_language'):
                if self.error:
                    raise ValueError(self.error)
                import gal_service as gs
                setting=dict(self.settings.get(game,{}))
                if action=='ocr_language':
                    if p.get('language') not in ('ja','zh'):
                        raise ValueError('请选择日文或中文。')
                    setting['ocr_language']=p['language']
                elif action=='route_source':
                    import gal_auto_routes
                    setting['route_source']='' if p.get('source')=='' else gal_auto_routes.source_name(p.get('source'))
                elif action in ('enable','auto_routes'):
                    if type(p.get('enabled')) is not bool:
                        raise ValueError('请选择开或关。')
                    setting['auto_routes' if action=='auto_routes' else 'enabled']=p['enabled']
                else:
                    setting['region']=region(p.get('region'))
                settings={**self.settings,game:setting}
                gs.write_json(self.path,settings,backup=False)
                self.settings=settings
                if f:
                    f.box,f.enabled=self.config(game)
                    if not self.routes_enabled(game) or not f.enabled:
                        f.pending_key=None
                        f.route_error=''
                    f.change()
                    if f.thread is None and f.enabled:
                        f.start()
            elif action in ('pause','resume','split'):
                if not f:
                    raise ValueError('游戏已经结束。')
                if action=='split':
                    if p.get('active_id')!=f.id:
                        raise ValueError('游玩记录已变动，请刷新后再切换路线。')
                    f.id=secrets.token_hex(8)
                    f.rejoined=f.rewind_notice=None
                    f.pending_key=None
                    f.route_error=''
                    f.split_menu=f.last_menu
                    f.book=None
                    # Retain only the comparison baseline until the game advances.
                    f.last_from_feed=False
                else:
                    f.paused=action=='pause'
                f.change()
            elif action=='float':
                child=self.children.get(game)
                if not child or child.poll() is not None:
                    exe=Path(sys.executable).with_name('pythonw.exe')
                    script=Path(__file__).with_name('gal_live_float.py')
                    self.children[game]=subprocess.Popen([str(exe),'-B','-X','utf8',str(script),str(self.port),game],
                        cwd=script.parent,creationflags=subprocess.CREATE_NO_WINDOW)
            elif action in ('lookup','correct'):
                book=self.book(game,p.get('session_id'))
                if not book:
                    raise ValueError('还没有读到原文。')
                scene,line=p.get('scene'),p.get('line')
                if type(scene) is not int or type(line) is not int:
                    raise ValueError('请选中原句。')
                if action=='correct':
                    book.correct(scene,line,p.get('text'))
                else:
                    row=next((r for r in book.history() if r['scene']==scene and r['line']==line),None)
                    if not row or not isinstance(p.get('word'),str) or not p['word'].strip() or p['word'] not in row['text']:
                        raise ValueError('请选择本句中的词。')
                    import reading_jobs
                    return reading_jobs.submit_lookup(self.service,game,row['text'],p['word'])
            else:
                raise ValueError('未知的随玩阅读操作。')
        return dict(ok=True)
