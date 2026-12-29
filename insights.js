"use strict";
let lastAlert=0, switchTarget=null;
const dateTime=ts=>{
  const d=new Date(ts*1000);
  return pad(d.getMonth()+1)+"/"+pad(d.getDate())+" "+clock(ts,true);
};
function resetClock() {
  if (!data?.quota) return;
  const left=data.quota.reset-Date.now()/1000;
  const days=Math.floor(left/86400);
  $("countdown").textContent=left<=0?"到期待确认":"还剩 "+(days?days+" 天 ":"")+duration(left%86400);
}
function renderInsights() {
  const q=data.quota, d=data.stats, history=data.alerts.history, settings=data.alerts.settings;
  const available=q&&q.reset>data.now;
  const windowText=q?(q.minutes%1440===0?q.minutes/1440+" 天":q.minutes%60===0?q.minutes/60+" 小时":q.minutes+" 分钟"):"";
  $("windowTitle").textContent=windowText+"额度剩余";
  $("remaining").textContent=available?Number(q.left.toFixed(1))+"%":"—";
  $("quotaBar").innerHTML='<svg><rect width="100%" height="4" fill="#e7eeec"/><rect width="'+(available?q.left:0)+'%" height="4" fill="#129c79"/></svg>';
  $("quotaSource").textContent=q?(q.stale?"上次记录 ":"已用 "+q.used+"% · ")+(q.stale?dateTime(q.at):clock(q.at,true)):"暂无额度样本";
  $("deadline").textContent=q?dateTime(q.reset):"—";
  $("bell").textContent=settings.notify?"提醒已开":"已静音";
  $("bell").classList.toggle("muted",!settings.notify);
  if (!q) $("countdown").textContent="查看重置记录";
  resetClock();
  const mode={official:"最近一次官方查询 "+dateTime(data.checkedAt)+"。每 10 分钟通过本机 Codex 查询额度，并结合最近会话。",local:"依据本机 Codex 会话更新，闲置期间可能延迟。",failed:"官方查询暂不可用，当前按本机记录更新。"};
  $("accountDetail").textContent=(q?"最近样本 "+dateTime(q.at)+"，已用 "+q.used+"%，计划重置 "+dateTime(q.reset)+"。":"")+
    mode[data.accountStatus]+"提醒仅在看板进程运行时生效。";
  $("paceTitle").textContent=data.day===data.today?"近 1 小时消耗":"当天最后 1 小时";
  $("burn").innerHTML=compact(d.hour)+"<small> tokens</small>";
  $("shortBurn").textContent=(data.day===data.today?"近":"最后 ")+"15 分钟 "+compact(d.quarter);
  $("paceDetail").textContent=data.day+" · "+$("paceTitle").textContent+" "+fmt(d.hour)+" tokens，折合每分钟 "+fmt(d.hour/60)+"。最近 15 分钟 "+fmt(d.quarter)+" tokens。按本机会话汇总，含缓存输入。";
  renderForecast(q);
  renderRank(d);
  renderHealth();
  $("resetTitle").textContent="重置历史 · "+history.length+" 次";
  setHTML($("history"),history.map(e=>'<div><span>'+dateTime(e.at)+'</span><span>'+esc(e.text)+'</span></div>').join("")||'<p class="caption">暂无已确认的重置记录</p>');
  const event=history[0];
  if (event&&lastAlert&&event.at>lastAlert&&settings.notify&&settings.flash&&(event.kind==="early"||settings.cycle)){
    announce(event.text);
  }
  lastAlert=event?.at||data.now;
}
function announce(text) {
  $("announcement").textContent=text;$("announcement").hidden=false;
  setTimeout(()=>{$("announcement").hidden=true;},12000);
}
async function post(action,payload) {
  const response=await fetch("/api/"+action,{method:"POST",headers:{"X-Codex-Dashboard":"1","Content-Type":"application/json"},body:JSON.stringify(payload),signal:AbortSignal.timeout(35000)});
  if(!response.ok) throw Error(response.status);
  return response.json();
}
const settingsLabels={notify:"启用重置提醒",toast:"Windows 通知",sound:"系统提示音",cycle:"正常到期也通知",flash:"页面高亮提示"};
function preferences() {
  if (!data) return;
  $("saved").textContent="提前重置默认提醒，正常到期默认只记入历史。";
  $("prefs").innerHTML=Object.entries(settingsLabels).map(([k,v])=>'<label><input type="checkbox" data-pref="'+k+'" '+(data.alerts.settings[k]?"checked":"")+'>'+v+'</label>').join("");
  $("alertPanel").showModal();
}
$("prefs").onchange=async e=>{
  const input=e.target;
  input.disabled=true;
  try {
    data.alerts=await post("alerts",{[input.dataset.pref]:input.checked});
    $("saved").textContent="提醒设置已保存。";renderInsights();
  } catch {
    input.checked=!input.checked;$("saved").textContent="保存失败，请重新打开设置。";
  } finally {input.disabled=false;}
};
for(const k of ["resetCard","quotaCard"]) $(k).onclick=preferences;
function showDetail(section){
  const panel=$("analysisPanel");
  $("healthPane").hidden=section!=="health";
  $("forecastPane").hidden=section!=="forecast";
  $("historyPane").hidden=section!=="history";
  for(const b of $("analysisTabs").children)b.setAttribute("aria-pressed",String(b.dataset.detail===section));
  if(!panel.open)panel.showModal();
  panel.scrollTop=0;
}
for(const k of ["estimateCard","rankCard","paceCard"]) $(k).onclick=()=>{if(data)showDetail(k==="rankCard"?"history":"forecast");};
$("analysisTabs").onclick=e=>{if(e.target.dataset.detail)showDetail(e.target.dataset.detail);};
$("rankSpans").onclick=e=>{
  if(!e.target.dataset.span)return;
  rankSpan=Number(e.target.dataset.span);
  $("ranking").scrollTop=0;
  renderRank(data.stats);
  load(true);
};
$("ranking").onclick=e=>{
  const row=e.target.closest("[data-date]");
  if(row){$("analysisPanel").close();goDay(row.dataset.date);}
};
function renderRank(d) {
  const scope=rankSpan?"近 "+rankSpan+" 天":"全部历史";
  $("rankTitle").textContent="本机"+scope+"排名";
  $("rankDay").textContent=data.day.replaceAll("-","/");
  for(const b of $("rankSpans").children)b.setAttribute("aria-pressed",String(Number(b.dataset.span)===rankSpan));
  const waiting=d.pending||d.span!==rankSpan;
  const rank=d.rank;
  const place=waiting?"汇总中…":rank?.position?"第 "+rank.position+" / "+rank.days+" 名":"当天暂无用量";
  const more=!waiting&&rank?.percentile!=null?"超过 "+Number(rank.percentile.toFixed(1))+"% 的其他用量日":"";
  $("position").textContent=place;
  $("rankHint").textContent=waiting?"历史记录加载中":more?"超过 "+rank.lower+" 天 · "+Number(rank.percentile.toFixed(1))+"%":"查看每日用量 ›";
  $("rankSummary").textContent=waiting?(d.pending?"正在后台读取 "+d.pending+" 份历史记录":"正在更新排名…"):
    place+(more?"　·　"+more+"（"+rank.lower+"/"+(rank.days-1)+" 天）":"");
  const list=waiting?[]:d.daily.filter(x=>x.total>0).sort((a,b)=>b.total-a.total);
  let pos=0;
  setHTML($("ranking"),list.map((r,i)=>{
    if(!i||list[i-1].total!==r.total)pos=i+1;
    return '<button type="button" data-date="'+r.day+'" class="rankRow '+(r.day===data.day?"thisDay":"")+'"><span>'+pos+'</span><span>'+r.day.replaceAll("-","/")+'</span><svg aria-hidden="true"><rect height="7" rx="3" width="'+(r.total/list[0].total*100)+'%" fill="currentColor"/></svg><b title="'+fmt(r.total)+' tokens">'+compact(r.total)+'</b></button>';
  }).join(""));
  $("rankFoot").textContent="截至所选日，"+scope+(waiting?"":"有 "+list.length+" 天用量记录")+"。用量相同并列，超越比例只比较其他有记录日。"+(data.day===data.today?"今天按当前累计计算。":"")+"点击日期回看当天。无官方全球排名数据。";
}

