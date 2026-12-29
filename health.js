"use strict";

$("healthCard").onclick=()=>showDetail("health");
$("healthQuota").onclick=()=>showDetail("forecast");

// The comparator always covers all local sessions, independently of table filters.
function leadingUsage() {
  const groups=new Map();
  let session=null, project=null;
  for(const s of data.sessions){
    const t=sum(s.turns.flatMap(turn=>turn.parts));
    if(!t.total)continue;
    const uncached=Math.max(0,t.input-t.cached);
    if(!session||t.total>session.total)session={name:label(s),total:t.total,uncached};
    if(!groups.has(s.projectKey))groups.set(s.projectKey,{name:projectLabel(s),total:0,uncached:0});
    const row=groups.get(s.projectKey);
    row.total+=t.total;
    row.uncached+=uncached;
    if(!project||row.total>project.total)project=row;
  }
  return {project,session};
}

function healthDifference(n,points=false,margin=null){
  if(n==null)return "—";
  const rounded=Number(n.toFixed(points?2:1));
  if(margin!=null&&Math.abs(rounded)===margin&&Math.abs(n)>margin){
    return (n>0?"＞":"＜−")+margin+"%";
  }
  return (rounded>0?"+":"")+rounded+(points?" 点":"%");
}

function healthMetrics(h,today) {
  const header='<div><span>指标</span><span>'+(today?"今天":"当日")+'</span><span>同期中位数</span><span>变化</span></div>';
  const metrics=[["total","总用量"],["uncached","未缓存输入"],["output","输出"],["cacheRate","缓存率"],["responses","响应次数"]];
  return header+metrics.map(([key,name])=>{
    const a=h.current[key], b=h.median?.[key], rate=key==="cacheRate";
    const value=n=>n==null?"—":rate?n.toFixed(2)+"%":key==="responses"?nfmt.format(n):precise(n);
    const diff=a==null||b==null||!h.current.total?null:rate?a-b:b?(a-b)*100/b:null;
    return '<div><span>'+name+'</span><b>'+value(a)+'</b><span>'+value(b)+'</span><span>'+healthDifference(diff,rate,key==="total"?h.margin:null)+'</span></div>';
  }).join("");
}

function healthChart(h,today){
  const max=Math.max(1,...h.series.map(day=>day.total||0));
  const line=h.median?58*(1-h.median.total/max):null;
  return h.series.map(({day,total})=>{
    const current=day===data.day, height=total?Math.max(1,total*58/max):0;
    const when=current&&today?"今天":day.slice(5).replace("-","/");
    const legend=day+" · "+(total?fmt(total)+" tokens":"无可比用量");
    return '<div role="img" aria-label="'+legend+'" title="'+legend+'" class="'+(current?"selectedDay":"")+'"><span>'+(total?compact(total):"—")+'</span>'+
      '<svg aria-hidden="true" viewBox="0 0 48 60" preserveAspectRatio="none">'+
      '<rect x="10" y="'+(59-height)+'" width="28" height="'+height+'" rx="2.5" fill="currentColor"/>'+
      (line==null?"":'<path d="M0 '+(line+1)+'h48" stroke="#748c86" stroke-dasharray="3 3" stroke-width="1"/>')+
      '</svg><span>'+when+'</span></div>';
  }).join("");
}

