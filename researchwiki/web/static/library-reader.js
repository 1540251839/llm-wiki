// Library edits are separate from extracted knowledge and review decisions.
window.LibraryReader = (() => {
  const states = {unread:"未读", reading:"阅读中", studied:"已精读", organized:"已整理"};
  const selected = new Set();
  const options = Object.entries(states).map(([key, value]) => `<option value="${key}">${value}</option>`).join("");

  function filters() {
    const params = new URLSearchParams();
    for (const element of document.querySelectorAll("[data-lib-filter]")) {
      const value = element.type === "checkbox" ? (element.checked ? "true" : "") : element.value.trim();
      if (value) params.set(element.dataset.libFilter, value);
    }
    return params.toString();
  }
  function row(item) {
    const prefs = item.library || {};
    return `<label class="library-row-pick"><input type="checkbox" data-lib-id="${escapeHTML(item.id)}" ${selected.has(item.id) ? "checked" : ""} aria-label="选择 ${escapeHTML(item.title)}"> ${prefs.favorite ? "★ · " : ""}${states[prefs.reading_state] || "未读"}${prefs.last_page ? ` · 第 ${prefs.last_page}/${prefs.total_pages} 页` : ""}</label>`;
  }
  function sync() {
    const size = selected.size;
    const bar = document.querySelector("#library-batch");
    bar.hidden = !size;
    bar.querySelector("strong").textContent = `已选 ${size} 篇`;
    const boxes = [...document.querySelectorAll("[data-lib-id]")];
    const all = document.querySelector("#library-select-page");
    all.checked = boxes.length > 0 && boxes.every(el => selected.has(el.dataset.libId));
    all.indeterminate = !all.checked && boxes.some(el => selected.has(el.dataset.libId));
  }
  async function apply(action, control) {
    if (!selected.size) return;
    const ids = [...selected];
    const patch = {source_ids:ids};
    if (action === "state") {
      if (!control.value) return;
      patch.reading_state = control.value;
    } else if (action === "star" || action === "unstar") {
      patch.favorite = action === "star";
    } else if (action === "add" || action === "remove") {
      const tags = document.querySelector("#library-tags-input").value.split(/[,，]/).map(t=>t.trim()).filter(Boolean);
      if (!tags.length) return toast("请填写标签，多个标签用逗号分隔");
      patch[action === "add" ? "add_tags" : "remove_tags"] = tags;
    }
    control.disabled = true;
    try {
      if (action === "enrich") {
        if (!window.confirm(`将 ${ids.length} 篇论文加入标准深读队列，按当前模型的 API 用量计费。继续？`)) return;
        const errors = [];
        let queued = 0;
        for (const id of ids) {
          try { await api(`/api/documents/${encodeURIComponent(id)}/enrich?quality_mode=standard`, {method:"POST"}); selected.delete(id); queued++; }
          catch (error) { errors.push(error.message); }
        }
        toast(`已入队 ${queued} 篇${errors.length ? `，失败 ${errors.length} 篇：${errors[0]}` : ""}`);
      } else {
        await api("/api/library/papers", {method:"PATCH", headers:{"Content-Type":"application/json"}, body:JSON.stringify(patch)});
        ids.forEach(id => selected.delete(id));
        toast("已保存资料整理信息");
      }
      await loadDocuments();
    } catch(error) { toast(error.message); }
    finally { control.disabled=false; if (action==="state") control.value=""; sync(); }
  }
  function init() {
    const host = document.querySelector("#library-organization");
    if (!host) return;
    host.innerHTML = `<details><summary>阅读筛选与标签</summary><form class="library-controls">
      <label>年份 <input type="number" min="1000" max="9999" data-lib-filter="year"></label>
      <label>研究方向 <input maxlength="200" data-lib-filter="topic" placeholder="主题名称"></label>
      <label>标签 <input maxlength="200" data-lib-filter="tag" placeholder="知识标签或自定义标签"></label>
      <select aria-label="阅读状态" data-lib-filter="reading_state"><option value="">全部阅读状态</option>${options}</select>
      <label><input type="checkbox" data-lib-filter="favorite"> 仅收藏</label>
      <button class="secondary">应用筛选</button><button type="reset" class="text-button">重置</button></form></details>
      <div id="library-batch" class="library-controls" hidden><strong></strong>
      <select data-lib-action="state" aria-label="批量修改阅读状态"><option value="">更改阅读状态</option>${options}</select>
      <button type="button" class="text-button" data-lib-action="star">收藏</button><button type="button" class="text-button" data-lib-action="unstar">取消收藏</button>
      <input id="library-tags-input" aria-label="批量标签" placeholder="自定义标签"><button type="button" class="text-button" data-lib-action="add">添加标签</button><button type="button" class="text-button" data-lib-action="remove">移除标签</button>
      <button type="button" class="secondary" data-lib-action="enrich">标准深读</button><button type="button" class="text-button" data-lib-action="clear">清除选择</button></div>`;
    const form = host.querySelector("form");
    const refresh = () => { state.documentPage=1; loadDocuments(); };
    form.onsubmit = event => { event.preventDefault(); refresh(); };
    form.onreset = () => setTimeout(refresh,0);
    host.querySelectorAll("[data-lib-action]").forEach(el => {
      el.addEventListener(el.tagName === "SELECT" ? "change" : "click", () => {
        if (el.dataset.libAction === "clear") {selected.clear(); document.querySelectorAll("[data-lib-id]").forEach(b=>b.checked=false); sync();}
        else apply(el.dataset.libAction,el);
      });
    });
    document.querySelector("#library-select-page").onchange = event => {
      document.querySelectorAll("[data-lib-id]").forEach(el => { el.checked=event.target.checked; if(el.checked) selected.add(el.dataset.libId); else selected.delete(el.dataset.libId); }); sync();
    };
    document.querySelector("#documents-body").onchange = event => {
      const id=event.target.dataset.libId;
      if (id) { if(event.target.checked) selected.add(id); else selected.delete(id); sync(); }
    };
  }
  function details(root, item) {
    const prefs = item.library;
    if (!prefs) return;
    const panel = document.createElement("details");
    panel.className = "advanced-details";
    panel.innerHTML = `<summary>阅读分类与关联论文</summary><p>${escapeHTML(states[prefs.reading_state])}${prefs.favorite ? " · 已收藏" : ""} · 自定义标签：${escapeHTML(prefs.tags.join("、") || "无")}</p>
      <p>知识标签：${prefs.knowledge_tags.map(t => `<button type="button" class="text-button" data-lib-wiki="${Number(t.id)}">${escapeHTML(t.title)}</button>`).join(" ") || "暂无"}</p><div class="library-peers"></div>`;
    root.prepend(panel);
    panel.onclick = event => {
      const el=event.target.closest("[data-lib-wiki]");
      if (el) { document.querySelector("#document-dialog")?.close(); goToWikiPage(Number(el.dataset.libWiki)); }
    };
    const own = item.wiki_pages?.find(p => p.stable_id === "paper:"+item.id);
    if (!own) return;
    panel.addEventListener("toggle", async () => {
      if (!panel.open || panel.dataset.loaded) return;
      panel.dataset.loaded="1";
      const box=panel.querySelector(".library-peers");
      try {
        const graph=await api(`/api/graph/research?center=page:${own.id}&limit=1`);
        box.innerHTML=(graph.related_papers || []).slice(0,6).map(p=>`<p><button class="text-button" data-lib-wiki="${Number(p.page_id)}">${escapeHTML(p.name)}</button> · ${escapeHTML(p.shared_entities.map(t=>t.name).join("、"))}</p>`).join("") || "暂无共享知识的库内论文";
      } catch(error) { box.textContent=error.message; delete panel.dataset.loaded; }
    });
  }
  document.addEventListener("DOMContentLoaded",init);
  return {filters, row, sync, details};
})();
