// Reviewed knowledge history, separate from the immutable source and claim audit.
window.WikiHistory = (() => {
  const esc = value => escapeHTML(String(value ?? ""));
  const pointList = (points, label) => points.length ? '<h4>'+esc(label)+'</h4><ul>'+
    points.map(p=>'<li>'+esc(p.statement)+' <small>· '+(p.evidence_refs||[]).length+' 处原文</small></li>').join("")+'</ul>' : "";
  function bind(root,page,isLive,reload) {
    const button=root.querySelector("#wiki-history-open"), panel=root.querySelector("#wiki-history-panel");
    if(!button||!panel)return;
    const path="/api/wiki/pages/"+encodeURIComponent(page.id)+"/knowledge/history";
    let ticket=0;
    const live=t=>t===ticket&&isLive()&&panel.isConnected;
    async function open() {
      const t=++ticket;
      panel.hidden=false; panel.textContent="正在读取知识版本…";
      try {
        const data=await api(path);
        if(!live(t)||data.entity_id!==page.stable_id)return;
        panel.innerHTML='<div class="section-head"><h3>经确认知识点 · 版本历史</h3><button type="button" class="text-button" data-close-history>关闭</button></div>'+
          '<p class="muted">当前第 '+Number(data.current_revision)+' 版。恢复只改变经确认知识综合，不覆盖原文、基础论断审核或个人笔记。</p>'+
          '<div class="wiki-history-grid"><div class="wiki-history-list">'+(data.items.map(v=>
            '<button type="button" class="secondary" data-revision="'+Number(v.revision)+'">'+
            '第 '+Number(v.revision)+' 版 · '+esc(v.time)+(v.restored_from?' · 恢复自 '+Number(v.restored_from):'')+
            (v.snapshot_available?'':' · 无快照')+'</button>').join("")||'<p class="muted">尚无已确认知识版本。</p>')+
          '</div><div class="wiki-history-detail"><p class="muted">选择版本，查看历史内容与恢复差异。</p></div></div>';
        panel.querySelector("[data-close-history]").onclick=()=>{++ticket;panel.hidden=true;};
        panel.querySelectorAll("[data-revision]").forEach(b=>b.onclick=()=>show(Number(b.dataset.revision),data.current_revision));
      }catch(err){if(live(t))panel.textContent=err.message;}
    }
    async function show(version,current) {
      const t=++ticket, detail=panel.querySelector(".wiki-history-detail");
      if(!detail)return;
      detail.textContent="正在读取历史知识…";
      try {
        const snapshot=await api(path+"/"+version);
        if(!live(t)||snapshot.entity_id!==page.stable_id)return;
        detail.innerHTML='<h4>第 '+version+' 版'+(version===current?'（当前）':'（历史快照）')+'</h4>'+
          '<p class="muted">历史内容仅供回顾，原文及审核状态可能已变化。</p>'+pointList(snapshot.points||[],"历史知识点");
        if(version===current)return;
        const plan=await api(path+"/"+version+"/preview");
        if(!live(t))return;
        const changed=(plan.modified||[]).map(v=>'<li><del>'+esc(v.before.statement)+'</del> → '+esc(v.after.statement)+
          '（来源 '+(v.before.evidence_refs||[]).length+' → '+(v.after.evidence_refs||[]).length+'）</li>').join("");
        detail.insertAdjacentHTML("beforeend",'<h4>相对当前版本的恢复差异</h4>'+
          pointList(plan.added||[],"将恢复")+pointList(plan.removed||[],"将移出确认区")+
          (changed?'<h4>将调整</h4><ul>'+changed+'</ul>':'')+
          (plan.can_restore?'<label><input type="checkbox" data-restore-confirm> 我已核对，确认创建新的恢复版本</label><br><button type="button" class="primary" data-restore-version disabled>恢复该版本</button>':
          '<p class="notice">不能恢复：'+(plan.invalid_ids||[]).length+' 项历史知识的原文或审核状态失效，或版本已变化。</p>'));
        const checkbox=detail.querySelector("[data-restore-confirm]"), apply=detail.querySelector("[data-restore-version]");
        if(apply&&checkbox){
          checkbox.onchange=()=>{apply.disabled=!checkbox.checked;};
          apply.onclick=async()=>{if(!checkbox.checked||!live(t))return;apply.disabled=true;try{
            await api(path+"/"+version+"/restore",{method:"POST",headers:{"Content-Type":"application/json"},
              body:JSON.stringify({preview_token:plan.preview_token,confirm:true})});
            toast("已创建恢复版本"); if(live(t))await reload();
          }catch(err){toast(err.message);if(live(t))apply.disabled=false;}};
        }
      }catch(err){if(live(t))detail.textContent=err.message;}
    }
    button.onclick=()=>{if(panel.hidden)open();else{++ticket;panel.hidden=true;}};
  }
  return {bind};
})();
