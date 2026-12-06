// Contextual reading tools preserve source verification and explicit model actions.
window.ReadingSelection = (() => {
  function position(bounds, anchor, width, height, gap = 8) {
    const clamp = (v, lo, hi) => Math.min(Math.max(v, lo), Math.max(lo, hi));
    const left = clamp(anchor.left, bounds.left + gap, bounds.right - width - gap);
    const below = anchor.bottom + gap, above = anchor.top - height - gap;
    const top = below + height <= bounds.bottom - gap ? below :
      above >= bounds.top + gap ? above :
      (bounds.bottom - anchor.bottom >= anchor.top - bounds.top ? below : above);
    return {left, top:clamp(top, bounds.top + gap, bounds.bottom - height - gap)};
  }
  function place(original, pages, host, value, compact = false) {
    const node = pages.querySelector('.paper-pdf-page[data-page="' + Number(value.page) + '"]');
    if (!node || host.hidden) return false;
    const p = node.getBoundingClientRect(), b = pages.getBoundingClientRect(), o = original.getBoundingClientRect();
    const [x0,y0,x1,y1] = value.rect;
    const bounds = {left:b.left+pages.clientLeft, top:b.top+pages.clientTop,
      right:b.left+pages.clientLeft+pages.clientWidth, bottom:b.top+pages.clientTop+pages.clientHeight};
    const anchor = {left:p.left+x0*p.width, top:p.top+y0*p.height, right:p.left+x1*p.width, bottom:p.top+y1*p.height};
    if (anchor.right <= bounds.left || anchor.left >= bounds.right || anchor.bottom <= bounds.top || anchor.top >= bounds.bottom) return false;
    host.style.width = Math.max(0, Math.min(compact ? 300 : 460, pages.clientWidth - 16)) + "px";
    host.style.maxHeight = Math.max(0, pages.clientHeight - 16) + "px";
    const coords = position(bounds, anchor, host.offsetWidth, host.offsetHeight);
    host.style.left = (coords.left - o.left - original.clientLeft) + "px";
    host.style.top = (coords.top - o.top - original.clientTop) + "px";
    return true;
  }
  function bind(original, sid, pageRef, title, dock) {
    const host = original.querySelector(".paper-selection-float");
    const pages = original.querySelector(".paper-pdf-pages");
    const knowledge = dock?.parentElement;
    const events = new AbortController(), signal = events.signal;
    let picked = null, verified = null, latestAnswer = "", history = [], ticket = 0, timer = null, dockScroll = 0;
    let expanded = false, docked = false;
    const root = `/api/documents/${encodeURIComponent(sid)}`;
    const send = (url, method, body) => api(url, {method,headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    function progress(page,total) {
      clearTimeout(timer);
      timer = setTimeout(() => send(root+"/reading-position","PUT",{page,total}).catch(error => {
        if (original.isConnected) toast(error.message);
      }), 300);
    }
    function unDock() {
      if (!docked) return;
      docked = false; original.append(host); dock.hidden = true;
      if (knowledge) knowledge.scrollTop = dockScroll;
      host.classList.remove("is-docked");
    }
    function close() {
      ++ticket; host.hidden = true; unDock(); picked = null;
    }
    function reflow() {
      if (!picked || host.hidden || docked) return;
      if (!place(original, pages, host, picked, !expanded)) close();
    }
    function expand() {
      expanded = true; host.classList.add("is-expanded");
      reflow();
    }
    function switchDock() {
      if (!dock || !picked) return;
      if (docked) { unDock(); host.querySelector("[data-dock]").textContent = "展开到右侧"; reflow(); return; }
      expand();
      if (!picked) return;
      dockScroll = knowledge?.scrollTop || 0;
      docked = true; dock.hidden = false; dock.append(host);
      host.classList.add("is-docked");
      for(const key of ["left","top","width","max-height"]) host.style.removeProperty(key);
      host.querySelector("[data-dock]").textContent = "返回浮窗";
      if (knowledge) knowledge.scrollTop = 0;
      dock.scrollIntoView({block:"nearest"});
    }
    function compose(withAnswer) {
      if (!verified) return;
      const evidence = verified.evidence, last = history[history.length-1];
      const content = withAnswer && last ? latestAnswer+" [1]" : evidence.evidence_text+" [1]";
      window.ResearchNotes?.compose({origin:withAnswer ? "ai" : "human",question:withAnswer ? last?.question : "",note_kind:withAnswer ? "interpretation" : "literature_fact",
        title:`${title} · 第 ${evidence.page_number} 页${withAnswer ? "解读" : "标注"}`.slice(0,200),content,
        wiki_pages:[pageRef],citations:[{citation_index:1,title,provenance:[evidence]}]});
    }
    function pick(value) {
      if (!host.hidden && picked?.page === value.page && picked.quote === value.quote &&
          picked.rect.every((v,i)=>Math.abs(v-value.rect[i])<.001)) return;
      close();
      const current = ++ticket;
      picked = value; verified = null; latestAnswer=""; history=[]; expanded = false;
      host.classList.remove("is-expanded");
      host.hidden=false;
      host.innerHTML=`<div class="paper-selection-toolbar" role="group" aria-label="选段操作">
        <button type="button" data-action="translate">翻译</button>
        <button type="button" data-ask>提问</button><button type="button" data-save disabled>笔记</button>
        <button type="button" data-copy>复制</button><button type="button" data-close aria-label="关闭选段工具">×</button>
        </div><div class="paper-selection-detail">
        <div class="paper-selection-heading"><strong>第 ${value.page} 页选段</strong><button type="button" class="text-button" data-dock>展开到右侧</button></div>
        <details class="paper-selection-quote"><summary>查看所选原文</summary><blockquote></blockquote></details>
        <p class="paper-selection-status" data-status aria-live="polite">正在核对原文位置…</p>
        <div class="paper-selection-answer"><output aria-live="polite"></output><div data-terms></div>
        <button type="button" class="text-button" data-answer-save hidden>保存解读笔记</button></div>
        <div class="paper-selection-prompts" hidden aria-label="快捷提问">
          <button type="button" data-quick-question="这段话是什么意思？">这段话是什么意思？</button>
          <button type="button" data-quick-question="这里的核心原理是什么？">核心原理是什么？</button>
          <button type="button" data-quick-question="为什么作者这样设计？">为什么这样设计？</button>
          <button type="button" data-quick-question="这段内容在整个方法中有什么作用？">在方法中有什么作用？</button>
        </div>
        <form class="paper-reading-actions"><input aria-label="选段提问" maxlength="800" required placeholder="围绕所选原文继续提问"><button type="submit" class="secondary">提问</button></form></div>`;
      host.querySelector("blockquote").textContent = value.quote;
      host.querySelector("[data-close]").onclick = close;
      host.querySelector("[data-dock]").onclick = switchDock;
      host.querySelector("[data-save]").onclick = () => compose(false);
      host.querySelector("[data-answer-save]").onclick = () => compose(true);
      host.querySelector("[data-copy]").onclick = async () => {
        try { await navigator.clipboard.writeText(value.quote); toast("已复制原文"); }
        catch { if(ticket===current){ expand(); host.querySelector(".paper-selection-quote").open = true; toast("无法访问剪贴板，请手动复制原文"); } }
      };
      host.querySelector("[data-ask]").onclick = () => {
        expand();
        if(ticket!==current) return;
        host.querySelector(".paper-selection-prompts").hidden = false;
        host.querySelector("form input").focus();
        reflow();
      };
      const output=host.querySelector("output"), status=host.querySelector("[data-status]");
      const controls=[...host.querySelectorAll("[data-action], [data-save], [data-quick-question], form button")];
      let pending=false;
      const busy = on => { pending=on; controls.forEach(el=>el.disabled=on); };
      async function run(action, question="") {
        if (pending || ticket !== current) return;
        if (action !== "locate") { expand(); if(ticket!==current) return; output.textContent="正在解读选区…"; }
        busy(true);
        try {
          const result=await send(root+"/reading/selection","POST",{page:value.page,quote:value.quote,rect:value.rect,action,question,history:history.slice(-4)});
          if (ticket !== current || !host.isConnected) return;
          verified=result;
          status.textContent=`已定位第 ${result.evidence.page_number} 页，字符 ${result.evidence.char_start}–${result.evidence.char_end}`;
          if (result.answer) {
            latestAnswer=result.answer;
            history.push({question:(question || (action === "translate" ? "翻译所选原文" : "解释所选原文")).slice(0,500),answer:result.answer.slice(0,2000)});
            output.textContent=result.answer;
            host.querySelector("[data-answer-save]").hidden=false;
          }
          const links=host.querySelector("[data-terms]");
          links.replaceChildren(...(result.terms || []).map(term=>{
            const link=document.createElement("button");
            link.className="text-button";link.textContent=term.title+" ↗";link.onclick=()=>goToWikiPage(term.id,term.title);return link;
          }));
        } catch(error) {
          if(ticket===current) { if(action==="locate") status.textContent=error.message; else output.textContent=error.message; expand(); }
        } finally {
          if(ticket===current) {busy(false);host.querySelector("[data-save]").disabled=!verified; reflow();}
        }
      }
      host.querySelectorAll("[data-action]").forEach(el=>el.onclick=()=>run(el.dataset.action));
      host.querySelectorAll("[data-quick-question]").forEach(el=>el.onclick=()=>run("ask",el.dataset.quickQuestion));
      host.querySelector("form").onsubmit=event=>{event.preventDefault();const field=event.target.querySelector("input");const q=field.value.trim();if(q&&!pending){field.value="";run("ask",q);}};
      host.querySelector(".paper-selection-quote").addEventListener("toggle",reflow);
      reflow();
      if(picked) run("locate");
    }
    pages.addEventListener("scroll",reflow,{passive:true,signal});
    window.addEventListener("resize",reflow,{signal});
    document.addEventListener("pointerdown",event=>{
      if (!host.hidden && !docked && !host.contains(event.target) && !document.querySelector("dialog[open]")) close();
    },{signal});
    document.addEventListener("keydown",event=>{
      if(event.key==="Escape" && !host.hidden && !document.querySelector("dialog[open]")) close();
    },{signal});
    const resize = typeof ResizeObserver === "function" ? new ResizeObserver(reflow) : null;
    resize?.observe(host); resize?.observe(pages);
    return {progress,pick,close,destroy(){close(); events.abort(); resize?.disconnect();}};
  }
  return {bind,position,place};
})();
