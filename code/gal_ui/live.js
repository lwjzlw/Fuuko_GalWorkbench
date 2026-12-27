'use strict';
// The tracker runs in the service. Only the visible game tab polls for its text.
const renderLive=(()=>{
  let active=null;
  const visible=(node,show)=>node.classList.toggle('hidden',!show);
  const set=(node,value)=>{if(node.textContent!==value)node.textContent=value};
  const group=(className,...nodes)=>{const g=el('div',className);g.append(...nodes);return g};
  const strip=(...nodes)=>group('live-strip',...nodes);
  const small=(label,fn)=>btn(label,fn,'button small-button');
  const idOf=r=>r&&JSON.stringify([r.scene,r.line]);
  const here=id=>{const r=parseRoute();return r.view==='game'&&r.gameId===id&&r.tab==='live'};
  // Match the local dictionary's word rules before starting a model job.
  const trimWord=s=>s.replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu,'');
  const wordOK=s=>[...s].length<=24&&/\p{L}/u.test(s)&&/^[\p{L}\p{N}]+(?:・[\p{L}\p{N}]+)*$/u.test(s);
  function create(game){
    const id=game.id,page=el('section','live-page');
    let data={},sid='',pin=null,row=null,timer,loading=false,again=false,revision=0;
    let selected='',pending=null,mode='',shownSession='',opened='',changing=false;
    const current=()=>active===self&&here(id)&&!appStopped;
    const chinese=()=>data.ocr_language==='zh';
    const lang=()=>chinese()?'zh':'ja';
    const call=(action,params={})=>api('/api/live',{game_id:id,action,...params},15000);
    const target=()=>({session_id:data.session_id,scene:row.scene,line:row.line});
    const lamp=el('strong','live-lamp','正在连接…'),hint=el('span','live-hint');
    const start=btn('启动游戏',()=>confirmLaunch(game),'button primary','play');
    const pause=small('暂停识别',()=>change(data.paused?'resume':'pause'));
    const enable=small('开启随玩阅读',()=>change('enable',{enabled:!data.enabled}));
    const autoRoutes=small('自动留痕',()=>change('auto_routes',{enabled:data.auto_routes===false}));
    const source=small('接入本机工具',()=>{
      const name=el('input');name.maxLength=48;name.value=data.route_source||'';name.placeholder='例如 local-engine';
      name.setAttribute('aria-label','本机工具来源名');
      const form=group('live-form',el('p','','本机工具发来的记录默认等你补选。填入来源名后，该工具明确报告的选择会自动记入本作路线图。'),name,
        el('p','live-hint','来源名由本机工具自报，不能证明工具身份。只填写你信任的工具，留空即可撤销。'));
      showAction('接入本机工具',form,'保存',()=>commit('route_source',{source:name.value.trim()}));
      name.focus()
    });
    const mini=small('置顶小窗',()=>change('float'));
    const split=small('换档另开路线',()=>{
      const box=group('live-form',el('p','','从下一句开始单独记录。之前的内容仍可在「回顾剧情」里查看。'));
      const expected=data.active_id;
      showAction('开始新路线？',box,'另开路线',async()=>{
        if(!expected||expected!==data.active_id||!current())throw Error('游戏状态已改变，请重新打开。');
        await commit('split',{active_id:expected});
      });
    });
    const area=small('调整识别区',region);
    // Keep an editor across ordinary polls, but never revive it after A → B → A.
    let recordEpoch=0;
    const record=small('记选项',()=>{
      const token=++recordEpoch;
      const anchor=row&&data.session_id?target():null;
      renderRoutes.record(game,choiceKey,anchor,()=>current()&&token===recordEpoch)
    });
    record.disabled=true;
    let choiceKey=null,checkedKey=null;
    function clearChoice(){
      choiceKey=null;checkedKey=null;record.title='';set(record.querySelector('span'),'记选项');record.classList.remove('rt-live-new');set(prompt,'');trail.classList.remove('pending')
    }
    function saved(e){if(e.detail===id)clearChoice()}
    function checkChoice(){
      const k=data.pending_key;
      if(!k||sid||!data.running){
        if(checkedKey)clearChoice();
        const receipt=!sid&&data.running&&data.route_notice;
        const visual=receipt?.method==='visual',item=receipt?'第 '+(receipt.index+1)+' 项':'';
        const message=visual?(receipt.confidence||'画面推断')+' · '+item:receipt?'已自动记录'+item:'';
        set(prompt,sid?'':data.route_error||message||(data.auto_routes===false?'自动留痕已关':''));
        return
      }
      const r=data.choice_hint;if(!r)return;
      checkedKey=k;choiceKey=k;
      set(record.querySelector('span'),(r.watching?'查看 · ':'补选 · ')+r.count+' 项 · '+r.label);record.classList.add('rt-live-new');
      record.title=r.reason||'';
      set(prompt,(/分线|关键|后续/.test(r.label)?'已留痕，建议单独留档':r.watching?'直接在游戏里点选':'已留痕，等你补选'));
      trail.classList.add('pending')
    }
    const viewRoute=small('路线图',()=>navigate(gameHref(game.id,'routes')));
    const bar=strip(lamp,hint,start,pause,mini);
    const prompt=el('strong','choice-prompt');prompt.setAttribute('role','status');
    const trail=group('live-trail',icon('route'),el('span','trail-label','剧情选择'),prompt,record,viewRoute,split);
    const rewind=el('p','live-rewind');rewind.setAttribute('role','status');
    function showRewind(concealed){
      const info=data.rewind_notice;
      const latest=!sid&&!concealed&&data.session_id&&(!data.active_id||data.session_id===data.active_id);
      const count=info?.matched;
      let text='';
      if(latest&&(info?.loaded||(Number.isInteger(count)&&count>0))){
        const cause=info.loaded?'已看到你在游戏里确认读档':(count>1?'连续 ':'')+count+' 句与之前的记录吻合，可能刚刚读档';
        text=cause+'。已另开记录，旧路线可在「回顾剧情」中查看。';
      }
      set(rewind,text);visible(rewind,!!text);
    }
    bar.classList.add('live-status');
    const error=el('p','live-error');error.setAttribute('role','alert');
    const empty=group('live-empty'),emptyTitle=el('h3'),emptyHint=el('p');
    const review=btn('查看上次记录',()=>{
      if(!current()||data.running||!data.session_id)return;
      opened=data.session_id;draw();jp.focus({preventScroll:true});
    },'button soft','book');
    empty.append(emptyTitle,emptyHint,review);
    const who=el('strong','live-speaker'),mark=el('span','live-hint');
    const keep=small('留在这句',hold),back=btn('回到当前',()=>switchSession(''),'button soft small-button');
    const jp=el('p','live-original');jp.lang='ja';jp.tabIndex=0;jp.setAttribute('aria-live','polite');
    const lookup=btn('查词',chooseWord,'button primary','search');
    const notes=btn('只看词注',()=>request('notes')),translation=btn('看译文',()=>request('translation'));
    const edit=small('校正原文',correct),deep=small('去精读',()=>{
      if(!row)return;
      renderReading.jump(game,row);
      // The reader initializes from this bookmark. Never fall back to a
      // different route if browser storage is full or unavailable.
      let saved;
      try{saved=JSON.parse(readPreference('reader.'+id,'null'))}catch{}
      if(saved?.branch!==row.route||saved?.sid!==row.scene||saved?.pos!==row.pos){
        toast('未能保存阅读位置，已停留在原句。请检查浏览器的本地存储。',true);return;
      }
      navigate(gameHref(id,'reading'));
    });
    const tools=strip(lookup,notes,translation,edit,deep);tools.classList.add('live-tools');
    const result=el('div','live-result');result.setAttribute('role','status');
    const close=small('收起',clearAnswer);
    const answerPanel=group('live-answer',result,close);
    const wordInput=el('input');wordInput.placeholder='输入或点选原文里的词';wordInput.maxLength=48;
    wordInput.setAttribute('aria-label','要查的词');
    const check=small('查询',()=>request('lookup',trimWord(wordInput.value)));
    wordInput.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.isComposing)check.click()});
    const suggestions=strip(),picker=group('live-picker',strip(wordInput,check,small('取消',clearAnswer)),suggestions);
    const card=group('live-card',strip(who,mark,keep,back),jp,tools,picker,answerPanel);
    const history=el('details','live-history'),summary=el('summary','','回顾剧情'),sessions=el('select'),lines=el('div','live-lines');
    sessions.setAttribute('aria-label','游玩记录');
    sessions.onchange=()=>switchSession(sessions.value);
    history.append(summary,sessions,lines);
    const settings=el('details','live-settings');
    let savingLanguage=false;
    const japaneseButton=small('日文',()=>setLanguage('ja')),chineseButton=small('中文',()=>setLanguage('zh'));
    const language=group('live-language',el('span','','原文识别'),japaneseButton,chineseButton);
    language.setAttribute('role','group');
    language.setAttribute('aria-label','原文识别');
    async function setLanguage(value){
      if(savingLanguage||value===lang())return;
      savingLanguage=true;language.setAttribute('aria-busy','true');
      try{await change('ocr_language',{language:value})}
      finally{savingLanguage=false;language.removeAttribute('aria-busy')}
    }
    settings.append(el('summary','','识别设置'),strip(language,area,enable),
      el('p','live-hint','只对本作生效。中文模式保留原文，不做日语查词和翻译。'),
      strip(autoRoutes,source),
      el('p','live-hint','自动留痕优先采用游戏日志或指定工具报告的选择。没有选中日志时，仅在游戏处于前台且选项或读档确认框稳定显示时，核对窗口内的鼠标左键点按，再根据菜单消失或整组换题推断选择。'),
      el('p','live-hint','识别到确认读档或连续三句重现时，会另开记录。不监听键盘，不保存指针位置。无法判断时会留待补选。误判可在路线图中更正，也可在这里关闭自动留痕。'));
    page.append(bar,error,empty,card,trail,rewind,history,settings);
    [error,start,pause,mini,split,empty,card,rewind,history,settings].forEach(node=>visible(node,false));
    function hold(){
      if(!row)return;
      pin=row;visible(keep,false);visible(back,true);
      updateMark();
    }
    function updateMark(){
      set(mark,(sid?'历史记录':pin?'停在这句':data.running?'当前句':'上次读到')+
        (chinese()?' · 当前用中文识别':'')+
        (row?.title?' · '+row.title.replace(/^\d{4}-\d\d-\d\d \d\d:\d\d(?::\d\d)? · /,''):''));
      mark.title=row?.title||'';
    }
    const selection=()=>{
      const s=window.getSelection();
      return s&&!s.isCollapsed&&jp.contains(s.anchorNode)&&jp.contains(s.focusNode)?s.toString().trim():'';
    };
    function pick(){
      if(chinese())return;
      const value=selection();
      if(!value||!row)return;
      hold();selected=trimWord(value);
      lookup.title=wordOK(selected)?'查「'+selected+'」':'请选择一个短词';
    }
    jp.addEventListener('pointerdown',()=>{selected='';lookup.title='';hold()});
    lookup.addEventListener('pointerdown',()=>{
      if(selection())pick();else selected='';
    });
    function clearAnswer(){
      pending=null;mode='';result.textContent='';
      visible(picker,false);visible(answerPanel,false);wordInput.value='';suggestions.replaceChildren();
      [lookup,translation,notes,check].forEach(n=>n.disabled=false);
      notes.setAttribute('aria-pressed','false');translation.setAttribute('aria-pressed','false');
    }
    function reset(){
      selected='';lookup.title='';clearAnswer();row=null;
      set(jp,'');set(who,'');set(mark,'');
    }
    function chooseWord(){
      if(!row||chinese()||savingLanguage)return;
      hold();const word=trimWord(selection()||selected);
      selected='';lookup.title='';
      if(wordOK(word))return request('lookup',word);
      clearAnswer();visible(picker,true);
      if(Intl.Segmenter){
        const pieces=new Intl.Segmenter('ja',{granularity:'word'}).segment(row.text);
        const seen=new Set();
        for(const part of pieces){
          if(!part.isWordLike||seen.has(part.segment)||!wordOK(part.segment))continue;
          seen.add(part.segment);
          suggestions.append(small(part.segment,()=>request('lookup',part.segment)));
          if(seen.size>=24)break;
        }
      }
      wordInput.focus();
    }
    function output(text){
      set(result,text);visible(answerPanel,true);
      [lookup,notes,translation,check].forEach(n=>n.disabled=!!pending);
      notes.setAttribute('aria-pressed',String(mode==='notes'));
      translation.setAttribute('aria-pressed',String(mode==='translation'));
    }
    function value(goal,r){
      if(goal==='notes')return [r.note,r.pun].filter(Boolean).join('\n');
      if(goal==='translation')return r.zh;
      return r.meaning&&[r.word+(r.reading?'（'+r.reading+'）':''),r.meaning].join('\n');
    }
    function finish(text){
      pending=null;output(text||'这句没有可用的注释。');
    }
    async function request(goal,word){
      if(!row||pending||chinese()||savingLanguage)return;
      if(goal==='lookup'&&(!wordOK(word)||!row.text.includes(word))){
        toast('请在原文中选一个不含标点的短词，最多 24 个字。',true);wordInput.focus();return;
      }
      hold();clearAnswer();mode=goal;
      if(goal!=='lookup'&&value(goal,row))return finish(value(goal,row));
      const task=pending={goal,word};
      output(goal==='lookup'?'正在本机查词…':goal==='notes'?'正在本机整理词注…':'正在本机翻译…');
      try{
        const reply=goal==='lookup'?await call('lookup',{...target(),word}):
          await api('/api/assist',{game_id:id,scene:row.scene,line:row.line,goal});
        if(!current()||pending!==task)return;
        if(!reply.job)return finish(value(goal,reply));
        task.id=reply.job.id;mergeJob(reply.job);jobs([reply.job]);
      }catch(e){if(current()&&pending===task)finish(e.message)}
    }
    function jobs(list){
      if(!current()||!pending?.id)return;
      const job=list.find(j=>j.id===pending.id);
      if(!job||['queued','running'].includes(job.status))return;
      if(job.status!=='completed')return finish(job.message||'本次查询未完成，请稍后重试。');
      if(mode==='lookup'&&job.result?.word!==pending.word)return finish('没有收到所选词的释义，请重试。');
      const direct=value(mode,job.result||{});
      if(direct||mode==='lookup')return finish(direct);
      pending.done=true;pending.id=null;invalidate();
    }
    function correct(){
      if(!row)return;
      hold();const item=target(),original=row.text,box=el('textarea');
      box.value=original;box.lang=lang();box.rows=4;box.maxLength=4000;box.setAttribute('aria-label',chinese()?'原文':'日文原文');
      const form=group('live-form',el('p','','只修改工作台中的原文。本句或后文已有译注时，请去精读校订译文。'),box);
      showAction('校正原文',form,'保存校正',async()=>{
        if(!box.value.trim())throw Error('请保留原文。');
        if(!current()||item.session_id!==data.session_id||idOf(item)!==idOf(row)||original!==row.text)throw Error('原文已变动，请重新选择。');
        if(box.value!==original)await commit('correct',{...item,text:box.value});
      });
      box.focus();
    }
    function region(){
      const presets=[[4,65,92,32],[0,25,100,50],[0,0,100,100],[0,65,100,35]];
      const initial=data.region||presets[0],form=el('div','live-form'),select=el('select'),fields=el('div','live-fields');
      select.setAttribute('aria-label','识别范围');
      fillSelect(select,[['0','自动 · 对话框、旁白和日文整页'],['3','只看底部'],['1','画面中间'],['2','整个游戏画面'],['-1','自定义范围']]);
      select.value=String(presets.findIndex(p=>p.join()===initial.join()));
      const inputs=['距左','距顶','宽度','高度'].map((label,i)=>{
        const field=el('label','',label+' %'),input=el('input');
        input.type='number';input.min=[0,0,10,5][i];input.max=100;input.value=initial[i];
        field.append(input);fields.append(field);return input;
      });
      const preview=el('div','live-region'),rect=el('div');preview.append(rect);
      const read=()=>presets[select.value]||inputs.map(x=>x.valueAsNumber);
      const valid=([x,y,w,h])=>[x,y,w,h].every(Number.isInteger)&&x>=0&&y>=0&&w>=10&&h>=5&&x+w<=100&&y+h<=100;
      const draw=()=>{
        visible(fields,select.value==='-1');
        const [x,y,w,h]=read();visible(rect,valid(read()));
        Object.assign(rect.style,{left:x+'%',top:y+'%',width:w+'%',height:h+'%'});
      };
      form.append(select,preview,fields,el('p','live-hint','色块标记主识别区。自动模式在下方没有对白时也会查看居中旁白。'));
      select.onchange=fields.oninput=draw;draw();
      showAction('调整识别区',form,'应用',async()=>{
        if(!valid(read()))throw Error('请填写整百分比，宽度至少 10%，高度至少 5%，且选区在画面内。');
        await commit('region',{region:read()});
      });
    }

    function syncLanguage(){
      japaneseButton.setAttribute('aria-pressed',String(!chinese()));
      chineseButton.setAttribute('aria-pressed',String(chinese()));
      if(jp.lang!==lang()){
        jp.lang=lang();selected='';lookup.title='';clearAnswer();
        for(const button of [lookup,notes,translation])visible(button,!chinese());
        for(const item of lines.children)item.lang=lang();
      }
    }
    function showRow(next){
      if(idOf(next)!==idOf(row)||next?.text!==row?.text)reset();
      row=next||null;
      visible(card,!!row);visible(empty,!row);
      if(!row)return;
      if(pin)pin=row;
      set(jp,row.text);set(who,row.speaker||(chinese()?'原文':'日文原文'));updateMark();
      visible(keep,!pin&&!sid);visible(back,!!pin||!!sid);
      if(pending?.done)finish(value(mode,row)||'暂无结果，请稍后再试。');
    }
    let optionsKey='',historyKey='',defaultSession=null;
    function updateHistory(concealed){
      // The last playthrough can be empty, in which case every stored session
      // must remain selectable, including the first item in the history.
      if(!sid)defaultSession=data.session_id;
      const currentId=data.running?data.active_id:defaultSession;
      const options=(data.sessions||[]).filter(s=>s.session_id!==currentId||s.session_id===sid)
        .map(s=>[s.session_id,(s.title||s.route)+' · '+s.count+' 句']);
      const placeholder=data.running?'本次游玩':currentId?'最近一次游玩':'本次游玩（无原文）';
      const key=JSON.stringify([placeholder,options]);
      if(optionsKey!==key){
        fillSelect(sessions,options,placeholder);optionsKey=key;
      }
      if(sessions.value!==sid)sessions.value=sid;
      visible(sessions,options.length>0);
      visible(history,!!(options.length||sid||(!concealed&&data.rows.length)));
      set(summary,concealed?'其他游玩记录':data.rows.length?'回顾剧情 · 最近 '+data.rows.length+' 句':'查看游玩记录');
      if(concealed){lines.replaceChildren();historyKey='';return}
      const lineKey=JSON.stringify(data.rows.map(r=>[r.line,r.speaker,r.text]));
      if(lineKey!==historyKey){
        const existing=new Map([...lines.children].map(x=>[x.dataset.key,x]));
        const top=lines.scrollTop,oldHeight=lines.scrollHeight;
        let before=lines.firstChild;
        for(const r of [...data.rows].reverse()){
          const key=idOf(r);
          let item=existing.get(key);
          if(!item){
            item=btn('',()=>{
              const found=data.rows.find(x=>idOf(x)===key);
              if(!found)return;
              pin=found;showRow(found);markCurrent();jp.focus();
            },'live-line');
            item.dataset.key=key;item.lang=lang();
          }
          set(item,(r.speaker?'【'+r.speaker+'】':'')+r.text);
          if(before!==item)lines.insertBefore(item,before);
          existing.delete(key);before=item.nextSibling;
        }
        for(const old of existing.values())old.remove();
        if(top>0)lines.scrollTop=top+lines.scrollHeight-oldHeight;
        historyKey=lineKey;
      }
      markCurrent();
    }
    function markCurrent(){
      for(const item of lines.children)item.setAttribute('aria-current',String(item.dataset.key===idOf(row)));
    }
    function draw(){
      if(shownSession!==data.session_id){
        recordEpoch++;clearChoice();
        pin=null;reset();lines.replaceChildren();historyKey='';shownSession=data.session_id;
      }
      syncLanguage();checkChoice();record.disabled=false;
      const running=data.running,enabled=data.enabled!==false;
      const last=data.sessions?.find(s=>s.session_id===data.session_id);
      // Once a game closes, status defaults to the last *nonempty* session.
      // That may belong to an entirely different route than the one just played.
      if(running&&!sid)opened=data.session_id;
      const concealed=!running&&!sid&&!!data.rows.length&&opened!==data.session_id;
      showRewind(concealed);
      const emptyEnd=!running&&!sid&&!data.session_id&&!!data.sessions?.length;
      const label=!enabled?'随玩阅读已关闭':!running?(last||emptyEnd?'游玩已结束':'游戏未启动'):data.paused?'已暂停识别':'本机识别中';
      set(lamp,label);lamp.classList.toggle('on',running&&enabled&&!data.paused);
      const count=last?.count||data.rows.length;
      const saved=(!running&&count)?(sid?'所选记录':'最近一次记录')+' · 已保存 '+count+' 句':'';
      const original=chinese()?'中文':'日文';
      set(hint,enabled&&emptyEnd?'本次没有记录到'+original+'。':enabled&&saved?saved:data.message&&data.message!==label?data.message:'');
      visible(start,!running);start.disabled=!game.launch_available||game.deleted||!!activeJob(id);
      visible(pause,running&&enabled);set(pause,data.paused?'继续识别':'暂停识别');
      visible(split,running&&enabled&&!sid);visible(mini,running&&enabled&&!sid);
      visible(settings,true);set(enable,enabled?'关闭随玩阅读':'开启随玩阅读');
      set(autoRoutes.querySelector('span'),data.auto_routes===false?'开启选项自动留痕':'关闭选项自动留痕');
      set(source.querySelector('span'),data.route_source?'本机工具 · '+data.route_source:'接入本机工具');
      if(!enabled&&enable.parentNode!==bar)bar.append(enable);
      if(enabled&&enable.parentNode!==area.parentNode)area.after(enable);
      visible(review,concealed);
      set(emptyTitle,concealed?(chinese()?'接着回顾上次的原文？':'接着回顾上次的日文？'):emptyEnd?'可以回顾之前的游玩记录':!enabled?'开启后，游戏里的'+original+'会出现在这里':!running?'从工作台启动游戏，边玩边读':data.paused?'已暂停，继续后会接收新对话':'等待游戏中出现'+original);
      const stamp=last?.title?.match(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}/)?.[0];
      set(emptyHint,emptyEnd?'展开下方的游玩记录，选择想回看的那次游玩。':
        concealed?((stamp?stamp+' · ':'')+count+' 句原文已保存在本机。'):
        !running&&!game.launch_available?'请先在游戏信息里设置启动程序。':
        running&&enabled?'对话位置不对？在识别设置里调整范围。':chinese()?'当前用中文识别，原文和游玩记录保存在本机。':'原文和游玩记录保存在本机，查词和翻译按需进行。');
      const next=pin?(data.rows.find(r=>idOf(r)===idOf(pin))||pin):data.rows.at(-1);
      showRow(concealed?null:next);updateHistory(concealed);
    }
    async function commit(action,params){
      if(!current()||changing)throw Error('请等待上次操作完成。');
      changing=true;
      try{
        await call(action,params);
        if(!current())return;
        if(action==='split'){switchSession('');return}
        if(action==='ocr_language'){
          data.ocr_language=params.language;syncLanguage();
          if(row)showRow(row);
        }
        if(action==='correct'&&pin&&idOf(pin)===idOf(params))pin={...pin,text:params.text};
        invalidate();
      }finally{changing=false}
    }
    async function change(action,params){
      try{await commit(action,params)}catch(e){if(current())toast(e.message,true)}
    }
    function switchSession(selectedId){
      recordEpoch++;record.disabled=true;
      sid=selectedId;reset();pin=null;lines.replaceChildren();historyKey='';
      clearChoice();set(rewind,'');visible(rewind,false);
      if(data.running)opened='';
      visible(card,false);visible(empty,false);visible(split,false);visible(mini,false);
      set(lamp,'正在读取…');invalidate();
    }
    function invalidate(){revision++;void poll()}
    async function poll(){
      clearTimeout(timer);
      if(!current()||document.hidden)return;
      if(loading){again=true;return}
      const token=revision;loading=true;
      try{
        const res=await call('status',sid?{session_id:sid}:{});
        if(!current()||token!==revision||document.hidden)return;
        if(sid&&res.session_id!==sid)throw Error('找不到这次游玩记录，请切回当前。');
        // A historical view can have a different active game in the background.
        data={...res,session_id:res.session_id||(res.running&&res.active_id)||''};
        visible(error,false);draw();
      }catch(e){
        if(current()&&token===revision){set(error,e.message);visible(error,true);set(lamp,'暂时无法更新');lamp.classList.remove('on')}
      }finally{
        loading=false;
        if(current()&&!document.hidden)timer=setTimeout(poll,again?0:1300);
        again=false;
      }
    }
    const self={id,jobs,poll,open(){
      $('game-live').replaceChildren(page);document.addEventListener('selectionchange',pick);document.addEventListener('gal-route-saved',saved);void poll();
    },stop(){
      clearTimeout(timer);revision++;document.removeEventListener('selectionchange',pick);
      document.removeEventListener('gal-route-saved',saved);
      if(document.querySelector('#action-dialog[open] .live-form')&&!actionBusy)$('action-dialog').close();
      page.remove();
    }};
    return self;
  }
  function render(game){
    if(active?.id===game.id)return;
    active?.stop();active=create(game);active.open();
  }
  render.jobs=list=>active?.jobs(list);
  window.addEventListener('hashchange',()=>{
    if(active&&!here(active.id)){active.stop();active=null}
  });
  document.addEventListener('visibilitychange',()=>active?.poll());
  return render;
})();
