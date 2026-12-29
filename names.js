"use strict";

const shelf=$("namePanel"), editor=$("nameEditor");
let catalog=null, shelfTab="projects", editing=null, savingName=false, shelfSeq=0;
let previewKeys=[], proposals=new Map();
let startShelf=new URLSearchParams(location.search).get("names");

function reflectNameMask(){
  for(const button of document.querySelectorAll("[data-mask-names]")){
    button.textContent=mask?"显示名称":"隐藏名称";
    button.title=mask?"显示本机项目和对话的真实名称":"隐藏名称，方便截图";
  }
  $("recPrivacy").textContent=mask?"名称已隐藏，当前显示代号":"项目和对话名称已显示";
  if(mask){
    if(editor.open)editor.close();
    if(shelf.open&&!$("revealCatalog").hidden)return;
    if(shelf.open)shelf.close();
  }
  if(startShelf==="missing"||startShelf==="projects"){
    const dest=startShelf;startShelf="";
    openShelf(dest);
  }
}
function linkButton(action,key,caption,tip){
  return '<button type="button" class="nameLink" data-name-action="'+action+'" data-target-key="'+esc(key)+
    '" title="'+esc(tip||caption)+'">'+caption+'</button>';
}
function projectEdit(key,enabled=data?.renameEnabled){
  if(mask||!key||key==="unknown")return "";
  const folder=key.startsWith("d-");
  if(!folder&&!enabled)return linkButton("project",key,"起名建议","预览项目名称建议");
  return linkButton("project",key,folder?"设别名":"改名",folder?"修改看板分组名称，不改文件夹":"修改 Codex 项目名");
}
function threadControls(r){
  if(r.archived)return "";
  const key=r.session||r.key;
  if(r.agent&&!r.parent)return "";
  const main=r.parent||key;
  if(!main||!/^[a-f0-9]{12}$/.test(main))return "";
  const open=linkButton("open",main,r.parent?"打开主对话 ↗":"打开 ↗","在 Codex 打开"+(r.parent?"所属主对话":"这条对话"));
  const edit=mask||r.agent||r.parent||!data?.renameEnabled?"":linkButton("thread",main,"改名","修改 Codex 对话名称");
  return '<div class="nameActions">'+open+edit+'</div>';
}
function tellNames(text){
  if(shelf.open)$("nameFeedback").textContent=text;
  else if(recPanel.open)$("recommendNotice").textContent=text;
  else announce(text);
}
async function openThread(button,key){
  if(button.disabled)return;
  button.disabled=true;
  try{
    const result=await post("open-thread",{key});
    tellNames(result.ok?"已请求 Codex 打开对话。":result.error);
  }catch{tellNames("未能打开对话，请检查本机服务。");}
  finally{button.disabled=false;}
}
function showCatalog(){
  if(!catalog||mask||!shelf.open)return;
  const all=catalog.threads, groups=catalog.projects;
  const items={projects:groups.filter(g=>!g.local),folders:groups.filter(g=>g.local),missing:all.filter(t=>!t.name),all};
  const titles={projects:"项目",folders:"目录分组",missing:"未命名",all:"主对话"};
  for(const button of $("nameTabs").children){
    const k=button.dataset.shelf;
    button.textContent=titles[k]+" "+items[k].length;
    button.setAttribute("aria-pressed",String(k===shelfTab));
  }
  const writable=catalog.renameEnabled;
  $("nameExplanation").textContent={
    projects:writable?"确认后更改 Codex 侧栏项目名，保留目录和所有对话。":"可根据已有对话名预览项目名称建议。",
    folders:"未登记为 Codex 项目的工作目录。别名只在看板显示，不改文件夹名称。",
    missing:"仅点预览或「建议名称」时，在本机从对应的首条消息提取关键词。预览不会改名。",
    all:"仅列出未归档的主对话。点「打开」可在 Codex 中查看。"
  }[shelfTab]+(shelfTab==="folders"||writable?"":" 当前仅可预览。要同步到 Codex，请停止服务并加 --allow-rename 重启。");
  const q=$("nameQuery").value.trim().toLowerCase();
  const isGroup=shelfTab==="projects"||shelfTab==="folders";
  const matched=items[shelfTab].filter(r=>(isGroup?r.name:label(r)+" "+r.project+" "+r.currentModel+" "+(proposals.get(r.key)||"")).toLowerCase().includes(q));
  previewKeys=shelfTab==="missing"?matched.filter(r=>!proposals.has(r.key)).slice(0,64).map(r=>r.key):[];
  $("previewNames").hidden=!previewKeys.length;
  $("previewNames").textContent="预览 "+previewKeys.length+" 条起名建议";
  const counts=new Map();
  if(isGroup)for(const r of matched)counts.set(r.name,(counts.get(r.name)||0)+1);
  $("nameList").innerHTML=matched.map(r=>{
    const proposed=!isGroup&&!r.name&&proposals.get(r.key);
    const title=isGroup?r.name+(counts.get(r.name)>1?" · "+r.key.slice(-4).toUpperCase():""):
      proposed?"建议用「"+proposed+"」":label(r);
    const subtitle=isGroup?r.count+" 个主对话"+(r.local?" · 仅看板":" · Codex 项目"):
      r.project+(r.updated?" · "+dateTime(r.updated):"")+(r.currentModel?" · "+modelName(r.currentModel):"");
    const buttons=isGroup?projectEdit(r.key,writable):
      linkButton("open",r.key,"打开 ↗","在 Codex 打开对话")+
      (!writable&&r.name?"":linkButton("thread",r.key,r.name?"改名":proposed?"查看建议":"起名"));
    return '<div class="nameRow"><div><b>'+esc(title)+'</b><small>'+esc(subtitle)+'</small></div>'+buttons+'</div>';
  }).join("")||'<p class="recEmpty">'+(q?"没有符合条件的记录":shelfTab==="missing"?"主对话都已有名称。":"暂时没有记录")+'</p>';
}
async function fetchNames(){
  const sequence=++shelfSeq;
  const response=await fetch("/api/names",{headers:{"X-Codex-Dashboard":"1"},cache:"no-store",signal:AbortSignal.timeout(8000)});
  if(!response.ok)throw Error(response.status);
  const result=await response.json();
  if(sequence!==shelfSeq||mask)return;
  if(recPanel.open&&Array.isArray(recIndex)){
    recIndex=result.threads;
    renderRecommendations();
  }
  if(shelf.open){
    catalog=result;
    showCatalog();
  }
}
async function openShelf(tab="projects"){
  if(applying)return;
  catalog=null;shelfTab=tab;
  $("nameQuery").value="";
  $("nameExplanation").textContent=mask?"名称已隐藏。确认显示后，才能查看项目和对话名称。":"正在读取本机名称…";
  $("revealCatalog").hidden=!mask;
  $("shelfTools").hidden=mask;
  $("previewNames").hidden=true;
  $("previewNames").disabled=false;
  $("nameList").replaceChildren();
  $("nameFeedback").textContent="";
  if(!shelf.open)shelf.showModal();
  if(mask)return;
  try{await fetchNames();}
  catch{$("nameExplanation").textContent="读取失败，请稍后重试。";}
}

