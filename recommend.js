"use strict";

// Keep decisions local, deterministic and explainable. Never use total token count as a proxy for difficulty.
function modelAdvice(name,project,mode,available){
  const astra="gpt-6.3-astra", sol="gpt-6.2-sol", terra="gpt-6.1-terra", luna="gpt-6-luna";
  const quality=mode==="quality", save=mode==="save";
  const pick=(model,effort,reason)=>available.includes(model)?{model,effort,reason}:
    {reason:"建议模型不在当前列表中，暂时保留原设置。"};
  const title=(name||"").trim();
  if(!title||/^(?:会话 [a-f0-9]+|新对话|新建对话|未命名(?:对话.*)?|new (?:chat|thread)|untitled)$/i.test(title))
    return {reason:"缺少明确的对话名称，暂时保留原设置。"};
  if(/删除|清理|清空|格式化磁盘|全盘|覆盖|迁移|生产环境|上线|回滚|发布|权限|安全审计|支付|财务|医疗|合同|deploy|delete|migration|production|security/i.test(title+" "+project))
    return pick(astra,quality?"xhigh":"high","涉及重要操作或数据，优先核对影响范围。");
  if(/架构|重构|疑难|故障|根因|跨服务|跨系统|并发|事故|排障|debug|refactor|root cause|architecture/i.test(title))
    return pick(astra,"xhigh","需要跨步骤推理和验证，保留较高强度。");
  if(/简单分类|归类|分类整理|批量重命名|去重|提取字段|格式转换|转成表格|结构化摘录|categorize|deduplicate/i.test(title))
    return quality?pick(sol,"high","重复整理任务，优先核对分类和例外。"):
      pick(luna,"high","分类和格式处理有明确规则，适合轻量模型。");
  if(/截图|看图|识图|界面识别|视觉检查|浏览器操作|桌面操作|操作网页|screenshot|computer use/i.test(title))
    return pick(terra,quality?"high":"medium","需要辨认画面或操作界面，优先视觉理解。");
  if(/看板|系统开发|开发系统|方案设计|深度分析|分析.*数据|数据分析|策略|分镜|创意|剧本|脚本策划|ppt|演示文稿|dashboard|research/i.test(title))
    return pick(astra,quality?"xhigh":"high","需要整合多项约束并检查结果，优先保留分析能力。");
  if(/代码|编程|进度|测试|接口|修复|调试|开发|脚本|bug|api\b|code|unit test/i.test(title))
    return pick(quality?astra:sol,save?"medium":"high","日常代码与进度核对，兼顾执行和复查。");
  if(/文章|写作|改写|文案|周报|总结|摘要|翻译|润色|计划|笔记|邮件|学习|draft|summary|translate/i.test(title))
    return pick(quality?astra:sol,quality?"high":save?"low":"medium","写作与资料整理，按所选策略分配推理强度。");
  if(/视频制作|视频剪辑|动画项目|软件开发|工程开发/i.test(project))
    return pick(astra,"high","项目涉及多环节交付，建议保留较强推理。");
  return {reason:"名称不足以判断任务难度，建议保留原设置。"};
}

function recommendationRows(index,snapshot,mode,offline){
  const main=s=>!s.agent&&!s.parent&&!s.archived&&s.currentModel!=="codex-auto-review";
  const day=new Map(snapshot.sessions.map(s=>[s.key,s]));
  const entries=index??[...day.values()];
  const result=[];
  for(const info of entries){
    const s=day.get(info.key);
    if(!main(info)||(s&&!main(s)))continue;
    const turn=s?.turns.at(-1);
    const running=turn?.status==="running";
    const ready=!!(s?.canSwitch&&s.ticket&&!running&&!offline);
    const currentModel=s?.currentModel||info.currentModel;
    const effort=s?.currentEffort||info.effort||turn?.parts.at(-1)?.effort;
    const name=info.name||s?.name||"";
    const advice=modelAdvice(name,info.project,mode,snapshot.models);
    result.push({...info,name:name||"会话 "+info.key.slice(-4).toUpperCase(),
      ticket:ready&&s.currentEffort?s.ticket:null,
      currentModel,effort,ready,running,day:!!s,advice,updated:turn?.updated??info.updated});
  }
  return result.sort((a,b)=>Number(b.day)-Number(a.day)||b.updated-a.updated);
}

