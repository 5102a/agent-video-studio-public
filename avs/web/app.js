'use strict';
const $ = id => document.getElementById(id);
const video = $('video');
const paths = {
  plug:'M14 7l3-3m0 6 3-3M9 7l8 8m-6-6-6 6a4 4 0 005 5l6-6M7 18l-4 4',
  search:'M17 10a7 7 0 11-14 0 7 7 0 0114 0zm-2 5 6 6',
  plus:'M12 5v14M5 12h14', close:'M6 6l12 12M18 6 6 18',
  play:'M6 4l14 8-14 8z',pause:'M7 5h3v14H7zm7 0h3v14h-3z',
  prev:'M6 5v14m13-14L9 12l10 7z',next:'M18 5v14M5 5l10 7-10 7z',
  muted:'M3 9h4l5-4v14l-5-4H3zM16 10l5 5m0-5-5 5',
  sound:'M3 9h4l5-4v14l-5-4H3zm13 0a5 5 0 010 6m3-9a9 9 0 010 12',
  render:'M4 12v8h16v-8M12 16V3m-5 5 5-5 5 5',
  check:'M12 2 4 5v6c0 5 3 9 8 11 5-2 8-6 8-11V5zm-4 9 3 3 5-5',
  download:'M4 16v4h16v-4m-8-2V3m-5 6 5 5 5-5',
  expand:'M4 9V4h5m6 0h5v5m0 6v5h-5m-6 0H4v-5',
  sliders:'M4 6h5m4 0h7M4 12h10m4 0h2M4 18h3m4 0h9M9 4v4m7 2v4m-7 2v4',
  refresh:'M20 6v5h-5m5 0a8 8 0 10-2 7',
  spark:'M10 4l2.5 6L19 12l-6.5 2L10 21l-2.5-7L1 12l6.5-2zM19 2v5m-2.5-2.5h5',
  queue:'M5 5h14v14H5zM8 9h8m-8 4h5'
};
function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg','svg');
  const path = document.createElementNS(svg.namespaceURI,'path');
  for (const [k,v] of Object.entries({viewBox:'0 0 24 24',width:17,height:17,fill:['play','pause'].includes(name)?'currentColor':'none',stroke:'currentColor','stroke-width':1.7,'stroke-linecap':'round','stroke-linejoin':'round','aria-hidden':true})) svg.setAttribute(k,v);
  path.setAttribute('d',paths[name]);svg.append(path);return svg;
}
document.querySelectorAll('[data-icon]').forEach(e=>e.prepend(icon(e.dataset.icon)));
const el=(tag,text,cls)=>{const e=document.createElement(tag);if(text!=null)e.textContent=text;if(cls)e.className=cls;return e};
const pad=n=>String(n).padStart(2,'0');
const clock=(frame,fps)=>pad(Math.floor(frame/fps/60))+':'+pad(Math.floor(frame/fps)%60)+':'+pad(frame%fps);
const duration=p=>clock(Math.round(p.frames/p.fps)*p.fps,p.fps).slice(0,5);
const setIcon=(id,name,label)=>{$(id).replaceChildren(icon(name));$(id).setAttribute('aria-label',label)};
let projects=[], selected, jobs=[], currentOnly=false, active=-1, timer, detailID, lastSnapshot;
const names={build:'渲染',review:'质检',produce:'智能制作'};
const actionName=j=>j.action==='edit'?'剪辑导出':names[j.action];
const states={queued:'排队中',running:'执行中',succeeded:'已完成',failed:'失败',cancelled:'已取消',interrupted:'已中断',needs_review:'待复核'};
const busy=j=>['queued','running'].includes(j.state);
function toast(text){
  clearTimeout(timer);$('toast').textContent=text;$('toast').hidden=false;
  timer=setTimeout(()=>$('toast').hidden=true,4200);
}
const revisions = new Map();
async function api(path,data){
  const options=data===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json','X-AVS-Client':'studio'},body:JSON.stringify(data)};
  if(data===undefined && revisions.has(path))options.headers={'If-None-Match':revisions.get(path)};
  const res=await fetch('/api/'+path,{...options,cache:'no-store',signal:AbortSignal.timeout(20000)});
  if(res.status===304)return null;
  if(!res.ok)throw Error('请求未完成，请刷新队列核对任务');
  const value=await res.json(), tag=res.headers.get('ETag');
  if(data===undefined) {
    if(tag)revisions.set(path,tag);
    else revisions.delete(path);
  }
  return value;
}
function picture(url){
  if(!url)return el('div',null,'poster');
  const img=el('img');img.src=url;img.alt='';return img;
}
function library(){
  const filter=$('search').value.toLowerCase().trim();
  const rows=projects.filter(p=>[p.title,p.category,p.id].join(' ').toLowerCase().includes(filter)).map(p=>{
    const b=el('button',null,'project'),label=el('span');
    label.append(el('strong',p.title),el('small',p.category+' · '+duration(p)));
    b.dataset.project=p.id;b.setAttribute('aria-pressed',p.id===selected?.id);
    b.title=p.title+' · '+p.category;
    b.append(picture(p.poster),label);b.onclick=()=>select(p);return b;
  });
  $('library').replaceChildren(...(rows.length?rows:[el('div','未找到工程','blank')]));
}
function pairs(node,fields){
  node.replaceChildren();
  for(const [k,v] of fields)node.append(el('dt',k),el('dd',v));
}
function waitingFor(id){
  if(selected){
    selected=undefined;
    video.pause();video.removeAttribute('src');video.removeAttribute('poster');video.load();
  }
  $('projectView').hidden=$('projectPanel').hidden=true;
  $('missingProject').hidden=false;
  $('missingID').textContent=id.slice(0,64);
  document.title='等待工程登记 · AVS Studio';
  library();
}
function select(p){
  $('missingProject').hidden=true;
  $('projectView').hidden=$('projectPanel').hidden=false;
  if(location.hash!=='#'+p.id)history.replaceState(null,'','#'+p.id);
  selected=p;active=-1;video.pause();video.muted=true;video.playbackRate=1;$('speed').textContent='1×';
  if(p.preview)video.src=p.preview;else video.removeAttribute('src');
  if(p.poster)video.poster=p.poster;else video.removeAttribute('poster');
  video.load();document.title=p.title+' · AVS Studio';
  $('title').textContent=p.title;$('kind').textContent=p.category;
  $('duration').textContent=clock(p.frames,p.fps);$('scrub').max=p.frames-1;
  $('empty').hidden=!!p.preview;$('download').hidden=!p.preview;$('download').href=p.preview||'';
  $('download').download=p.title+'.mp4';
  $('editor').hidden=!p.preview;$('editor').href='/edit.html?id='+encodeURIComponent(p.id);
  for(const id of ['mute','play','prev','next','scrub','expand','speed'])$(id).disabled=!p.preview;
  $('mute').disabled=!p.audio||!p.preview;
  $('sceneCount').textContent=pad(p.shots.length);
  $('shots').replaceChildren(...p.shots.map((s,i)=>{
    const b=el('button',null,'shot'),stamp=el('small');
    stamp.append(el('span',pad(i+1)),el('span',clock(s.start,p.fps).slice(0,5)));
    b.title=s.id+' · '+clock(s.start,p.fps);b.dataset.shot=s.id;
    b.setAttribute('aria-label','镜头 '+(i+1)+' '+s.id);
    b.append(picture(s.poster||p.poster),stamp);b.onclick=()=>seek(s.start);return b;
  }));
  pairs($('meta'),[['分辨率',p.width+' × '+p.height],['帧率',p.fps+' fps'],['时长',duration(p)+' · '+p.frames+' 帧'],['轨道','视频'+(p.audio?' / 音频':'')+(p.shots.some(s=>s.caption)?' / 字幕':'')]]);
  library();update(0);playState();renderQueue();
  $('library').querySelector('[aria-pressed="true"]')?.scrollIntoView({block:'nearest',inline:'nearest'});
}
function update(frame){
  if(!selected)return;
  frame=Math.max(0,Math.min(selected.frames-1,frame));
  $('scrub').value=frame;$('scrub').style.setProperty('--pct',frame/Math.max(1,selected.frames-1)*100+'%');
  $('clock').textContent=clock(frame,selected.fps);$('frame').textContent='F '+String(frame).padStart(4,'0')+' / '+selected.frames;
  const i=selected.shots.findIndex(s=>s.end>frame);
  if(active!==i){
    active=i;const s=selected.shots[i];
    [...$('shots').children].forEach((b,k)=>b.setAttribute('aria-pressed',i===k));
    $('caption').textContent=s.caption||'';
    const strip=$('shots'),b=strip.children[i];
    if(b.offsetLeft-strip.scrollLeft<strip.offsetLeft||b.offsetLeft+b.offsetWidth>strip.offsetLeft+strip.scrollLeft+strip.clientWidth)
      strip.scrollLeft=b.offsetLeft-strip.offsetLeft;
  }
}
function seek(frame){
  if(!selected.preview)return;
  video.currentTime=(frame+.001)/selected.fps;update(frame);
}
function playState(){
  const paused=video.paused;
  $('largePlay').hidden=!selected?.preview||!paused||video.currentTime>0&&!video.ended;
  setIcon('play',paused?'play':'pause',paused?'播放':'暂停');
  setIcon('mute',video.muted?'muted':'sound',video.muted?'开启声音':'静音');
}
async function toggle(){
  if(!selected?.preview)return;
  if(video.paused){try{await video.play()}catch{toast('无法播放，请检查样片文件')}}else video.pause();
}
function step(n){
  const i=Math.min(selected.shots.length-1,Math.max(0,active+n));
  seek(selected.shots[i].start);
}
function tick(){
  if(!selected)return;
  update(Math.floor(video.currentTime*selected.fps+0.0001));
  if(!video.paused)requestAnimationFrame(tick);
}
video.onplay=()=>{playState();tick()};video.onpause=video.onvolumechange=playState;
video.onended=()=>{if(selected&&video.ended)update(selected.frames-1);playState()};
video.onseeked=()=>{if(video.paused)tick();playState()};
video.onerror=()=>{if(selected?.preview)toast('无法加载样片。可尝试渲染新版本。')};
video.onclick=$('play').onclick=$('largePlay').onclick=toggle;
$('prev').onclick=()=>step(-1);$('next').onclick=()=>step(1);
$('mute').onclick=()=>video.muted=!video.muted;
$('expand').onclick=()=>video.requestFullscreen().catch(()=>toast('浏览器不支持全屏'));
$('speed').onclick=()=>{video.playbackRate=({1:1.5,1.5:2,2:0.5,0.5:1})[video.playbackRate]||1;$('speed').textContent=video.playbackRate+'×'};
$('scrub').oninput=e=>seek(Number(e.target.value));$('search').oninput=library;
document.addEventListener('keydown',e=>{
  if($('modal').open||!selected||e.target.closest('input,button,a'))return;
  if(e.key===' '){e.preventDefault();toggle()}
  if(e.key==='ArrowRight'||e.key==='ArrowLeft')seek(Math.min(selected.frames-1,Math.max(0,Number($('scrub').value)+(e.key==='ArrowRight'?1:-1))));
});
function modal(title,...children){
  $('modal-title').textContent=title;$('details').replaceChildren(...children);
  if(!$('modal').open)$('modal').showModal();
}
$('close').onclick=()=>$('modal').close();
$('modal').onclose=()=>{detailID=null;$('details').replaceChildren()};
$('connect').onclick=()=>modal('连接 Agent',
  el('p','在本机 MCP 客户端中，将命令设为可用的 Python 解释器，参数如下。'),
  el('pre','-B -m avs mcp --port '+(location.port||'80')),
  el('p','工作目录设为 AVS 仓库根目录。客户端与这里共用任务队列。'),
  el('pre','avs_projects  ·  avs_submit  ·  avs_jobs\navs_job  ·  avs_cancel'));
