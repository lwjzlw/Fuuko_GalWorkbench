'use strict';
// Pull-only integration. A normal page render uses local JSON and local covers.
const vnShelf=(()=>{
  const name=m=>m.alttitle||m.title;
  const rating=m=>Number.isFinite(m.rating)?(m.rating/10).toFixed(2):'';
  const year=m=>/^\d{4}/.test(m.released)?m.released.slice(0,4):'';
  const length=m=>m.length_minutes>0?(m.length_minutes<60?m.length_minutes+' 分钟':number(m.length_minutes/60)+' 小时'):['','很短','较短','中等','较长','很长'][m.length]||'';
  const request=(g,body)=>api('/api/vndb',{game_id:g.id,...body},62000);
  const keys=g=>g.vndb?[g.vndb.id,g.vndb.title,g.vndb.alttitle,...list(g.vndb.titles),...list(g.vndb.aliases),...list(g.vndb.developers)]:[];
  function cover(game,large=false){
    const id=game.vndb?.cover;
    if(!/^cv[1-9][0-9]*$/.test(id))return null;
    const image=el('img',large?'vn-picture large':'vn-picture');
    image.alt=large?name(game.vndb)+' 封面':'';
    image.loading='lazy';image.decoding='async';image.referrerPolicy='no-referrer';
    image.onerror=()=>image.remove();
    image.src='/api/cover?id='+id;
    return image;
  }
  function compare(a,b,sort){
    const value=g=>{
      const m=g.vndb;if(!m)return null;
      if(sort==='vn-date')return year(m)?-Number(m.released.replaceAll('-','').padEnd(8,'0')):null;
      if(sort==='vn-rating')return m.rating==null?null:-m.rating;
      return m.length_minutes||null;
    };
    const x=value(a),y=value(b);
    return Number(x===null)-Number(y===null)||(x??0)-(y??0)||titleOf(a).localeCompare(titleOf(b),'ja');
  }
  function annotate(game,body){
    const m=game.vndb;if(!m)return;
    const studio=body.querySelector('.company');
    if(!game.company&&m.developers?.length)studio.textContent=m.developers[0];
    if(year(m))studio.textContent+=' · '+year(m);
    const line=el('div','vn-card-line');
    line.append(el('span','vn-by',rating(m)?'VNDB '+rating(m):'VNDB'));
    if(length(m))line.append(el('span','','参考 '+length(m)));
    line.title=[name(m),rating(m)?'社区评分 '+rating(m)+' / 10':'',length(m)?'全作参考时长 '+length(m):''].filter(Boolean).join(' · ');
    body.append(line);
  }
  async function change(game,action,chosen){
    const result=await request(game,{action,expected:game.vndb?.updated_at||'',id:chosen,confirmed:true});
    await loadState();
    toast(result.warning||(action==='unlink'?'已解除关联，本机记录未改动。':action==='find_cover'?'已采用正式发行版封面。':'已更新 VNDB 资料。'),!!result.warning);
  }
  function editions(game,panel){
    const e=game.edition||{mode:'auto',stamp:''};
    const box=el('div','edition-row');
    if(e.hidden_trials)box.append(el('p','vn-updated','体验版已隐藏。可在游戏库筛选「已隐藏」查看登记记录。'));
    for(const id of [e.parent,...list(e.trials)]){
      if(!id)continue;
      const other=gameById(id);if(!other)continue;
      const a=el('a','edition-link',(id===e.parent?'完整版 · ':'体验版 · ')+titleOf(other)+' ↗');
      a.href=gameHref(id);box.append(a)
    }
    if(game.file_evidence){
      const proof=el('details','vn-updated');
      proof.append(el('summary','','引擎识别依据'),el('p','',game.engine+' · '+game.file_evidence));
      box.append(proof)
    }
    box.append(btn('识别引擎与文件',()=>{window.galInspectNext=game.id;navigate(gameHref(game.id,'tools'))},'button small-button','folder'));
    box.append(btn('设置版本关系',()=>{
      const wrap=el('div','vn-dialog edition-form'),mode=el('select'),parent=el('select');
      const kind=el('label','','当前版本'),target=el('label','','对应的完整版');
      kind.append(mode);target.append(parent);
      const candidates=state.games.filter(g=>!g.deleted&&g.id!==game.id&&g.edition?.role!=='trial'&&
        (!game.vndb||!g.vndb||game.vndb.id===g.vndb.id));
      const match=g=>game.vndb&&game.vndb.id===g.vndb?.id?1:0;
      candidates.sort((a,b)=>match(b)-match(a)||titleOf(a).localeCompare(titleOf(b),'ja'));
      fillSelect(mode,[['auto','自动识别'],['full','完整版'],['trial','体验版'],['separate','单独展示']]);
      mode.value=e.mode;
      fillSelect(parent,candidates.map(g=>[g.id,titleOf(g)+' ／ '+g.path]),'暂时没有完整版');
      parent.value=e.parent||'';
      const paint=()=>{target.hidden=mode.value!=='trial';target.style.display=target.hidden?'none':'grid'};
      mode.onchange=paint;paint();
      wrap.append(kind,target,el('p','','完整版可启动时，体验版折叠到它的概览下。搜索或在筛选中选择「显示所有版本」可找回。各版本的存档与阅读进度分别保留。'));
      showAction('版本关系 · '+titleOf(game),wrap,'保存版本',async()=>{
        await request(game,{action:'edition',stamp:e.stamp||'',mode:mode.value,parent:mode.value==='trial'?parent.value:'',confirmed:true});
        await loadState();toast('已更新版本关系。')
      })
    },'button small-button','link'));
    panel.append(box);
  }
  function complete(game){
    if(game&&!game.vndb)return choose(game);
    const root=el('div','vn-dialog'),tools=el('div','vn-local-tools'),results=el('div','vn-results');
    const keyword=el('input'),kind=el('select');
    keyword.type='search';keyword.placeholder='搜索本机游戏或原登记名';keyword.setAttribute('aria-label','搜索本机游戏');
    kind.setAttribute('aria-label','资料状态');
    fillSelect(kind,[['all','全部作品'],['new','未关联'],['no-photo','待补封面'],['linked','已关联']]);
    const available=state.games.filter(g=>!g.deleted);
    const rank=g=>!g.vndb?0:!g.vndb.cover?1:2;
    const candidates=game?[game]:available.sort((a,b)=>rank(a)-rank(b)||titleOf(a).localeCompare(titleOf(b),'ja'));
    const run=async(button,g,action)=>{
      if(root.dataset.loading)return;
      root.dataset.loading='yes';const label=button.querySelector('span'),before=label.textContent;
      label.textContent='查询中…';button.disabled=true;
      try{
        await change(g,action);
        if(root.isConnected){const i=candidates.indexOf(g);candidates[i]=gameById(g.id)||g;paint()}
      }catch(e){if(root.isConnected)setError('action-error',e.message)}
      finally{delete root.dataset.loading;button.disabled=false;label.textContent=before}
    };
    function paint(){
      const q=keyword.value.trim().toLocaleLowerCase();
      results.replaceChildren();
      const shown=candidates.filter(g=>(kind.value==='all'||(kind.value==='new'&&!g.vndb)||
        (kind.value==='no-photo'&&!g.vndb?.cover)||(kind.value==='linked'&&g.vndb))&&
        [titleOf(g),g.title,g.company,...keys(g)].join(' ').toLocaleLowerCase().includes(q));
      if(!shown.length)results.append(el('p','vn-updated','没有符合条件的作品。'));
      for(const g of shown){
        const row=el('div','vn-complete-row'),copy=el('div'),actions=el('div','vn-commands'),pic=cover(g);
        const descriptor=[g.title!==titleOf(g)?g.title:'',g.vndb?.id||'未关联',g.company].filter(Boolean).join(' · ');
        copy.append(el('strong','',titleOf(g)),el('small','',descriptor));
        if(pic)row.append(pic);
        actions.append(btn(g.vndb?'重新匹配':'匹配作品',()=>{if(!root.dataset.loading)choose(g)},'button small-button'));
        if(g.vndb){
          const action=g.vndb.cover?'refresh':'find_cover';
          actions.prepend(btn(action==='refresh'?'刷新资料':'查找封面',e=>run(e.currentTarget,g,action),'button soft small-button'));
        }
        row.append(copy,actions);results.append(row)
      }
    }
    if(!game){tools.append(keyword,kind);root.append(tools);keyword.oninput=kind.onchange=paint}
    root.append(results,el('p','vn-message','匹配作品时可粘贴 VNDB 链接或 v 编号。查找封面会检查正式发行版，找不到时保留文字卡片。'));
    paint();showAction('从 VNDB 补全资料',root,'完成',async()=>{});
  }
  function choose(game){
    const group=el('div','vn-dialog');
    const line=el('div','vn-search'),q=el('input'),results=el('div','vn-results');
    q.setAttribute('aria-label','VNDB 作品名或编号');q.maxLength=160;
    q.placeholder='日文名、v 编号或 VNDB 作品链接';
    const raw=titleOf(game);
    q.value=game.vndb?.id||(!/[\\/]|^[a-z]:/i.test(raw)?raw:'');
    const message=el('p','vn-message','输入名称点查找，再核对会社和发售年份。');
    message.setAttribute('role','status');
    const search=btn('查找',lookup,'button soft','search');
    let selected=null,serial=0;
    function reset(){serial++;selected=null;results.replaceChildren();message.textContent='';search.disabled=false}
    q.addEventListener('input',reset);
    q.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.isComposing){e.preventDefault();search.click()}});
    async function lookup(){
      reset();setError('action-error','');
      const seq=serial;
      if(!q.value.trim()){message.textContent='请先输入检索词。';return}
      search.disabled=true;message.textContent='正在查询 VNDB…';
      try{
        const data=await request(game,{action:'search',term:q.value.trim()});
        if(!group.isConnected||seq!==serial)return;
        message.textContent=data.items.length?'找到 '+data.items.length+' 项'+(data.more?'，可输入更完整的名字缩小范围。':'，请选择匹配的作品。'):'没有找到，试试原名或作品编号。';
        for(const m of data.items){
          const entry=el('label','vn-option'),r=el('input'),copy=el('span');
          r.type='radio';r.name='vn-item';r.value=m.id;r.onchange=()=>{selected=m.id};
          copy.append(el('strong','',name(m)),el('small','',[m.id,m.developers.join(' / '),m.released,m.title===name(m)?'':m.title].filter(Boolean).join(' · ')));
          entry.append(r,copy);results.append(entry)
        }
      }catch(e){if(seq===serial)message.textContent=e.message}
      finally{if(seq===serial)search.disabled=false}
    }
    line.append(q,search);
    group.append(el('p','','查找只发送输入的作品名或编号。关联后自动显示作品名与可用封面，保留自定义显示名、原登记名和游玩记录。'),line,message,results);
    showAction('匹配 VNDB · '+titleOf(game),group,'关联所选作品',async()=>{
      if(!selected)throw Error('请先查找并选中一部作品。');
      await change(game,'link',selected);
    });
  }
  function render(game,target){
    if(game.deleted)return;
    const m=game.vndb,section=panel('VNDB 资料','book'),actions=el('div','panel-actions');
    actions.append(btn(m?'重新匹配':'匹配作品',()=>choose(game),'button small-button '+(m?'':'soft'),'search'));
    if(m){
      const wrap=el('div','vn-facts'),photo=cover(game,true),copy=el('div');
      if(photo)wrap.append(photo);
      const anchor=el('a','',m.id+' ↗');anchor.href='https://vndb.org/'+m.id;anchor.target='_blank';anchor.rel='noreferrer noopener';anchor.title='在 VNDB 查看，站外页面可能剧透';
      section.querySelector('.panel-heading').append(anchor);
      copy.append(el('h3','',name(m)));
      if(m.title!==name(m))copy.append(el('p','vn-latin',m.title));
      copy.append(dataList([['开发商',m.developers.join(' / ')||'暂无资料'],['首发',m.released==='tba'?'待定':m.released||'暂无资料'],
        ['社区评分',rating(m)?rating(m)+' / 10 · '+number(m.votecount)+' 票':'暂无评分'],['参考时长',length(m)||'暂无资料']]));
      wrap.append(copy);
      if(m.cover_release)copy.append(el('p','vn-updated','封面取自 '+m.cover_release+' 发行版'));
      section.append(wrap,el('p','vn-updated','全作资料 · '+date(m.updated_at,true)+' 更新'+(!photo?' · 无可用封面':'')));
      const refresh=btn('刷新资料',async()=>{
        refresh.disabled=true;refresh.querySelector('span').textContent='更新中…';
        try{await change(game,'refresh')}catch(e){toast(e.message,true)}
        finally{refresh.disabled=false;refresh.querySelector('span').textContent='刷新资料'}
      },'button small-button','refresh');
      actions.prepend(refresh);
      if(!photo)actions.prepend(btn('查找封面',async e=>{
        const b=e.currentTarget;b.disabled=true;
        try{await change(game,'find_cover')}catch(error){toast(error.message,true)}
        finally{b.disabled=false}
      },'button small-button soft','image'));
      if(name(m)!==titleOf(game))actions.append(btn('采用 VNDB 原名',()=>{
        showAction('使用作品原名',el('p','confirm-copy','将「'+titleOf(game)+'」的显示名改为「'+name(m)+'」。原登记名和游戏目录不变。'),'采用原名',async()=>{
          await api('/api/games/update',{id:game.id,patch:{display_name:name(m)}});
          await loadState()
        })
      },'button small-button'));
      actions.append(btn('解除关联',()=>showAction('解除 VNDB 关联？',el('p','',titleOf(game)+' 将不再显示该作品资料和封面。本机游戏记录不变。'),'解除关联',()=>change(game,'unlink')),'button small-button text-button'))
    }else section.append(el('p','note-content',state.vndb_error||'核对作品后可查看封面、发售日、社区评分和参考时长。'));
    section.append(actions);target.append(section);
  }
  return {keys,cover,compare,annotate,panel:render,editions,complete};
})();