function checkName(){
  const value=$("nextName").value.trim();
  $("saveName").disabled=savingName||!editing?.writable||!editing.ticket||!value||value===editing.name||$("suggestName").disabled;
}
async function editName(kind,key){
  if(mask||applying||editor.open||savingName)return;
  const pending=editing={kind,key};
  $("renameHeading").textContent="名称管理";
  $("oldName").textContent="正在核对当前名称…";
  $("nextName").value="";
  $("nextName").disabled=true;
  $("suggestName").hidden=true;
  $("renameFeedback").textContent="";
  $("renameHelp").textContent="";
  $("saveName").textContent="确认同步到 Codex";
  $("saveName").hidden=true;
  checkName();
  editor.showModal();
  try{
    const result=await post("prepare-name",{kind,key});
    if(pending!==editing||!editor.open||mask)return;
    if(!result.ok){$("oldName").textContent=result.error;return;}
    Object.assign(pending,result);
    const thread=kind==="thread";
    $("renameHeading").textContent=!result.writable?"预览名称建议":result.local?"修改目录别名":thread?"修改对话名":"修改项目名";
    $("saveName").hidden=!result.writable;
    $("nextName").readOnly=!result.writable;
    $("nextName").placeholder=result.writable?"输入一个容易识别的名称":"点「建议名称」在本机生成";
    $("dismissName").textContent=result.writable?"取消":"关闭";
    $("oldName").textContent=thread?result.project+" / "+(result.name||"未命名对话")+" · "+key.slice(-4).toUpperCase():
      result.name+" · "+result.count+" 个主对话";
    $("nextName").disabled=false;
    $("nextName").value=result.name||(thread&&proposals.get(key))||"";
    $("nextName").focus();
    $("nextName").select();
    $("suggestName").disabled=false;
    $("suggestName").hidden=thread&&!!result.name;
    checkName();
    $("saveName").textContent=result.local?"保存看板别名":"确认同步到 Codex";
    $("renameHelp").textContent=thread?(result.name?"只更新这条对话的名称，不发送消息。":
      "建议来自本机关键词，可自由修改。只在点击预览或建议时提取，原文不会传给页面。") :
      (result.local?"这个分组不是已登记的项目。别名仅保存在本机看板，不改目录。":
      "修改 Codex 项目显示名，不移动目录。可从已有对话名称中提炼主题。");
    if(!result.writable)$("renameHelp").textContent=(thread?
      "仅在点建议时从首条消息提取关键词，页面不接收原文。":"建议根据本机已有对话名生成。")+
      " 可复制建议。要同步到 Codex，请停止服务并加 --allow-rename 重启。";
  }catch{if(editing===pending)$("oldName").textContent="读取失败，请关闭后重试。";}
}
$("suggestName").onclick=async()=>{
  const current=editing, previous=$("nextName").value;
  if(!current?.ticket||savingName)return;
  $("suggestName").disabled=true;
  checkName();
  $("renameFeedback").textContent="正在本机提取关键词…";
  try{
    const res=await post("suggest-name",{ticket:current.ticket});
    if(current!==editing||mask||!editor.open)return;
    if(!res.ok){$("renameFeedback").textContent=res.error;return;}
    if($("nextName").value===previous){
      $("nextName").value=res.suggestion;
      $("renameFeedback").textContent=current.writable?"已填入建议，可继续编辑。尚未保存。":"建议已生成，可选中复制。";
    }else $("renameFeedback").textContent="建议用「"+res.suggestion+"」，已保留你的输入。";
  }catch{if(editing===current)$("renameFeedback").textContent="未取得建议，请手动输入名称。";}
  finally{if(editing===current){$("suggestName").disabled=false;checkName();}}
};
$("saveName").onclick=async()=>{
  const target=editing, name=$("nextName").value.trim();
  if(!target?.writable||!target.ticket||savingName||!name||name===target.name||$("suggestName").disabled)return;
  savingName=true;checkName();
  $("nextName").disabled=true;
  $("suggestName").disabled=true;
  $("renameFeedback").textContent=target.local?"正在保存别名…":"正在同步到 Codex 并核对结果…";
  try{
    const result=await post("rename",{ticket:target.ticket,name,confirm:true});
    if(!result.ok){$("renameFeedback").textContent=result.error+" 请关闭后重试。";target.ticket=null;return;}
    editor.close();
    const message=target.local?"看板别名已更新。":"已核实 Codex 名称，侧栏可能需要刷新。";
    if(recPanel.open){
      retainChoices(recRows,choicesShown,ignored);
      for(const r of recRows){
        if(target.kind==="thread"?r.key===target.key:r.projectKey===target.key)ignored.add(r.key);
      }
      $("recommendNotice").textContent="已改名，关联对话需要重新核对建议并勾选。";
    }
    proposals.delete(target.key);
    try{
      await load(true);
      if(shelf.open||recPanel.open)await fetchNames();
      tellNames(failed?"名称已保存，请重新加载看板。":message);
    }catch{tellNames("名称已保存，列表需要刷新。");}
  }catch{
    target.ticket=null;
    $("renameFeedback").textContent="未能确认保存结果，请关闭窗口核对最新名称。";
  }finally{savingName=false;checkName();}
};
editor.addEventListener("cancel",event=>{if(savingName)event.preventDefault();});
editor.addEventListener("close",()=>{
  editing=null;
  $("nextName").value="";$("oldName").textContent="";
  $("renameFeedback").textContent="";
});
editor.addEventListener("click",e=>{
  if(savingName&&(e.target===editor||e.target.closest(".close")))e.stopImmediatePropagation();
},true);
shelf.addEventListener("close",()=>{
  catalog=null;
  proposals.clear();previewKeys=[];
  $("nameList").replaceChildren();
  $("nameQuery").value="";
});
$("nextName").oninput=checkName;
$("mainOnly").checked=localStorage.getItem("mainOnly")==="yes";
$("mainOnly").onchange=()=>{
  localStorage.setItem("mainOnly",$("mainOnly").checked?"yes":"no");
  if(data)table();
};
$("revealCatalog").onclick=()=>{
  if(mask)$("mask").onclick();
  if(!mask)openShelf(shelfTab);
};
$("previewNames").onclick=async()=>{
  if(mask||!previewKeys.length||$("previewNames").disabled)return;
  const current=catalog, keys=previewKeys.slice();
  $("previewNames").disabled=true;
  $("nameFeedback").textContent="正在本机提取关键词…";
  try{
    const res=await post("preview-names",{keys});
    if(current!==catalog||mask||!shelf.open)return;
    if(!res.ok){$("nameFeedback").textContent=res.error;return;}
    const pairs=Object.entries(res.suggestions);
    for(const [key,name] of pairs)proposals.set(key,name);
    showCatalog();
    $("nameFeedback").textContent="已生成 "+pairs.length+" 条建议，未修改 Codex。"+
      (current.renameEnabled?"点「查看建议」可逐条编辑并确认。":"点「查看建议」可复制。");
  }catch{if(current===catalog)$("nameFeedback").textContent="读取失败，请重试或单独起名。";}
  finally{$("previewNames").disabled=false;}
};
$("nameQuery").oninput=showCatalog;
$("nameTabs").onclick=e=>{
  const tab=e.target.closest("[data-shelf]");
  if(!tab)return;
  shelfTab=tab.dataset.shelf;$("nameQuery").value="";$("nameFeedback").textContent="";
  showCatalog();$("nameList").scrollTop=0;
};
for(const b of document.querySelectorAll("[data-mask-names]"))b.onclick=()=>$("mask").onclick();
for(const b of document.querySelectorAll("[data-manage-names]"))b.onclick=()=>openShelf();
document.addEventListener("click",event=>{
  const b=event.target.closest("[data-name-action]");
  if(!b||applying||savingName)return;
  const {nameAction:action,targetKey:key}=b.dataset;
  if(action==="open")openThread(b,key);
  else editName(action,key);
});
