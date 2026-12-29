"use strict";
const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const vm=require("node:vm");
const path=require("node:path");

const context=vm.createContext({$:()=>({addEventListener(){}}),location:{search:""},URLSearchParams});
vm.runInContext(fs.readFileSync(path.join(__dirname,"recommend.js"),"utf8"),context);
const {modelAdvice,recommendationRows,batchChoices,unchangedTarget,runChoices}=context;
const models=["gpt-6.3-astra","gpt-6.2-sol","gpt-6.1-terra","gpt-6-luna"];
const [astra,sol,terra,luna]=models;
const advise=(title,mode="balanced")=>modelAdvice(title,"项目",mode,models);

test("balanced recommendations and effort",()=>{
  for(const [title,target,effort] of [
    ["项目监控看板",astra,"high"],["分析视频数据",astra,"high"],["官网升级PPT",astra,"high"],
    ["查看最新代码进度",sol,"high"],["设计每日学习文章",sol,"medium"],["下载文件归类",luna,"high"],
    ["根据截图检查界面",terra,"medium"],["跨服务故障分析",astra,"xhigh"]
  ]){
    const a=advise(title);
    assert.equal(a.model,target,title);
    assert.equal(a.effort,effort);
    assert.ok(a.reason);
  }
});

test("modes respect risk, missing titles and available model list",()=>{
  assert.equal(advise("文案","quality").model,astra);
  assert.equal(advise("文案","save").effort,"low");
  for(const mode of ["balanced","quality","save"]){
    assert.equal(advise("全盘清理和文件归类",mode).model,astra);
    assert.equal(modelAdvice("分类整理","生产环境",mode,models).model,astra);
    for(const title of ["","新对话","会话 AAF1","继续"])assert.equal(advise(title,mode).model,undefined);
  }
  assert.equal(modelAdvice("归类","项目","balanced",[astra]).model,undefined);
});

test("index preview includes older sessions, prioritizes the day and only offers valid actions",()=>{
  const row=(key,props={})=>({key,currentModel:astra,name:"测试代码",canSwitch:true,ticket:"ok",
    turns:[{updated:17,parts:[{effort:"max"}],status:"done"}],...props});
  const snapshot={models,sessions:[row("x"),row("a",{agent:true}),row("b",{archived:true}),
    row("c",{currentModel:"codex-auto-review"}),row("d",{turns:[{updated:18,parts:[],status:"running"}]})]};
  const index=[{key:"old",updated:1000,currentModel:sol,name:"旧文章"}, {key:"d"}, {key:"x"}];
  const rows=recommendationRows(index,snapshot,"balanced",false);
  assert.equal(rows.map(r=>r.key).join(),"d,x,old");
  assert.equal(rows.filter(r=>r.ready).map(r=>r.key).join(),"x");
  assert.equal(rows[1].effort,"max");
  assert.equal(rows[2].day,false);
  assert.equal(recommendationRows(null,snapshot,"balanced",false).length,2);
  assert.equal(recommendationRows(index,snapshot,"balanced",true).some(r=>r.ready),false);
  assert.equal(recommendationRows([],snapshot,"balanced",false).length,0);
});

test("newer status and effort override the index and the selected historical turn",()=>{
  const index=["main","child","archived","review"].map(key=>({key,effort:"medium",currentModel:astra}));
  const sessions=[
    {key:"main",currentEffort:"high",currentModel:astra,turns:[{status:"done",parts:[{effort:"max"}]}]},
    {key:"child",agent:true},{key:"archived",archived:true},{key:"review",currentModel:"codex-auto-review"}
  ];
  const rows=recommendationRows(index,{sessions,models},"balanced",false);
  assert.equal(rows.length,1);
  assert.equal(rows[0].effort,"high");
  sessions[0].currentEffort="";
  assert.equal(recommendationRows(index,{sessions,models},"balanced",false)[0].effort,"medium");
});

test("one click uses eligible changes only and snapshots both settings",()=>{
  const row=(key,props={})=>({key,currentModel:astra,currentEffort:"max",name:"代码测试",canSwitch:true,
    ticket:"token"+key,turns:[{updated:42,parts:[],status:"done"}],...props});
  const sessions=[row("model"),row("effort",{name:"项目看板"}),row("unchanged",{name:"项目看板",currentEffort:"high"}),
    row("running",{turns:[{updated:42,parts:[],status:"running"}]}),row("unknown",{name:"继续"}),
    row("expired",{ticket:null}),row("missing",{currentEffort:""}),row("child",{agent:true})];
  const data={models,sessions};
  const plan=batchChoices(recommendationRows(null,data,"balanced",false));
  assert.equal(plan.map(r=>r.key).join(),"model,effort");
  assert.equal(plan[1].advice.model,astra);
  assert.equal(plan[1].advice.effort,"high");
  assert.ok(unchangedTarget(plan[0],data));
  for(const updated of [{currentEffort:"low"},{currentModel:sol},{archived:true},{canSwitch:false},{ticket:null},{agent:true}]){
    sessions[0]=row("model",updated);
    assert.equal(unchangedTarget(plan[0],data),false);
  }
  assert.equal(unchangedTarget(plan[0],{models,sessions:[]}),false);
});

test("clearing the search for privacy never expands the batch",()=>{
  const rows=["chosen","explicitly-off","hidden"].map(key=>({key}));
  const excluded=new Set(["explicitly-off"]);
  context.retainChoices(rows,rows.slice(0,2),excluded);
  assert.deepEqual(rows.filter(r=>!excluded.has(r.key)),[rows[0]]);
  context.retainChoices(rows,[],excluded);
  assert.equal(excluded.size,3);
});

test("queue runs serially and verifies each response without retries",async()=>{
  const plan=["ok","busy","drift","offline","stale","last"].map(ticket=>({ticket,advice:{model:sol,effort:"high"}}));
  const calls=[],results=[];
  let pending=0;
  await runChoices(plan,r=>r.ticket!=="stale",async (action,body)=>{
    assert.equal(++pending,1);
    assert.equal(action,"model");
    assert.equal(body.confirm,true);
    assert.equal(body.effort,"high");
    calls.push(body.ticket);
    await Promise.resolve();
    pending--;
    if(body.ticket==="offline")throw Error();
    if(body.ticket==="busy")return {ok:false,error:"已占用"};
    return {ok:true,model:sol,effort:body.ticket==="drift"?"low":"high"};
  },(r,status)=>results.push(r.ticket+"-"+status));
  assert.equal(calls.join(),"ok,busy,drift,offline,last");
  assert.equal(results.join(),"ok-ok,busy-fail,drift-fail,offline-fail,stale-skip,last-ok");
});