function renderForecast(q) {
  const f=data.forecast, history=data.validation, fresh=q&&!q.stale&&q.reset>data.now;
  const risk={high:"高风险",medium:"临界",low:"低风险",empty:"已用尽",unknown:""}[f.risk];
  const badge=$("riskBadge");
  badge.textContent=risk;
  badge.hidden=!risk;
  badge.dataset.risk=f.risk;
  const rate=n=>n==null?"—":Number(n.toFixed(2))+" 点/时";
  const outcome=t=>t>=q.reset?"可用至重置":"约 "+dateTime(t)+" 用尽";
  const missing=f.risk==="empty"?"额度已用尽":!fresh?"等待新样本":"样本不足";
  const current=f.current?outcome(f.current):missing;
  $("estimate").textContent=current;
  $("estimate").classList.toggle("warning",["high","empty"].includes(f.risk));
  $("slope").textContent=f.current?"当前 "+rate(q.rate):"查看额度情景 ›";
  $("forecastLead").textContent=fresh?"当前剩余 "+Number(q.left.toFixed(1))+"%  ·  "+dateTime(q.reset)+" 重置":"当前账号额度";
  $("forecastHeadline").textContent=f.current?(f.risk==="high"?"按当前速度，可能提前用尽":"按当前速度，可用至重置"):missing;
  $("confidence").textContent=({high:"可信度较高",medium:"可信度中等",low:"可信度较低",none:""})[f.confidence];
  $("budget").textContent=f.budget!=null?"按 "+clock(q.at,true)+" 样本计算，用到重置的每小时预算为 "+(f.budget>0&&f.budget<.01?"不足 0.01":Number(f.budget.toFixed(2)))+" 个百分点。":"样本过期或尚未确认重置，暂不推算预算。";
  const scenarios=[
    ["保持当前速度",f.current?q.rate:null,current],
    ["强度减半",f.half?q.rate/2:null,f.half?outcome(f.half):missing],
    ["近 7 天习惯",fresh?history?.habitRate:null,f.habit?outcome(f.habit):
      !history&&data.stats.pending?"读取中…":fresh&&history?.habitRate===0&&q.left?"可用至重置":fresh&&q.left?"样本不足":missing]
  ];
  setHTML($("scenarios"),scenarios.map(([label,pace,end])=>
    '<div class="scenario"><b>'+label+'</b><span>'+rate(pace)+'</span><strong>'+end+'</strong></div>').join(""));
  setHTML($("bands"),f.ranges.map(r=>{
    const range=r.low==null?"可回测次数不足 5 次":"参考范围 "+r.low.toFixed(1)+"% – "+r.high.toFixed(1)+"%";
    return '<div><small>'+r.hours+' 小时后预计剩余</small><b>'+r.left.toFixed(1)+'%</b><svg aria-hidden="true"><rect width="100%" height="5" fill="#deebe6"/><rect width="'+r.left+'%" height="5" fill="#109e7a"/></svg><small>'+range+'</small></div>';
  }).join(""));
  $("forecastDetail").textContent=(f.current?"当前速度依据最近 "+Math.round(q.period/60)+" 分钟的额度变化，假设强度持续不变。":"当前速度至少需同一周期内 3 次采样，覆盖 30 分钟，且近 3 小时消耗达到 2 个百分点。")+
    "预测使用账号额度变化，1 点表示 1 个百分点。";
  setHTML($("errors"),history?history.errors.map(e=>'<div><span>'+e.hours+' 小时平均绝对误差</span><b>'+(e.n?e.mae.toFixed(2)+' 个百分点':'暂无对照')+'</b><span>'+e.n+' 次</span></div>').join(""):"正在汇总近 7 天数据…");
}
$("expandAll").onclick=()=>toggleAllBranches();
function switchableSession(key){
  if(failed)return;
  return data.sessions.find(x=>x.key===key&&x.canSwitch&&x.ticket&&!x.agent&&!x.archived);
}
function openModelDialog(key,advice=null){
  const s=switchableSession(key);
  if(!s)return;
  switchTarget=s;
  $("switchName").textContent=label(s);
  $("previousModel").textContent="当前模型　"+modelName(s.currentModel);
  $("newModel").innerHTML='<option value="" disabled selected>选择目标模型</option>'+data.models.filter(m=>m!==s.currentModel).map(m=>'<option value="'+esc(m)+'">'+esc(modelName(m))+'</option>').join("");
  const recommended=advice?.model;
  if(recommended&&recommended!==s.currentModel&&data.models.includes(recommended))$("newModel").value=recommended;
  $("effortAdvice").hidden=!advice?.effort;
  $("effortAdvice").textContent=advice?.effort?"建议推理强度为"+effortName[advice.effort]+"。此处仅切换模型，推理强度请在 Codex 中调整。":"";
  $("switchStatus").textContent="";
  $("changeModel").disabled=!$("newModel").value;$("newModel").disabled=false;
  $("modelPanel").showModal();
}
$("newModel").onchange=()=>{$("changeModel").disabled=!$("newModel").value;$("effortAdvice").hidden=true;};
$("changeModel").onclick=async()=>{
  const original=switchTarget,m=$("newModel").value;
  if(!m||!original||!$("modelPanel").open||$("changeModel").disabled)return;
  const s=switchableSession(original.key);
  if(!s||s.currentModel!==original.currentModel||!data.models.includes(m)){
    $("switchStatus").textContent="会话状态或模型已变化，请关闭后重新选择。";
    $("changeModel").disabled=true;$("newModel").disabled=true;
    return;
  }
  $("changeModel").disabled=true;$("newModel").disabled=true;
  $("switchStatus").textContent="正在检查对话占用并回读设置…";
  let message;
  try {
    const result=await post("model",{ticket:original.ticket,model:m,confirm:true});
    message=result.ok?"已核实下一轮模型为 "+modelName(result.model):result.error;
  } catch {message="无法确认切换结果，请刷新后核对。";}
  if($("modelPanel").open&&switchTarget===original)$("switchStatus").textContent=message;
  else announce(message);
  load(true);
};
