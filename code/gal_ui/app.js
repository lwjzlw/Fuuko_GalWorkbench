'use strict';
const $=id=>document.getElementById(id);
const text=value=>value===null||value===undefined?'':String(value);
const list=value=>Array.isArray(value)?value:[];
const finite=value=>value===null||value===undefined||value===''?null:Number.isFinite(Number(value))?Number(value):null;
const titleOf=game=>text(game?.display_name).trim()||text(game?.shelf_title).trim()||text(game?.title).trim()||'未命名游戏';
const number=value=>(Number(value)||0).toLocaleString('zh-CN',{maximumFractionDigits:1});
const paths={route:'M9 6a3 3 0 1 1 0-0.1M9 18a3 3 0 1 1 0-0.1M21 6a3 3 0 1 1 0-0.1M6 9v6m12-6q0 5-6 5-3 0-4 2',shield:'M12 2L3 6v6q0 6 9 10 9-4 9-10V6z M8 12l3 3 5-6',library:'M3 4h5v16H3z M10 4h5v16h-5z M18 4l4 15-4 1-4-15',tools:'M14 6a5 5 0 0 0-6 6L3 17l4 4 5-5a5 5 0 0 0 6-6l-3 3-4-4z',settings:'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8 M9 3h6l1 3 3 1 2 5-2 5-3 1-1 3H9l-1-3-3-1-2-5 2-5 3-1z',search:'M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14 M15 15l6 6',filter:'M3 5h18 M6 12h12 M10 19h4 M8 3v4 M15 10v4',grid:'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',list:'M4 5h2 M10 5h10 M4 12h2 M10 12h10 M4 19h2 M10 19h10',plus:'M12 4v16 M4 12h16',refresh:'M20 7a9 9 0 1 0 1 8 M20 2v5h-5',play:'M7 4l13 8-13 8z',clock:'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18 M12 7v6l4 2',star:'m12 3 3 6 6 1-4 5 1 6-6-3-6 3 1-6-4-5 6-1z',book:'M12 6c-3-3-7-3-10-2v15c4-1 7-1 10 2 3-3 6-3 10-2V4c-3-1-7-1-10 2z M12 6v15',folder:'M3 6h7l2 3h9v11H3z M3 6V4h6l2 2',back:'M19 12H5 M11 6l-6 6 6 6',close:'M6 6l12 12 M6 18 12-12',edit:'m4 16 12-12 4 4L8 20H4z M13 7l4 4',activity:'M3 12h4l3-8 4 16 3-8h4',file:'M5 3h9l5 5v13H5z M14 3v6h5 M8 13h8 M8 17h5',arrow:'M5 12h14 M13 6l6 6-6 6',save:'M4 3h14l3 3v15H3V3z M7 3v6h10V3 M7 21v-8h10v8',check:'m5 12 5 5L20 7',link:'M10 14l4-4 M8 16l-2 2a4 4 0 0 1-6-6l5-5a4 4 0 0 1 6 0 M16 8l2-2a4 4 0 0 1 6 6l-5 5a4 4 0 0 1-6 0',image:'M3 3h18v18H3z m0 13 6-6 7 7 3-3 2 2 M15 7h.01'};
function el(tag,className,content){const node=document.createElement(tag);if(className)node.className=className;if(content!==undefined)node.textContent=text(content);return node;}
function icon(name){const node=document.createElementNS('http://www.w3.org/2000/svg','svg');node.setAttribute('viewBox','0 0 24 24');node.setAttribute('class','icon');node.setAttribute('aria-hidden','true');const path=document.createElementNS(node.namespaceURI,'path');path.setAttribute('d',paths[name]||paths.file);node.append(path);return node;}
function btn(label,handler,style='button',iconName){const node=el('button',style);node.type='button';if(iconName)node.append(icon(iconName));node.append(el('span','',label));node.addEventListener('click',handler);return node;}
function badge(label,style=''){return el('span',`badge ${style}`,label);}
function date(value,full=false){if(!value)return'暂无记录';const stamp=new Date(value);return Number.isNaN(stamp.valueOf())?'时间未识别':stamp.toLocaleString('zh-CN',full?{year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'}:{month:'2-digit',day:'2-digit'});}
function duration(value){const seconds=Math.max(0,Number(value)||0);if(seconds<60)return seconds?'不到 1 分钟':'尚未游玩';if(seconds<3600)return`${Math.floor(seconds/60)} 分钟`;return`${(seconds/3600).toLocaleString('zh-CN',{maximumFractionDigits:1})} 小时`;}
function readPreference(key,fallback){try{return localStorage.getItem('gal.ui.'+key)||fallback;}catch{return fallback;}}
function savePreference(key,value){try{localStorage.setItem('gal.ui.'+key,value);}catch{}}
let state={games:[],records:[],jobs:[],tools:[],activities:[],config:{},stats:{}},loaded=false,loadPromise=null,jobsBusy=false;
let appStopped=false,jobsPollTimer=null,statePollTimer=null;const activeRequests=new Set();
let route={view:'library',gameId:null,tab:'info',recordId:null},gamePage=0,layout=readPreference('layout','cards');
let settingsDirty=false,settingsBaseline=null,editorGame=null,editorBaseline=null,editorDirty=false,editorBusy=false;
let actionHandler=null,actionBusy=false,registerMode=null,registerBusy=false,registerGameId=null;
let scanJobId=null,scanRenderedJobId=null,scanBusy=false,scanStarting=false,scanNotify=false,scanRows=[];
let jobsSignature='',toolCategory='all',toolGameId='',searchTimer=null,settingsPending=false;
const frames=new Map(),fileLists=new Map(),PAGE_SIZE=36;
function gameById(id){return state.games.find(game=>text(game.id)===text(id));}
function recordsFor(id){return state.records.filter(record=>text(record.game_id)===text(id));}
function activeJob(id){return state.jobs.find(job=>job.kind==='launch'&&text(job.game_id)===text(id)&&['queued','running'].includes(job.status));}
function setError(id,message){$(id).textContent=message;$(id).classList.toggle('hidden',!message);}
function toast(message,error=false){if(!error)$('toast-stack').querySelectorAll('.toast:not(.error)').forEach(n=>n.remove());const node=el('div',`toast${error?' error':''}`);node.append(el('span','',message),btn('×',()=>node.remove(),'icon-button'));$('toast-stack').append(node);setTimeout(()=>node.remove(),error?11000:5500);}
async function api(path,body,timeout=45000){if(appStopped)throw new Error('后台已停止，请关闭窗口后重新打开工作台。');const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),timeout);activeRequests.add(controller);try{const headers={Accept:'application/json'};if(body!==undefined){if(!state.token)throw new Error('尚未连接工作台，请先刷新。');headers['Content-Type']='application/json';headers['X-Gal-Token']=state.token;}const response=await fetch(path,{method:body===undefined?'GET':'POST',headers,body:body===undefined?undefined:JSON.stringify(body),signal:controller.signal,cache:'no-store'});let data;try{data=await response.json();}catch{throw new Error(`工作台返回了无法识别的响应（${response.status}）。`);}if(appStopped)throw new Error('后台已停止。');if(!response.ok){const error=new Error(text(data.error||data.message)||`请求失败（${response.status}）。`);error.status=response.status;throw error;}return data;}catch(error){if(error.name==='AbortError')throw new Error(body===undefined?'读取超时，请稍后刷新。':'请求等待超时。操作可能仍在执行，请先查看任务状态，勿重复提交。');throw error;}finally{activeRequests.delete(controller);clearTimeout(timer);}}
async function loadState(){if(appStopped)return false;if(loadPromise)return loadPromise;loadPromise=(async()=>{try{const data=await api('/api/state');if(appStopped)return false;if(!data||!Array.isArray(data.games))throw new Error('游戏库响应格式无效。');state={...state,...data,games:list(data.games),records:list(data.records),jobs:list(data.jobs),tools:list(data.tools),activities:list(data.activities)};loaded=true;$('initial-loading').classList.add('hidden');setError('global-error',data.shelf_error||data.vndb_error||'');$('service-state').textContent='本机工作台已连接';$('service-dot').classList.remove('offline');$('last-updated').textContent=`${new Date().toLocaleTimeString('zh-CN',{hour:'2-digit',minute:'2-digit'})} 已同步`;$('service-version').textContent='本机工作台 '+(data.version||'');const fresh=data.library_bound===false;
$('disk-note').classList.toggle('hidden',fresh||data.disk_ready!==false);
$('bind-library').classList.toggle('hidden',!fresh);
$('view-library').classList.toggle('unbound',fresh);
renderShared();updateContinue();renderView();renderJobs();return true;}catch(error){if(appStopped)return false;$('initial-loading').classList.add('hidden');const box=$('global-error');box.replaceChildren(el('span','',`${error.message}${loaded?' 已显示的记录仍保留。':' 请确认工作台服务已启动。'}`),btn('重新连接',loadState,'button small-button','refresh'));box.classList.remove('hidden');$('service-state').textContent='连接暂不可用';$('service-dot').classList.add('offline');return false;}finally{loadPromise=null;}})();return loadPromise;}
async function mutate(path,body,{success,control}={}){if(control?.disabled)return;const old=control?.textContent;if(control){control.disabled=true;control.textContent='处理中…';}try{const result=await api(path,body);if(result.job)mergeJob(result.job);if(success)toast(success);if(!['/api/games/open','/api/jobs/open'].includes(path))await loadState();return result;}catch(error){toast(error.message,true);return null;}finally{if(control){control.disabled=false;control.textContent=old;}}}
function gameHref(gameId,tab='info',recordId=null){return`#game/${encodeURIComponent(gameId)}/${tab}${recordId?'/'+encodeURIComponent(recordId):''}`;}
function parseRoute(){let parts;try{parts=location.hash.slice(1).split('/').map(decodeURIComponent);}catch{parts=[];}if(parts[0]==='game'&&parts[1])return{view:'game',gameId:parts[1],tab:['info','live','routes','reading','records','activity','tools'].includes(parts[2])?parts[2]:'info',recordId:parts[3]||null};if(parts[0]==='records'&&parts[1])return{view:'record-link',recordId:parts[1]};return{view:['maintenance','tools','settings','reading','protection'].includes(parts[0])?(parts[0]==='tools'?'maintenance':parts[0]):'library'};}
function navigate(hash){if(location.hash===hash){route=parseRoute();renderView();}else location.hash=hash;}
function renderShared(){const games=state.games.filter(game=>!game.deleted&&!game.edition?.folded);$('nav-game-count').textContent=number(games.length);const recent=[...games].filter(game=>game.latest||Number(game.play_seconds)>0).sort((a,b)=>new Date(b.latest||0)-new Date(a.latest||0)||Number(b.play_seconds)-Number(a.play_seconds)).slice(0,6);$('recent-games').replaceChildren();if(!recent.length)$('recent-games').append(el('span','sidebar-muted','暂无游玩记录'));for(const game of recent){const link=el('a','recent-link');link.href=gameHref(game.id);link.title=titleOf(game);link.append(el('span','recent-dot'),el('span','',titleOf(game)));$('recent-games').append(link);}fillSelect($('filter-company'),[...new Set(state.games.map(game=>text(game.company)).filter(Boolean))].sort().map(value=>[value,value]),'全部会社');fillSelect($('filter-engine'),[...new Set(state.games.map(game=>text(game.engine)).filter(Boolean))].sort().map(value=>[value,value]),'全部引擎');fillSelect($('game-switch'),state.games.filter(g=>!g.deleted).map(game=>[text(game.id),titleOf(game)]));}
function fillSelect(select,options,placeholder){if(!select)return;const value=select.value;select.replaceChildren();if(placeholder!==undefined){const item=el('option','',placeholder);item.value='';select.append(item);}for(const[val,label]of options){const item=el('option','',label);item.value=val;select.append(item);}select.value=value;if(![...select.options].some(item=>item.value===value))select.selectedIndex=0;}
// Display choices live in this browser. Never change the route, session or book.
const folio=(()=>{
  const html=document.documentElement,focus=$('focus-mode');
  const menus=[...document.querySelectorAll('details.folio-menu')];
  function close(except){
    for(const menu of menus)if(menu!==except)menu.open=false;
  }
  document.addEventListener('click',event=>{
    const menu=event.target.closest('.folio-menu');
    close(event.target.closest('[data-game-tab]')?null:menu);
  });
  document.addEventListener('focusin',event=>close(event.target.closest('.folio-menu')));
  const paper=[...document.querySelectorAll('[data-paper]')],sizes=[...document.querySelectorAll('[data-scale]')];
  function select(buttons,key,value){
    html.dataset[key]=value;
    for(const b of buttons)b.setAttribute('aria-pressed',String((b.dataset.paper||b.dataset.scale)===value));
  }
  for(const [buttons,key,fallback] of [[paper,'ink','day'],[sizes,'letters','m']]){
    const saved=readPreference(key,fallback);
    select(buttons,key,buttons.some(b=>(b.dataset.paper||b.dataset.scale)===saved)?saved:fallback);
    for(const b of buttons)b.onclick=()=>{
      const value=b.dataset.paper||b.dataset.scale;
      select(buttons,key,value);savePreference(key,value);
    };
  }
  function setFocus(on){
    html.classList.toggle('immersive',on);
    focus.setAttribute('aria-pressed',String(on));
    focus.title=on?'退出专注模式（Esc）':'专注模式';
    const mark=icon('grid');
    mark.querySelector('path').setAttribute('d',on?'M9 3v6H3m12-6v6h6M3 15h6v6m6 0v-6h6':'M9 4H4v5m11-5h5v5M4 15v5h5m6 0h5v-5');
    focus.replaceChildren(mark,el('span','',on?'退出专注':'专注'));
  }
  setFocus(false);
  focus.onclick=()=>{
    setFocus(!html.classList.contains('immersive'));
    if(route.tab==='reading')document.querySelector('.reader-page')?.focus({preventScroll:true});
  };
  document.addEventListener('keydown',event=>{
    if(event.key!=='Escape'||event.isComposing||event.defaultPrevented||document.querySelector('dialog[open]'))return;
    const menu=menus.find(m=>m.open);
    if(menu){
      close();
      const page=route.tab==='reading'&&document.querySelector('.reader-page');
      (page||menu.querySelector('summary')).focus({preventScroll:true});return
    }
    if(!$('jobs-panel').classList.contains('hidden')){$('close-jobs').click();return}
    if(html.classList.contains('immersive'))setFocus(false);
  });
  return game=>{
    close();
    const inside=route.view==='game'&&!!game;
    const desk=inside&&['live','routes','reading'].includes(route.tab);
    html.classList.toggle('in-game',inside);
    html.classList.toggle('reading-desk',desk);
    if(!desk)setFocus(false);
    focus.classList.toggle('hidden',!desk);
    $('work-switch').classList.toggle('hidden',!inside);
    $('work-tabs').classList.toggle('hidden',!inside);
    $('breadcrumbs').classList.toggle('hidden',inside);
    const tab=inside&&{tools:'找内容',records:'游玩记录页',activity:'游玩时长'}[route.tab];
    $('other-title').textContent=tab||'更多';
    $('other-tabs').classList.toggle('selected',!!tab);
    $('game-switch').title=inside?titleOf(game)+' · 切换游戏':'';
  };
})();
function renderView(){if(!loaded)return;route=parseRoute();if(route.view==='record-link'){const record=state.records.find(item=>text(item.id)===route.recordId);if(record?.game_id){history.replaceState(null,'',gameHref(record.game_id,'records',record.id));route=parseRoute();}else{route={view:'settings'};if(record)toast('此阅读页尚未关联游戏，可在设置中查看。');}}for(const name of ['library','game','maintenance','settings','reading','protection'])$('view-'+name).classList.toggle('hidden',route.view!==name);document.querySelectorAll('[data-nav]').forEach(link=>{const active=link.dataset.nav===(route.view==='game'?(route.tab==='reading'?'reading':'library'):route.view);link.classList.toggle('active',active);active?link.setAttribute('aria-current','page'):link.removeAttribute('aria-current');});const crumb=$('breadcrumbs');crumb.replaceChildren(el('span','','我的工作台'),el('span','crumb-separator','/'));const game=gameById(route.gameId);folio(game);crumb.append(el('strong','',route.view==='game'?titleOf(game):{library:'游戏库',maintenance:'找内容',settings:'设置',reading:'读原文',protection:'资料保护'}[route.view]||'游戏库'));document.title=game?`${titleOf(game)} · Gal 工作台`:'Gal 工作台';for(const entry of frames.values())entry.frame?.classList.add('hidden');if(route.view==='library'){updateContinue();renderLibrary()}if(route.view==='reading')renderShelf();if(route.view==='game')renderGame();if(route.view==='maintenance')renderMaintenance();if(route.view==='settings')renderSettings();}
function statCard(label,value,iconName,unit=''){const card=el('div','stat-card'),symbol=el('span','stat-icon');symbol.append(icon(iconName));const content=el('div'),strong=el('strong','',value);if(unit)strong.append(el('small','',unit));content.append(strong,el('p','',label));card.append(symbol,content);return card;}
function filteredGames(){const needle=$('game-search').value.trim().toLocaleLowerCase(),company=$('filter-company').value,engine=$('filter-engine').value,status=$('filter-status').value,score=$('filter-score').value,vn=$('filter-vn').value,time=$('filter-time').value,from=$('filter-date-from').value,to=$('filter-date-to').value,hidden=$('filter-hidden').checked||status==='hidden';return state.games.filter(game=>{if(Boolean(game.deleted)!==hidden)return false;
const version=$('filter-edition').value,e=game.edition;
if(!hidden&&((!version&&e?.folded&&!needle)||(version==='folded'&&!e?.folded)||(version==='trial'&&e?.role!=='trial')||(version==='full'&&!e?.trials?.length)))return false;
if(vn==='no-cover'&&game.vndb?.cover)return false;
if(vn==='cover'&&!game.vndb?.cover||vn==='linked'&&!game.vndb||vn==='missing'&&game.vndb||vn==='short'&&!(game.vndb?.length_minutes>0&&game.vndb.length_minutes<=600))return false;if(company&&game.company!==company||engine&&game.engine!==engine)return false;const seconds=Number(game.play_seconds)||0,rating=finite(game.score);if(status==='played'&&seconds<=0||status==='unplayed'&&seconds>0||status==='launchable'&&!game.launch_available||status==='unavailable'&&game.available)return false;if(/^v[1-9][0-9]*$/.test(needle)&&game.vndb?.id!==needle)return false;if(needle&&!([titleOf(game),game.title,game.display_name,game.company,game.path,game.root,...list(game.aliases),...vnShelf.keys(game)].join('\n').toLocaleLowerCase().includes(needle)))return false;if(score==='unrated'&&rating!==null||score==='below60'&&(rating===null||rating>=60)||['60','80','90'].includes(score)&&(rating===null||rating<Number(score)))return false;if(time==='unplayed'&&seconds>0||time==='under5'&&!(seconds>0&&seconds<18000)||time==='5to20'&&!(seconds>=18000&&seconds<=72000)||time==='over20'&&seconds<=72000)return false;if(from||to){const stamp=new Date(game.latest);if(!game.latest||Number.isNaN(stamp.valueOf()))return false;if(from&&stamp<new Date(from+'T00:00:00'))return false;if(to&&stamp>new Date(to+'T23:59:59.999'))return false;}return true;});}
function renderLibrary(){const games=state.games.filter(game=>!game.deleted&&!game.edition?.folded),stats=state.stats||{};$('library-total').textContent=`${number(games.length)} 部`;$('library-stats').replaceChildren(statCard('累计游玩',number(stats.played_hours??games.reduce((sum,g)=>sum+(Number(g.play_seconds)||0),0)/3600),'clock','小时'),statCard('已评分',number(stats.rated??games.filter(g=>finite(g.score)!==null).length),'star'),statCard('阅读记录页',number(stats.records??state.records.length),'book'));const filtered=filteredGames(),sort=$('game-sort').value;filtered.sort((a,b)=>{if(sort==='vn-rating'||sort==='vn-date'||sort==='vn-time')return vnShelf.compare(a,b,sort);if(sort==='score-desc')return(finite(b.score)??-1)-(finite(a.score)??-1)||titleOf(a).localeCompare(titleOf(b),'zh-CN');if(sort==='time-desc'||sort==='time-asc')return((Number(b.play_seconds)||0)-(Number(a.play_seconds)||0))*(sort==='time-desc'?1:-1);if(sort==='company')return text(a.company).localeCompare(text(b.company),'zh-CN')||titleOf(a).localeCompare(titleOf(b),'zh-CN');if(sort==='title')return titleOf(a).localeCompare(titleOf(b),'zh-CN');return new Date(b.latest||0)-new Date(a.latest||0)||titleOf(a).localeCompare(titleOf(b),'zh-CN');});const filterCount=['filter-company','filter-engine','filter-status','filter-score','filter-vn','filter-edition','filter-time','filter-date-from','filter-date-to'].filter(id=>$(id).value).length+Number($('filter-hidden').checked);$('filter-count').textContent=filterCount;$('filter-count').classList.toggle('hidden',!filterCount);$('library-result').textContent=`${filtered.length===games.length&&!filterCount&&!$('game-search').value?'游戏库':'符合条件'} · ${number(filtered.length)} 部`;$('game-grid').classList.toggle('list-mode',layout==='list');$('layout-cards').setAttribute('aria-pressed',layout==='cards');$('layout-list').setAttribute('aria-pressed',layout==='list');const pages=Math.max(1,Math.ceil(filtered.length/PAGE_SIZE));gamePage=Math.min(Math.max(0,gamePage),pages-1);const shown=filtered.slice(gamePage*PAGE_SIZE,(gamePage+1)*PAGE_SIZE),grid=$('game-grid');grid.replaceChildren();if(!shown.length)grid.append(emptyState(state.games.length?'没有找到符合条件的游戏':'游戏库暂无条目',state.games.length?'换一个关键词，或清除评分、日期与分类筛选。':'登记本机游戏，或到资源工具中扫描游戏库存。',state.games.length?'清除筛选':'登记游戏',state.games.length?clearFilters:()=>openRegistration('game')));for(const game of shown)grid.append(gameCard(game));$('game-page-label').textContent=`第 ${gamePage+1} / ${pages} 页`;$('games-prev').disabled=gamePage<=0;$('games-next').disabled=gamePage>=pages-1;$('games-prev').parentElement.classList.toggle('hidden',pages<=1);}


function gameCard(game){const card=el('article','game-card'),main=btn('',()=>navigate(gameHref(game.id)),'game-card-main');main.setAttribute('aria-label',`查看 ${titleOf(game)}`);const visual=vnShelf.cover(game);const body=el('div','game-card-body'),title=el('h3','',titleOf(game));title.title=titleOf(game);body.append(title,el('p','company',text(game.company)||game.vndb?.developers?.[0]||'会社未填写'));const status=game.deleted?badge('已隐藏','warm'):!game.available?badge('目录未找到','warm'):activeJob(game.id)?badge('游玩中','green'):null;
if(status){status.classList.add('book-status');body.append(status)}
const meta=el('div','game-card-meta'),time=el('span');time.append(icon('clock'),document.createTextNode(duration(game.play_seconds)));const rating=el('span','score');rating.append(icon('star'),document.createTextNode(finite(game.score)===null?'未评分':number(game.score)));meta.append(time,rating);body.append(meta);vnShelf.annotate(game,body);if(visual)main.append(visual);main.append(body);const footer=el('div','game-card-footer');if(game.vndb?.cover){footer.append(el('span','',game.latest?'最近 · '+date(game.latest):''))}else if(!game.deleted){const quick=btn(game.vndb?'补封面':'补资料',()=>vnShelf.complete(game),'button text-button small-button quick-vn');quick.title='从 VNDB 完善资料 · '+titleOf(game);footer.append(quick)}const control=btn(game.deleted?'恢复':activeJob(game.id)?'进行中':'启动',()=>game.deleted?toggleHidden(game):confirmLaunch(game),'button soft',game.deleted?'refresh':'play');control.disabled=!game.deleted&&(!game.launch_available||Boolean(activeJob(game.id)));control.title=!game.launch_available&&!game.deleted?'进入游戏详情设置启动程序':'';if(!game.deleted)footer.append(btn(activeJob(game.id)?'随玩阅读':'精读',()=>navigate(gameHref(game.id,activeJob(game.id)?'live':'reading')),'button small-button','book'));footer.append(control);card.append(main,footer);return card;}
function emptyState(title,copy,action,handler){const node=el('div','empty-state');node.append(el('span','empty-symbol','✧'),el('h3','',title),el('p','',copy));if(action&&handler)node.append(btn(action,handler,'button soft','plus'));return node;}
function clearFilters(){for(const id of ['game-search','filter-company','filter-engine','filter-status','filter-score','filter-vn','filter-edition','filter-time','filter-date-from','filter-date-to'])$(id).value='';$('filter-hidden').checked=false;gamePage=0;renderLibrary();}
function panel(title,iconName){const node=el('section','panel'),heading=el('div','panel-heading'),h=el('h2');h.append(icon(iconName),document.createTextNode(title));heading.append(h);node.append(heading);return node;}
function dataList(entries){const node=el('dl','data-list');for(const[label,value]of entries)node.append(el('dt','',label),el('dd','',value||'未填写'));return node;}
function renderGame(){const game=gameById(route.gameId);if(!game){$('game-heading').replaceChildren(emptyState('找不到这部游戏','它可能已被移出当前库，请返回游戏库刷新。','返回游戏库',()=>navigate('#library')));for(const id of ['game-info','game-live','game-routes','game-reading','game-records','game-activity','game-tools'])$(id).classList.add('hidden');return;}$('game-switch').value=text(game.id);renderGameHeading(game);for(const tab of document.querySelectorAll('[data-game-tab]')){tab.href=gameHref(game.id,tab.dataset.gameTab);tab.classList.toggle('active',route.tab===tab.dataset.gameTab);tab.setAttribute('aria-current',route.tab===tab.dataset.gameTab?'page':'false');}$('game-record-count').textContent=recordsFor(game.id).length;for(const tab of ['info','live','routes','reading','records','activity','tools'])$('game-'+tab).classList.toggle('hidden',route.tab!==tab);if(route.tab==='info')renderGameInfo(game);if(route.tab==='live')renderLive(game);if(route.tab==='routes')renderRoutes(game);if(route.tab==='reading')renderReading(game);if(route.tab==='records')renderRecords(game);if(route.tab==='activity')renderActivity(game);if(route.tab==='tools')renderGameTools(game);}
function renderGameHeading(game){const heading=$('game-heading'),copy=el('div','game-heading-copy');copy.append(el('h1','',titleOf(game)),el('p','company',text(game.company)||game.vndb?.developers?.[0]||'会社未填写'));const badges=el('div','inline-badges');badges.append(badge(game.engine||'引擎未识别'),badge(game.launch_method==='locale_emulator'?'日文转区':'直接启动'));if(game.edition?.role==='trial'&&!titleOf(game).includes('体验版'))badges.append(badge('体验版','warm'));if(game.deleted)badges.append(badge('已隐藏','warm'));else if(!game.available)badges.append(badge('目录未找到','warm'));const running=activeJob(game.id);if(running)badges.append(badge(running.status==='queued'?'准备启动':'运行中 · 正在计时','green'));copy.append(badges);if(game.launch_warning)copy.append(el('p','form-error',game.launch_warning));const actions=el('div','game-heading-actions'),start=btn(running?'正在游玩':'启动游戏',()=>confirmLaunch(game),'button primary','play');start.disabled=!game.launch_available||Boolean(game.deleted)||Boolean(running);actions.append(start,btn('编辑信息',()=>openEditor(game),'button','edit'));heading.replaceChildren(copy,actions);}
function renderGameInfo(game){const target=$('game-info'),layoutNode=el('div','info-layout'),left=el('div'),right=el('div'),launch=panel('游戏与攻略','folder'),locationInfo=el('details','location-details');locationInfo.append(el('summary','','启动设置与路径'),dataList([['启动方式',game.launch_method==='locale_emulator'?'Locale Emulator · 日文转区':'直接启动'],['游戏目录',game.folder||game.path],['启动程序',game.launch_path||game.launch_exe||'尚未设置'],['翻译器',game.launch_translator_on_launch?'启动时打开':'手动打开'],['攻略',game.open_guide_on_launch?'启动时打开':'手动打开']]));const actions=el('div','panel-actions');actions.append(btn('找内容',()=>navigate(gameHref(game.id,'tools')),'button small-button','search'),btn('打开游戏目录',event=>openGameLocation(game,'folder',event.currentTarget),'button small-button','folder'),btn('打开攻略',event=>openGameLocation(game,'guide',event.currentTarget),'button small-button','book'));launch.append(actions,locationInfo);left.append(launch);const notes=panel('游玩笔记','edit');notes.append(el('p','note-content',game.notes||'暂无笔记，可点击编辑添加。'));notes.querySelector('.panel-heading').append(btn('编辑',()=>openEditor(game),'button text-button small-button'));if(game.vndb)vnShelf.panel(game,left);left.append(notes);if(!game.vndb)vnShelf.panel(game,left);const stats=el('div','info-stats');for(const[value,label]of[[duration(game.play_seconds),'累计计时'],[finite(game.score)===null?'—':`${number(game.score)} / 100`,'我的评分']]){const item=el('div','info-stat');item.append(el('strong','',value),el('span','',label));stats.append(item);}right.append(stats);const info=panel('游戏信息','library');info.append(dataList([['原登记名',game.title],['别名',list(game.aliases).join('\n')],['最近活动',date(game.latest,true)],['阅读记录',`${recordsFor(game.id).length} 个已接入页面`]]));if(!game.deleted)vnShelf.editions(game,info);right.append(info);const saves=panel('存档位置','save');if(list(game.save_locations).length){game.save_locations.forEach((location,index)=>{const value=typeof location==='string'?{path:location}:location;const row=el('div');row.style.marginBottom='12px';row.append(el('p','path-box',game.save_paths?.[index]||value.path),el('small','',value.confirmed?'已确认的位置':'候选位置 · 尚未确认'),btn('打开',event=>openGameLocation(game,'save',event.currentTarget,index),'button text-button small-button','folder'));saves.append(row);});}else saves.append(el('p','note-content','尚未登记存档位置，可在编辑信息中添加。'));right.append(saves);layoutNode.append(left,right);target.replaceChildren(layoutNode);const footer=el('div','section-line');footer.append(el('span','muted','隐藏条目会保留评分、时长及阅读记录。'),btn(game.deleted?'恢复到游戏库':'隐藏这部游戏',()=>toggleHidden(game),'button text-button small-button'));target.append(footer);}
async function openGameLocation(game,action,control,index){await mutate('/api/games/open',{id:game.id,action,...(index===undefined?{}:{index})},{control});}
function showAction(title,content,label,handler){if(actionBusy)return;actionHandler=handler;$('action-cancel').classList.toggle('hidden',label==='完成');$('action-title').textContent=title;$('action-body').replaceChildren(content);$('action-confirm').textContent=label;setError('action-error','');$('action-dialog').showModal();}
function confirmLaunch(game){if(activeJob(game.id)){toast('这部游戏已有启动任务，请查看后台状态。');return;}const body=el('div');body.append(el('h3','confirm-title',titleOf(game)),el('p','confirm-copy','确认后计时。随玩阅读默认在本机识别游戏窗口的日文并保留文字，可在随玩页暂停或关闭。'),el('div','path-box',game.launch_path||game.launch_exe||'尚未设置启动程序'));const detail=el('div','confirm-detail');detail.append(el('span','','启动方式'),el('strong','',game.launch_method==='locale_emulator'?'Locale Emulator 转区':'直接启动'),el('span','','附带操作'),el('strong','',[game.open_guide_on_launch?'打开攻略':'',game.launch_translator_on_launch?'打开翻译器':''].filter(Boolean).join('、')||'无'));body.append(detail,el('p','launch-note','部分游戏需要 Windows 权限提示。确认后可继续浏览工作台，后台会显示启动与计时状态。'));showAction('启动游戏',body,'确认启动',async()=>{const result=await api('/api/games/launch',{id:game.id});if(result.job)mergeJob(result.job);navigate(gameHref(game.id,'live'));toast('正在启动游戏。');});}
function finishPrepareEject(message){
  appStopped=true;clearInterval(jobsPollTimer);clearInterval(statePollTimer);jobsPollTimer=null;statePollTimer=null;
  for(const request of activeRequests)request.abort();activeRequests.clear();
  for(const entry of frames.values()){entry.frame?.remove();entry.loading=false;}frames.clear();
  const finalMessage='后台已停止，可以关闭窗口并安全弹出硬盘。';
  const detail=[text(message).trim(),finalMessage].filter(Boolean).join('\n');
  $('prepare-eject-status').textContent=detail;$('prepare-eject-status').classList.remove('hidden');
  $('prepare-eject').disabled=true;$('prepare-eject').textContent='后台已停止';$('refresh-state').disabled=true;
  $('service-state').textContent='后台已停止';$('last-updated').textContent='自动更新已停止';
  const banner=$('global-error');banner.replaceChildren(el('span','',detail));banner.classList.remove('hidden','error');
  $('record-status').textContent=finalMessage;$('retry-record').disabled=true;$('reload-record').disabled=true;
}
function prepareEject(){
  if(appStopped)return;
  const body=el('div');body.append(el('p','confirm-copy','请先保存并退出游戏。'),el('p','confirm-copy','确认后将停止工作台和阅读后台，并关闭已打开的阅读页。完成后请关闭工作台窗口，再使用 Windows 安全弹出硬盘。'));
  showAction('准备拔出硬盘',body,'确认停止后台',async()=>{
    const result=await api('/api/prepare-eject',{});
    if(result.ok===false||result.error)throw new Error(text(result.error||result.message)||'后台未能停止，请稍后重试。');
    finishPrepareEject(result.message);
  });
}
function toggleHidden(game){const content=el('p','confirm-copy',game.deleted?`把「${titleOf(game)}」恢复到游戏库。`:`将「${titleOf(game)}」从默认游戏库中隐藏。它的文件、评分、时长和阅读记录都会保留，可在“已隐藏”分类中恢复。`);showAction(game.deleted?'恢复游戏':'隐藏游戏',content,game.deleted?'恢复':'隐藏',async()=>{await api('/api/games/update',{id:game.id,patch:{deleted:!game.deleted}});toast(game.deleted?'已恢复游戏。':'已隐藏，可在分类中恢复。');await loadState();});}
const editorFields=['display_name','title','company','score','play_hours','engine','aliases','notes','launch_exe','launch_method','open_guide_on_launch','launch_translator_on_launch','guide_note','save_locations','analysis_notes'];
function saveText(value){return list(value).map(item=>typeof item==='string'?item:`${item.confirmed?'':'?'}${text(item.path)}`).join('\n');}
function editorValues(){const form=$('editor-form'),values={};for(const key of editorFields){const input=form.elements.namedItem(key);values[key]=input.type==='checkbox'?input.checked:input.value;}return values;}
function openEditor(game){if(editorBusy)return;editorGame=game;$('editor-title').textContent=`编辑 · ${titleOf(game)}`;const form=$('editor-form');for(const key of editorFields){const input=form.elements.namedItem(key);if(input.type==='checkbox')input.checked=Boolean(game[key]);else input.value=key==='play_hours'?(Math.max(0,Number(game.play_seconds)||0)/3600).toFixed(2):key==='aliases'?list(game.aliases).join('\n'):key==='save_locations'?saveText(game.save_locations):text(game[key]);}form.elements.namedItem('launch_method').value=game.launch_method==='locale_emulator'?'locale_emulator':'direct';$('exe-options').replaceChildren();for(const path of list(game.exe_paths)){const option=el('option');option.value=typeof path==='string'?path:text(path.path);$('exe-options').append(option);}editorBaseline=editorValues();editorDirty=false;setError('editor-error','');$('editor-dialog').showModal();}
function parsedSaveLocations(value,original){const old=new Map(list(original).map(item=>[text(typeof item==='string'?item:item.path).toLocaleLowerCase(),item]));return value.split(/\r?\n/).map(line=>line.trim()).filter(Boolean).map(line=>{const confirmed=!/^[?？]/.test(line),path=line.replace(/^[?？]/,'').trim(),previous=old.get(path.toLocaleLowerCase());return typeof previous==='object'?{...previous,path,confirmed}:{path,confirmed,source:'manual'};}).filter(item=>item.path);}
async function saveEditor(event){event.preventDefault();if(editorBusy||!$('editor-form').reportValidity())return;const values=editorValues(),patch={};for(const[key,value]of Object.entries(values)){if(value===editorBaseline[key])continue;patch[key==='play_hours'?'play_seconds':key]=key==='play_hours'?Math.round(Number(value)*3600):key==='score'?(value===''?null:Number(value)):key==='aliases'?value.split(/\r?\n/).map(line=>line.trim()).filter(Boolean):key==='save_locations'?parsedSaveLocations(value,editorGame.save_locations):key==='display_name'?value.trim():value;}if(!Object.keys(patch).length){$('editor-dialog').close();return;}editorBusy=true;const controls=$('editor-dialog').querySelectorAll('button');controls.forEach(button=>button.disabled=true);setError('editor-error','');try{await api('/api/games/update',{id:editorGame.id,patch});editorDirty=false;$('editor-dialog').close();toast('游戏信息已保存。');await loadState();}catch(error){setError('editor-error',error.message);}finally{editorBusy=false;controls.forEach(button=>button.disabled=false);}}
function closeDialog(id){if(id==='editor-dialog'&&(editorBusy||editorDirty&&!confirm('放弃尚未保存的游戏信息修改？')))return;if(id==='register-dialog'&&registerBusy)return;if(id==='scan-dialog'&&scanBusy)return;$(id).close();}
function renderRecords(game){const records=recordsFor(game.id),directory=$('record-directory');directory.replaceChildren();const heading=el('div','section-heading');heading.append(el('h2','','这部游戏的阅读记录'),btn('接入本机阅读页',()=>openRegistration('record',game.id),'button small-button','plus'));directory.append(heading);const grid=el('div','record-grid');if(!records.length)grid.append(emptyState('还没有接入阅读记录','关联本机阅读助手，在游戏详情中回看历史文本、阅读进度与选择路线。','接入阅读页',()=>openRegistration('record',game.id)));for(const record of records){const card=el('article','record-card'),symbol=el('span','record-icon');symbol.append(icon('book'));if(record.type==='moon'){card.append(symbol,el('h3','','MOON · 选择与回顾'),el('p','','从已走过的选择点回顾前文，查看方向与分支。'),btn('打开路线图',()=>navigate(gameHref(game.id,'routes')),'button primary','book'))}else{card.append(symbol,el('h3','',record.title),el('p','',record.description||'保留原页面中的历史文本、进度与交互。'))}card.append(btn(record.type==='moon'?'原版记录与覆盖统计':frames.has(text(record.id))?'继续阅读':'打开阅读记录',()=>navigate(gameHref(game.id,'records',record.id)),'button soft','arrow'));grid.append(card);}directory.append(grid);fillSelect($('record-switch'),records.map(record=>[text(record.id),text(record.title)]));const record=records.find(item=>text(item.id)===route.recordId);directory.classList.toggle('hidden',Boolean(record));$('record-workspace').classList.toggle('hidden',!record);if(record){$('record-switch').value=text(record.id);activateRecord(record);}else if(route.recordId){directory.prepend(el('p','launch-note','未找到这部游戏的对应阅读页，请从目录重新选择。'));}}
function localRecordURL(value){const url=new URL(text(value));if(url.protocol!=='http:'||!['127.0.0.1','localhost','[::1]','::1'].includes(url.hostname)||!url.port||url.username||url.password)throw new Error('阅读页需要使用带端口的本机 http 地址，例如 http://127.0.0.1:25232/ 。');return url.href;}
function recordDelay(ms){return new Promise(resolve=>setTimeout(resolve,ms));}
async function waitForRecordAddress(id,entry){
  const deadline=Date.now()+150000;
  let result=await api('/api/records/open',{id},45000);
  while(true){
    if(result.status==='failed')throw new Error(text(result.error||result.message)||'阅读页启动失败，请稍后重试。');
    if(result.url)return result;
    if(result.status!=='starting')throw new Error('阅读页未返回可用地址，请重试或检查本机服务。');
    entry.message=text(result.message)||'正在准备本机阅读页，可以先切换游戏或继续浏览…';
    if(route.recordId===id&&route.tab==='records')renderRecordStatus(entry);
    const remaining=deadline-Date.now();
    if(remaining<=0)throw new Error('等待阅读页启动已超过 150 秒。服务可能仍在准备，可稍后重试；本机记录会保留。');
    await recordDelay(Math.min(1000,remaining));
    const requestTime=deadline-Date.now();
    if(requestTime<=0)throw new Error('等待阅读页启动已超过 150 秒。服务可能仍在准备，可稍后重试；本机记录会保留。');
    result=await api('/api/records/status?id='+encodeURIComponent(id),undefined,Math.min(45000,requestTime));
  }
}
async function activateRecord(record,retry=false){
  if(appStopped)return;
  const id=text(record.id);let entry=frames.get(id);
  for(const other of frames.values())other.frame?.classList.add('hidden');
  if(entry&&!retry){entry.frame?.classList.remove('hidden');renderRecordStatus(entry);return;}
  if(entry?.loading)return;
  entry=entry||{id,title:record.title,frame:null};entry.loading=true;entry.error='';entry.message='正在连接本机阅读页…';frames.set(id,entry);renderRecordStatus(entry);
  try{
    const result=await waitForRecordAddress(id,entry);if(appStopped)return;const url=localRecordURL(result.url);entry.url=url;entry.title=result.title||record.title;
    if(!entry.frame){
      const frame=el('iframe');frame.title=entry.title;frame.setAttribute('referrerpolicy','no-referrer');
      frame.addEventListener('load',()=>{entry.loaded=true;entry.loading=false;entry.error='';if(route.recordId===id&&route.tab==='records')renderRecordStatus(entry);});
      frame.addEventListener('error',()=>{entry.loading=false;entry.error='阅读页未能载入，请确认该本机服务仍在运行。';if(route.recordId===id)renderRecordStatus(entry);});
      entry.frame=frame;$('record-frame-host').append(frame);
    }
    entry.frame.src=url;entry.frame.classList.toggle('hidden',route.recordId!==id||route.tab!=='records');entry.loading=false;entry.loaded=false;
    setTimeout(()=>{if(!entry.loaded&&route.recordId===id){entry.error='页面仍未完成加载；可稍后重试，本机记录不会因此删除。';renderRecordStatus(entry);}},20000);
  }catch(error){entry.loading=false;entry.error=error.message;}
  if(route.recordId===id&&route.tab==='records')renderRecordStatus(entry);
}
function renderRecordStatus(entry){if(appStopped)return;$('record-status').textContent=entry.error||(entry.loading?entry.message||'正在连接本机阅读页…':entry.loaded?'已打开阅读页 · 切换游戏会保留页面':'正在打开原阅读页…');$('retry-record').classList.toggle('hidden',!entry.error);$('reload-record').disabled=entry.loading||!entry.frame;}
function renderActivity(game){const root=$('game-activity'),activities=state.activities.filter(item=>text(item.game_id)===text(game.id)).sort((a,b)=>new Date(b.started||0)-new Date(a.started||0)),sessions=activities.filter(item=>item.source==='session'),running=activeJob(game.id);const stats=el('div','stats-grid');stats.append(statCard('已保存游玩时长',number(Number(game.play_seconds)/3600),'clock','小时'),statCard('已完成的启动记录',sessions.filter(item=>item.status==='completed').length,'play'),statCard('存档活动线索',activities.filter(item=>item.source==='save').length,'save'),statCard('当前状态',running?'游玩中':'未计时','activity'));root.replaceChildren(stats,el('p','confirm-copy','时长来自工作台的启动与退出记录。存档更新时间仅作为活动线索，不折算成游玩时间。'));if(!activities.length){root.append(emptyState('还没有这部游戏的活动记录','从工作台启动游戏后，本次时长会出现在这里。已有存档线索可通过资源工具中的索引刷新获取。'));return;}const table=el('table','data-table'),head=el('thead'),tr=el('tr');for(const label of ['开始 / 活动时间','结束时间','时长','记录来源','状态'])tr.append(el('th','',label));head.append(tr);table.append(head);const body=el('tbody');for(const item of activities.slice(0,300)){const row=el('tr'),running=item.status==='running';const elapsed=running&&item.started?Math.max(Number(item.seconds)||0,(Date.now()-new Date(item.started).valueOf())/1000):item.seconds;for(const value of [date(item.started,true),item.end?date(item.end,true):'—',item.source==='save'?'—':duration(elapsed),item.source==='save'?'存档活动':'启动计时'])row.append(el('td','',value));const status=el('td');status.append(badge(running?'正在游玩':item.source==='save'?'检测到更新':item.status==='interrupted'?'中断前已确认':'已完成',running?'green':item.status==='interrupted'?'warm':''));row.append(status);body.append(row);}table.append(body);const wrapper=el('div','table-wrap');wrapper.append(table);root.append(wrapper);if(activities.length>300)root.append(el('p','small-text muted','显示最近 300 条活动；完整记录保留在本机游戏库中。'));}
function toolGroup(tool){if(tool.category)return text(tool.category);if(!tool.requires_game)return'library';if(tool.id.startsWith('g00'))return'image';if(/savedata|save/.test(tool.id))return'save';if(/inspect|snapshot|xp3$/.test(tool.id))return'overview';return'script';}
const groupNames={all:'全部资源工具',library:'库维护',overview:'目录与引擎',image:'图像资源',script:'脚本与文本',save:'存档观察'};
function toolCard(tool,game){return purposeToolCard(tool,game)}
function groupedTools(root,tools,game){root.replaceChildren();if(!tools.length){root.append(emptyState('暂无可用工具','当前工作台未提供此分类的资源工具。'));return;}for(const category of ['library','overview','image','script','save']){const group=tools.filter(tool=>toolGroup(tool)===category);if(!group.length)continue;root.append(el('h3','tool-group-title',groupNames[category]));const grid=el('div','tools-grid');for(const tool of group)grid.append(toolCard(tool,game));root.append(grid);}const known=new Set(['library','overview','image','script','save']),other=tools.filter(tool=>!known.has(toolGroup(tool)));if(other.length){const grid=el('div','tools-grid');other.forEach(tool=>grid.append(toolCard(tool,game)));root.append(grid);}}
function renderMaintenance(){
  const gameQuery=$('goal-search').value.trim().toLowerCase(),root=$('maintenance-tools');
  const matches=state.games.filter(g=>!g.deleted&&[titleOf(g),g.title,g.company,...list(g.aliases)].join(' ').toLowerCase().includes(gameQuery));
  matches.sort((a,b)=>new Date(b.latest||0)-new Date(a.latest||0)||titleOf(a).localeCompare(titleOf(b),'zh'));
  if(!matches.some(g=>g.id===toolGameId)){
    const last=readPreference('lastBook','');
    toolGameId=(matches.find(g=>g.id===last)||matches[0])?.id||''
  }
  const game=gameById(toolGameId);
  fillSelect($('global-tool-game'),matches.map(g=>[text(g.id),titleOf(g)]),matches.length?undefined:'没有匹配的作品');
  $('global-tool-game').value=toolGameId;
  const q=$('tool-query').value.trim().toLowerCase();
  const tools=state.tools.filter(tool=>(toolCategory==='all'||toolGroup(tool)===toolCategory)&&[tool.title,tool.description,tool.id,purposeToolKeywords(tool)].join(' ').toLowerCase().includes(q));
  if($('global-goals').dataset.game!==toolGameId){
    $('global-goals').dataset.game=toolGameId;renderGoals($('global-goals'),game)
  }
  groupedTools(root,tools,game);
  renderJobList($('maintenance-jobs'),state.jobs.filter(job=>job.kind!=='launch'),false)
}
function renderGameTools(game){
  const root=$('game-tools');renderGoals(root,game);
  const detail=el('details','advanced-tools'),container=el('div');
  detail.append(el('summary','','高级工具与分析记录'),container);
  groupedTools(container,state.tools.filter(tool=>tool.requires_game),game);
  if(game.analysis_notes)detail.append(el('p','note-content',game.analysis_notes));
  root.append(detail)
}
function inputField(label,name,type='text',value='',required=false){const row=el('label','',label),input=el(type==='textarea'?'textarea':type==='select'?'select':'input');input.name=name;if(input.tagName==='INPUT')input.type=type;input.value=value;input.required=required;if(type==='number')input.step='1';row.append(input);return{row,input};}
function prepareTool(tool,game){return preparePurposeTool(tool,game)}
function jobStatus(job){return{queued:['等待处理','warm'],running:['进行中','green'],completed:['已完成',''],succeeded:['已完成',''],done:['已完成',''],failed:['未完成','error'],error:['失败','error'],interrupted:['上次任务中断','warm']}[job.status]||[text(job.status)||'状态未知','warm'];}
function mergeJob(job){state.jobs=[job,...state.jobs.filter(item=>text(item.id)!==text(job.id))];renderJobs();if(route.view==='game'&&gameById(route.gameId))renderGameHeading(gameById(route.gameId));}
function renderJobList(root,jobs,compact){root.replaceChildren();if(!jobs.length){root.append(emptyState('暂无后台任务','翻译、图片和备份完成后，可以在这里查看结果。'));return;}root.classList.toggle('job-list-panel',!compact);for(const job of jobs.slice(0,compact?25:80)){const row=el('article','job-row'),top=el('div','job-top'),[label,style]=jobStatus(job);top.append(el('strong','',job.title||'后台任务'),badge(label,style));row.append(top,el('p','',job.message||'尚无状态说明'));const meta=el('div','job-meta');meta.append(el('span','',date(job.finished||job.started,true)));if(job.kind==='translation'&&gameById(job.game_id)){meta.append(btn('回到原文',()=>{$('jobs-panel').classList.add('hidden');navigate(gameHref(job.game_id,'reading'))},'button small-button','book'))}if(job.kind==='picture'&&job.status==='completed'){meta.append(btn('查看图片',()=>{const pic=el('div','picture-preview');paintPicture(pic,job);showAction('查看图片',pic,'完成',async()=>{})},'button small-button','image'))}if(job.result?.report){const open=btn('打开报告',event=>mutate('/api/jobs/open',{id:job.id},{control:event.currentTarget}),'button small-button','file');meta.append(open);}row.append(meta);if(['queued','running'].includes(job.status))row.append(el('div','job-running'));root.append(row);}}
function renderJobs(){const running=state.jobs.filter(job=>['queued','running'].includes(job.status));$('job-count').textContent=running.length;$('job-count').classList.toggle('hidden',!running.length);renderJobList($('jobs-list'),state.jobs,true);if(route.view==='maintenance')renderJobList($('maintenance-jobs'),state.jobs.filter(job=>job.kind!=='launch'),false);renderScan();renderReading.jobs?.(state.jobs);renderLive.jobs?.(state.jobs);paintOutcomes();}
async function pollJobs(){
  if(appStopped||jobsBusy||!loaded||document.hidden)return;
  jobsBusy=true;
  try{
    const scan=scanJobId&&scanRenderedJobId!==scanJobId?'&scan='+encodeURIComponent(scanJobId):'';
    const data=await api('/api/jobs?compact=1'+scan);
    if(appStopped)return;
    $('service-state').textContent='本机工作台已连接';$('service-dot').classList.remove('offline');
    const jobs=list(data.jobs),signature=JSON.stringify(jobs);
    if(signature===jobsSignature&&signature===JSON.stringify(state.jobs))return;
    const previous=state.jobs;jobsSignature=signature;state.jobs=jobs;renderJobs();
    const finished=jobs.some(j=>['launch','tool'].includes(j.kind)&&!['queued','running'].includes(j.status)
      &&previous.some(old=>old.id===j.id&&['queued','running'].includes(old.status)));
    if(finished&&route.view!=='settings'&&route.view!=='maintenance'&&route.tab!=='reading'&&route.tab!=='tools'&&!document.querySelector('dialog[open]'))await loadState();
    else if(route.view==='game'&&gameById(route.gameId)&&route.tab!=='reading'){
      renderGameHeading(gameById(route.gameId));
      if(route.tab==='activity')renderActivity(gameById(route.gameId))
    }
  }catch(error){if(!appStopped){$('service-state').textContent='暂时无法连接';$('service-dot').classList.add('offline')}}
  finally{jobsBusy=false}
}
const configFields={game_roots:c=>list(c.game_roots).join('\n'),include_profile_dirs:c=>Boolean(c.include_profile_dirs),auto_match_external_saves:c=>Boolean(c.auto_match_external_saves),leproc_path:c=>c.locale_emulator?.leproc_path,le_config_path:c=>c.locale_emulator?.config_path,profile_name:c=>c.locale_emulator?.profile_name,profile_guid:c=>c.locale_emulator?.profile_guid,le_arguments:c=>list(c.locale_emulator?.arguments).join('\n'),translator_path:c=>c.translator?.path,range_days:c=>c.date_scan?.range_days,scan_top:c=>c.date_scan?.top,samples:c=>c.date_scan?.samples,latest_count:c=>c.rating?.latest_count};
function renderSettings(){fillSelect($('locale-profile'),list(state.locale_profiles).map(profile=>[text(profile.guid),text(profile.name)||text(profile.guid)]),'保留当前配置');if(!settingsDirty&&!settingsPending){for(const[name,getter]of Object.entries(configFields)){const field=$('settings-form').elements.namedItem(name),value=getter(state.config);if(field.type==='checkbox')field.checked=value;else field.value=text(value);}settingsBaseline=settingsValues();$('locale-profile').value=text(state.config.locale_emulator?.profile_guid);}$('settings-dirty').classList.toggle('hidden',!settingsDirty);const records=$('settings-records');records.replaceChildren();if(!state.records.length)records.append(emptyState('尚未接入阅读页','进入一部游戏的阅读记录页，可以关联本机运行的阅读助手。'));for(const record of state.records){const row=el('div','settings-record-row'),copy=el('div');copy.append(el('strong','',record.title),el('small','',gameById(record.game_id)?titleOf(gameById(record.game_id)):'尚未关联到当前游戏库'));row.append(copy);if(gameById(record.game_id))row.append(btn('进入游戏',()=>navigate(gameHref(record.game_id,'records',record.id)),'button small-button','arrow'));records.append(row);}}
function settingsValues(){const values={};for(const name of Object.keys(configFields)){const field=$('settings-form').elements.namedItem(name);values[name]=field.type==='checkbox'?field.checked:field.value;}return values;}
function lines(value){return text(value).split(/\r?\n/).map(line=>line.trim()).filter(Boolean);}
async function saveSettings(event){event.preventDefault();if(settingsPending||!$('settings-form').reportValidity())return;const values=settingsValues(),patch={},maps={leproc_path:['locale_emulator','leproc_path'],le_config_path:['locale_emulator','config_path'],profile_name:['locale_emulator','profile_name'],profile_guid:['locale_emulator','profile_guid'],le_arguments:['locale_emulator','arguments'],translator_path:['translator','path'],range_days:['date_scan','range_days'],scan_top:['date_scan','top'],samples:['date_scan','samples'],latest_count:['rating','latest_count']};for(const[name,value]of Object.entries(values)){if(value===settingsBaseline?.[name])continue;const numeric=['range_days','scan_top','samples','latest_count'].includes(name);if(numeric&&value===''){setError('settings-error','扫描与记录数量不能为空。');return;}const converted=['game_roots','le_arguments'].includes(name)?lines(value):numeric?Number(value):value;if(maps[name]){const[group,key]=maps[name];patch[group]={...(patch[group]||{}),[key]:converted};}else patch[name]=converted;}if(!Object.keys(patch).length){toast('设置没有变化。');return;}settingsPending=true;const control=$('settings-form').querySelector('button[type=submit]');control.disabled=true;setError('settings-error','');try{await api('/api/config',{config:patch});settingsDirty=false;toast('设置已保存。');await loadState();}catch(error){setError('settings-error',error.message);}finally{settingsPending=false;control.disabled=false;if(!settingsDirty)renderSettings();}}
function openRegistration(mode,gameId){registerMode=mode;registerGameId=gameId||null;const root=$('register-fields');root.replaceChildren();$('register-title').textContent=mode==='record'?'接入本机阅读页':'登记游戏';setError('register-error','');if(mode==='record'){root.append(el('p','confirm-copy',`关联到「${titleOf(gameById(gameId))}」。已接入页面会保留自己的历史记录与状态。`));for(const[label,name,type,placeholder]of[['阅读页名称','title','text','例如：历史文本与路线'],['本机页面地址','url','url','http://127.0.0.1:25232/']]){const field=inputField(label,name,type,'',true);field.input.placeholder=placeholder;root.append(field.row);}root.append(el('small','','填写已运行的本机阅读助手地址，即可从这部游戏进入阅读页。'));}else{for(const[label,name,required]of[['游戏名称 · 留空使用文件夹名','title',false],['游戏目录或 EXE 路径','path',true],['启动程序路径 · 可留空','launch_exe',false],['会社','company',false]]){const field=inputField(label,name,'text','',required);field.input.spellcheck=false;root.append(field.row);}root.append(el('small','','可直接粘贴资源管理器复制的带引号路径。目录中只有一个游戏程序时自动选用；登记后可继续编辑。'));}$('register-dialog').showModal();}
async function submitRegistration(event){event.preventDefault();if(registerBusy||!$('register-form').reportValidity())return;const values=Object.fromEntries(new FormData($('register-form')));if(registerMode==='record'){try{values.url=localRecordURL(values.url);}catch(error){setError('register-error',error.message);return;}values.game_id=registerGameId;}registerBusy=true;const control=$('register-form').querySelector('button[type=submit]');control.disabled=true;setError('register-error','');try{const result=await api(registerMode==='record'?'/api/records/register':'/api/games/register',values);$('register-dialog').close();toast(registerMode==='record'?'阅读页已关联到这部游戏。':result.needs_launch?'游戏已登记，请在编辑中选择启动程序。':'游戏已登记。');await loadState();if(registerMode==='game'&&result.id)navigate(gameHref(result.id));}catch(error){setError('register-error',error.message);}finally{registerBusy=false;control.disabled=false;}}
function updateScanSelection(){const selected=scanRows.filter(row=>row.check.checked).length;$('scan-selection').textContent=`已选择 ${selected} 部`;$('scan-import').disabled=scanBusy||!selected;}
function renderScan(){
  if(!scanJobId)return;
  const job=state.jobs.find(item=>item.id===scanJobId);if(!job)return;
  const running=['queued','running'].includes(job.status);
  $('scan-retry').disabled=running||scanStarting||scanBusy;
  if(running){$('scan-status').textContent='正在查找新游戏，可以关闭此窗口并继续使用工作台…';$('scan-import').disabled=true;return;}
  if(job.status!=='completed'){$('scan-status').textContent='扫描未完成';setError('scan-error',job.error||job.message||'请重试扫描。');return;}
  if(scanRenderedJobId===job.id||!job.result)return;
  scanRenderedJobId=job.id;scanRows=[];const result=job.result||{},candidates=list(result.candidates),root=$('scan-results');root.replaceChildren();
  $('scan-status').textContent=`发现 ${candidates.length} 部新游戏 · 已跳过 ${result.stats?.existing_skipped||0} 个已登记目录`;
  $('scan-found').textContent=candidates.length;$('scan-found').classList.toggle('hidden',!candidates.length);
  if(scanNotify&&candidates.length)toast(`发现 ${candidates.length} 部新游戏，点击“查找新游戏”查看。`);scanNotify=false;
  if(!candidates.length)root.append(emptyState('没有发现新游戏','将解压后的游戏放入 Gal 目录，再重新扫描。'));
  for(const candidate of candidates){
    const row=el('div','scan-row'),label=el('label','scan-choice'),check=el('input');check.type='checkbox';check.checked=true;check.setAttribute('aria-label',`加入 ${candidate.title}`);
    const copy=el('span','scan-copy');copy.append(el('strong','',candidate.title),el('small','',candidate.path));label.append(check,copy);
    const launchLabel=el('label','scan-launch','启动程序'),select=el('select');select.setAttribute('aria-label',`${candidate.title} 的启动程序`);
    const empty=el('option','','稍后设置启动程序');empty.value='';select.append(empty);
    for(const path of list(candidate.exe_paths)){const option=el('option','',path.startsWith(candidate.path+'/')?path.slice(candidate.path.length+1):path);option.value=path;select.append(option);}
    select.value=candidate.launch_exe||'';launchLabel.append(select);row.append(label,launchLabel);root.append(row);scanRows.push({candidate,check,select});check.addEventListener('change',updateScanSelection);
  }
  const warnings=list(result.warnings);if(warnings.length){const details=el('details','scan-warnings');details.append(el('summary','',`${warnings.length} 个位置未能完整扫描`));for(const warning of warnings)details.append(el('p','',warning));root.append(details);}
  updateScanSelection();
}
async function openScan(force=false,silent=false){
  if(scanBusy)return;if(!silent&&!$('scan-dialog').open)$('scan-dialog').showModal();if(scanStarting)return;
  if(!force&&scanJobId&&state.jobs.some(job=>job.id===scanJobId)){renderScan();return;}
  const running=state.jobs.find(job=>job.kind==='discovery'&&['queued','running'].includes(job.status));
  scanJobId=null;scanRenderedJobId=null;scanRows=[];scanNotify=silent;$('scan-found').classList.add('hidden');$('scan-results').replaceChildren();setError('scan-error','');$('scan-status').textContent='正在准备扫描…';$('scan-selection').textContent='';$('scan-import').disabled=true;
  if(running){scanJobId=running.id;renderScan();return;}
  scanStarting=true;$('scan-retry').disabled=true;
  try{const result=await api('/api/games/scan',{});scanJobId=result.job.id;mergeJob(result.job);}catch(error){$('scan-status').textContent='扫描未能开始';setError('scan-error',error.message);}finally{scanStarting=false;const job=state.jobs.find(item=>item.id===scanJobId);$('scan-retry').disabled=Boolean(job&&['queued','running'].includes(job.status));}
}
async function importScanned(){
  if(scanBusy)return;const games=scanRows.filter(row=>row.check.checked).map(row=>({path:row.candidate.path,launch_exe:row.select.value}));if(!games.length)return;
  scanBusy=true;$('scan-import').disabled=true;$('scan-retry').disabled=true;for(const row of scanRows){row.check.disabled=true;row.select.disabled=true;}setError('scan-error','');
  try{const result=await api('/api/games/import',{scan_id:scanJobId,games});$('scan-dialog').close();scanJobId=null;scanRenderedJobId=null;scanRows=[];$('scan-found').classList.add('hidden');toast(`已加入 ${list(result.added).length} 部游戏${list(result.skipped).length?'，已登记的目录自动跳过':''}。`);await loadState();if(result.added?.length===1)navigate(gameHref(result.added[0]));else{clearFilters();navigate('#library');}}catch(error){setError('scan-error',error.message);}finally{scanBusy=false;$('scan-retry').disabled=false;for(const row of scanRows){row.check.disabled=false;row.select.disabled=false;}updateScanSelection();}
}
for(const node of document.querySelectorAll('[data-icon]'))node.replaceChildren(icon(node.dataset.icon));
$('prepare-eject').addEventListener('click',prepareEject);
$('complete-vn').addEventListener('click',()=>vnShelf.complete());
$('refresh-state').addEventListener('click',()=>{fileLists.clear();loadState()});$('add-game').addEventListener('click',()=>openRegistration('game'));
$('scan-games').addEventListener('click',()=>openScan());$('scan-retry').addEventListener('click',()=>openScan(true));$('scan-import').addEventListener('click',importScanned);$('scan-dialog').addEventListener('cancel',event=>{if(scanBusy)event.preventDefault();});
$('toggle-filters').addEventListener('click',()=>{const open=$('library-filters').classList.contains('hidden');$('library-filters').classList.toggle('hidden',!open);$('toggle-filters').setAttribute('aria-expanded',open);});
$('game-search').addEventListener('input',()=>{clearTimeout(searchTimer);searchTimer=setTimeout(()=>{gamePage=0;renderLibrary();},140);});
for(const id of ['filter-company','filter-engine','filter-status','filter-score','filter-vn','filter-edition','filter-time','filter-date-from','filter-date-to','filter-hidden','game-sort'])$(id).addEventListener('change',()=>{gamePage=0;renderLibrary();});
$('clear-filters').addEventListener('click',clearFilters);for(const mode of ['cards','list'])$('layout-'+mode).addEventListener('click',()=>{layout=mode;savePreference('layout',mode);renderLibrary();});
$('games-prev').addEventListener('click',()=>{gamePage--;renderLibrary();$('game-grid').scrollIntoView({block:'start'});});$('games-next').addEventListener('click',()=>{gamePage++;renderLibrary();$('game-grid').scrollIntoView({block:'start'});});
$('game-switch').addEventListener('change',event=>navigate(gameHref(event.target.value,route.tab)));$('record-switch').addEventListener('change',event=>navigate(gameHref(route.gameId,'records',event.target.value)));$('close-record-view').addEventListener('click',()=>navigate(gameHref(route.gameId,'records')));
$('retry-record').addEventListener('click',()=>{const record=state.records.find(item=>text(item.id)===route.recordId);if(record)activateRecord(record,true);});$('reload-record').addEventListener('click',()=>{const entry=frames.get(route.recordId);if(!entry)return;const body=el('p','confirm-copy','重新载入原阅读页可能会丢失页面内尚未保存的输入。只是切换游戏不需要重新载入。');showAction('重新载入阅读页',body,'重新载入',async()=>{entry.loaded=false;entry.frame.src=entry.url;renderRecordStatus(entry);});});
$('jobs-toggle').addEventListener('click',()=>{$('jobs-panel').classList.toggle('hidden');void pollJobs()});$('close-jobs').addEventListener('click',()=>$('jobs-panel').classList.add('hidden'));
$('display-name-reset').addEventListener('click',()=>{const input=$('editor-form').elements.namedItem('display_name');input.value='';editorDirty=JSON.stringify(editorValues())!==JSON.stringify(editorBaseline);input.focus();});
$('editor-form').addEventListener('input',()=>{editorDirty=JSON.stringify(editorValues())!==JSON.stringify(editorBaseline);});$('editor-form').addEventListener('submit',saveEditor);$('editor-dialog').addEventListener('cancel',event=>{event.preventDefault();closeDialog('editor-dialog');});
for(const control of document.querySelectorAll('[data-close]'))control.addEventListener('click',()=>closeDialog(control.dataset.close));
$('action-dialog').addEventListener('close',()=>{if(!$('action-dialog').open){$('action-body').replaceChildren();actionHandler=null}});
$('action-confirm').addEventListener('click',async()=>{if(actionBusy||!actionHandler)return;actionBusy=true;for(const id of ['action-confirm','action-cancel','action-close'])$(id).disabled=true;setError('action-error','');try{await actionHandler();$('action-dialog').close();}catch(error){setError('action-error',error.message);}finally{actionBusy=false;for(const id of ['action-confirm','action-cancel','action-close'])$(id).disabled=false;}});
for(const id of ['action-cancel','action-close'])$(id).addEventListener('click',()=>{if(!actionBusy)$('action-dialog').close();});$('action-dialog').addEventListener('cancel',event=>{if(actionBusy)event.preventDefault();});
$('register-form').addEventListener('submit',submitRegistration);$('register-dialog').addEventListener('cancel',event=>{if(registerBusy)event.preventDefault();});
$('locale-profile').addEventListener('change',event=>{const profile=list(state.locale_profiles).find(item=>text(item.guid)===event.target.value);if(!profile)return;const form=$('settings-form');form.elements.namedItem('profile_name').value=text(profile.name);form.elements.namedItem('profile_guid').value=text(profile.guid);settingsDirty=JSON.stringify(settingsValues())!==JSON.stringify(settingsBaseline);$('settings-dirty').classList.toggle('hidden',!settingsDirty);});
$('settings-form').addEventListener('input',()=>{settingsDirty=JSON.stringify(settingsValues())!==JSON.stringify(settingsBaseline);$('settings-dirty').classList.toggle('hidden',!settingsDirty);});$('settings-form').addEventListener('submit',saveSettings);
$('global-tool-game').addEventListener('change',event=>{toolGameId=event.target.value;renderMaintenance();});$('global-tool-category').addEventListener('change',event=>{toolCategory=event.target.value;renderMaintenance();});
window.addEventListener('hashchange',()=>{renderView();window.scrollTo({top:0,behavior:'instant'});});window.addEventListener('beforeunload',event=>{if(editorDirty||settingsDirty){event.preventDefault();event.returnValue='';}});
document.addEventListener('keydown',event=>{if((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==='k'&&!document.querySelector('dialog[open]')){event.preventDefault();navigate('#library');$('game-search').focus();}});
document.addEventListener('visibilitychange',()=>{if(!document.hidden){pollJobs();}});
$('bind-library').addEventListener('submit',async event=>{
  event.preventDefault();
  const submit=$('bind-submit');
  if(submit.disabled)return;
  submit.disabled=true;
  setError('bind-error','');
  try{
    const root=$('bind-root').value.trim().replace(/^"(.+)"$/,'$1');
    await api('/api/library/bind',{root,confirmed:true});
    if(await loadState())await openScan();
  }catch(error){setError('bind-error',error.message)}
  finally{submit.disabled=false}
});
setupActions();loadState();
jobsPollTimer=setInterval(()=>{if(!appStopped&&state.jobs.some(j=>['queued','running'].includes(j.status)))void pollJobs()},1800);
statePollTimer=setInterval(()=>{if(!appStopped&&!document.hidden)pollJobs()},15000);
