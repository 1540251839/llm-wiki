// Model actions are explicit; selecting a span and saving excerpts work offline.
window.ReadingSelection = (() => {
  function bind(original, sid, pageRef, title) {
    const host = original.querySelector(".paper-local-reading");
    let picked = null, verified = null, latestAnswer = "", history = [], ticket = 0, timer = null;
    const root = `/api/documents/${encodeURIComponent(sid)}`;
    const send = (url, method, body) => api(url, {method,headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    function progress(page,total) {
      clearTimeout(timer);
      timer = setTimeout(() => send(root+"/reading-position","PUT",{page,total}).catch(error => {
        if (original.isConnected) toast(error.message);
      }), 300);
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
      const current = ++ticket;
      picked = value; verified = null; latestAnswer=""; history=[];
      host.hidden=false;
      host.innerHTML=`<div class="section-head"><strong>第 ${value.page} 页选段</strong><button type="button" class="text-button" data-close>收起</button></div>
        <blockquote></blockquote><div class="paper-reading-actions">
        <button type="button" class="secondary" data-action="translate">翻译</button><button type="button" class="secondary" data-action="explain">解释</button><button type="button" class="text-button" data-save>标注入笔记</button></div>
        <form class="paper-reading-actions"><input aria-label="选段提问" maxlength="800" required placeholder="围绕所选原文提问"><button class="text-button">提问</button></form>
        <output aria-live="polite">正在核对原文位置…</output><div data-terms></div>
        <button type="button" class="text-button" data-answer-save hidden>保存解读笔记</button>`;
      host.querySelector("blockquote").textContent = value.quote;
      host.querySelector("[data-close]").onclick = () => { ++ticket;host.hidden=true; };
      host.querySelector("[data-save]").onclick = () => compose(false);
      host.querySelector("[data-answer-save]").onclick = () => compose(true);
      const output=host.querySelector("output");
      const controls=[...host.querySelectorAll("[data-action], [data-save], form button")];
      const busy = on => controls.forEach(el=>el.disabled=on);
      async function run(action, question="") {
        busy(true);
        if (action !== "locate") output.textContent="正在解读选区…";
        try {
          const result=await send(root+"/reading/selection","POST",{...picked,action,question,history:history.slice(-4)});
          if (ticket !== current || !host.isConnected) return;
          verified=result;
          if (result.answer) {
            latestAnswer=result.answer;
            history.push({question:(question || (action === "translate" ? "翻译所选原文" : "解释所选原文")).slice(0,500),answer:result.answer.slice(0,2000)});
            output.textContent=result.answer;
            host.querySelector("[data-answer-save]").hidden=false;
          } else output.textContent=`已定位第 ${result.evidence.page_number} 页，字符 ${result.evidence.char_start}–${result.evidence.char_end}`;
          const links=host.querySelector("[data-terms]");
          links.replaceChildren(...result.terms.map(term=>{
            const link=document.createElement("button");
            link.className="text-button";link.textContent=term.title+" ↗";link.onclick=()=>goToWikiPage(term.id,term.title);return link;
          }));
        } catch(error) {if(ticket===current) output.textContent=error.message;}
        finally {if(ticket===current) {busy(false);host.querySelector("[data-save]").disabled=!verified;}}
      }
      host.querySelectorAll("[data-action]").forEach(el=>el.onclick=()=>run(el.dataset.action));
      host.querySelector("form").onsubmit=event=>{event.preventDefault();const field=event.target.querySelector("input");const q=field.value.trim();if(q){field.value="";run("ask",q);}};
      run("locate");
    }
    return {progress,pick};
  }
  return {bind};
})();
