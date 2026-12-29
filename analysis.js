"use strict";

function renderAnalysis(shown, query) {
  const target=$("table");
  if (!shown.length) {setHTML(target,"");return;}
  const projects=new Map(), models=new Map(), low=[], spikes=[];
  const start=new Date(data.day+"T00:00:00"), end=new Date(start);
  end.setDate(end.getDate()+1);
  const until=Math.min(data.now,end.getTime()/1000);
  const comparable=until-start.getTime()/1000>=1800;
  let total=0;
  for (const r of shown) {
    total+=r.total;
    if (!projects.has(r.projectKey)) {
      projects.set(r.projectKey,{key:r.projectKey,name:r.project,count:0,total:0,input:0,cached:0});
    }
    const project=projects.get(r.projectKey);
    project.count++;project.total+=r.total;project.input+=r.input;project.cached+=r.cached;
    if (r.responses>=3 && r.input>=10000 && r.cached<r.input*.5) low.push(r);

    let recent=0, prior=0;
    for (const t of r.group) {
      for (const p of t.parts) {
        recent+=p.recent||0;prior+=p.prior||0;
        if (!models.has(p.model)) {
          models.set(p.model,{name:modelName(p.model),input:0,output:0,seconds:0,timedOutput:0,count:0});
        }
        const m=models.get(p.model);
        m.input+=p.input;m.output+=p.output;
      }
      // There is one duration per turn. Do not charge that duration to several models.
      if (t.status==="done" && t.responses && t.seconds>0 && !t.partial && t.parts.length &&
          t.parts.every(p=>p.model===t.parts[0].model)) {
        const m=models.get(t.parts[0].model);
        m.seconds+=t.seconds;m.timedOutput+=t.output;m.count++;
      }
    }
    if (comparable && prior>0 && recent>=prior*2 && recent-prior>=10000) {
      spikes.push({row:r,recent,prior});
    }
  }

  const arrow='<svg class="ana-chevron" aria-hidden="true"><use href="#i-right"/></svg>';
  const nameCell=name=>'<span class="ana-name" title="'+esc(name)+'">'+esc(name)+'</span>';
  function panel(type, heading, summary, columns, content, note="", empty="") {
    const header='<div class="ana-heading"><h3>'+heading+'</h3><span>'+summary+'</span></div>';
    const list=content?'<div class="ana-scroll"><div class="ana-line ana-labels">'+
      columns.map(c=>'<span>'+c+'</span>').join("")+'</div>'+content+'</div>':
      '<p class="ana-empty">'+empty+'</p>';
    return '<section class="ana-'+type+'" aria-label="'+heading+'">'+header+
      (note?'<p class="ana-note">'+note+'</p>':"")+list+'</section>';
  }
  const projectRows=[...projects.values()].sort((a,b)=>b.total-a.total).map(p=>{
    const share=percent(p.total,total);
    return '<button type="button" class="ana-line" data-project-id="'+esc(p.key)+'">'+
      '<span class="ana-project">'+nameCell(p.name)+'<svg aria-hidden="true">'+
      '<rect width="100%" height="4" fill="#eaf0ed"/><rect width="'+(total?share:"0%")+
      '" height="4" fill="#13a681"/></svg></span><span>'+share+'</span><span>'+
      percent(p.cached,p.input)+'</span><span>'+fmt(p.count)+'</span><b>'+precise(p.total)+'</b>'+arrow+'</button>';
  }).join("");
  const rate=m=>m.seconds?m.timedOutput/m.seconds:-1;
  const modelRows=[...models.values()].sort((a,b)=>rate(b)-rate(a)||b.output-a.output).map(m=>{
    const efficiency=m.input?1000*m.output/m.input:null;
    return '<div class="ana-line">'+nameCell(m.name)+'<span>'+fmt(m.count)+'</span><b>'+
      (m.seconds?rate(m).toFixed(1):"—")+'</b><span>'+
      (efficiency===null?"—":efficiency>=10000?compact(efficiency):efficiency.toFixed(1))+
      '</span><span>'+precise(m.output)+'</span></div>';
  }).join("");
  function inspect(r,a,b,metric) {
    return '<button type="button" class="ana-line" data-inspect="'+esc(r.session)+'">'+
      '<span class="ana-session">'+nameCell(r.name)+'<small>'+esc(r.project)+'</small></span>'+
      precise(a)+precise(b)+'<b>'+metric+'</b>'+arrow+'</button>';
  }
  const misses=r=>r.input-r.cached;
  const lowRows=low.sort((a,b)=>misses(b)-misses(a))
    .map(r=>inspect(r,r.input,misses(r),percent(r.cached,r.input))).join("");
  const spikeRows=spikes.sort((a,b)=>(b.recent-b.prior)-(a.recent-a.prior))
    .map(s=>inspect(s.row,s.prior,s.recent,"+"+compact(s.recent-s.prior))).join("");
  const scope=(query?"匹配 ":"共 ")+projects.size+" 个项目 · "+compact(total)+" tokens";
  const markup='<div class="ana-grid">'+
    panel("projects","项目用量",scope,["项目","占比","缓存率","会话","总量 ↓"],projectRows,
      "按筛选后的总量计算占比，点击项目查看对话。")+
    panel("models","模型表现",models.size+" 个模型",["模型","轮次","tok/s ↓","每千输入","总输出"],modelRows,
      "速度仅计完整的单模型已完成轮次，含工具等待。每千输入对应的输出量按所有轮次计算。")+
    panel("low","低缓存会话",low.length+" 个会话",["会话","输入","未命中 ↓","缓存率"],lowRows,
      "输入至少 1 万 tokens、响应至少 3 次、缓存命中率低于 50%。","没有符合条件的低缓存会话")+
    panel("spikes","用量突增",spikes.length+" 个会话",["会话","前 15 分","后 15 分","增量 ↓"],spikeRows,
      "截至 "+(data.day===data.today?clock(until,true):"当日结束")+"，前段有用量，后段达到前段的 2 倍且增加至少 1 万 tokens。",
      comparable?"没有符合条件的突增会话":"当日尚不足 30 分钟，暂不比较")+'</div>';

  // Preserve context when a live refresh changes the content of a long list.
  const saved=new Map([...target.querySelectorAll(".ana-scroll")].map(el=>
    [el.parentElement.className,{top:el.scrollTop,focus:el.querySelector("button:focus")?.dataset}]));
  setHTML(target,markup);
  target.querySelectorAll(".ana-scroll").forEach(el=>{
    const state=saved.get(el.parentElement.className);
    if (!state) return;
    el.scrollTop=state.top;
    if (state.focus) [...el.querySelectorAll("button")].find(b=>
      state.focus.projectId?b.dataset.projectId===state.focus.projectId:b.dataset.inspect===state.focus.inspect
    )?.focus({preventScroll:true});
  });
}