$('import').onclick=()=>modal('导入 AVS 工程',el('p','在本机仓库根目录运行导入命令。替换工作区、工程和样片路径，使用新的 ID。'),
  el('pre','python -B -m avs register WORKSPACE PROJECT.json --id new-cut --title "新工程" --preview TAKE.mp4'),
  el('p','导入会复制已引用的媒体。新工程自动出现在列表顶部，当前播放不受影响。也可以点工程库旁的刷新按钮。'));
function jobDetails(j){
  detailID=j.id;
  const project=projects.find(p=>p.id===j.project);
  const fields=[['任务',actionName(j)],['状态',states[j.state]],['时间',new Date(j.created_at*1000).toLocaleString()],['任务 ID',j.id]];
  if(j.finished_at&&j.started_at)fields.push(['耗时',(j.finished_at-j.started_at).toFixed(1)+' 秒']);
  const list=el('dl'),content=[list],result=j.result;
  if(result){
    if(result.frames)fields.push(['帧数',result.frames]);
    if(result.total)fields.push(['镜头复用',result.reused+' / '+result.total]);
    if(result.rounds!=null)fields.push(['制作轮次',result.rounds]);
    if(result.reason)fields.push(['制作结果',result.reason]);
    if(result.findings){
      fields.push(['质检提示',result.findings.length+' 项']);
      for(const f of result.findings)content.push(el('p',({black:'黑场',freeze:'静帧',silence:'静音'})[f.kind]+' · '+f.start.toFixed(2)+'–'+f.end.toFixed(2)+' 秒 · '+f.shots.join(', ')));
    }
    if(result.sha256)fields.push(['SHA-256',result.sha256]);
    if(result.media){
      const link=el('a','下载成片');link.href=result.media;link.download=(project?.title||j.project)+'-'+j.id.slice(0,8)+'.mp4';
      const preview=el('video');preview.src=result.media;preview.muted=true;preview.controls=true;preview.preload='metadata';content.push(preview,link);
    }
  }
  if(j.error)content.push(el('p',j.error));
  if(j.state==='queued'){
    const cancel=el('button','取消排队');cancel.onclick=async()=>{cancel.disabled=true;try{await api('jobs/'+j.id+'/cancel',{});await refresh()}catch(e){toast(e.message);await refresh()}};content.push(cancel);
  }
  pairs(list,fields);modal(project?.title||j.project,...content);
}
const pending=new Set();
function renderQueue(){
  if(!selected)return;
  for(const action of Object.keys(names)){
    const b=$(action);b.hidden=!selected.actions.includes(action);
    b.disabled=pending.has(selected.id+'/'+action)||jobs.some(j=>j.project===selected.id&&j.action===action&&busy(j));
  }
  $('running').textContent=jobs.filter(busy).length+' 进行中';
  const items=jobs.filter(j=>!currentOnly||j.project===selected.id).map(j=>{
    const b=el('button',null,'job'),row=el('span'),sub=el('span'),state=el('em',states[j.state]);
    state.prepend(el('i',null,'dot '+j.state));b.dataset.job=j.id;
    row.append(el('strong',projects.find(p=>p.id===j.project)?.title||j.project),state);
    sub.append(el('small',actionName(j)+' · '+j.id.slice(0,7)),el('time',new Date(j.created_at*1000).toLocaleTimeString('zh-CN',{hour12:false})));
    b.append(row,sub);b.onclick=()=>jobDetails(j);return b;
  });
  if(!items.length){const blank=el('div',null,'blank');blank.append(icon('queue'),el('p','暂无任务'));items.push(blank)}
  $('jobs').replaceChildren(...items);
}
function filter(current){
  currentOnly=current;
  $('all').setAttribute('aria-pressed',!current);$('current').setAttribute('aria-pressed',current);
  renderQueue();
}
$('all').onclick=()=>filter(false);$('current').onclick=()=>filter(true);
let polling;
async function refresh(){
  // A submission or manual refresh needs a read started after the current one.
  if(polling)await polling;
  if(!polling)polling=readQueue().finally(()=>{polling=null});
  return polling;
}
async function readQueue(){
  try{
    const result=await api('jobs');
    const snapshot=result===null?lastSnapshot:JSON.stringify(result);
    if(snapshot!==lastSnapshot){
      const old=jobs.find(j=>j.id===detailID);
      jobs=result;lastSnapshot=snapshot;renderQueue();
      const task=jobs.find(j=>j.id===detailID);
      if(task&&old?.state!==task.state)jobDetails(task);
    }
    $('status').textContent='本地服务在线';$('status').className='online';
  }catch{$('status').textContent='服务已断开';$('status').className=''}
}
$('refresh').onclick=refresh;
async function submit(action){
  const project=selected.id, key=project+'/'+action;
  if(pending.has(key))return;
  pending.add(key);renderQueue();
  try{
    const request_id=sessionStorage.getItem(key)||crypto.randomUUID();
    sessionStorage.setItem(key,request_id);
    await api('jobs',{project,action,request_id});
    sessionStorage.removeItem(key);
    toast(names[action]+'任务已提交');await refresh();
  }catch{toast('提交结果未确认，重试将沿用同一请求 ID');await refresh()}
  finally{pending.delete(key);renderQueue()}
}
for(const action of Object.keys(names))$(action).onclick=()=>submit(action);
let loadingLibrary=false;
async function syncLibrary(manual=false){
  if(loadingLibrary)return;
  loadingLibrary=true;
  try{
    const next=await api('projects');
    const changed=next!==null && JSON.stringify(next.reverse())!==JSON.stringify(projects);
    if(changed){projects=next;$('count').textContent=projects.length}
    const requested=location.hash.slice(1);
    const target=requested?projects.find(p=>p.id===requested):projects[0];
    if(!target){
      if(changed||selected||$('missingID').textContent!==requested.slice(0,64))waitingFor(requested);
    }else if(!selected||JSON.stringify(target)!==JSON.stringify(selected)){
      $('search').value='';
      select(target);
    }else if(changed){
      library();renderQueue();
    }
    if(manual)toast('工程库已更新，共 '+projects.length+' 项');
  }catch{
    if(!selected)$('status').textContent='无法加载工作区';
    if(!selected||manual)toast('请检查本地服务和工程清单');
  }finally{loadingLibrary=false}
}
$('reloadLibrary').onclick=()=>syncLibrary(true);
window.addEventListener('hashchange',()=>syncLibrary());
document.addEventListener('visibilitychange',()=>{if(!document.hidden)syncLibrary()});
async function init(){
  await syncLibrary();
  await refresh();
  setInterval(()=>{if(!document.hidden&&!polling)refresh()},2000);
  setInterval(()=>{if(!document.hidden)syncLibrary()},6000);
}
init();
