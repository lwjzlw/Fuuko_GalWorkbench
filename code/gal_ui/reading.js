'use strict';
// All imported text, translations and model notes are rendered as text nodes.
const renderReading = (() => {
  const common='共通', host=document.getElementById('game-reading');
  const box=(...items)=>{const x=el('div','reader-row');x.append(...items);return x};
  const caption=s=>el('div','reader-sub',s);
  const safe=fn=>async(...a)=>{try{await fn(...a)}catch(e){
    if(document.querySelector('#action-dialog[open] .reader-form'))setError('action-error',e.message);
    else toast(e.message,true);
  }};
  const action=(label,fn,style='button small-button')=>btn(label,safe(fn),style);
  const field=(label,input)=>{const x=el('label','reader-field',label);x.append(input);return x};
  const choice=(opts,val)=>{const sel=el('select');fillSelect(sel,opts);if(val!==undefined)sel.value=val;return sel};
  function input(val='',placeholder='',kind='text'){
    const x=el(kind==='area'?'textarea':'input');
    if(kind!=='area')x.type=kind;
    x.value=val;x.placeholder=placeholder;return x;
  }
  function detail(title,...children){
    const node=el('details','reader-more');node.append(el('summary','',title),...children);return node;
  }
  function entry(game){
    const key='reader.'+game.id;
    let saved;
    try{saved=JSON.parse(readPreference(key,'{}'))||{}}catch{saved={}}
    const b={id:game.id,branch:saved.branch||common,sid:saved.sid,pos:saved.pos||0,model:saved.model,chosen:false,submitting:false,
      show:false,notes:false,range:1,epoch:0,intent:0,book:null,rows:[],info:'',job:null,draw:null};
    const save=()=>{
      const local=b.book?.models.find(m=>m.id===b.model&&m.local===true);
      savePreference(key,JSON.stringify({branch:b.branch,sid:b.sid,pos:b.pos,model:local?.id}));
      if(b.sid){
        savePreference('lastBook',b.id);
        if(typeof updateContinue==='function')updateContinue();
        savePreference(key+'.route.'+b.branch,String(b.sid));
        savePreference(key+'.scene.'+b.sid,String(b.pos));
      }
    };
    const call=(action,data={})=>api('/api/reading',{...data,game_id:b.id,action},245000);
    const panel=el('div','reader-layout');
    const present=()=>active===b && route.view==='game' && route.tab==='reading' && route.gameId===b.id;
    const idle=()=>present()&&!document.querySelector('dialog[open]');
    function guard(){
      const epoch=b.epoch, intent=++b.intent;
      return ()=>idle()&&b.epoch===epoch&&b.intent===intent;
    }
    const pending=job=>job?.kind==='translation'&&['queued','running'].includes(job.status);
    const currentJob=()=>state.jobs.find(pending);
    async function refresh(reset=false){
      const n=++b.epoch;
      if(reset||!b.book){
        b.show=b.notes=false;b.range=1;b.info=b.failure='';b.rows=[];b.draw=null;
        panel.replaceChildren(caption('正在读取场景…'));
      }
      try{
        const cat=await call('catalog',{route:b.branch});
        if(!present()||b.epoch!==n)return;
        if(!cat.routes.includes(b.branch)){
          b.branch=common;b.sid=null;b.pos=0;return refresh(true);
        }
        const sid=cat.scenes.some(s=>s.id===b.sid)?b.sid:cat.scenes[0]?.id;
        const data=sid?await call('view',{scene:sid}):{rows:[]};
        if(!present()||b.epoch!==n)return;
        if(sid!==b.sid)b.pos=0;
        b.sid=sid;b.book=cat;b.rows=data.rows;b.data=data;
        if(!cat.models.some(m=>m.id===b.model&&(m.local===true||b.chosen))){
          b.model=cat.models.find(m=>m.id==='offline-light'&&m.local===true)?.id||cat.models.find(m=>m.local===true)?.id||'';
          b.chosen=false;
        }
        b.pos=Math.max(0,Math.min(b.pos,b.rows.length-1));
        paint();save();
      }catch(error){
        if(!present()||b.epoch!==n)return;
        if(!b.draw)panel.replaceChildren(box(caption(error.message),action('重新读取',()=>refresh(true))));
        else toast(error.message,true);
      }
    }
    async function scene(branch,sid,pos){
      b.intent++;b.branch=branch;b.sid=sid||Number(readPreference(key+'.route.'+branch,0));
      b.pos=pos??Number(readPreference(key+'.scene.'+b.sid,0));
      await refresh(true);
      panel.querySelector('.reader-page')?.focus({preventScroll:true});
    }
    function go(pos){
      if(!b.draw)return;
      if(pos<0||pos>=b.rows.length){
        const i=b.book.scenes.findIndex(s=>s.id===b.sid);
        const next=b.book.scenes[i+(pos<0?-1:1)];
        if(next)void scene(b.branch,next.id,pos<0?next.total-1:0);
        return;
      }
      b.intent++;b.pos=pos;b.show=b.notes=false;b.range=1;b.info=b.failure='';
      b.draw();save();
    }
    function paint(){
      if(!present())return;
      const cat=b.book,s=b.data.scene;
      const focus=panel.contains(document.activeElement)?document.activeElement.dataset.focus:null;
      panel.replaceChildren();
      const captions=cat.routes.map(x=>x===common?'共通篇':routeCaption(x));
      const branch=choice(cat.routes.map((x,i)=>{
        const name=captions[i],same=captions.filter(c=>c===name).length;
        return [x,same===1?name:name+'（'+(1+captions.slice(0,i).filter(c=>c===name).length)+'）'];
      }),b.branch);
      branch.onchange=safe(()=>scene(branch.value));
      if(!b.rows.length){
        if(cat.routes.length>1)panel.append(box(field('路线',branch)));
        const empty=el('div','reader-page reader-empty');
        empty.append(el('div','reader-kicker','日本語を読む'),el('h2','','从一段原文开始'),
          el('p','','粘贴日文、选择文本文件，或接着读本机保存的游戏记录。'),
          action('导入原文',importScene,'button primary'),caption('先读日文。导入不调用模型，译文和词注按需展开。'));
        panel.append(empty);return;
      }
      const chapter=choice(cat.scenes.map(x=>{
        const label=x.title.replace(/^(\d{4}-\d\d-\d\d \d\d:\d\d):\d\d( · 第 \d+ 段)$/, '$1$2');
        return [x.id,label];
      }),b.sid);
      const chapterIndex=cat.scenes.findIndex(x=>x.id===b.sid);
      chapter.onchange=safe(()=>scene(b.branch,+chapter.value));
      const header=box(field('路线',branch),field('场景',chapter),action('＋ 导入原文',importScene));
      header.classList.add('reader-bar');
      const page=el('article','reader-page'),nav=box();
      page.tabIndex=-1;page.setAttribute('aria-label','日文精读');
      const progress=el('progress');progress.max=b.rows.length;progress.setAttribute('aria-label','场景进度');
      const jump=choice(b.rows.map((x,i)=>[i,'第 '+(i+1)+' 句']),b.pos);
      jump.setAttribute('aria-label','阅读位置');jump.onchange=()=>{go(+jump.value);page.focus({preventScroll:true})};
      const parent=cat.common.find(c=>c.id===s.fork);
      const done=b.rows.filter(x=>x.zh).length;
      const prefix=parent?'继承至 '+parent.title+' · ':s.route===common?'':'独立路线 · ';
      const mode=el('span','reader-mode');
      nav.append(jump,caption('/ '+b.rows.length),progress,caption(prefix+'已译 '+done+' 句'),mode);
      nav.classList.add('reader-progress');
      const words=el('div','reader-original');words.lang='ja';words.setAttribute('aria-live','polite');
      const speaker=el('div','reader-kicker'),line=el('p');
      const previous=el('p','reader-previous');
      words.append(previous,speaker,line);
      const step=delta=>event=>{
        if(event.detail)page.focus({preventScroll:true});
        go(b.pos+delta);
      };
      const left=action('← 上一句',step(-1)),right=action('下一句 →',step(1),'button primary');
      const zh=action('翻译这句',()=>{
        if(!b.rows[b.pos].zh)return translate(false);
        b.show=!b.show;draw();
      });
      const notes=action('只看词注',()=>{
        if(!b.rows[b.pos].zh)return translate(true);
        b.notes=!b.notes;if(b.notes)b.show=false;draw();
      });
      const editBtn=action('改译文',edit,'button text-button');
      const controls=box(left,right,zh,notes,editBtn);controls.classList.add('reader-controls');
      const extra=el('div','reader-extra'),meta=caption('');
      const receipt=caption('');receipt.setAttribute('role','status');
      extra.setAttribute('aria-live','polite');
      page.append(nav,words,controls,extra,receipt);
      const work=el('div','reader-desk');
      const choices=cat.models.map(m=>[m.id,m.label]);
      if(!b.model)choices.unshift(['','请选择翻译方式']);
      const model=choice(choices,b.model);
      model.onchange=()=>{b.intent++;b.model=model.value;b.chosen=true;save();draw()};
      const count=choice([]);
      count.onchange=()=>{b.intent++;b.range=+count.value;draw()};
      const trigger=action('预览翻译',()=>translate(false,true),'button soft');
      const settings=box(field('翻译模型',model),field('选段',count),trigger);
      settings.classList.add('reader-settings');
      const info=caption('');
      const tools=box(action('已知记忆',memory),action('一致性检查',check),action('导出',output));
      tools.classList.add('reader-tools');
      const prefs=detail('翻译选项与来源',settings,
        caption('选段只影响这里的预览和重译。阅读区每次只处理当前句。'),meta,info,
        action('重新读取场景',()=>refresh()));
      prefs.classList.add('reader-options');
      work.append(prefs,tools);
      panel.append(header,page,work);
      [branch,chapter,jump,left,right,zh,notes,editBtn,model,count,trigger].forEach((node,i)=>node.dataset.focus=String(i));
      function draw(){
        const r=b.rows[b.pos],job=currentJob();
        const change=(button,label)=>{button.firstElementChild.textContent=label};
        jump.value=String(b.pos);progress.value=b.pos+1;
        const prior=b.pos>0?b.rows[b.pos-1]:null;
        const before=prior?(prior.speaker?prior.speaker+'　':'')+prior.text:'';
        if(previous.textContent!==before)previous.textContent=before;
        previous.hidden=!before;
        speaker.textContent=r.speaker||'地の文';
        if(line.textContent!==r.text)line.textContent=r.text;
        left.disabled=!b.pos&&chapterIndex===0;
        right.disabled=b.pos===b.rows.length-1&&chapterIndex===cat.scenes.length-1;
        change(left,!b.pos&&chapterIndex>0?'← 上一场':'← 上一句');
        change(right,b.pos===b.rows.length-1&&!right.disabled?'下一场 →':'下一句 →');
        const selected=cat.models.find(m=>m.id===b.model);
        mode.textContent=!selected?'未选翻译方式':selected.local===true?'本机翻译':'云端 · 发送前确认';
        mode.classList.toggle('reader-cloud',!!selected&&selected.local!==true);
        const unavailable=Boolean(job||b.submitting||!selected);
        change(zh,r.zh?(b.show?'收起译文':'看译文'):'翻译这句');
        zh.disabled=!r.zh&&unavailable;zh.setAttribute('aria-pressed',String(b.show));
        change(notes,b.notes?'收起词注':'只看词注');
        notes.title=r.zh?'查看词汇和双关':'只展开词注，同时保存译稿';
        notes.disabled=!r.zh&&unavailable;
        notes.setAttribute('aria-pressed',String(b.notes));
        editBtn.disabled=b.submitting||(job?.game_id===b.id&&job.scene===b.sid&&job.lines.includes(r.id));
        extra.replaceChildren();
        if(r.zh&&r.horizon>r.id&&!b.show&&!b.notes){
          extra.append(caption('此稿参考了后文。若要避免剧透，请先读到第 '+(b.pos+1+r.horizon-r.id)+' 句。'));
        }
        if(r.stale)extra.append(el('p','reader-warn','前文已修改，这句译文待复核。'));
        if(r.zh&&b.show)extra.append(el('div','reader-zh',r.zh));
        if(r.zh&&b.notes){
          const x=el('div','reader-annotation');
          x.append(el('b','','词汇'),el('span','',r.note||'暂无词注'),el('b','','双关'),el('span','',r.pun||'未标记'));
          extra.append(x);
        }
        const author=cat.models.find(m=>m.id===r.author)?.label||r.author;
        meta.textContent=[r.locator,r.zh?author+' · 第 '+r.version+' 版':'未译','← → 翻句',r.zh?'空格看译文':''].filter(Boolean).join('　·　');
        const max=Math.min(6,b.rows.length-b.pos);
        if(count.length!==max)fillSelect(count,Array.from({length:max},(_,i)=>[i+1,i?'从此句起 '+(i+1)+' 句':'只译此句']));
        b.range=Math.min(max,b.range);count.value=String(b.range);
        change(trigger,job?'翻译中…':r.zh?'预览重译':'预览翻译');
        trigger.disabled=unavailable;
        receipt.textContent=job?'后台正在翻译，可继续阅读或切换作品。':b.submitting?'正在准备翻译…':b.failure||'';
        info.textContent=job?'':b.info;
        model.classList.toggle('reader-cloud',cat.models.some(m=>m.id===b.model&&!m.local));
      }
      b.draw=draw;draw();
      if(focus)panel.querySelector('[data-focus="'+focus+'"]')?.focus({preventScroll:true});
    }
    function importScene(){
      b.intent++;
      const area=el('div','reader-form reader-import'),dialog=$('action-dialog');
      const paste=input('','粘贴日文，每行一句。也可以用【名字】标出话者。','area');
      paste.setAttribute('aria-label','粘贴日文原文');
      const file=input('','','file');file.accept='.txt,.tsv,.csv,.ks,.jsonl';
      file.setAttribute('aria-label','选择本机明文文件');
      const fileLabel=field('选择文件',file);fileLabel.classList.add('reader-file');
      const noFile=action('改为粘贴',()=>{file.value='';choose();paste.focus()});
      const src=choice([['','粘贴或选择文件']]),pastePane=el('div','reader-form');
      pastePane.append(paste,box(fileLabel,noFile));
      const target=input(b.branch,'共通，或输入分线名'),menu=el('datalist');
      menu.id='reader-routes';target.setAttribute('list',menu.id);
      for(const x of b.book.routes)menu.append(new Option(x,x));
      const title=input('','如 序章 · 车站');
      const fork=choice([[0,'不继承'],...b.book.common.map(c=>[c.id,'读到 '+c.title])]);
      const forkBox=field('本路线继承的共通进度',fork);
      const offset=input('1','','number'),limit=input('40','','number');
      offset.min=limit.min='1';limit.max='500';
      const from=box(field('从第几句开始',offset),field('最多读取',limit));
      const start=input('1','','number'),end=input('1','','number');
      const subset=box(field('预览中保留第',start),field('到第',end),caption('句'));
      const range=detail('调整读取范围',from,subset);
      const sample=el('div','reader-sample'),status=caption(''),hint=caption('');
      status.setAttribute('role','status');
      const all=input('','','checkbox'),verify=input('','','checkbox');
      const allSources=field('查找未匹配的记录',all),belongs=field('我确认这份记录来自「'+titleOf(game)+'」',verify);
      allSources.classList.add('reader-confirm');belongs.classList.add('reader-confirm');
      const records=detail('从本机记录接着读',field('选择记录',src),allSources,belongs);
      const nameKey=value=>String(value||'').normalize('NFKC').toLowerCase().replace(/[^\p{L}\p{N}]/gu,'');
      const names=[game.title,game.display_name,...list(game.aliases)].map(nameKey).filter(x=>x.length>=2);
      function matches(x){
        if(x.game_id)return x.game_id===b.id;
        const parts=x.label.split('·').map(part=>nameKey(part.trim().replace(/_[0-9a-f]{8}$/i,'')));
        return parts.some(part=>names.includes(part));
      }
      let sources=[],snapshot=null,epoch=0,timer,suggested='',defaultRoute=b.branch;
      const source=()=>sources.find(x=>x.id===src.value);
      const unmatched=()=>source()&&!matches(source());
      const open=()=>present()&&area.isConnected&&dialog.open;
      const listSources=()=>{
        const records=sources.filter(x=>matches(x)||all.checked);
        fillSelect(src,[['','粘贴或选择文件'],...records.map(x=>[x.id,x.label])]);
        allSources.classList.toggle('hidden',records.length===sources.length&&!all.checked);
      };
      const sync=()=>forkBox.classList.toggle('hidden',b.book.routes.includes(target.value.trim()));
      function suggest(label=''){
        if(title.value&&title.value!==suggested)return;
        const used=b.book.scenes.filter(x=>x.route===target.value.trim()).map(x=>x.title);
        const base=String(label).trim().slice(0,125);
        let n=1,next=base||'场景 1';
        while(used.includes(next))next=(base?base+' · ':'场景 ')+(++n);
        suggested=title.value=next;
      }
      function clear(){
        clearTimeout(timer);snapshot=null;epoch++;sample.replaceChildren();status.textContent='';
        subset.classList.add('hidden');
        if(open()){
          setError('action-error','');
          $('action-confirm').disabled=true;
        }
      }
      function queue(delay=0){
        clear();
        if(!open()||(!src.value&&!file.files.length&&!paste.value.trim())||(unmatched()&&!verify.checked))return;
        const t=epoch;
        status.textContent='正在预览…';
        timer=setTimeout(async()=>{
          try{
            const page={offset:+offset.value-1,limit:+limit.value};
            let params={text:paste.value};
            const selected=file.files[0];
            if(src.value)params={source_id:src.value,...page};
            else if(selected){
              if(!/^[^\\/:*?"<>|\x00-\x1f]+\.(?:txt|tsv|csv|ks|jsonl)$/i.test(selected.name))throw Error('仅支持 TXT、TSV、CSV、KS、JSONL 文本。');
              if(!selected.size)throw Error('文件为空，请选择有正文的文件。');
              if(selected.size>655360)throw Error('文件超过 640 KiB，可放入 resources/reading/inbox 后分段读取。');
              const bytes=new Uint8Array(await selected.arrayBuffer());let binary='';
              for(let i=0;i<bytes.length;i+=8192)binary+=String.fromCharCode(...bytes.subarray(i,i+8192));
              params={filename:selected.name,upload:btoa(binary),...page};
            }
            if(t!==epoch||!open())return;
            const v=await call('preview',params);
            if(t!==epoch||!open())return;
            const first=v.rows[0];
            if(!first){status.textContent='这里没有更多原文，可调整读取范围。';return}
            snapshot={...params,stamp:v.stamp};
            start.min=end.min='1';start.max=end.max=String(v.rows.length);
            start.value=1;end.value=v.rows.length;subset.classList.remove('hidden');
            if(first.route!=null&&String(first.route)!=='')target.value=defaultRoute=String(first.route);
            sync();suggest(first.scene||params.filename?.replace(/\.[^.]+$/,''));
            status.textContent='预览 · '+v.rows.length+' 句';
            for(const [i,x] of v.rows.entries())sample.append(el('p','',(i+1)+'  '+(x.speaker?'【'+x.speaker+'】':'')+x.text));
            $('action-confirm').disabled=false;
          }catch(error){
            if(t!==epoch||!open())return;
            status.textContent='';setError('action-error',error.message);
          }
        },delay);
      }
      function choose(){
        const attached=Boolean(file.files.length);
        pastePane.classList.toggle('hidden',!!src.value);
        paste.classList.toggle('hidden',attached);noFile.classList.toggle('hidden',!attached);
        from.classList.toggle('hidden',!src.value&&!attached);
        verify.checked=false;belongs.classList.toggle('hidden',!unmatched());
        if(target.value===defaultRoute)target.value=defaultRoute=b.branch;
        sync();suggest();
        offset.value=src.value?Number(readPreference(key+'.offset.'+src.value,'1'))||1:1;
        hint.classList.toggle('reader-warn',source()?.kind==='luna'||!!unmatched());
        hint.textContent=unmatched()?'未匹配到当前游戏，请先确认记录归属。':
          source()?.kind==='luna'?'记录可能混有其他路线，请核对选区。':'';
        queue();
      }
      all.onchange=()=>{
        const selected=src.value;
        listSources();
        if(selected!==src.value)choose();
      };
      verify.onchange=()=>{
        hint.textContent=verify.checked?'请核对原文、场景和路线。':'未匹配到当前游戏，请先确认记录归属。';
        queue();
      };
      src.onchange=file.onchange=choose;
      paste.oninput=offset.oninput=limit.oninput=()=>queue(260);
      target.oninput=sync;
      area.append(pastePane,records,hint,status,sample,range,box(field('路线 · 可新建',target),field('场景名',title)),menu,forkBox);
      showAction('读「'+titleOf(game)+'」的原文',area,'保存并阅读',async()=>{
        if(!open()||!snapshot||(unmatched()&&!verify.checked))throw Error('请先核对预览和路线。');
        const branch=target.value.trim(),saveBatch=snapshot,last=+end.value;
        if(!branch||!title.value.trim())throw Error('请填写路线和场景名。');
        const res=await call('import',{...saveBatch,title:title.value,route:branch,start:+start.value,end:last,
          fork:b.book.routes.includes(branch)?undefined:+fork.value});
        if(saveBatch.source_id)savePreference(key+'.offset.'+saveBatch.source_id,String(saveBatch.offset+last+1));
        b.branch=branch;b.sid=res.scene;b.pos=0;await refresh(true);
        toast(res.reused?'已定位到相同场景。':'原文已保存，没有调用模型。');
      });
      dialog.addEventListener('close',()=>{
        clearTimeout(timer);epoch++;
        if(!dialog.open)$('action-confirm').disabled=false;
      },{once:true});
      choose();paste.focus({preventScroll:true});
      void call('sources').then(data=>{
        if(!open())return;
        sources=data.sources;listSources();
        const count=sources.filter(matches).length;
        records.querySelector('summary').textContent=count?'从本机记录接着读 · '+count+' 份匹配':'从本机记录接着读';
        records.classList.toggle('hidden',!sources.length);
      }).catch(()=>{if(open())records.querySelector('summary').textContent='本机记录暂时不可用'});
    }
    async function translate(notesOnly=false,preview=false){
      if(b.submitting||currentJob())throw Error('已有翻译任务，可在任务栏查看。');
      const current=guard(),intent=b.intent,selected=b.rows.slice(b.pos,b.pos+(preview?b.range:1));
      const req={scene:b.sid,lines:selected.map(x=>x.id),model:b.model};
      const model=b.book.models.find(m=>m.id===req.model);
      if(!model)throw Error('请在翻译选项中选择模型。');
      const reviewed=selected.some(x=>x.author==='人工'),local=model.local===true;
      let v;
      const submit=async()=>{
        if(!present()||b.sid!==req.scene||b.rows[b.pos]?.id!==req.lines[0]||intent!==b.intent)throw Error('阅读位置已变化，请重新预览。');
        const {job}=await call('translate_job',{...req,request_id:v.request_id,stamp:v.stamp,
          allow_cloud:!local,replace_reviewed:reviewed});
        b.job={id:job.id,intent,line:req.lines[0],notesOnly};
        b.range=1;mergeJob(job);b.jobs(state.jobs);
      };
      b.submitting=true;b.failure='';b.draw();
      try{
        v=await call('context',req);if(!current())return;
        if(local&&!preview&&!reviewed&&selected.length===1&&!selected[0].zh){
          await submit();return;
        }
      }finally{b.submitting=false;b.draw?.()}
      const body=el('div','reader-form');
      if(notesOnly)body.append(caption('只处理当前句，同时保存译稿。完成后仅展开词注。'));
      if(selected.length>1)body.append(caption('这些句子将互相提供语境。想避免提前知道后文，可返回选择「只译此句」。'));
      body.append(el('b','',model.label+' · '+selected.length+' 句'),
        el('p',local?'':'reader-warn',local?'仅在本机推理，可能需要等待加载。':'将把以下选段、提示和上下文发给所选云端服务，按用量计费。'));
      for(const x of selected)body.append(el('div','reader-quote',(x.speaker?'【'+x.speaker+'】':'')+x.text));
      body.append(caption('前文 '+v.context.previous.length+' 句 · 记忆 '+v.context.memory.length+' 条 · 人工例句 '+v.context.corrections.length+' 条'),
        detail('查看实际提示和上下文',el('pre','',v.system+'\n'+JSON.stringify(v.context,null,2))));
      if(v.omitted)body.append(caption('因长度限制，本次有 '+v.omitted+' 条记忆未带入。'));
      if(reviewed)body.append(el('p','reader-warn','这次会替换人工校订，旧版本保留在历史中。'));
      showAction('确认选段',body,local?'在本机翻译':'确认发送并翻译',submit);
    }
    b.jobs=jobs=>{
      if(!present())return;
      const job=b.job?jobs.find(x=>x.id===b.job.id):jobs.find(x=>pending(x)&&x.game_id===b.id&&x.scene===b.sid);
      if(job&&!b.job)b.job={id:job.id};
      const running=currentJob()?.id||null;
      if(b.running!==running){b.running=running;b.draw?.()}
      if(!job||pending(job))return;
      if(!idle()){
        if(!b.deferred){
          b.deferred=true;
          document.querySelector('dialog[open]').addEventListener('close',()=>{b.deferred=false;b.jobs(state.jobs)},{once:true});
        }
        return;
      }
      const watch=b.job;b.job=null;
      if(job.scene!==b.sid||job.game_id!==b.id)return;
      if(job.status!=='completed'){
        b.failure=job.message||'翻译未完成，请核对任务记录。';b.draw?.();return;
      }
      b.failure='';
      const result=job.result||{},usage=result.usage;
      b.info='已译 '+job.lines.length+' 句'+(result.seconds!=null?' · '+result.seconds+' 秒':'')+
        (usage?.input_tokens!=null?' · 输入 '+usage.input_tokens+' / 输出 '+usage.output_tokens+' tokens':'');
      if(watch.intent===b.intent&&watch.line===b.rows[b.pos]?.id){
        b.show=!watch.notesOnly;b.notes=!!watch.notesOnly;
      }
      void refresh();
    };
    async function edit(){
      const current=guard(),r=b.rows[b.pos],sid=b.sid;
      const versions=(await call('history',{scene:sid,line:r.id})).versions;
      if(!current())return;
      const form=el('div','reader-form');
      const zh=input(r.zh||'','请完整保留原文中的控制符和占位符','area'),note=input(r.note||'','读音、语境义'),pun=input(r.pun||'','原梗和译法取舍'),reason=input('','本次改动的理由');
      const mem=el('div','reader-form');
      function addFact(f={}){
        const kind=choice(b.book.kinds.map(x=>[x,x]),f.kind||'术语'),key=input(f.key||'','原词或人物'),value=input(f.value||'','固定译名或事实');
        const line=box(kind,key,value,action('移除',()=>line.remove()));
        line.classList.add('reader-fact');mem.append(line);
      }
      const restore=x=>{zh.value=x.zh;note.value=x.note;pun.value=x.pun;mem.replaceChildren();x.facts.forEach(addFact)};
      (r.facts||[]).forEach(addFact);
      form.append(el('div','reader-quote',r.text),field('译文',zh),field('词注',note),field('双关',pun),
        caption('保留在下方的条目将作为人工确认记忆。删除推测，术语填写原词和固定译法。'),mem,action('＋ 添加记忆',()=>addFact()),field('修订说明',reason));
      if(versions.length){
        const history=detail('修订历史 · '+versions.length+' 版');
        for(const x of versions)history.append(caption('v'+x.version+' · '+x.author+' · '+x.created+' · '+x.reason),
          el('p','',x.zh),action('以此版为底稿',()=>{restore(x);reason.value='据 v'+x.version+' 复核'}));
        form.append(history);
      }
      showAction('校订第 '+(b.pos+1)+' 句',form,'保存为新版本',async()=>{
        const entries=[...mem.children].map(line=>{const [kind,key,value]=line.querySelectorAll('select,input');return {kind:kind.value,key:key.value,value:value.value}});
        await call('revise',{scene:sid,line:r.id,version:r.version,zh:zh.value,note:note.value,pun:pun.value,reason:reason.value,facts:entries});
        b.show=true;await refresh();toast('校订已保存，后文将使用新版本。');
      });
    }
    async function memory(){
      const current=guard(),r=b.rows[b.pos],v=await call('view',{scene:b.sid,through:r.id});
      if(!current())return;
      const area=el('div','reader-form');
      area.append(caption('截至本句。整批形成的记忆在批末才会出现。'));
      if(!v.memory.length)area.append(el('p','','尚无可用记忆。'));
      for(const m of v.memory)area.append(caption(m.kind+' · '+(m.manual?'人工确认':'模型提议')+' · #'+m.line),el('div','reader-quote',m.key+'　'+m.value));
      showAction('本路线已知信息',area,'知道了',async()=>{});
    }
    async function check(){
      const current=guard(),res=await call('check',{scene:b.sid});
      if(!current())return;
      const area=el('div','reader-form');
      area.append(caption(res.count+' 句 · 核对控制符、固定译法、漏译及前文修订。'));
      if(!res.issues.length)area.append(el('p','','自动检查未发现问题。'));
      const later=[];
      const item=(x,idx)=>action('第 '+(idx+1)+' 句 · '+x.message,()=>{$('action-dialog').close();go(idx)});
      for(const x of res.issues){
        const idx=b.rows.findIndex(r=>r.id===x.id);
        if(idx>b.pos)later.push([x,idx]);
        else if(idx>=0)area.append(item(x,idx));
      }
      if(later.length){
        const more=detail('查看后文 '+later.length+' 项提示（可能含剧透）');
        more.ontoggle=()=>{
          if(more.open)for(const [x,idx] of later)more.append(item(x,idx));
          else more.querySelectorAll('button').forEach(node=>node.remove());
        };
        area.append(more);
      }
      showAction('一致性检查',area,'完成',async()=>{});
    }
    function output(){
      const scope=choice([['one','仅本场景'],['route','本路线截至本场景，含已继承共通篇']]);
      const fmt=choice([['jsonl','JSONL · 原文、译文、定位和记忆'],['tsv','TSV · 对照表'],['txt','TXT · 仅中文台词'],['tmx','TMX · 翻译记忆库']]);
      const area=el('div','reader-form');
      area.append(field('范围',scope),field('格式',fmt),caption('只写入本机阅读目录。TXT 和 TMX 需补齐并复核，导出不会改游戏文件。'));
      showAction('导出阅读成果',area,'生成文件',async()=>{
        const res=await call('export',{format:fmt.value,scene:b.sid,whole:scope.value==='route'});
        const link=action('打开导出目录',()=>call('show_export',{file:res.file}));
        const out=el('div','reader-desk');out.append(caption('已导出 '+res.count+' 句 · '+res.issues.length+' 个提示'),el('code','',res.path),link);
        panel.append(out);toast('文件已生成。');
      });
    }
    b.keydown=e=>{
      if(!idle()||!b.draw||e.defaultPrevented||e.isComposing||e.ctrlKey||e.altKey||e.metaKey||e.shiftKey)return;
      const inAppearance=e.target.closest('#display-menu');
      if(inAppearance&&!inAppearance.open&&['ArrowLeft','ArrowRight'].includes(e.key)){
        panel.querySelector('.reader-page')?.focus({preventScroll:true});
      }else if(e.target.closest('input,select,textarea,summary,[contenteditable],a'))return;
      const button=e.target.closest('button');
      if(button&&(!panel.contains(button)||e.code==='Space'))return;
      if(e.key==='ArrowLeft'||e.key==='ArrowRight'){
        if(e.repeat&&(b.pos===0||b.pos===b.rows.length-1))return;
        go(b.pos+(e.key==='ArrowLeft'?-1:1));
      }else if(e.code==='Space'&&b.rows[b.pos].zh){
        if(!e.repeat){b.show=!b.show;b.draw()}
      }else return;
      e.preventDefault();
    };
    b.leave=()=>{
      b.epoch++;b.intent++;b.show=b.notes=false;b.chosen=false;
      if(document.querySelector('#action-dialog[open] .reader-form')&&!actionBusy)$('action-dialog').close();
      b.draw?.();
    };
    b.open=()=>{host.replaceChildren(panel);void refresh()};
    b.refresh=()=>{if(idle())void refresh()};
    return b;
  }
  let active=null;
  document.addEventListener('keydown',e=>active?.keydown(e));
  window.addEventListener('hashchange',()=>{
    const next=parseRoute();
    if(next.view!=='game'||next.tab!=='reading'||next.gameId!==active?.id)active?.leave();
  });
  document.getElementById('action-dialog')?.addEventListener('close',()=>{
    const body=$('action-body');
    if(!$('action-dialog').open&&body.querySelector('.reader-form'))body.replaceChildren();
  });
  const render=game=>{
    if(active?.id!==game.id){active?.leave();active=entry(game);active.open()}
    else active.refresh();
    active.jobs(state.jobs);
  };
  render.jobs=jobs=>active?.jobs(jobs);
  render.jump=(game,row)=>{
    // A live row has a zero-based position within its scene. Reset the
    // cached reader even when the user returns to the same game.
    active?.leave();active=null;
    const key='reader.'+game.id;
    let previous;
    try{previous=JSON.parse(readPreference(key,'{}'))}catch{}
    savePreference(key,JSON.stringify({branch:row.route,sid:row.scene,pos:row.pos,model:previous?.model}));
  };
  return render;
})();
