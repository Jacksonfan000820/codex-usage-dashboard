"use strict";
const $ = id => document.getElementById(id);
const esc = x => String(x).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
const nfmt = new Intl.NumberFormat("en-US");
const fmt = n => nfmt.format(Math.round(n));
const pad = n => String(n).padStart(2, "0");
function localDate(d = new Date()) {
  return [d.getFullYear(), pad(d.getMonth()+1), pad(d.getDate())].join("-");
}
function clock(ts, short=false) {
  const d = new Date(ts*1000);
  return pad(d.getHours())+":"+pad(d.getMinutes())+(short ? "" : ":"+pad(d.getSeconds()));
}
function compact(n) {
  for (const [size, symbol] of [[1e9,"B"],[1e6,"M"],[1e4,"K"]]) {
    if (n >= size) return Number((n / (symbol === "K" ? 1000 : size)).toFixed(2)) + symbol;
  }
  return fmt(n);
}
function precise(n) {
  return '<span title="'+fmt(n)+' tokens">'+compact(n)+'</span>';
}
function setCount(id,n,unit="") {
  $(id).textContent = compact(n);
  if (unit) $(id).insertAdjacentHTML("beforeend",'<small class="tokens">'+unit+'</small>');
  $(id).title = fmt(n)+" tokens";
}
function duration(n) {
  const sec=Math.floor(Math.max(n,0)), h=Math.floor(sec/3600), m=Math.floor(sec/60)%60, s=sec%60;
  return h ? h+"时"+m+"分" : m ? m+"分"+s+"秒" : s+"秒";
}
function percent(a,b) { return b ? (100*a/b).toFixed(1)+"%" : "—"; }
const statusName = {running:"进行中",done:"已完成",idle:"未确认",aborted:"已中止",continued:"跨日"};
const tierName = {all:"全部",standard:"标准",fast:"Fast",ultrafast:"Ultrafast",unknown:"未标注"};
const effortName = {minimal:"极低",low:"低",medium:"中",high:"高",xhigh:"超高",ultra:"Ultra",max:"Max"};
const modelName = m => m.replace(/^gpt-/i,"GPT-").replace(/\b(astra|sol|terra|luna|codex|mini)\b/gi,w=>w[0].toUpperCase()+w.slice(1));
const fields = ["input","output","cached","reasoning","responses"];
function sum(parts) {
  const result = {};
  for (const k of fields) result[k] = parts.reduce((a,b)=>a+b[k],0);
  result.total=result.input+result.output;
  return result;
}
let data, dateChoice="", tier="all", model="", view="recent", selection="";
let turns=[], rows=[], snapshotAt=0, failed=false, sorting="", direction=-1;
let mask = localStorage.getItem("mask")!=="no";
const speedOf = t => t && t.seconds>0 && t.responses ? t.output/t.seconds : null;
const speedText = t => speedOf(t) == null ? "—" : speedOf(t).toFixed(1);
function label(s) {
  const suffix=s.key.slice(-4).toUpperCase();
  if(mask)return (s.agent?"子任务 ":"会话 ")+suffix;
  if(!s.name||/^(?:会话 [A-F0-9]{4,12}|未命名对话 · [A-F0-9]{4})$/i.test(s.name)){
    const ts=s.updated||s.turns?.at(-1)?.updated;
    return "未命名对话 · "+(ts?dateTime(ts):suffix);
  }
  return s.name;
}
const projectLabel = s => mask ? "项目 "+s.projectKey.slice(-4).toUpperCase() : s.project;
function setHTML(el, markup) {
  if (el._rendered !== markup) {el.innerHTML=markup;el._rendered=markup;}
}
function choices() {
  const parts=data.sessions.flatMap(s=>s.turns.flatMap(t=>t.parts));
  const models=[...new Set(parts.map(p=>p.model))].sort();
  if (!models.includes(model)) model="";
  setHTML($("model"),'<option value="">全部模型</option>'+models.map(m=>'<option value="'+esc(m)+'">'+esc(modelName(m))+'</option>').join(""));
  $("model").value=model;
  $("modelText").textContent=model?modelName(model):"全部模型";
  const levels=["all","standard","fast",...["ultrafast","unknown"].filter(k=>parts.some(p=>p.tier===k))];
  if (!levels.includes(tier)) tier="all";
  const bolt='<svg viewBox="0 0 16 18"><path d="m9.8 0-8 10.4h5L5.7 18l8.5-11h-5z"/></svg>';
  setHTML($("tiers"),levels.map(k=>'<button data-tier="'+k+'" aria-pressed="'+(k===tier)+'">'+(k.includes("fast")?bolt:"")+tierName[k]+'</button>').join(""));
}
function aggregate() {
  turns=[]; rows=[];
  for (const s of data.sessions) {
    const group=[];
    for (const [position,orig] of s.turns.entries()) {
      const parts=orig.parts.filter(p=>(!model||p.model===model)&&(tier==="all"||tier===p.tier));
      if (!parts.length) continue;
      const t={...orig,...sum(parts),partial:parts.length!==orig.parts.length,number:position+1,parts,session:s.key,agent:s.agent,name:label(s),id:s.key+"-"+orig.index,
               model:parts.at(-1).model,effort:parts.at(-1).effort};
      turns.push(t); group.push(t);
    }
    if (group.length) {
      const last=group.at(-1);
      rows.push({...last,...sum(group),seconds:group.reduce((n,t)=>n+t.seconds,0),agent:s.agent,
                 project:projectLabel(s),
                 projectKey:s.projectKey,parent:s.parent,archived:s.archived,canSwitch:s.canSwitch,currentModel:s.currentModel,
                 count:group.length,models:[...new Set(group.flatMap(t=>t.parts.map(p=>p.model)))],group});
    }
  }
  turns.sort((a,b)=>b.updated-a.updated);
  rows.sort((a,b)=>b.updated-a.updated);
}
function activeTurn() {
  const live=turns.filter(t=>t.status==="running");
  return turns.find(t=>t.id===selection) || live.find(t=>!t.agent) ||
         live.find(t=>t.responses) || live[0] || turns.find(t=>!t.agent) || turns[0];
}
function daily() {
  const total=sum(turns), t=total.total;
  $("dayTitle").textContent=data.day===data.today?"今日用量":"当日用量";
  setCount("total",t);setCount("input",total.input);setCount("output",total.output);
  $("cache").textContent=percent(total.cached,total.input);
  $("cache").title="缓存输入 "+fmt(total.cached)+" / 全部输入 "+fmt(total.input);
  $("output").title+="（其中推理 "+fmt(total.reasoning)+"）";
  $("summary").textContent=rows.length+" 个会话 · "+turns.length+" 轮 · "+fmt(total.responses)+" 次响应";
  const pct=t?total.input/t*100:0;
  $("breakdown").innerHTML='<svg aria-hidden="true"><rect width="100%" height="7" fill="'+(t?"#7289d2":"#edf1ef")+'"/><rect width="'+pct+'%" height="7" fill="#13a681"/></svg>';
  $("breakdown").title="输入 "+percent(total.input,t)+" · 输出 "+percent(total.output,t);
  $("activeCount").textContent=rows.filter(r=>r.status==="running").length;
}
function chart() {
  const points=turns.filter(t=>speedOf(t)!=null).slice(0,10).reverse();
  const el=$("plot");
  if (points.length<2) { setHTML(el,"");return; }
  const values=points.map(speedOf), max=Math.max(1,...values)*1.08, min=Math.min(...values)*0.75;
  const w=Math.max(60,el.clientWidth-6), h=72;
  const xy=values.map((n,i)=>[3+i*w/(values.length-1),h-(n-min)/(max-min)*(h-4)]);
  let curve="M"+xy[0].join(" ");
  for (let i=1;i<xy.length;i++) {
    const [x,y]=xy[i], [px,py]=xy[i-1], d=(x-px)*.36;
    curve+=" C"+(px+d)+" "+py+" "+(x-d)+" "+y+" "+x+" "+y;
  }
  const circles=xy.map(([x,y],i)=>{
    const t=points[i], focus=t.id===activeTurn()?.id;
    return '<circle cx="'+x+'" cy="'+y+'" r="'+(focus?4.3:2.8)+'" fill="'+(focus?"#099971":"white")+'" stroke="'+(focus?"white":"#099971")+'" stroke-width="1.7"/>'+
      '<circle class="plotHit" data-turn="'+esc(t.id)+'" data-hint="'+clock(t.updated,true)+' · '+speedText(t)+' tok/s" cx="'+x+'" cy="'+y+'" r="10" fill="transparent"/>';
  }).join("");
  const line='<svg viewBox="0 0 '+(w+6)+' 78" preserveAspectRatio="none" class="graph" role="img" aria-label="最近 '+points.length+' 轮平均输出速度趋势">'+
    '<defs><linearGradient id="shade" x1="0" y1="0" x2="0" y2="1"><stop stop-color="#36bf94" stop-opacity=".24"/><stop offset="1" stop-color="#36bf94" stop-opacity=".01"/></linearGradient></defs>'+
    [10,42,74].map(y=>'<path stroke="#e3ece8" stroke-dasharray="3 4" d="M0 '+y+'h'+(w+6)+'"/>').join("")+
    '<path d="'+curve+' L'+(w+3)+' 78H3Z" fill="url(#shade)"/><path d="'+curve+'" fill="none" stroke="#0a9f76" stroke-width="2.25"/>'+circles+'</svg>';
  setHTML(el,line+'<div class="legend"><span>近 '+points.length+' 轮速度</span><span class="last">最新</span></div><span class="plotTip" hidden></span>');
}
function primary() {
  const t=activeTurn(), status=t?.status;
  $("pick").disabled=!t;
  $("pick").title=t?"切换轮次 · "+t.name:"没有可选轮次";
  $("subject").textContent=t?t.name:"暂无匹配的用量记录";
  $("activeState").className="state "+(status||"");
  $("activeState").textContent=statusName[status]||"";
  $("activeState").hidden=!t;
  $("focusedModel").textContent=t?modelName(t.model)+" · "+clock(t.start,true)+" 开始":"";
  $("follow").hidden=!selection;
  $("responses").textContent=t?fmt(t.responses)+" 次":"—";
  if (t?.responses) {
    setCount("roundTotal",t.total,"tokens");setCount("roundOut",t.output,"tokens");
  } else for (const id of ["roundTotal","roundOut"]) {$(id).textContent="—";$(id).title="";}
  chart();
  tick();
}
function tick() {
  const t=activeTurn();
  const seconds=t?t.seconds+(t.status==="running"&&!failed?(performance.now()-snapshotAt)/1000:0):0;
  $("elapsed").textContent=t?duration(seconds):"—";
  const speed=t?.responses&&seconds>0?t.output/seconds:null;
  $("speed").textContent=speed==null?"—":speed.toFixed(1);
  const recent=turns.filter(r=>r.status==="done"&&r.id!==t?.id&&speedOf(r)!=null).slice(0,10);
  let compare=t?"完成更多轮次后显示对比":"暂无可比较轮次";
  if (recent.length) {
    const average=recent.reduce((n,r)=>n+speedOf(r),0)/recent.length;
    const change=average && speed!=null ? (speed/average-1)*100 : null;
    compare="近 "+recent.length+" 轮平均 <b>"+average.toFixed(1)+" tok/s</b>";
    if (change!=null) compare+='<span class="trend '+(change<0?"down":"")+'">'+(change<0?"↓":change>0?"↑":"")+" "+Math.abs(change).toFixed(1)+"%</span>";
  }
  setHTML($("compare"),compare);
}