// Freeze the exact choices and single-use tickets visible when the user clicks.
function batchChoices(rows){
  return rows.filter(r=>r.ready&&r.ticket&&r.advice.model&&r.advice.effort&&
    (r.currentModel!==r.advice.model||r.effort!==r.advice.effort));
}
function unchangedTarget(r,snapshot){
  const s=snapshot.sessions.find(item=>item.key===r.key);
  return !!(s&&s.ticket&&s.canSwitch&&!s.agent&&!s.parent&&!s.archived&&
    s.currentModel===r.currentModel&&s.currentEffort===r.effort&&
    s.turns.at(-1)?.status!=="running"&&snapshot.models.includes(r.advice.model));
}
async function runChoices(plan,allowed,send,record){
  for(const r of plan){
    if(!allowed(r)){
      record(r,"skip","未执行，已停止或会话状态发生变化。");
      continue;
    }
    const {model,effort}=r.advice;
    try{
      const result=await send("model",{ticket:r.ticket,model,effort,confirm:true});
      if(result.ok&&result.model===model&&result.effort===effort){
        record(r,"ok","已回读核实模型和推理强度。");
      }else record(r,"fail",result.error||"返回设置与预期不符，请刷新核对。");
    }catch{record(r,"fail","无法确认结果，请刷新核对。");}
  }
}
let recIndex, recScope="all", recRows=[], recRequest;
let choicesShown=[], applying=false, stopRequested=false;
const ignored=new Set(), outcomes=new Map();
function batchSummary(){
  const picked=choicesShown.filter(r=>!ignored.has(r.key));
  const models=picked.filter(r=>r.currentModel!==r.advice.model).length;
  const all=$("batchAll");
  all.checked=!!picked.length&&picked.length===choicesShown.length;
  all.indeterminate=!!picked.length&&!all.checked;
  all.disabled=applying||!choicesShown.length;
  $("batchApply").textContent="一键切换"+(picked.length?" "+picked.length+" 个":"");
  $("batchApply").disabled=applying||!picked.length||failed;
  $("batchApply").hidden=applying;
  $("batchStop").hidden=!applying;
  $("batchStop").disabled=stopRequested;
  const results=[...outcomes.values()];
  const count=kind=>results.filter(r=>r.kind===kind).length;
  const summary="已切换 "+count("ok")+" · 跳过 "+count("skip")+" · 未确认 "+count("fail");
  $("batchInfo").textContent=applying?"已处理 "+outcomes.size+" / "+picked.length+"　"+summary:
    outcomes.size?summary:choicesShown.length?"换模型 "+models+" 个 · 仅调强度 "+(picked.length-models)+" 个":"当前范围没有可调整项";
}
function clearBatch(){
  choicesShown=[];ignored.clear();outcomes.clear();stopRequested=false;
}
function retainChoices(rows,shown,excluded){
  const visible=new Set(shown.map(r=>r.key));
  for(const row of rows)if(!visible.has(row.key))excluded.add(row.key);
}
function toggleBatchControls(busy){
  for(const el of recPanel.querySelectorAll("#recommendMode,#recommendQuery,#recommendScopes button,.recAction button,[data-batch],[data-name-action],[data-mask-names],[data-manage-names]"))el.disabled=busy;
}
$("batchAll").onchange=()=>{
  if(applying)return;
  for(const input of $("recommendList").querySelectorAll("[data-batch]")){
    input.checked=$("batchAll").checked;
    if(input.checked)ignored.delete(input.dataset.batch);else ignored.add(input.dataset.batch);
  }
  batchSummary();
};
$("recommendList").onchange=e=>{
  if(applying||!e.target.matches("[data-batch]"))return;
  const key=e.target.dataset.batch;
  if(e.target.checked)ignored.delete(key);else ignored.add(key);
  batchSummary();
};
$("batchStop").onclick=()=>{stopRequested=true;$("batchStop").disabled=true;};
$("batchApply").onclick=async()=>{
  if(applying||failed||!recPanel.open||$("batchApply").disabled)return;
  const checked=new Set([...$("recommendList").querySelectorAll("[data-batch]:checked")].map(input=>input.dataset.batch));
  const plan=choicesShown.filter(r=>checked.has(r.key)&&!ignored.has(r.key)), day=data.day;
  if(!plan.length)return;
  applying=true;stopRequested=false;outcomes.clear();
  toggleBatchControls(true);
  batchSummary();
  try{
    await load(true);
    await runChoices(plan,r=>!stopRequested&&recPanel.open&&!failed&&day===data.day&&unchangedTarget(r,data),
      post,(r,kind,text)=>{
        outcomes.set(r.key,{kind,text});
        if(recPanel.open)batchSummary();
      });
    await load(true);
  }finally{
    applying=false;
    toggleBatchControls(false);
    if(!recPanel.open){
      const done=[...outcomes.values()].filter(x=>x.kind==="ok").length;
      announce("批量切换已结束，已核实 "+done+" / "+plan.length+" 个。其余未执行或未确认。");
      clearBatch();
    }
    renderRecommendations();
  }
};
let openRecommendationLink=new URLSearchParams(location.search).get("recommend")==="1";
const recPanel=$("recommendPanel");
function renderRecommendations(){
  $("recommend").disabled=!data||applying;
  if(applying)return;
  if(data&&openRecommendationLink){
    openRecommendationLink=false;
    $("recommend").click();
  }
  if(!recPanel.open||recIndex===undefined)return;
  $("recNote").textContent=data.switchEnabled?
    "根据本机对话名和项目名给出建议。请先核对勾选范围、目标模型和推理强度。":
    "仅预览建议，依据本机对话名和项目名。若要修改设置，请停止服务并加 --allow-switch 重新启动。";
  $("recFoot").hidden=!data.switchEnabled;
  if(!data.switchEnabled&&recScope==="ready")recScope="all";
  recRows=recommendationRows(recIndex,data,$("recommendMode").value,failed);
  const scopes={all:recRows,day:recRows.filter(r=>r.day),ready:recRows.filter(r=>r.ready)};
  const labels={all:"全部",day:data.day===data.today?"今天":data.day.slice(5).replace("-","/"),ready:"可切换"};
  for(const b of $("recommendScopes").children){
    const key=b.dataset.scope;
    b.hidden=key==="ready"&&!data.switchEnabled;
    b.textContent=labels[key]+" "+scopes[key].length;
    b.setAttribute("aria-pressed",String(recScope===key));
  }
  const query=$("recommendQuery").value.trim().toLowerCase();
  const visible=scopes[recScope].filter(r=>!query||
    [label(r),projectLabel(r),r.currentModel,r.advice.model].join(" ").toLowerCase().includes(query));
  choicesShown=batchChoices(visible).filter(r=>!outcomes.has(r.key));
  const selectable=new Set(choicesShown.map(r=>r.key));
  $("batchBar").hidden=!data.switchEnabled;
  batchSummary();
  const changes=visible.filter(r=>r.advice.model&&r.advice.model!==r.currentModel).length;
  const note=failed?"看板已断开，仅供参考。":recIndex===null?"索引不可用，仅显示所选日主对话。":
    "本机未归档主对话 · "+data.day.slice(5).replace("-","/")+" 有记录的优先";
  $("recommendInfo").textContent=note+"　共 "+visible.length+" 个，建议换模型 "+changes+" 个";
  const choice=(m,e)=>esc((m?modelName(m).replace(/^GPT-/,""):"未记录模型")+(e?" · "+(effortName[e]||e):""));
  const html=visible.map(r=>{
    const a=r.advice, name=esc(label(r)), project=esc(projectLabel(r));
    const same=a.model===r.currentModel, change=a.model&&!same;
    const result=outcomes.get(r.key);
    const action=result?'<span class="batchResult '+result.kind+'">'+({ok:"已切换",skip:"已跳过",fail:"未确认"})[result.kind]+'</span>':
      r.ready?'<button data-rec-key="'+esc(r.key)+'" aria-label="'+(change?"切换模型":"模型设置")+' · '+name+'">'+(change?"切换模型":"模型设置")+'</button>':
      '<span>'+(failed?"已断开":!data.switchEnabled?"仅建议":r.running?"进行中":r.day?"不可切换":"仅建议")+'</span>';
    const checkbox=selectable.has(r.key)?'<input type="checkbox" data-batch="'+esc(r.key)+'" aria-label="切换 '+name+'" '+(!ignored.has(r.key)?"checked":"")+'>':"";
    const target=!a.model?"保留原设置":same&&r.effort===a.effort?"维持当前设置":choice(a.model,a.effort);
    return '<article class="recRow"><div class="recIdentity">'+checkbox+'<div><b class="recName" title="'+name+'">'+name+'</b>'+
      '<small class="recName" title="'+project+'">'+project+'</small>'+threadControls(r)+'</div></div>'+
      '<div><div class="recPair"><span>'+choice(r.currentModel,r.effort)+'</span><span aria-hidden="true">→</span>'+
      '<b class="'+(a.model?"suggested":"")+'">'+target+'</b></div><small>'+esc(result?.text||a.reason)+'</small></div>'+
      '<div class="recAction">'+action+'</div></article>';
  }).join("");
  setHTML($("recommendList"),html||'<p class="recEmpty">'+(query?"未找到匹配的对话":recScope==="ready"?"所选日暂无可切换的主对话":"暂无可推荐的主对话")+'</p>');
}

