'use strict';
// Everyday entry points. Details about engines and paths stay under Advanced.
function routeCaption(value){
  return String(value||'共通篇').replace(/^(游玩 \d{4}-\d\d-\d\d \d\d:\d\d) · [0-9a-f]{10}$/, '$1');
}
function readingPlace(game){
  if(!game||game.deleted)return null;
  try{const p=JSON.parse(readPreference('reader.'+game.id,'{}'));return p?.sid?p:null}
  catch{return null}
}
function updateContinue(){
  const last=gameById(readPreference('lastBook','')),p=readingPlace(last);
  const resume=$('resume-reading');
  resume.classList.toggle('hidden',!p);
  if(p){resume.href=gameHref(last.id,'reading');$('resume-title').textContent=titleOf(last)}
  const root=$('home-continue');
  root.replaceChildren();
  const recent=state.games.filter(g=>!g.deleted&&!g.edition?.folded&&g.latest&&g.launch_available)
    .sort((a,b)=>new Date(b.latest)-new Date(a.latest))[0];
  const tile=(title,game,hint,action,name)=>{
    const tile=btn('',action,'continue-tile',name);
    const body=el('span');
    body.append(el('small','',title),el('strong','',titleOf(game)),el('span','',hint));
    tile.replaceChildren(vnShelf.cover(game)||icon(name),body,icon('arrow'));root.append(tile)
  };
  if(p)tile('接着读',last,routeCaption(p.branch)+' · 第 '+(Number(p.pos)+1)+' 句',()=>navigate(gameHref(last.id,'reading')),'book');
  if(recent)tile(activeJob(recent.id)?'游玩中':'继续玩',recent,'上次活动 · '+date(recent.latest),
    ()=>activeJob(recent.id)?navigate(gameHref(recent.id,'activity')):confirmLaunch(recent),'play');
  root.classList.toggle('hidden',!root.childElementCount);
}
function renderShelf(){
  const root=$('book-list'),q=$('book-search').value.trim().toLowerCase();
  const saved=readPreference('lastBook','');
  const games=state.games.filter(g=>!g.deleted&&(q||!g.edition?.folded)&&[titleOf(g),g.title,g.company,g.path,...list(g.aliases)].join(' ').toLowerCase().includes(q));
  const places=new Map(games.map(game=>[game.id,readingPlace(game)]));
  games.sort((a,b)=>Number(b.id===saved)-Number(a.id===saved)||Number(!!places.get(b.id))-Number(!!places.get(a.id))||
    new Date(b.latest||0)-new Date(a.latest||0)||titleOf(a).localeCompare(titleOf(b),'zh'));
  root.replaceChildren();
  if(!games.length)root.append(el('p','muted','找不到匹配的作品。可以换个名字试试，或先去游戏库登记。'));
  let index=0;
  function more(){
    const page=games.slice(index,index+24);index+=page.length;
    for(const game of page){
      const p=places.get(game.id);
      const link=el('a','shelf-entry');link.href=gameHref(game.id,'reading');
      const desc=el('div');
      desc.append(el('strong','',titleOf(game)),el('small','',p?routeCaption(p.branch)+' · 第 '+(Number(p.pos)+1)+' 句':game.company||''));
      link.append(icon('book'),desc,el('span','',p?'接着读':'开始阅读'),icon('arrow'));
      root.append(link)
    }
    if(index<games.length)root.append(btn('更多作品',e=>{e.currentTarget.remove();more()},'button shelf-more'));
  }
  more()
}