function groupModels() {
  const totals=new Map();
  for (const t of turns) {
    for (const p of t.parts) {
      if (!totals.has(p.model)) totals.set(p.model,{name:modelName(p.model),model:p.model,ids:new Set(),parts:[]});
      const row=totals.get(p.model);
      row.ids.add(t.session);row.parts.push(p);
    }
  }
  return [...totals.values()].map(r=>({...r,...sum(r.parts),count:r.ids.size}));
}
const columns=[
  ["name","项目 / 对话",""],["effort","推理强度","effort"],["updated","最近更新","updated"],
  ["count","轮次","count"],["responses","响应次数","responses"],["output","输出 tokens",""],
  ["total","总用量","sum"],["seconds","用时","elapsed"],["rate","速度 tok/s","rate"]
];
const modelColumns=[
  ["name","模型",""],["count","会话数","count"],["responses","响应次数","responses"],
  ["input","输入",""],["output","输出",""],["ratio","缓存命中率","modelShare"],["total","总用量",""]
];
function order(r,k) {
  if(k==="rate") return speedOf(r)??-1;
  if(k==="ratio") return r.input?r.cached/r.input:-1;
  return r[k]??"";
}
function value(r,key,all) {
  if (key==="name") {
    if (view==="models"){
      const percentText=percent(r.total,all);
      return '<div class="title">'+esc(r.name)+'</div><div class="share" title="占总量 '+percentText+'"><svg aria-hidden="true"><rect width="100%" height="4" fill="#ecf0ef" rx="2"/><rect width="'+(all?r.total/all*100:0)+'%" height="4" rx="2" fill="#1faa85"/></svg></div>';
    }
    const status=statusName[r.status];
    return '<div class="title" title="'+esc(r.name)+'">'+(r.status==="running"?'<i class="dot" aria-label="进行中"></i>':"")+esc(r.name)+'</div>'+
      '<div class="meta">'+esc(modelName(r.model))+(r.models.length>1?" 等 "+r.models.length+" 个模型":"")+
      (r.agent?'<span class="tag">子任务</span>':"")+(["idle","aborted"].includes(r.status)?" · "+status:"")+
      (r.canSwitch&&r.currentModel!==r.model?" · 下次 "+esc(modelName(r.currentModel)):"")+"</div>";
  }
  if (key==="updated") return clock(r.updated);
  if (key==="rate") return speedText(r);
  if (key==="ratio") return percent(r.cached,r.input);
  if (key==="effort") return esc(effortName[r.effort] || r.effort || "—");
  if (key==="seconds") return duration(r.seconds);
  if (key==="responses"||key==="count") return fmt(r[key]);
  return precise(r[key]);
}
function table() {
  const byModel=view==="models", cols=byModel?modelColumns:columns;
  const key=sorting||(byModel?"total":"updated");
  const source=byModel?groupModels():rows;
  const query=$("search").value.trim().toLowerCase();
  const matched=source.filter(r=>(view!=="active"||r.status==="running")&&
      ((r.project||"")+" "+r.name+" "+(r.models?.join(" ")||r.model)).toLowerCase().includes(query));
  const isTree=view==="recent"||view==="active";
  const mains=matched.filter(r=>!r.agent);
  const shown=isTree&&$("mainOnly").checked?mains:matched;
  $("nameStrip").hidden=!isTree;
  $("threadCounts").textContent=mains.length+" 个主对话 · "+(matched.length-mains.length)+" 个子任务";
  shown.sort((a,b)=>{
    const left=order(a,key),right=order(b,key);
    return direction*(typeof left==="string"?left.localeCompare(right,"zh-CN"):left-right);
  });
  const active=activeTurn()?.session;
  const headers=cols.map(([k,title,css])=>'<th class="'+css+'" scope="col"'+(key===k?' aria-sort="'+(direction>0?"ascending":"descending")+'"':"")+'><button data-sort="'+k+'">'+title+(key===k?(direction>0?" ↑":" ↓"):"")+'</button></th>').join("");
  const total=sum(turns).total;
  $("expandAll").hidden=byModel||view==="analysis";
  if (view==="analysis") {
    renderAnalysis(shown,query);
    showEmpty(shown.length,query);
    return;
  }
  const list=byModel?shown.map(r=>{
    const attr=byModel?'data-model="'+esc(r.model)+'"':'data-session="'+esc(r.session)+'"';
    const selected=!byModel&&active===r.session;
    return '<tr tabindex="0" data-key '+attr+' class="'+(selected?"selected":"")+'">'+
      cols.map(([k,,css])=>'<td class="'+css+'">'+value(r,k,total)+'</td>').join("")+
      '<td class="arrow"><svg><use href="#i-right"/></svg></td></tr>';
  }).join(""):treeTable(shown,cols,key,direction,active,total,query);
  const focus=document.activeElement;
  const index=focus?.closest("#table")?[...$("table").querySelectorAll("button,tr[data-key]")].indexOf(focus):-1;
  setHTML($("table"),'<table aria-label="'+(byModel?"模型用量":"会话用量")+'"><thead><tr>'+headers+'<th class="arrow"></th></tr></thead><tbody>'+list+'</tbody></table>');
  if (index>=0&&!focus.isConnected) $("table").querySelectorAll("button,tr[data-key]")[index]?.focus({preventScroll:true});
  showEmpty(shown.length,query);
}
function showEmpty(count,query) {
  $("empty").hidden=Boolean(count);
  if (!count) {
    const filtered=query||model||tier!=="all"||((view==="recent"||view==="active")&&$("mainOnly").checked);
    const msg=filtered?"没有符合筛选条件的记录":view==="active"?"当前没有进行中的会话":"这一天没有可用的本机记录";
    const act=filtered?"清除筛选":view==="active"?"查看最近会话":dateChoice?"回到今天":"";
    $("empty").innerHTML=msg+(act?'<button id="reset">'+act+'</button>':"");
  }
}
function showRounds(key="") {
  const options=turns.filter(t=>!key||key===t.session);
  $("roundTitle").textContent=key?options[0]?.name:"选择轮次";
  $("roundNote").textContent="共 "+options.length+" 轮 · 选择一轮查看输出速度与用量";
  const current=activeTurn()?.id;
  $("roundList").innerHTML=options.map(t=>
    '<button class="turnEntry '+(t.id===current?"chosen":"")+'" data-turn="'+esc(t.id)+'">'+
    '<strong class="truncate">'+clock(t.start)+(key?" · "+esc(modelName(t.model)):" · "+esc(t.name))+'</strong>'+
    '<span>'+speedText(t)+' tok/s</span><small class="truncate">'+statusName[t.status]+' · '+duration(t.seconds)+' · '+t.responses+
    ' 次响应 · 输出 '+fmt(t.output)+'</small><small>'+compact(t.total)+' tokens</small></button>').join("");
  if (!$("rounds").open) $("rounds").showModal();
}
function render() {
  reflectNameMask();
  $("mask").setAttribute("aria-pressed",String(mask));
  $("mask").title=mask?"显示会话名称":"隐藏会话名称";
  $("mask").setAttribute("aria-label",$("mask").title);
  $("mask").querySelector("use").setAttribute("href",mask?"#i-mask":"#i-eye");
  if (!data) return;
  choices(); aggregate();
  if (selection&&!turns.some(t=>t.id===selection)) selection="";
  daily(); primary(); table(); renderInsights(); renderRecommendations();
}
function resetChoice() {selection=""; sorting="";direction=-1;}
function selectView(mode) {
  view=mode;sorting="";direction=-1;
  document.querySelectorAll("[data-view]").forEach(b=>b.setAttribute("aria-pressed",String(b.dataset.view===mode)));
  $("search").placeholder=mode==="models"?"搜索模型":"搜索项目、对话或模型";
  $("search").value="";$("search").closest("label").classList.remove("has-text");
  if (data) table();
}
function selectTurn(id) {
  selection=id;
  $("rounds").close();
  render();
  window.scrollTo({top:0,behavior:"instant"});
}
let seq=0, pending=false, rankSpan=7, retryHistory;
async function load(force=false) {
  if (pending&&!force) return;
  clearTimeout(retryHistory);
  const order=++seq;
  pending=true;
  if (force||!data) $("refresh").classList.add("busy");
  try {
    const response=await fetch("/api/usage?span="+rankSpan+(dateChoice?"&day="+dateChoice:""),{
      headers:{"X-Codex-Dashboard":"1"},cache:"no-store",signal:AbortSignal.timeout(30000)
    });
    if (!response.ok) throw Error(response.status);
    const snap=await response.json();
    if (order!==seq) return;
    if (data&&data.day!==snap.day) {resetChoice();$("rounds").close();}
    data=snap;failed=false;snapshotAt=performance.now();
    $("date").value=data.day;
    $("date").max=data.today;
    $("prev").disabled=data.day<=$("date").min;
    $("next").disabled=data.day>=data.today;
    $("dateText").textContent=(data.day===data.today?"今天 ":"")+(data.day.slice(0,4)===data.today.slice(0,4)?data.day.slice(5):data.day).replaceAll("-","/");
    $("fresh").textContent=clock(data.now)+" 更新";
    $("live").textContent=!data.available?"缺少记录":data.day===data.today?"监听中":"历史记录";
    $("live").classList.toggle("off",!data.available);
    $("notice").hidden=data.available&&!data.skipped&&data.saving;
    $("notice").textContent=!data.available?"未找到本机 Codex 会话目录，请检查 CODEX_HOME。":data.skipped?"有 "+fmt(data.skipped)+" 个文件或事件读取失败，当前统计可能不完整。":"";
    if (!data.saving) $("notice").textContent="提醒状态保存失败，请检查看板文件夹的写入权限。";
    render();
    if (snap.stats.pending) retryHistory=setTimeout(()=>{if(!document.hidden)load();},1200);
  } catch (err) {
    if (order!==seq) return;
    failed=true;
    console.warn("Dashboard refresh failed",err);
    $("live").textContent="已断开";$("live").classList.add("off");
    $("notice").hidden=false;
    $("notice").textContent="未能更新本机记录。"+(data?"当前保留上一次结果。":"")+"正在重试，若服务已停止请双击「启动看板.cmd」。";
    if (data) {renderHealth();renderRecommendations();}
    if (!data) $("empty").textContent="等待本地服务连接…";
  } finally {
    if (order===seq) {pending=false;$("refresh").classList.remove("busy");}
  }
}