$("recommend").onclick=async()=>{
  if(applying)return;
  $("recommendNotice").textContent="";
  clearBatch();
  $("batchBar").hidden=true;
  recScope="all";recIndex=undefined;
  $("recommendQuery").value="";
  $("recommendInfo").textContent="正在读取本机主对话…";
  $("recommendScopes").hidden=true;
  setHTML($("recommendList"),"");
  recPanel.showModal();
  const request=recRequest=new AbortController();
  const timeout=setTimeout(()=>request.abort(),5000);
  let index=null;
  try{
    const res=await fetch("/api/session-index",{headers:{"X-Codex-Dashboard":"1"},cache:"no-store",signal:request.signal});
    if(res.ok)index=await res.json();
  }catch{/* The selected day's snapshot is still useful without an index. */}
  finally{clearTimeout(timeout);}
  if(request!==recRequest||!recPanel.open)return;
  recIndex=Array.isArray(index)?index:null;
  $("recommendScopes").hidden=false;
  renderRecommendations();
  $("recommendList").scrollTop=0;
};
recPanel.addEventListener("close",()=>{
  if(applying)stopRequested=true;else clearBatch();
  recRequest?.abort();
  recIndex=undefined;recRows=[];recRequest=null;
  $("recommendQuery").value="";
  setHTML($("recommendList"),"");
});
$("recommendScopes").onclick=e=>{
  const b=e.target.closest("[data-scope]");
  if(b&&!applying){recScope=b.dataset.scope;renderRecommendations();$("recommendList").scrollTop=0;}
};
$("recommendQuery").oninput=$("recommendMode").onchange=e=>{
  if(applying)return;
  if(e.target===$("recommendMode"))outcomes.clear();
  renderRecommendations();
  $("recommendList").scrollTop=0;
};
$("recommendList").onclick=e=>{
  if(applying)return;
  const b=e.target.closest("[data-rec-key]");
  if(!b)return;
  const r=recRows.find(x=>x.key===b.dataset.recKey&&x.ready);
  if(r&&switchableSession(r.key)?.currentModel===r.currentModel)openModelDialog(r.key,r.advice);
};
