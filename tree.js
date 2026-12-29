"use strict";

// Keep expansion separate from the rows replaced by each live refresh.
const branchOverrides = new Map();
let visibleBranches = [], branchSearch = "";

function branchOpen(branch) {
  const override = branchOverrides.get(branch);
  if (branchSearch && branch.startsWith("p_") && override?.query !== branchSearch) return true;
  return override?.open ?? branch.startsWith("p_");
}

function toggleBranch(branch) {
  branchOverrides.set(branch, {open:!branchOpen(branch), query:branchSearch});
  table();
}

function toggleAllBranches() {
  const open = !visibleBranches.every(branchOpen);
  for (const branch of visibleBranches) branchOverrides.set(branch, {open, query:branchSearch});
  table();
}

function treeTable(shown, cols, key, direction, active, total, query) {
  const groups = new Map();
  for (const r of shown) {
    if (!groups.has(r.projectKey)) groups.set(r.projectKey, []);
    groups.get(r.projectKey).push(r);
  }
  const projects = Array.from(groups, ([id, group]) => ({
    ...sum(group), group, branch:"p_"+id, name:group[0].project,
    updated:Math.max(...group.map(r=>r.updated)),
    count:group.reduce((n,r)=>n+r.count,0),
    seconds:group.reduce((n,r)=>n+r.seconds,0),
    status:group.some(r=>r.status==="running") ? "running" : "",
    effort:""
  }));
  branchSearch=query;
  visibleBranches=[...projects.map(p=>p.branch), ...shown.map(r=>"s_"+r.session)];
  const expand=$("expandAll");
  if (expand) {
    expand.disabled=!shown.length;
    expand.textContent=shown.length && visibleBranches.every(branchOpen) ? "全部折叠" : "全部展开";
  }
  function compare(a,b) {
    const left=order(a,key), right=order(b,key);
    return direction*(typeof left==="string"?left.localeCompare(right,"zh-CN"):left-right) || b.updated-a.updated;
  }
  const current=activeTurn()?.id;
  const activeSession=active?.session || active;
  const chev='<svg class="tree-chevron" aria-hidden="true"><use href="#i-right"/></svg>';
  const folder='<svg class="tree-folder" viewBox="0 0 20 20" aria-hidden="true"><path d="M2 6V4.5A1.5 1.5 0 0 1 3.5 3h4L10 5.5h6.5A1.5 1.5 0 0 1 18 7v8a1.5 1.5 0 0 1-1.5 1.5h-13A1.5 1.5 0 0 1 2 15Z"/></svg>';
  function row(r, level, branch, selected, number) {
    const attr=branch?'data-branch="'+esc(branch)+'" aria-expanded="'+branchOpen(branch)+'"':'data-turn="'+esc(r.id)+'"';
    const live=r.status==="running"?'<i class="dot" aria-label="进行中"></i>':"";
    let name, action="";
    if (level==="project") {
      name=chev+folder+'<span class="title" title="'+esc(r.name)+'">'+live+esc(r.name)+'</span>'+
        '<span class="tree-size">'+r.group.length+' 个会话</span>'+
        projectEdit(r.group[0].projectKey);
    } else if (level==="session") {
      name=chev+'<div class="tree-text">'+value(r,"name",total)+threadControls(r)+'</div>';
      if (!r.agent && r.canSwitch) {
        action='<button class="tree-switch" data-switch="'+esc(r.session)+'" title="切换模型" aria-label="切换模型">'+
          '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M3 6h14l-3-3M17 14H3l3 3"/></svg><span>切换</span></button>';
      }
    } else {
      name='<span class="tree-elbow"></span><div class="tree-text"><div class="title">'+live+
        '第 '+number+' 轮 · '+clock(r.start)+'</div><div class="meta">'+esc(modelName(r.model))+
        ' · '+esc(statusName[r.status]||"未确认")+'</div></div>';
      action='<svg aria-hidden="true"><use href="#i-right"/></svg>';
    }
    const fields=cols.map(([k,,css])=>{
      const cell=k==="name" ? '<div class="tree-line">'+name+'</div>' :
        level==="turn" && k==="count" ? "—" : value(r,k,total);
      return '<td class="'+css+'">'+cell+'</td>';
    }).join("");
    return '<tr tabindex="0" data-key '+attr+' class="tree-'+level+(selected?' selected':'')+'">'+
      fields+'<td class="arrow">'+action+'</td></tr>';
  }
  const body=[];
  for (const p of projects.sort(compare)) {
    const open=branchOpen(p.branch);
    body.push(row(p,"project",p.branch,!open&&p.group.some(r=>r.session===activeSession)));
    if (!open) continue;
    for (const r of p.group.sort(compare)) {
      const branch="s_"+r.session, expanded=branchOpen(branch);
      body.push(row(r,"session",branch,!expanded&&r.session===activeSession));
      if (!expanded) continue;
      for (const t of [...r.group].sort(compare)) body.push(row(t,"turn","",t.id===current,t.number));
    }
  }
  return body.join("");
}