// Each description states the actual output and, where relevant, its scope.
// Keep IDs authoritative: a hint never invokes an engine or reads a resource.
const purposeGuides={
  index_refresh:['最近玩了什么','更新存档时间索引，回到游戏库查看近期活动。','会检查已配置的目录，修改时间只是线索。','刷新记录'],
  index_rebuild:['搬库后重建记录','重新建立存档活动索引，保留评分、游戏资料和读本。','遍历配置范围，可能较慢。日常更新请用刷新记录。','确认重建'],
  inventory:['盘点游戏目录','列出程序、压缩包和说明文件，生成库存报告。','建议先指定一个顶层目录，深度 1–12。全库盘点可能耗时较长。','生成盘点报告'],
  analysis_snapshot:['这部游戏里有什么','生成资源清单，列出程序、脚本与封包的相对路径和大小。','只查文件名与属性，结果可能只覆盖部分目录。','生成清单'],
  g00_inspect:['整理图片目录','生成 G00 图片清单和 CSV，便于按文件名查找。','列出名称和大小，不转图。只想看一张可用「看图片」。','导出清单'],
  g00_decode:['把图片另存为 PNG','选一张 G00 或一个目录，输出 PNG。已有成果会跳过。','目录会批量转换，可按前缀筛选。分帧占用更多空间，未支持的格式会跳过或报错。','转换图片'],
  kirikiri_inspect:['找脚本和存档线索','列出 XP3、KS、TJS、KSD、TSD 的文件名和大小。','只读名称与属性，封包内部的文件不会列出。','生成清单'],
};
const purposeSensitive=new Set(['g00_view','crass_extract','siglus_inspect','siglus_export','kinetic_inspect','kinetic_extract']);
const purposeReadables=new Set(['kirikiri_parse','kinetic_extract','siglus_export']);
const purposeArchives=['.xp3','.pak','.arc','.dat','.pac','.pck','.int','.npa','.ypf','.ar1','.bin','.cpz','.pfs'];
function purposeGuide(tool){
  return purposeGuides[tool.id]||[tool.title,tool.description,'完成后请在任务记录查看结果。','确认处理']
}
function purposeToolKeywords(tool){return purposeGuide(tool).join(' ')}
function purposeToolCard(tool,game){
  const [name,out,limit]=purposeGuide(tool),card=el('article','purpose-card'),heading=el('div','purpose-head');
  const risky=purposeSensitive.has(tool.id),needsSource=list(tool.fields).some(f=>f.name==='source');
  heading.append(el('small','',tool.title));
  if(risky)heading.append(badge('需核实来源','warm'));
  const control=btn(needsSource?'选择文件':'查看并确认',()=>preparePurposeTool(tool,tool.requires_game?game:null),'button small-button','arrow');
  control.disabled=!!tool.requires_game&&(!game||game.deleted||game.available===false);
  if(control.disabled)control.textContent=game?'游戏目录不可用':'请先选择作品';
  card.append(heading,el('h3','',name),el('p','',out),el('small','',limit),control);
  return card
}
function purposeFiles(game,refresh=false){
  const key=text(game.id);
  if(refresh)fileLists.delete(key);
  if(!fileLists.has(key)){
    const promise=api('/api/games/files?id='+encodeURIComponent(key));
    fileLists.set(key,promise);
    promise.catch(()=>{if(fileLists.get(key)===promise)fileLists.delete(key)})
  }
  return fileLists.get(key)
}
function purposeMatches(files,id,game){
  const norm=value=>text(value).replaceAll('\\','/').replace(/^\.\//,'').toLowerCase();
  return files.filter(f=>{
    const ext=norm(f.ext||text(f.path).match(/\.[^./\\]+$/)?.[0]);
    if(id.startsWith('g00'))return ext==='.g00';
    if(id.startsWith('kirikiri'))return ext==='.xp3';
    if(id==='kinetic_extract'){
      const rel=norm(f.path),folder=norm(game.folder||game.path).replace(/\/$/,'');
      return ext==='.exe'&&[game.launch_path,game.launch_exe].some(p=>p&&[rel,folder+'/'+rel].includes(norm(p)))
    }
    return id==='crass_extract'&&purposeArchives.includes(ext)
  })
}
function purposeFileLabel(file){
  if(file.dir)return '整个目录 · '+(file.path==='.'?'游戏根目录':file.path);
  if(!Number.isFinite(file.size))return file.path;
  const size=file.size>=1048576?(file.size/1048576).toFixed(1)+' MB':Math.max(1,Math.round(file.size/1024))+' KB';
  return file.path+' · '+size
}
function purposePicker(files,label,onChange){
  const root=el('div','purpose-picker'),pick=el('select'),search=el('input');
  pick.setAttribute('aria-label',label);
  search.type='search';search.placeholder='按文件名筛选';search.setAttribute('aria-label',search.placeholder);
  const draw=()=>{
    const q=search.value.trim().toLowerCase(),options=files.filter(f=>f.path.toLowerCase().includes(q));
    fillSelect(pick,options.map(f=>[f.path,purposeFileLabel(f)]),options.length?label+' · '+options.length+' 项':'没有匹配项');
    if(pick.value&&!options.some(f=>f.path===pick.value))pick.value='';
    onChange(pick.value)
  };
  if(files.length>7)root.append(search);
  root.append(pick);search.oninput=draw;pick.onchange=()=>onChange(pick.value);draw();
  return {root,pick}
}
function purposeSource(game,tool,prefill){
  const name=tool.id,group=el('div','purpose-source'),info=el('small','', '正在读取这部作品的文件名…');
  const input=el('input');input.type='text';input.name='source';input.required=true;input.autocomplete='off';
  const directory=name==='g00_decode';
  const label=directory?'文件或目录的相对路径':'文件的相对路径';
  input.setAttribute('aria-label',label);input.placeholder=label;
  const manual=el('details','purpose-manual'),picker=el('div');
  manual.append(el('summary','','没有列出？填写'+label),input);
  group.append(picker,info,manual);
  if(prefill){
    input.value=prefill;
    picker.append(el('p','path-box',prefill));
    info.textContent='已选资源';manual.remove();
    return {group,value:()=>prefill}
  }
  let selection='';
  purposeFiles(game).then(data=>{
    const files=purposeMatches(list(data.files),name,game);
    if(!files.length){
      info.textContent=(data.truncated?'清单不完整。':'')+(name==='kinetic_extract'?'没有匹配登记启动路径的程序。只可指定已核实的游戏主程序。':'未列出合适的资源。');
      manual.open=true;return
    }
    if(directory){
      const dirs=new Set(files.map(f=>f.path.includes('/')?f.path.slice(0,f.path.lastIndexOf('/')):'.'));
      files.unshift(...Array.from(dirs,path=>({path,dir:true})))
    }
    const result=purposePicker(files,directory?'选择图片或目录':'选择文件',value=>{selection=value});
    picker.append(result.root);
    info.textContent=(data.truncated?'仅列出部分结果。':'')+(name==='kinetic_extract'?'仅列登记的启动程序，请确认它确实是游戏本体。':'只列文件名和大小，确认后才读取。');
    result.pick.addEventListener('change',()=>{manual.open=false})
  }).catch(()=>{info.textContent='未能取得清单，请确认游戏目录和硬盘连接。';manual.open=true});
  return {group,value:()=>manual.open?input.value.trim():selection}
}
function preparePurposeTool(tool,game,prefill=''){
  if(tool.requires_game&&(!game||game.deleted||game.available===false)){toast('请先选择目录可用的作品。',true);return}
  const [name,out,limit,run]=purposeGuide(tool),body=el('div','form-fields purpose-confirm');
  body.append(el('small','',tool.title+(game?' · '+titleOf(game):' · 游戏库')),el('p','confirm-copy',out),el('p','muted',limit));
  if(purposeSensitive.has(tool.id))body.append(el('p','launch-note','这项操作会检查程序或调用外部工具。请核实来源，Windows 可能检测或隔离文件。'));
  if(game&&purposeSensitive.has(tool.id))body.append(el('p','path-box',game.folder||game.path));
  const inputs=[];
  let source,whole;
  for(const field of list(tool.fields)){
    if(field.name==='source'){
      source=purposeSource(game,tool,prefill);body.append(source.group);continue
    }
    if(field.name==='prefix'&&prefill)continue;
    const {row,input}=inputField(field.name==='bucket'?'选择或填写顶层目录':field.label||field.name,field.name,field.type||'text',field.default??'',!!field.required);
    if(field.name==='depth'){input.min='1';input.max='12'}
    if(field.type==='checkbox'){input.checked=field.default===true;row.classList.add('check-field')}
    inputs.push({field,input});body.append(row)
  }
  if(tool.id==='inventory'){
    const folders=new Set(state.games.map(g=>text(g.path).split(/[\\/]/)[0]).filter(x=>x&&!x.includes(':')&&x!=='.'&&x!=='..'));
    const opts=el('datalist');opts.id='purpose-buckets';
    for(const folder of folders){const opt=el('option');opt.value=folder;opts.append(opt)}
    const bucket=inputs.find(p=>p.field.name==='bucket').input;
    bucket.setAttribute('list',opts.id);bucket.placeholder='例如 Key';
    const confirm=el('label','check-field');whole=el('input');whole.type='checkbox';
    confirm.append(whole,el('span','','盘点整个游戏库'));
    whole.onchange=()=>{bucket.disabled=whole.checked};
    body.append(opts,confirm)
  }
  showAction(name,body,run,async()=>{
    const payload={action:tool.id};
    if(tool.requires_game)payload.game_id=game.id;
    if(source){payload.source=source.value();if(!payload.source)throw Error('请先选择要处理的资源。')}
    for(const {field,input} of inputs){
      if(field.name==='bucket'){
        if(!whole.checked&&!input.value.trim())throw Error('请选择顶层目录，或明确勾选盘点整个游戏库。');
        if(!whole.checked)payload.bucket=input.value.trim();
        continue
      }
      if(!input.reportValidity())throw Error('请检查“'+field.label+'”。');
      if(field.type==='checkbox')payload[field.name]=input.checked;
      else if(input.value!==''||field.required)payload[field.name]=field.type==='number'?Number(input.value):input.value
    }
    const {job}=await api('/api/tasks',payload);
    if(job)mergeJob(job);
    if(!game)$('jobs-panel').classList.remove('hidden');
    toast('已交给后台处理，可继续阅读。')
  })
}
function purposeButton(id,game,label,source='',primary=false){
  const tool=state.tools.find(t=>t.id===id);
  if(!tool)return document.createDocumentFragment();
  const b=btn(label,()=>preparePurposeTool(tool,game,source),'button'+(primary?' primary':''));
  if(game.available===false||game.deleted){b.disabled=true;b.title='请先连接游戏所在磁盘。'}
  return b
}
function purposeRow(root,title,hint,...controls){
  const row=el('div','purpose-row'),copy=el('div'),actions=el('div','purpose-actions');
  copy.append(el('strong','',title),el('p','',hint));actions.append(...controls);
  row.append(copy,actions);root.append(row);
  return row
}
function purposeResults(root,game){
  const job=state.jobs.find(j=>j.kind==='tool'&&text(j.game_id)===text(game.id));
  if(!job){root.replaceChildren();delete root.dataset.stamp;return}
  const key=[job.id,job.status,job.result?.report].join('|');
  if(root.dataset.stamp===key)return;
  root.dataset.stamp=key;root.replaceChildren();
  const tool=state.tools.find(t=>t.title===job.title),done=job.status==='completed',buttons=[];
  let hint=['queued','running'].includes(job.status)?'正在后台处理，可以继续阅读。':job.message||'请检查任务记录。';
  if(job.result?.report&&!['queued','running'].includes(job.status))buttons.push(btn('打开报告',e=>mutate('/api/jobs/open',{id:job.id},{control:e.currentTarget}),'button small-button'));
  if(done){
    hint='请在报告里核对结果和输出位置。';
    if(purposeReadables.has(tool?.id)){
      hint='如果生成了文本表，在精读中选择来源并核对路线、场景。';
      buttons.push(btn('去精读',()=>navigate(gameHref(game.id,'reading')),'button small-button soft'))
    }
    if(['kirikiri_parse','kirikiri_extract'].includes(tool?.id)){
      hint+=' 在路线图里选择一份已展开的 .ks 明文，可查看选项影响。';
      buttons.push(btn('看路线图',()=>navigate(gameHref(game.id,'routes')),'button small-button soft'))
    }
  }
  purposeRow(root,(done?'已完成 · ':job.status==='failed'?'未完成 · ':'')+job.title,hint,...buttons)
}
function purposeAnalysis(parent,game,data){
  if(!data)return;
  const report=el('div','purpose-analysis'),details=el('details');
  const engines=list(data.engines),scripts=list(data.scripts);
  const lead=engines.find(e=>e.name===data.identified)||engines[0];
  const name=data.identified||(!engines.length?'引擎待核对':'线索 · '+lead.name);
  report.append(el('strong','',name),el('p','',lead?.advice||'可从随玩阅读记录屏幕上的原文。'));
  details.append(el('summary','','核对文件线索和可用操作'),el('p','',data.note));
  if(data.registered&&data.registered!==data.identified)details.append(el('p','','原登记 · '+data.registered));
  for(const e of engines){
    details.append(el('p','',(e.confidence==='high'?'特征匹配':'待核实')+' · '+e.name+'　'+list(e.evidence).join('、')));
    if(e!==lead)details.append(el('p','',e.advice))
  }
  for(const f of list(data.formats)){
    const line=el('div','purpose-type');
    line.append(el('span','',f.ext+'　'+f.label),el('span','',f.count+' 个 · '+f.mode));
    details.append(line)
  }
  report.append(details);parent.append(report);
  if(!scripts.length)return;
  const area=el('div','purpose-format'),actions=el('div','purpose-actions'),content=el('div','purpose-excerpt');
  area.append(el('strong','','从明文读一段 · '+scripts.length+' 个候选'),
    el('p','','只在预览时读取所选文件，限 2 MiB。按文件顺序显示，可能含未玩路线。每次至多 8 句，不调用模型。'));
  let revision=0,trail=[];
  const {root:picker}=purposePicker(scripts,'选一份明文',source=>{
    revision++;trail=[];actions.replaceChildren();content.replaceChildren();
    if(!source)return;
    const kind=scripts.find(s=>s.path===source)?.format;
    actions.append(btn('预览开头',()=>preview(source,0,[]),'button small-button primary'),el('small','muted',kind))
  });
  area.append(picker,actions,content);parent.append(area);
  async function preview(source,offset,history){
    const current=++revision,common={game_id:game.id,source,offset,limit:8};
    content.replaceChildren(el('p','','正在核对所选明文…'));
    try{
      const page=await api('/api/assist',{...common,goal:'script_preview'});
      if(current!==revision||!content.isConnected)return;
      trail=history;
      const first=page.rows[0],nav=el('div','purpose-actions'),lines=el('ol');
      for(const r of page.rows)lines.append(el('li','',(r.speaker?'【'+r.speaker+'】':'')+r.text));
      lines.lang='ja';
      if(trail.length)nav.append(btn('上一段',()=>preview(source,trail.at(-1),trail.slice(0,-1)),'button small-button'));
      if(page.next!=null)nav.append(btn('看下一段',()=>preview(source,page.next,[...trail,offset]),'button small-button'));
      const more=el('details'),fields=el('div','purpose-fields'),err=el('p','form-error');
      more.append(el('summary','','把这段收入精读'));
      const route=inputField('路线名','route','text',String(first.route||''),true);
      route.input.readOnly=!!first.route;route.input.placeholder='请按实际分支填写';
      const heading=(first.scene||source.split('/').at(-1)).slice(0,115)+' · '+(offset+1);
      const title=inputField('场景名','title','text',heading,true);
      const start=inputField('从第几句','start','number','1'),end=inputField('到第几句','end','number',page.rows.length);
      for(const f of [start,end]){f.input.min=1;f.input.max=page.rows.length}
      fields.append(route.row,title.row,start.row,end.row);
      const commit=btn('确认收录',async()=>{
        if(!route.input.value.trim()||!title.input.value.trim()){err.textContent='请填写本段所属路线和场景。';return}
        commit.disabled=true;
        try{
          const loc=await api('/api/assist',{...common,goal:'script_import',stamp:page.stamp,fork:0,
            route:route.input.value.trim(),title:title.input.value.trim(),start:+start.input.value,end:+end.input.value});
          if(current!==revision||!more.isConnected){toast('已收录至精读');return}
          more.replaceChildren(el('summary','',loc.reused?'此段已在精读中':'已收录至精读'),btn('去读这一段',()=>{
            renderReading.jump(game,loc);
            const saved=readingPlace(game);
            if(saved?.branch!==loc.route||saved?.sid!==loc.scene||saved?.pos!==loc.pos){
              toast('无法保存位置，请在精读里选择刚收录的场景。',true);return
            }
            navigate(gameHref(game.id,'reading'))
          },'button primary'))
        }catch(e){err.textContent=e.message;commit.disabled=false}
      },'button primary');
      more.append(el('p','','按上方序号收录连续原文。新路线不继承共通篇，请分开保存不同分支。'),fields,err,commit);
      content.replaceChildren(el('p','',first.locator),lines,nav,more)
    }catch(e){if(current===revision)content.replaceChildren(el('p','form-error',e.message))}
  }
}
function renderGoals(root,game){
  root.replaceChildren();
  if(!game){root.append(el('p','goal-empty','选好作品后，可以读台词、找存档、看攻略或浏览图片。'));return}
  const grid=el('div','goals'),page=el('div','purpose-page'),outcome=el('div','purpose-outcome');
  outcome.dataset.game=game.id;outcome.setAttribute('aria-live','polite');
  const online=!game.deleted&&game.available!==false;
  const engine=text(game.engine),kag=/kirikiri|吉里吉里|kag|krkr/i.test(engine),siglus=/siglus/i.test(engine),key=/kinetic|reallive/i.test(engine);
  const jump=(tab,label,primary=false)=>btn(label,()=>navigate(gameHref(game.id,tab)),'button'+(primary?' primary':''));
  const editGuide=()=>{openEditor(game);$('editor-form').elements.namedItem('guide_note')?.focus()};
  let current='text',catalog=null,issue='',serial=0;
  const tabs=[
    ['text','读台词','book','边玩边读 · 整理原文'],
    ['image','看图片','image','预览单张 · 另存 PNG'],
    ['save','找存档','save','打开目录 · 核对位置'],
    ['route','攻略与路线','link','看分支 · 选项影响']
  ];
  grid.setAttribute('role','group');grid.setAttribute('aria-label','要找的内容');
  for(const [id,title,symbol,sub] of tabs){
    const b=btn('',()=>{current=id;draw(id==='image'&&!catalog&&online)},'goal-button');
    b.dataset.purpose=id;b.replaceChildren(icon(symbol),el('strong','',title),el('small','',sub));grid.append(b)
  }
  function listing(target,auto=false){
    if(!online){target.append(el('p','muted','游戏目录暂不可用。连接硬盘后刷新，已有的读本仍可查看。'));return}
    const section=el('div','purpose-list'),actions=el('div','purpose-actions');
    const load=btn(catalog?'重新列出':'查找可用文件',()=>fetchNames(true),'button small-button',catalog?'refresh':'search');
    const desc=el('span','',issue||(catalog?(catalog.truncated?'清单不完整 · ':'')+'已列出 '+catalog.files.length+' 个文件，仅核对名称和大小。':'仅列本作的文件名和大小，不打开程序或封包。'));
    const refreshToken=serial;
    async function fetchNames(refresh){
      load.disabled=true;desc.textContent='正在读取文件名…';
      try{
        const value=await purposeFiles(game,refresh);
        catalog={files:list(value.files),truncated:value.truncated,analysis:value.analysis};issue=''
      }catch(e){issue=e.message||'未能列出文件，请检查磁盘连接。';catalog=null}
      if(refreshToken===serial)draw()
    }
    actions.append(load);
    if(catalog)actions.append(purposeButton('analysis_snapshot',game,'另存清单'));
    section.append(desc,actions);target.append(section);
    if(auto)fetchNames(false)
  }
  function textPage(auto=false){
    purposeRow(page,'想接着读哪一段？','随玩阅读保留已读对白。精读可导入原文，再按句看词注和译文。',jump('live','随玩阅读',true),jump('reading','去精读'));
    const title='从游戏文件中找原文';
    const help=el('div','purpose-find');
    help.append(el('h3','',catalog?'从游戏文件中找原文':title));
    page.append(help);listing(help,auto);
    if(!catalog)return;
    const files=catalog.files,xp3=purposeMatches(files,'kirikiri_parse',game);
    purposeAnalysis(help,game,catalog.analysis);
    const has=ext=>files.some(f=>f.ext===ext);
    if(xp3.length)purposeRow(help,'找到 XP3 封包','可先用随玩阅读。分析选项需另备可读取的 .ks 明文。',jump('live','随玩阅读'));
    if(has('.ks'))purposeRow(help,'发现独立的 .ks 脚本','选择一份明文导入精读，或到路线图查看选项影响。',jump('reading','导入原文'),jump('routes','看路线图'));
    if(!help.querySelector('.purpose-format,.purpose-row,.purpose-analysis'))help.append(el('p','purpose-note',catalog.truncated?'这批文件里没有合适的文本候选。可先用随玩阅读。':'没有找到可直接推荐的资源。可用随玩阅读，或在精读中选择已有文本。'))
  }
  function images(auto){
    const help=el('div','purpose-find');help.append(el('h3','','预览 G00 原图'));page.append(help);
    listing(help,auto);
    if(!catalog)return;
    const files=purposeMatches(catalog.files,'g00_view',game);
    if(!files.length){help.append(el('p','purpose-note','本次清单未列出独立的 G00 图片。封包内的图片不会自动展开。'));return}
    const preview=el('div','picture-preview'),line=el('div','purpose-actions');
    const {root:picker,pick}=purposePicker(files,'请选择一张 G00',value=>{
      preview.replaceChildren();delete preview.dataset.job;line.replaceChildren();
      if(!value)return;
      const show=btn('查看这张',async()=>{
        show.disabled=true;
        try{
          const {job}=await api('/api/assist',{game_id:game.id,goal:'picture',source:value});
          if(show.isConnected)preview.dataset.job=job.id;
          mergeJob(job)
        }catch(e){if(show.isConnected)preview.replaceChildren(el('p','form-error',e.message))}
        finally{show.disabled=false}
      },'button primary');
      line.append(show,purposeButton('g00_decode',game,'另存 PNG 或分帧',value))
    });
    help.append(el('p','muted',files.length+' 张可选。内置预览仅转换选中图片的首个有效帧，保留原图。单张上限 32 MiB。'),picker,line,preview);
    pick.selectedIndex=1;pick.onchange();
    purposeRow(help,'整理多张图片','导出文件清单，或选目录并按文件名前缀续转。',purposeButton('g00_inspect',game,'图片清单'),purposeButton('g00_decode',game,'按目录转换'))
  }
  function saves(){
    const locations=list(game.save_locations);
    purposeRow(page,'存档位置',locations.length?'打开前请核对候选目录。':'还没有登记位置，可在作品信息中添加。',btn(locations.length?'编辑位置':'补充位置',()=>openEditor(game),'button'));
    locations.forEach((loc,i)=>{
      const p=game.save_paths?.[i]||loc.path||loc;
      const row=el('div','location-row');
      row.append(el('span','',loc.confirmed?'已确认':'待确认'),el('span','',p),
        btn('打开文件夹',e=>openGameLocation(game,'save',e.currentTarget,i),'button small-button'));
      page.append(row)
    });
  }
  function paths(){
    purposeRow(page,'选项会影响哪条线？','到路线图中选择一份 .ks 明文，查看选项与分支。分析可能涉及后续剧情。',jump('routes','看路线图',true));
    purposeRow(page,'已登记的攻略',game.guide_note?'按登记的信息打开攻略。':'可以把常用攻略记在这部作品下。',game.guide_note?btn('打开攻略',e=>openGameLocation(game,'guide',e.currentTarget),'button'):btn('添加攻略',editGuide,'button'))
  }
  function draw(auto=false){
    serial++;page.replaceChildren();
    for(const b of grid.children){const selected=b.dataset.purpose===current;b.classList.toggle('selected',selected);b.setAttribute('aria-pressed',String(selected))}
    if(current==='text')textPage(auto);
    if(current==='image')images(auto);
    if(current==='save')saves();
    if(current==='route')paths()
  }
  const inspect=window.galInspectNext===game.id;
  if(inspect){delete window.galInspectNext;fileLists.delete(text(game.id))}
  root.append(grid,outcome,page);draw(inspect&&online);purposeResults(outcome,game)
}
function paintPicture(panel,job){
  if(!job||panel.dataset.status===job.id+job.status)return;
  panel.dataset.status=job.id+job.status;
  if(job.status==='completed'){
    const pic=el('img');pic.alt=job.title;
    pic.onerror=()=>panel.replaceChildren(el('p','form-error','暂时无法显示这张图片。'));
    pic.src='/api/picture?id='+encodeURIComponent(job.id);panel.replaceChildren(pic)
  }else panel.replaceChildren(el('p','muted',['queued','running'].includes(job.status)?'正在准备图片…':job.message))
}
function paintOutcomes(){
  document.querySelectorAll('.purpose-outcome').forEach(panel=>{const game=gameById(panel.dataset.game);if(game)purposeResults(panel,game)});
  document.querySelectorAll('.picture-preview[data-job]').forEach(panel=>paintPicture(panel,state.jobs.find(j=>j.id===panel.dataset.job)));
  const last=state.jobs.find(j=>j.kind==='backup'),b=$('backup-data');
  b.disabled=!!last&&['queued','running'].includes(last.status);
  b.textContent=b.disabled?'正在备份…':'新建本地备份';
  if(last){
    const msg=b.nextElementSibling;
    const report=$('backup-report');
    report.classList.toggle('hidden',!last.result?.report);
    report.onclick=()=>mutate('/api/jobs/open',{id:last.id},{control:report});
    msg.textContent=last.status==='completed'?'上次备份 · '+date(last.finished,true)+' · '+last.result.count+' 份文件':last.message;
    msg.title=last.result?.folder||''
  }
}
function setupActions(){
  $('open-data').onclick=async()=>{try{await api('/api/storage/open',{})}catch(error){toast(error.message,true)}};
  $('goal-search').addEventListener('input',renderMaintenance);
  $('tool-query').addEventListener('input',renderMaintenance);
  $('book-search').addEventListener('input',renderShelf);
  $('backup-data').onclick=async e=>{
    const b=e.currentTarget;b.disabled=true;
    try{const {job}=await api('/api/backup',{});mergeJob(job);toast('正在本机备份，可以继续阅读。')}
    catch(error){b.disabled=false;toast(error.message,true)}
  };
  $('protection-check').onclick=async e=>{
    const btn=e.currentTarget,summary=$('protection-summary');
    btn.disabled=true;summary.textContent='正在核对本机记录…';
    try{
      const data=await api('/api/protection',{});
      summary.textContent=data.items.length?'找到 '+data.items.length+' 条相关记录':'保留的日志中未找到匹配项';
      $('protection-note').textContent='从 '+date(data.since)+' 起 · '+data.note;
      const root=$('protection-items');root.replaceChildren();
      for(const item of data.items){
        const detail=el('details','protection-item'),head=el('summary');
        const file=item.path.split('\\').pop();
        head.append(el('span','',date(item.recorded,true)),el('strong','',file),badge(item.label,item.label==='曾隔离'?'warm':''));
        detail.append(head,el('p','',item.path),el('p','',item.name+' · 事件 '+item.records.join(' / ')));
        root.append(detail)
      }
      btn.textContent='重新查询'
    }catch(error){summary.textContent=error.message}
    finally{btn.disabled=false}
  }
}