function goDay(next) {
  if (!next||next>localDate()||next<$("date").min) return;
  dateChoice=next===localDate()?"":next;
  $("live").textContent="读取中";
  load(true);
}
function shift(n) {
  const d=new Date((dateChoice||localDate())+"T12:00:00");
  d.setDate(d.getDate()+n);
  goDay(localDate(d));
}
$("dateBtn").onclick=()=>{try{$("date").showPicker();} catch {$("date").click();}};
$("date").onchange=e=>goDay(e.target.value);
$("prev").onclick=()=>shift(-1);
$("next").onclick=()=>shift(1);
$("refresh").onclick=()=>load(true);
$("mask").onclick=()=>{
  if(applying)return;
  if(recPanel.open&&$("recommendQuery").value.trim()){
    retainChoices(recRows,choicesShown,ignored);
    $("recommendNotice").textContent="已清空搜索，仅保留此前勾选的对话。";
  }
  mask=!mask;localStorage.setItem("mask",mask?"yes":"no");
  $("recommendQuery").value="";
  $("nameQuery").value="";
  $("roundList").replaceChildren();$("roundTitle").textContent="";
  $("switchName").textContent="";
  $("search").value="";$("search").closest("label").classList.remove("has-text");
  render();
};
$("tiers").onclick=e=>{
  const b=e.target.closest("[data-tier]");
  if(b){tier=b.dataset.tier;resetChoice();render();}
};
$("model").onchange=e=>{model=e.target.value;resetChoice();render();};
$("search").oninput=e=>{e.target.closest("label").classList.toggle("has-text",!!e.target.value);if(data)table();};
$("pick").onclick=()=>showRounds();
$("follow").onclick=()=>selectTurn("");
$("roundList").onclick=e=>{const b=e.target.closest("[data-turn]");if(b)selectTurn(b.dataset.turn);};
$("plot").onclick=e=>{if(e.target.dataset.turn)selectTurn(e.target.dataset.turn);};
$("plot").onpointerover=e=>{
  const tip=$("plot").querySelector(".plotTip");
  if(!tip)return;
  const hint=e.target.dataset.hint;
  tip.hidden=!hint;
  if(hint){
    tip.textContent=hint;
    const x=e.target.getBoundingClientRect().left-$("plot").getBoundingClientRect().left+10;
    tip.style.left=Math.max(40,Math.min(x,$("plot").clientWidth-43))+"px";
  }
};
$("plot").onpointerleave=()=>{const el=$("plot").querySelector(".plotTip");if(el)el.hidden=true;};
for(const b of document.querySelectorAll("[data-view]")) b.onclick=()=>selectView(b.dataset.view);
for(const b of document.querySelectorAll(".info")) b.onclick=()=>$("help").showModal();
for(const b of document.querySelectorAll(".close")) b.onclick=()=>b.closest("dialog").close();
for(const dialog of document.querySelectorAll("dialog")) dialog.onclick=e=>{if(e.target===dialog)dialog.close();};
$("table").onclick=e=>{
  if(e.target.closest("[data-name-action]"))return;
  const inspect=e.target.closest("[data-inspect]");
  if(inspect){showRounds(inspect.dataset.inspect);return;}
  const project=e.target.closest("[data-project-id]");
  if(project){
    const id=project.dataset.projectId;
    const item=rows.find(r=>r.projectKey===id);
    if(!item)return;
    selectView("recent");
    $("search").value=item.project;
    $("search").closest("label").classList.add("has-text");
    branchOverrides.set("p_"+id,{open:true,query:item.project.toLowerCase()});
    table();
    const node=[...$("table").querySelectorAll(".tree-project")].find(r=>r.dataset.branch==="p_"+id);
    node?.focus({preventScroll:true});
    node?.scrollIntoView({block:"center"});
    return;
  }
  const switcher=e.target.closest("[data-switch]");
  if (switcher) {openModelDialog(switcher.dataset.switch);return;}
  const sort=e.target.closest("[data-sort]")?.dataset.sort;
  if(sort){
    const old=sorting||(view==="models"?"total":"updated");
    direction=old===sort?-direction:(sort==="name"?1:-1);sorting=sort;table();return;
  }
  const row=e.target.closest("[data-key]");
  if(!row)return;
  if (row.dataset.branch) {toggleBranch(row.dataset.branch);return;}
  if (row.dataset.turn) {selectTurn(row.dataset.turn);return;}
  if(row.dataset.model){
    model=row.dataset.model;resetChoice();selectView("recent");render();
    window.scrollTo({top:0,behavior:"instant"});
  } else showRounds(row.dataset.session);
};
$("table").onkeydown=e=>{
  if((e.key==="Enter"||e.key===" ")&&e.target.matches("tr[data-key]")){e.preventDefault();e.target.click();}
};
$("empty").onclick=e=>{
  if(e.target.id!=="reset")return;
  if(tier!=="all"||model||$("search").value||$("mainOnly").checked){
    $("mainOnly").checked=false;tier="all";model="";resetChoice();selectView(view);render();
  } else if(view==="active")selectView("recent");else goDay(localDate());
};
window.addEventListener("resize",()=>{if(data)chart();});
document.addEventListener("visibilitychange",()=>{if(!document.hidden)load();});
setInterval(()=>{if(data&&!failed){tick();resetClock();}},1000);
setInterval(()=>{if(!document.hidden)load();},5000);
document.addEventListener("DOMContentLoaded",()=>{render();load();});