function healthBudget(today){
  const q=data.quota, f=data.forecast;
  $("healthQuota").hidden=!today||failed;
  $("healthRisk").dataset.risk=f.risk;
  $("healthQuota").dataset.risk=f.risk;
  if(!today||failed){
    $("healthRisk").textContent="";
    $("healthAllowance").textContent=failed?"数据已断开":"按全天比较";
    return;
  }
  const risk={high:"额度高风险",medium:"额度临界",low:"额度低风险",empty:"额度已用尽",unknown:"额度风险待定"}[f.risk];
  $("healthRisk").textContent=risk;
  if(!q||q.stale||q.reset<=data.now||f.budget==null){
    $("healthAllowance").textContent="等待更新";
    setHTML($("healthAdvice"),"暂无有效额度样本，暂不计算预算。查看额度预测");
    return;
  }
  const daily=q.reset-q.at>=86400;
  const points=n=>n>0&&n<.01?"不足 0.01":Number(n.toFixed(2));
  $("healthAllowance").textContent=f.risk==="empty"?"等待重置":
    (daily?"日均预算 ":"每小时预算 ")+points(f.budget*(daily?24:1))+" 点";
  const allowance=daily?"平均每天 "+points(f.budget*24)+" 点，每小时 "+points(f.budget)+" 点":"平均每小时 "+points(f.budget)+" 点";
  const explanation=f.risk==="empty"?"等待新样本确认重置。":
    "用到重置的预算为"+allowance+"。"+(f.current?"当前每小时消耗 "+points(q.rate)+" 点。":"近期样本不足，暂不推算速度。");
  setHTML($("healthAdvice"),'<b>'+risk+' · 剩余 '+Number(q.left.toFixed(1))+'% · '+clock(q.at,true)+' 更新</b><span>'+explanation+'</span>');
}

function renderHealth(){
  const h=data.stats.health, today=data.day===data.today, pending=data.stats.pending;
  const states={normal:"正常",light:"节省",heavy:"偏高",empty:"暂无用量",insufficient:"样本不足"};
  const level=failed?"已断开":h?states[h.level]:pending?"汇总中":"数据不全";
  const change=failed?"上次记录 "+clock(data.now,true):!h?(pending?"正在读取历史":"等待完整记录"):
    h.change!=null?"较同期 "+healthDifference(h.change,false,h.margin):h.level==="empty"?"当日暂无记录":"仅 "+h.count+" 个可比日";
  $("healthCard").disabled=false;
  $("healthLevel").textContent=level;
  $("healthLevel").dataset.level=failed?"":h?.level||"";
  $("healthChange").textContent=(model||tier!=="all"?"全模型 · ":"")+change;
  $("healthScope").textContent="本机全部会话 · "+data.day+(today?" 截至 "+clock(data.now,true):" 全天");
  $("healthVerdict").textContent=(today?"今日":"当日")+"用量"+(h?.change!=null&&!failed?"":" · ")+level;
  $("healthDelta").textContent=h?.change!=null&&!failed?change:"";
  $("healthDelta").dataset.level=h?.level||"";
  $("healthContext").textContent=!h||failed?change:
    "前 7 天"+(today?"同时段":"全天")+"有 "+h.count+" 天可比。"+(h.median?"虚线为总用量中位数 "+compact(h.median.total)+"。":"至少需要 "+h.minDays+" 天。");
  setHTML($("healthChart"),h&&!failed?healthChart(h,today):"");
  setHTML($("healthMetrics"),h&&!failed?healthMetrics(h,today):"");
  healthBudget(today);
  const {project,session}=h?.current.total&&!failed?leadingUsage():{};
  $("healthLeader").textContent=project?.name||"";
  $("healthLeader").title=project?.name||"";
  $("healthShare").textContent=project?percent(project.total,h.current.total):"";
  $("healthLeader").parentElement.hidden=!project;
  function sourceRow(label,item){
    const prefix=mask?"":"<small>"+label+"</small>";
    return '<div><span class="truncate" title="'+esc(item.name)+'">'+prefix+esc(item.name)+'</span><b>'+precise(item.total)+'</b><span>'+percent(item.total,h.current.total)+'</span><span>'+precise(item.uncached)+'</span></div>';
  }
  setHTML($("healthSources"),project?'<div><span>用量最多</span><span>总量</span><span>占比</span><span>未缓存输入</span></div>'+
    sourceRow("项目",project)+sourceRow("会话",session):"");
  $("healthMethod").textContent=h&&!failed?
    "总量在同期中位数 ±"+h.margin+"% 内为正常，低于区间为节省，高于区间为偏高。仅比较有用量的时段，不受筛选影响。项目和会话分开比较。1 点为 1 个百分点，Token 占比不代表额度占比。":"";
}
