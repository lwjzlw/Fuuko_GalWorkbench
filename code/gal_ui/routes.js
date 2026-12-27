'use strict';
// The map follows narrative time vertically. Inspecting a branch never chooses it.
const renderRoutes=(()=>{
 const labels={short:'短期变化',later:'后续触发',route:'路线关键',unknown:'待判断',conflict:'依据有分歧'};
 const names={choice:'选择点',mark:'存档 / 标记',end:'结局'};
 const $r=(cls,...items)=>{const b=el('div','rt-'+cls);b.append(...items);return b};
 const button=(s,fn,cls='')=>btn(s,fn,'button small-button '+cls);
 const link=(game,action,params={})=>api('/api/routes',{game_id:game.id,action,...params},30000);
 const pill=kind=>el('span','rt-pill rt-'+kind,labels[kind]);
 const level=n=>n.assessment==='route'&&n.impact!=='route'?'疑似分线':labels[n.assessment]||'待判断';
 const fmt=n=>String(n).padStart(2,'0');
 const captures=n=>[n,...(n.replays||[])];
 const newest=n=>n.replays?.at(-1)||n;
 const generated=n=>n.origin==='auto'&&/^随玩选择 · \d\d-\d\d \d\d:\d\d$/.test(n.title);
 const cardTitle=n=>{
   if(!generated(n))return n.title;
   const first=n.recorded_index,last=newest(n).recorded_index;
   if(last==null)return '待确认选择';
   if(n.replays?.length&&first!=null)return '初选 '+(first+1)+' → 最近 '+(last+1);
   return '第 '+(last+1)+' 项 · '+n.options[last];
 };
 const provenance=e=>e.corrected?'已手动更正':e.method==='visual'?'画面推断 · 点选后菜单消失或换题':e.confidence||(e.provider==='MOON'?'日志明确':'工具报告');
 const cut=(s,n)=>[...s].length>n?[...s].slice(0,n-1).join('')+'…':s;
 const error=e=>toast(e.message||'未能完成，请重试。',true);
 const disabled=(n,off)=>{n.disabled=!!off;return n};
 const kinds=['unknown','short','later','route'];
 function select(values,value){
   const sel=el('select');fillSelect(sel,values);sel.value=String(value);return sel
 }
 function row(title,input){
   const l=el('label','rt-field');l.append(el('span','',title),input);return l
 }
 function input(value,placeholder,max,lines=0){
   const n=el(lines?'textarea':'input');n.value=value||'';n.placeholder=placeholder;
   n.maxLength=max;if(lines)n.rows=lines;return n
 }
 function editor(game,data,{existing,kind='choice',candidate,anchor,parent,via,saveHint=false,stillHere}={},done){
   const form=$r('form'),edit=!!existing,prior=existing||{};
   if(edit)kind=prior.kind;
   const num=data.nodes.filter(n=>n.kind===kind).length+1;
   const title=input(prior.title,'例如 车站前的约定',200);
   const save=input(prior.save,'例如 03 · 分线前',128);
   const note=input(prior.note,'只记自己想留下的内容',2000,2);
   const titleDefault=({choice:'选择点 ',mark:'标记 ',end:'结局 '})[kind]+fmt(num);
   title.placeholder=titleDefault+' · 可另起标题';
   const gameLabel=el('p','rt-help',titleOf(game));
   form.append(gameLabel);
   let owner;
   if(!edit){
     const cur=data.current,from=parent===undefined?cur?.id:parent;
     const last=data.nodes.find(n=>n.id===from);
     const session=anchor?.session_id||candidate?.session_id;
     const switched=!!(session&&last&&session!==(newest(last).auto_session||last.session_id));
     const start=from==null||last?.kind==='end'||(switched&&parent===undefined);
     const items=[['','另起一段，独立记录']];
     if(last&&last.kind!=='end'){
       if(last.kind==='choice')last.options.forEach((s,i)=>items.push([String(i),last.title+'  ›  '+s]));
       else items.push(['mark','接在「'+last.title+'」之后']);
     }
     const selected=via===undefined?cur?.index:via;
     owner=select(items,start?'':last?.kind==='mark'?'mark':selected==null?'':String(selected));
     if(items.length>1){
       form.append(row('接在哪个选择后',owner));
       if(switched)form.append(el('small','rt-help','游玩记录变了。确认接在同一条路线后，才选上次的分支。'));
     }
   }
   form.append($r('two',row('标题',title),row('存档号或位置',save)));
   const opts=input((prior.options||candidate?.options||[]).join('\n'),'每行一个选项，按游戏里的顺序填写',9650,3);
   const answer=select([['','还没决定']],'');
   const importance=select(kinds.map(k=>[k,k==='unknown'?'保留自动判断':labels[k]]),prior.impact||'unknown');
   const why=input(prior.evidence,'例如 第二周目后确认会多一段对白',500,2);
   if(kind==='choice'){
     if(candidate)form.append(el('p','rt-help',candidate.origin==='adapter'?'本机工具提供的候选，请核对实际选择。':candidate.origin==='journal'?'来自本机游玩记录，请核对选项和顺序。':'识别到了疑似选项。请核对文字，并标出实际选项。'));
     const refresh=()=>{
       const values=opts.value.split(/\r?\n/).map(v=>v.trim()).filter(Boolean);
       fillSelect(answer,values.map((v,i)=>[String(i),v]),'还没决定');return values
     };
     opts.addEventListener('input',refresh);refresh();if(candidate?.index!=null)answer.value=String(candidate.index);
     form.append(row('选项原文 · 每行一项',opts));
     if(!edit)form.append(row('这次选了',answer));
     if(candidate?.signal)form.append($r('basis',pill(candidate.signal.kind),el('span','',candidate.signal.reason)));
     const more=el('details','rt-more');more.open=edit;
     more.append(el('summary','','补充影响判断'),row('我的判断',importance),row('观察依据',why));form.append(more);
   }
   form.append(row('个人笔记',note),el('small','rt-help','只写入本机路线图。记录存档位置不会操作游戏存档。'));
   const currentVersion=data.version;
   showAction((edit?'编辑':'记录')+names[kind],form,edit?'保存修改':'记入路线图',async()=>{
     if(stillHere&&!stillHere())throw Error('游玩记录已切换。请复制要保留的内容，关闭后重新记选项。');
     const options=kind==='choice'?opts.value.split(/\r?\n/).map(v=>v.trim()).filter(Boolean):[];
     if(kind==='choice'&&!options.length)throw Error('请填写至少一个选项。');
     const payload={version:currentVersion,title:title.value.trim()||titleDefault,options,save:save.value.trim(),note:note.value,
       impact:importance.value,evidence:why.value};
     if(edit)payload.id=existing.id;
     else{
       const chosen=owner.value;
       Object.assign(payload,{kind,parent:chosen===''?null:(parent===undefined?data.current?.id:parent),
        via:['','mark'].includes(chosen)?null:Number(chosen),index:answer.value===''?null:Number(answer.value)});
       if(candidate)payload.source_key=candidate.key;
       else if(anchor)Object.assign(payload,anchor)
     }
     const result=await link(game,edit?'edit':'add',payload);
     if(!stillHere||stillHere())done(result,edit?existing.id:result.current.id);
   });
   (saveHint?save:kind==='choice'&&!candidate&&!edit?opts:title).focus()
 }

 function indexDialog(game,data,done){
    const form=$r('form');
    const mode=select([['extract','使用工作台已展开的脚本'],['files','自己选取本机 .ks 明文']],'files');
    const files=el('input');files.type='file';files.accept='.ks';files.multiple=true;
    mode.onchange=()=>files.classList.toggle('hidden',mode.value!=='files');mode.onchange();
    form.append(el('p','','匹配本作已经遇到的选项。只保留匹配摘要和判断依据，不展示后面的剧情。'),
      row('分析来源',mode),files,el('small','rt-help','适用于部分 Kirikiri / KAG 游戏。只在本机读明文，绝不运行脚本。自行选取时单批共 640 KiB 以内。'),
      el('small','rt-help','支持简单的分支跳转、汇合和状态判断。换一批脚本会更新自动依据，个人标注保持不变。'));
    showAction('检查选项影响',form,'在本机分析',async()=>{
      const body={index_version:data.index_version,from_extracted:mode.value==='extract'};
      if(!body.from_extracted){
        const chosen=[...files.files];
        if(!chosen.length||chosen.length>128||chosen.some(f=>!f.name.toLowerCase().endsWith('.ks'))||chosen.reduce((t,f)=>t+f.size,0)>655360)
          throw Error('请选择总大小不超过 640 KiB 的 KS 文件，最多 128 份。');
        body.files=await Promise.all(chosen.map(async f=>{
          const bytes=new Uint8Array(await f.arrayBuffer());let s='';
          for(let i=0;i<bytes.length;i+=8192)s+=String.fromCharCode(...bytes.subarray(i,i+8192));return btoa(s)
        }))
      }
      const updated=await link(game,'index',body);
      done(updated);toast('分析完成。已匹配 '+updated.nodes.filter(n=>n.signals?.some(s=>s.source==='脚本')).length+' 个已记选择点。')
    })
 }
 function diagram(data,all,fold){
    const path=new Map(data.path.map(r=>[r.id,r.index])),visible=data.nodes.filter(n=>all||path.has(n.id));
    const groups=new Map(),included=new Set(),layout=new Map(),positions=new Map();
    const group=(id,i)=>(id||0)+'/'+(i??'-');
    for(const node of visible){
       if(node.parent!=null&&(!included.has(node.parent)||fold.has(node.parent)))continue;
       const tag=group(node.parent,node.via);
       if(!groups.has(tag))groups.set(tag,[]);
       groups.get(tag).push(node);included.add(node.id)
    }
    const sum=arr=>arr.reduce((v,n)=>v+layout.get(n.id).w,0)+Math.max(0,arr.length-1)*30;
    for(const n of [...visible].reverse()){
      if(!included.has(n.id))continue;
      const slots=fold.has(n.id)?[]:(n.kind==='choice'?n.options.map((_,i)=>i):[null]).map(i=>{
       const children=groups.get(group(n.id,i))||[];
         return {i,children,w:Math.max(i===null?0:158,sum(children))}
      });
      const w=slots.reduce((t,v)=>t+v.w,0)+Math.max(0,slots.length-1)*18;
      // A single explored path stays on a vertical spine, even when each
      // level has many side options. Reserve width only for competing subtrees.
      const single=slots.reduce((t,s)=>t+s.children.length,0)===1;
      const inner=single&&n.kind==='choice'?slots.length*176-18:w;
      layout.set(n.id,{w:Math.max(238,inner,...slots.map(s=>s.w)),slots,inner,single});
    }
    const roots=groups.get(group(null,null))||[],width=sum(roots);
    let height=0;
    function place(row,x,y){
      for(const n of row){
        const l=layout.get(n.id),cx=x+l.w/2;
        let at=cx-l.inner/2;
        positions.set(n.id,{x:cx,y,n,slots:l.slots});height=Math.max(height,y+76);
        for(const s of l.slots){
          const width=l.single&&s.i!==null?158:s.w;
          s.x=at+width/2;s.y=y+115;s.cx=l.single?cx:s.x;
          if(s.i!==null)height=Math.max(height,s.y+43);
          at+=width+18
        }
        x+=l.w+30
      }
    }
    place(roots,0,0);
    // The map is in creation order. A vertical chain may have thousands of steps.
    for(const pos of positions.values())for(const s of pos.slots)
      place(s.children,s.cx-sum(s.children)/2,pos.y+(s.i===null?135:215));
    return {width,height,path,positions}
 }
 const svg=(tag,attrs={},s)=>{
   const node=document.createElementNS('http://www.w3.org/2000/svg',tag);
   for(const [k,v] of Object.entries(attrs))node.setAttribute(k,v);
   if(s!==undefined)node.textContent=s;return node;
 };
 function graph(host,onPick){
   const layer=svg('svg',{class:'rt-world',width:'100%',height:'100%',role:'group','aria-label':'剧情从上往下展开。拖动画布移动，滚轮缩放，点选节点查看详情。'});
   const world=svg('g'),wires=svg('g'),cards=svg('g');world.append(wires,cards);layer.append(world);
   const pct=button('100%',()=>fit()),tools=$r('zoom',button('−',()=>zoom(.8)),pct,button('＋',()=>zoom(1.25)),button('全图',()=>fit()),button('当前',()=>focus(cur,true)));
   host.append(layer,tools);pct.title='适应画布';
   let g,tx=0,ty=0,z=1,cur=null,dragged=false,selection=null;
   const size=()=>[host.clientWidth,host.clientHeight-54];
   let lastSize=size(),fitted=false;
   const observer=new ResizeObserver(()=>{
     const next=size();
     if(!next[0]||next[1]<1||next.every((n,i)=>n===lastSize[i]))return;
     const [w,h]=lastSize;lastSize=next;
     if(!g?.positions.size)return;
     if(fitted)fit(true);
     else{tx+=(next[0]-w)/2;ty+=(next[1]-h)/2;apply()}
   });
   observer.observe(host);
   function apply(ease=false){
     world.style.transition=ease&&!matchMedia('(prefers-reduced-motion:reduce)').matches?'transform .32s ease':'none';
     world.style.transform='translate('+tx+'px,'+ty+'px) scale('+z+')';
     host.classList.toggle('rt-far',z<.52);host.style.backgroundPosition=tx+'px '+ty+'px';
     pct.querySelector('span').textContent=Math.round(100*z)+'%'
   }
   function zoom(k,x,y){
     fitted=false;const [w,h]=size();x??=w/2;y??=h/2;
     const nz=Math.max(.06,Math.min(2.6,z*k));tx=x-(x-tx)*nz/z;ty=y-(y-ty)*nz/z;z=nz;apply()
   }
   function fit(initial=false){
     if(!g?.positions.size)return;
     const [w,h]=size();
     fitted=true;lastSize=[w,h];z=Math.min(1.12,(w-43)/g.width,(h-46)/g.height);
     if(initial&&z<.63){focus(cur,true);return}
     tx=(w-g.width*z)/2;ty=(h-g.height*z)/2+10;apply(true)
   }
   function focus(id,reset=false){
     const p=g?.positions.get(id)||g?.positions.values().next().value;if(!p)return;
     fitted=false;const [w,h]=size();lastSize=[w,h];if(reset||z<.5)z=Math.min(1,Math.max(.54,(w-30)/Math.max(310,p.slots.length*176)));
     tx=w/2-p.x*z;ty=h/2-(p.y+60)*z;apply(true)
   }
   const points=new Map();let distance=0,moved=0;
   layer.addEventListener('wheel',e=>{e.preventDefault();const r=layer.getBoundingClientRect();zoom(Math.exp(-Math.sign(e.deltaY)*.14),e.clientX-r.left,e.clientY-r.top)},{passive:false});
   layer.addEventListener('pointerdown',e=>{
     if(e.button!==0)return;
     if(!points.size){dragged=false;moved=0}points.set(e.pointerId,[e.clientX,e.clientY]);distance=0;
   });
   layer.addEventListener('pointermove',e=>{
     const last=points.get(e.pointerId);if(!last)return;fitted=false;
     points.set(e.pointerId,[e.clientX,e.clientY]);
     if(points.size===2){
        const [a,b]=[...points.values()],r=layer.getBoundingClientRect();
        const d=Math.hypot(a[0]-b[0],a[1]-b[1]);
        if(distance>0&&d>0)zoom(d/distance,(a[0]+b[0])/2-r.left,(a[1]+b[1])/2-r.top);
        distance=d;dragged=true;return
     }
     const dx=e.clientX-last[0],dy=e.clientY-last[1];moved+=Math.abs(dx)+Math.abs(dy);
     if(moved>4){dragged=true;layer.setPointerCapture(e.pointerId);tx+=dx;ty+=dy;apply()}
   });
   const up=e=>{points.delete(e.pointerId);distance=0};
   for(const name of ['pointerup','pointercancel','lostpointercapture','pointerleave'])layer.addEventListener(name,up);
   function hit(g,title,fn){
     g.setAttribute('role','button');g.setAttribute('aria-label',title);g.setAttribute('tabindex','0');g.append(svg('title',{},title));
     g.onclick=e=>{if(!dragged||e.detail===0)fn()};
     g.onkeydown=e=>{if(['Enter',' '].includes(e.key)){e.preventDefault();fn()}}
   }
   function wire(x,y,a,b,hot){
      const m=(y+b)*.5;
      wires.append(svg('path',{d:'M'+x+' '+y+' C'+x+' '+m+' '+a+' '+m+' '+a+' '+b,class:hot?'rt-hot':''}))
   }
   function highlight(id){
     selection?.classList.remove('rt-selected');selection=g?.positions.get(id)?.node;
     selection?.classList.add('rt-selected')
   }
   function draw(data,all,fold,selected,mode){
      g=diagram(data,all,fold);cur=data.current?.id;
      wires.replaceChildren();cards.replaceChildren();
      for(const {n,x,y,slots} of g.positions.values()){
        const inPath=g.path.has(n.id),current=cur===n.id;
        const b=svg('g',{class:'rt-card'+(inPath?' on':'')+(current?' current':'')+' '+n.kind,transform:'translate('+x+','+y+')'});
        g.positions.get(n.id).node=b;
        const badge=fold.has(n.id)?'已折叠':n.kind==='choice'?level(n):n.kind==='end'?'结局':'标记';
        const head=current?'正在这里':n.kind==='choice'?'选择  '+fmt(n.id):n.kind==='end'?'终点  '+fmt(n.id):'位置  '+fmt(n.id);
        b.append(svg('rect',{x:-114,y:0,width:228,height:76,rx:14}),
          svg('text',{x:-97,y:23,class:'rt-caption'},head),
          svg('text',{x:96,y:23,'text-anchor':'end',class:'rt-caption rt-'+n.assessment},badge),
          svg('text',{x:-97,y:49,class:'rt-name'},cut(cardTitle(n),12)));
        if(n.save)b.append(svg('text',{x:-97,y:67,class:'rt-save'},'存档  '+cut(n.save,n.replays?.length?8:18)));
        if(n.replays?.length)b.append(svg('text',{x:97,y:67,'text-anchor':'end',class:'rt-save'},'读档 × '+n.replays.length));
        hit(b,cardTitle(n),()=>onPick(n.id));cards.append(b);
        for(const s of slots){
          const hot=inPath&&g.path.get(n.id)===s.i;
          const y1=s.i===null?y+76:s.y+38;
          if(s.i!==null){
            wire(x,y+76,s.x,s.y,hot);
            const seen=n.visited.includes(s.i);
            const q=svg('g',{class:'rt-branch'+(hot?' on':seen?' seen':''),transform:'translate('+s.x+','+s.y+')'});
            q.append(svg('rect',{x:-77,y:0,width:154,height:38,rx:19}),
              svg('circle',{cx:-60,cy:19,r:4}),svg('text',{x:5,y:24,'text-anchor':'middle'},cut(n.options[s.i],9)));
            hit(q,n.options[s.i],()=>onPick(n.id,s.i));cards.append(q);
          }
          for(const child of s.children){
            const c=g.positions.get(child.id);
            wire(s.x,y1,c.x,c.y,hot&&g.path.has(child.id))
          }
        }
      }
      highlight(selected);
      if(mode==='reset')fit(true);else if(mode==='focus')focus(selected,true);else apply()
   }
   return {draw,fit,focus,highlight,stop:()=>observer.disconnect()}
 }
 function create(game){
   const target=$('game-routes'),root=$r('page'),stage=$r('stage'),inspector=el('aside','rt-inspector');
   const holder=$r('layout',stage,inspector);
   const counter=el('span','rt-count'),alert=$r('inbox'),message=el('p','rt-error');
   const here=()=>active===self&&parseRoute().view==='game'&&parseRoute().tab==='routes'&&parseRoute().gameId===game.id;
   let data=null,selected=null,all=false,highlight=null,fold=new Set(),busy=false,serial=0,timer=0;
   const selectedNode=()=>data.nodes.find(n=>n.id===selected);
   const graphView=graph(stage,pick);
   const empty=$r('empty',el('strong','','记下第一个选择点'),el('p','','从工作台启动游戏，选项会自动留在这里。没有明确选择记录时，你可以稍后补选。'),
     button('＋ 记选项',()=>add('choice'),'primary'),button('回到随玩阅读',()=>navigate(gameHref(game.id,'live'))));
   const nowPath=button('当前足迹',()=>view(false)),whole=button('全部记录',()=>view(true));
   const back=button('撤销',()=>{const text=$r('form',el('p','','撤销最近一次路线图操作。游戏存档和阅读记录保持原样。'));
      const version=data.version;showAction('撤销上一步？',text,'撤销',async()=>accept(await link(game,'undo',{version})))});
   const moon=button('同步 MOON',async()=>{
     try{
       const info=await link(game,'moon_preview');if(!here())return;
       if(!info.available)return toast(info.message,true);
       const f=$r('form',el('p','',info.message),el('p','rt-help','相同来源跳过，原记录保持不变。不同片段独立起笔。'));
       const version=data.version;
       showAction('接入旧游玩记录',f,'同步记录',async()=>{
         const res=await link(game,'moon_import',{version});accept(res);toast('新增 '+res.imported+' 个选择点。')
       })
     }catch(e){error(e)}
   });
   moon.classList.toggle('hidden',String(game.path||'').replaceAll('\\','/').toLowerCase()!=='key/moon');
   const score=button('检查影响',()=>indexDialog(game,data,r=>accept(r,selected,'keep')));
   const addChoice=button('＋ 记选项',()=>add('choice'),'primary'),addSave=button('记存档',()=>add('mark')),addEnd=button('记结局',()=>add('end'));
   const auto=button('自动留痕',async()=>{
      if(!data||busy)return;busy=true;auto.disabled=true;
      try{
        const enabled=data.auto_routes===false;
        await api('/api/live',{action:'auto_routes',game_id:game.id,enabled});
        if(here()){data.auto_routes=enabled;inbox();toast(enabled?'已开启选项自动留痕。':'已关闭自动留痕，已有记录保留。')}
      }catch(e){error(e)}finally{busy=false;auto.disabled=false}
   },'rt-auto');
   auto.title='先保留菜单。游戏日志、本机工具或点选后菜单消失或换题的画面证据可标成走过。画面推断可更正或撤销。';
   const bar=$r('toolbar',$r('toggle',nowPath,whole),counter,$r('ops',auto,moon,score,back,addSave,addEnd,addChoice));
   const overview=el('select');overview.setAttribute('aria-label','跳到选择点或存档');overview.onchange=()=>{
     const id=Number(overview.value);if(!id)return;
     if(fold.size){fold.clear();paint('keep')}pick(id,null,true)
   };
   const legend=$r('legend',el('span','rt-active-line','当前路线'),el('span','rt-dotted','其他分支'),el('span','rt-help','实心圆表示走过 · 拖动平移 · 滚轮缩放'));
   const jumper=$r('jumper',overview);
   const foot=$r('foot',legend);
   overview.title='跳到选择点或存档';
   const note=el('p','rt-help','影响只按已知依据标注。不同结局可能还受其他选择影响。点击选项只查看，确认后才记录选择。');
   stage.append(empty,jumper);root.append(bar,message,alert,holder,foot,note);
   function view(full){
     all=full;fold.clear();highlight=null;
     if(!all&&!data.path.some(s=>s.id===selected))selected=data.current?.id;
     paint('reset')
   }
   function pick(id,i=null,focus=false){
      selected=id;highlight=i;graphView.highlight(id);overview.value=String(id);
      if(focus)graphView.focus(id,true);details()
   }
   function accept(result,id,mode='focus'){
      if(!here())return;
      serial++;data=result;selected=id??result.current?.id??result.nodes[0]?.id;
      highlight=null;fold.clear();message.textContent='';
      paint(mode)
   }
   function add(kind,extra={}){
      const n=selectedNode();
      let linkTo={};
      if(n&&highlight!==null)linkTo={parent:n.id,via:highlight};
      else if(n&&n.id!==data.current?.id){
        if(n.kind==='choice')return toast('请在节点详情里点选要接续的选项。');
        linkTo={parent:n.kind==='end'?null:n.id,via:null}
      }
      editor(game,data,{kind,...linkTo,...extra},accept)
   }
   function paint(mode='keep'){
      if(!data)return;
      const pathIds=new Set(data.path.map(s=>s.id));
      const visible=all?data.nodes:data.nodes.filter(n=>pathIds.has(n.id));
      nowPath.setAttribute('aria-pressed',String(!all));whole.setAttribute('aria-pressed',String(all));
      const ends=visible.filter(n=>n.kind==='end').length;
      counter.textContent=visible.filter(n=>n.kind==='choice').length+' 个选择点 · '+ends+' 个结局';
      disabled(back,!data.can_undo);score.title=data.index_date?'最近分析 '+data.index_date:'用本机 KAG 脚本检查选项影响';
      empty.classList.toggle('hidden',!!data.nodes.length);holder.classList.toggle('rt-blank',!data.nodes.length);
      jumper.classList.toggle('hidden',!visible.length);
      fillSelect(overview,visible.map(v=>[String(v.id),(v.save?'存档 '+v.save+' · ':'')+(generated(v)?fmt(v.id)+' · ':'')+cardTitle(v)]),'跳到选择点或存档');
      overview.value=String(selected||'');
      graphView.draw(data,all,fold,selected,mode);details();inbox()
   }
   function inbox(){
      auto.setAttribute('aria-pressed',String(data.auto_routes!==false));
      auto.querySelector('span').textContent='自动留痕 · '+(data.auto_routes===false?'关':'开');
      empty.querySelector('p').textContent=data.auto_routes===false?'自动留痕已关闭。可手动记录，或开启后从工作台启动游戏。':'从工作台启动游戏，选项会自动留在这里。没有明确选择记录时，你可以稍后补选。';
      const opened=alert.querySelector('details')?.open;
      alert.replaceChildren();
      const latest=data.nodes.filter(n=>n.origin==='auto').reduce((best,n)=>
        !best||(newest(best).captured_version||0)<=(newest(n).captured_version||0)?n:best,null);
      if(latest&&!data.path.some(s=>s.id===latest.id)&&!all){
        alert.append($r('latest',el('span','','另有自动记录的随玩足迹，当前路线已保留。'),
          button('查看足迹',()=>{all=true;fold.clear();selected=latest.id;highlight=null;paint('focus')},'soft')))
      }
      const pending=data.pending,has=!!pending.length;
      holder.classList.toggle('hidden',has&&!data.nodes.length);
      alert.classList.toggle('hidden',!has&&!alert.children.length);
      if(!has)return;
      const queue=el('details','rt-queue');queue.open=opened??true;
      queue.append(el('summary','','已留痕 · 等你补选 '+pending.length+(data.pending_more?'+':'')+' 处'));
      const list=$r('drafts');
      for(const c of pending){
         const source=c.origin==='adapter'?'本机工具 · '+(c.provider||'待核对'):c.origin==='journal'?'游戏记录':'画面识别';
         const meta=$r('meta',el('strong','',source),el('small','',c.created.slice(5,16).replace('T',' ')));
         if(c.signal)meta.append(pill(c.signal.kind));
         const options=$r('draft-options');
         c.options.forEach((s,i)=>{
            const opt=button(fmt(i+1)+'   '+cut(s,32),()=>editor(game,data,{candidate:{...c,index:i}},accept),'rt-draft-option');
            opt.title='补选「'+s+'」';opt.lang='ja';options.append(opt);
         });
         list.append($r('draft',meta,options,$r('actions',
           button('校正并记录',()=>editor(game,data,{candidate:c},accept),'soft'),
           button('忽略',()=>write('ignore',{key:c.key},selected,'keep')))));
      }
      queue.append(list);alert.append(queue)
   }
   function correctChoice(n,event=n){
      const version=data.version;
      const previous=n.origin==='auto'?event.recorded_index:n.visited[0]??null;
      const options=select([['','尚未选择'],...n.options.map((s,i)=>[String(i),s])],previous??'');
      const linked=data.nodes.some(child=>child.parent===n.id);
      const form=$r('form',row('实际选择',options),el('p','rt-help',linked?
        '更正后，同一段自动记录的后续选择会随之移动。其他手动分支不会被改动。':'更正会替换本次选择。若是重玩，请另记一次选择。'));
      showAction('更正本次选择',form,'保存更正',async()=>{
        const index=options.value===''?null:Number(options.value);
        if(index===previous)return;
        accept(await link(game,'correct_choice',{version,id:n.id,index,capture_key:event.source_key}),n.id,'keep')
      })
   }
   function details(){
      const n=selectedNode();inspector.replaceChildren();if(!n)return;
      const picked=data.path.find(s=>s.id===n.id)?.index;
      const title=el('h3','',cardTitle(n));if(generated(n))title.title=n.title;
      const kind=$r('meta',el('span','',n.origin==='auto'?'自动记录 · '+fmt(n.id):n.origin==='moon'?'MOON · 游玩记录':names[n.kind]+'  '+fmt(n.id)));
      if(n.kind==='choice')kind.append(el('span','rt-pill rt-'+n.assessment,level(n)));inspector.append(kind,title);
      if(n.save)inspector.append(el('p','rt-saved','存档　'+n.save));
      if(n.kind==='choice'){
        if(n.origin==='auto'){
          const events=captures(n);
          const history=$r('visits');
          if(events.length>1)history.append(el('strong','','此处读档重选过 '+(events.length-1)+' 次'));
          const controls=$r('visit');
          const show=e=>{
            const answer=e.recorded_index==null?'未选':fmt(e.recorded_index+1)+' · '+n.options[e.recorded_index];
            const source=el('small','',e.provider+' · '+provenance(e));
            const ops=$r('actions',button(e.recorded_index!=null?'更正本次选择':'补记选择',()=>correctChoice(n,e),'rt-correct'));
            if(e.line&&events.length>1)ops.append(button('回到这次原句',()=>locate(e),'soft'));
            controls.replaceChildren(source,el('span','',answer),ops);
            if(e.matched_by)controls.append(el('small','','选项一致，'+({读档原文位置:'原文位置',菜单外画面:'背景画面',连续两句原文:'前两句原文',旧选项记录:'旧记录'}[e.matched_by]||'阅读位置')+'也吻合。'))
          };
          if(events.length>1){
            const menu=select(events.map((e,i)=>[String(i),(i?'重选 '+i:'首次')+' · '+(e.created||'').slice(5,16).replace('T',' ')]),events.length-1);
            menu.setAttribute('aria-label','查看和更正哪次选择');
            menu.onchange=()=>show(events[Number(menu.value)]);history.append(menu);
          }
          show(events.at(-1));history.append(controls);inspector.append(history)
        }else if(n.visited.length<=1&&n.origin!=='moon')inspector.append(button(n.visited.length?'更正本次选择':'补记选择',()=>correctChoice(n),'rt-correct'));
        const list=$r('answers');
        n.options.forEach((s,i)=>{
          const control=button(s,()=>pick(n.id,i),'rt-answer');
          control.setAttribute('aria-pressed',String(highlight===i));
          control.prepend(el('span','rt-num',fmt(i+1)));
          control.append(el('small','',picked===i?'当前':n.visited.includes(i)?'走过':'未选'));list.append(control)
        });
        inspector.append(list);
        const chosen=highlight??picked;
        const saveChoice=button(chosen==null?'点选一项后记录':highlight==null&&n.id===data.current?.id?'已记录此项':'记录「'+cut(n.options[chosen],9)+'」',()=>write('choose',{id:n.id,index:chosen}), 'primary rt-choose');
        disabled(saveChoice,chosen==null||(data.current?.id===n.id&&data.current.index===chosen));
        inspector.append(saveChoice);
        if(chosen!=null&&n.id===data.current?.id&&chosen===data.current.index)inspector.append(button('从这里继续记选项',()=>add('choice'),'rt-continue'));
        const evidence=$r('signals',el('strong','','影响依据'));
        evidence.dataset.impact=n.assessment;
        if(n.assessment==='conflict')evidence.append(el('p','','不同依据指向不同结果，建议保留分支前存档。'));
        if(!n.signals.length)evidence.append(el('p','','目前只有选项文字。建议先留档，等另一条路线有记录后再对照。'));
        else if(n.assessment==='short')evidence.append(el('p','','可先快速存档，仍不能排除后续影响。'));
        else if(n.assessment==='route'||n.assessment==='later')evidence.append(el('p','','建议在选择前单独留档。'));
        for(const s of n.signals){
           evidence.append($r('meta',el('span','rt-pill rt-'+s.kind,s.kind==='route'&&s.source!=='个人标注'?'疑似分线':labels[s.kind]),el('small','',s.source+' · '+s.confidence)),el('p','',s.reason))
        }
        inspector.append(evidence)
      }else if(n.id!==data.current?.id)inspector.append(button('定位到这里',()=>write('choose',{id:n.id,index:null}),'soft'));
      if(n.note)inspector.append(el('p','rt-note',n.note));
      if(n.origin==='moon'){
        const box=el('details','rt-recall');
        box.append(el('summary','','回顾当时的对白'));
        box.ontoggle=async()=>{
          if(!box.open||box.dataset.done)return;
          box.dataset.done='1';const m=el('p','rt-help','正在读取选择前的记录…');box.append(m);
          try{
            const res=await link(game,'moon_recall',{id:n.id});
            if(!here()||!box.isConnected)return;
            m.textContent=res.message||'只显示选择前的对白。';
            for(const r of res.rows)box.append(el('p','rt-excerpt',(r.speaker?'【'+r.speaker+'】':'')+r.text))
          }catch(e){m.textContent=e.message;delete box.dataset.done}
        };
        inspector.append(box);
      }
      const actions=$r('actions'),more=el('details','rt-secondary');
      const secondary=$r('actions',button('编辑记录',()=>editor(game,data,{existing:n},(v,id)=>accept(v,id,'keep'))));
      more.append(el('summary','','编辑与回退'),secondary);
      async function locate(event){
        try{
          const loc=await link(game,'locate',{id:n.id,capture_key:event.source_key});if(!here())return;
          renderReading.jump(game,loc);
          const saved=JSON.parse(readPreference('reader.'+game.id,'null'));
          if(saved?.branch!==loc.route||saved.sid!==loc.scene||saved.pos!==loc.pos)throw Error('阅读位置未保存，已留在当前节点。');
          navigate(gameHref(game.id,'reading'))
        }catch(e){error(e)}
      }
      if(n.line&&!n.replays?.length)actions.append(button('回到原句',()=>locate(n)));
      if(n.parent!=null)actions.append(button('上一个节点',()=>pick(n.parent,null,true)));
      const next=data.path[data.path.findIndex(s=>s.id===n.id)+1];
      if(next&&data.path.some(s=>s.id===n.id)&&!fold.has(n.id))actions.append(button('下一个节点',()=>pick(next.id,null,true)));
      if(n.kind==='choice'&&n.id!==data.current?.id)secondary.append(button('回到选择前',()=>write('choose',{id:n.id,index:null})));
      if(n.kind!=='end')actions.append(button(fold.has(n.id)?'展开后续':'收起后续',()=>{
         if(fold.has(n.id))fold.delete(n.id);else fold.add(n.id);paint('focus')
      }));
      secondary.append(button('新片段',()=>editor(game,data,{kind:'choice',parent:null},accept)));
      inspector.append(actions,more)
   }
   async function write(action,params,id,mode){
     if(busy)return;busy=true;
     try{accept(await link(game,action,{...params,version:data.version}),id,mode)}
     catch(e){error(e);refresh()}finally{busy=false}
   }
   async function refresh(){
     clearTimeout(timer);
     if(!here()||document.hidden||appStopped)return;
     const token=++serial;
     try{
       const d=await link(game,'map');
       if(!here()||token!==serial)return;
       const first=!data;message.textContent='';
       if(first||data.version!==d.version||data.index_version!==d.index_version)accept(d,undefined,first?'reset':'focus');
       else if(data.auto_routes!==d.auto_routes||data.pending_more!==d.pending_more||JSON.stringify(data.pending)!==JSON.stringify(d.pending)){data=d;inbox()}
     }catch(e){if(here())message.textContent=e.message}
     finally{
       if(here()){bar.inert=!data;clearTimeout(timer);timer=setTimeout(refresh,activeJob(game.id)?2200:6500)}
     }
   }
   const self={game,open(){target.replaceChildren(root);bar.inert=true;empty.classList.add('hidden');refresh()},
     stop(){clearTimeout(timer);serial++;graphView.stop();root.remove()},refresh};
   return self;
 }
 let active=null;
 function render(game){
   if(active?.game.id===game.id)return;
   active?.stop();active=create(game);active.open()
 }
 render.record=async(game,candidateKey,anchor,current)=>{
   const page=location.hash;
   const stillHere=()=>location.hash===page&&current();
   try{
     const data=await link(game,'map');
     if(!stillHere())return;
     const candidate=data.pending.find(i=>i.key===candidateKey);
     if(candidateKey&&!candidate)throw Error('此候选已经处理，请查看路线图。');
     editor(game,data,{candidate,anchor,stillHere},r=>{
       toast('选项已记入路线图。');document.dispatchEvent(new CustomEvent('gal-route-saved',{detail:game.id}))
     })
   }catch(e){if(stillHere())error(e)}
 };
 window.addEventListener('hashchange',()=>{
   if(active&&(parseRoute().tab!=='routes'||parseRoute().gameId!==active.game.id)){
     active.stop();active=null
   }
 });
 document.addEventListener('visibilitychange',()=>{if(!document.hidden)active?.refresh()});
 return render
})();
