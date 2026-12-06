window.ReadingRegion = (() => {
  function bind(original, sid, viewer, closeSelection = () => {}) {
    const drawBtn=original.querySelector("[data-region-draw]"), marks=original.querySelector("[data-reader-marks]");
    const pages=original.querySelector(".paper-pdf-pages"), host=original.querySelector(".paper-region-reading");
    let armed=false, drag=null, revision=0, currentPage=1, anchor=null;
    const events = new AbortController(), signal = events.signal;
    function close() {
      ++revision; host.hidden=true; anchor=null; host.classList.remove("paper-region-float"); host.removeAttribute("style");
      if (drag) {
        const {node,mark,pointer}=drag; drag=null; mark.remove();
        if (node.hasPointerCapture?.(pointer)) node.releasePointerCapture(pointer);
      }
      if (armed) arm(false);
    }
    function reflow() { if(anchor && !host.hidden && !window.ReadingSelection.place(original,pages,host,anchor)) close(); }
    const root="/api/documents/"+encodeURIComponent(sid);
    function arm(on) {
      if (on) { closeSelection(); close(); window.getSelection()?.removeAllRanges(); }
      armed=on; pages.classList.toggle("is-selecting-region",on);
      drawBtn.setAttribute("aria-pressed",String(on));
      drawBtn.textContent=on ? "取消框选" : "框选图表 / 公式";
    }
    function show(html, position = null) {
      close(); closeSelection(); anchor=position;
      host.classList.toggle("paper-region-float", Boolean(anchor));
      host.hidden=false;
      host.innerHTML='<button type="button" class="text-button paper-focus-close" data-close>收起</button>'+html;
      host.querySelector("[data-close]").onclick=close;
      reflow();
      return revision;
    }
    function point(event, bounds) {
      const clamp=x=>Math.max(0, Math.min(1,x));
      return [clamp((event.clientX-bounds.left)/bounds.width),clamp((event.clientY-bounds.top)/bounds.height)];
    }
    async function preview(page,rect) {
      const id=show(`<strong>第 ${page} 页区域</strong><div class="region-content"><img alt="所选 PDF 原文区域" hidden>
        <div><select aria-label="选区类型"><option value="figure">插图 / 模型架构</option><option value="table">实验表格</option><option value="formula">公式</option></select>
        <input aria-label="图表提问" maxlength="800" placeholder="想了解哪一部分？"><button type="button" class="secondary" data-text>按原文文字解读</button>
        <button type="button" class="secondary" data-vision hidden>发送选区给视觉模型</button></div></div><output aria-live="polite">正在核对选区…</output>`, {page,rect});
      const output=host.querySelector("output");
      let request=0;
      async function load(action) {
        const seq=++request;
        const buttons=[...host.querySelectorAll("[data-text], [data-vision]")];
        buttons.forEach(b=>b.disabled=true);
        if(action!=="preview") output.textContent="正在解读所选区域…";
        try {
          const result=await api(root+"/reading/region", {method:"POST", headers:{"Content-Type":"application/json"},
            body:JSON.stringify({page,rect,kind:host.querySelector("select").value,question:host.querySelector("input").value.trim(),action})});
          if(id!==revision || seq!==request || !host.isConnected) return;
          const image=host.querySelector("img"); image.src=result.image; image.hidden=false;
          host.querySelector("[data-vision]").hidden=!result.vision_available;
          if(result.answer) output.textContent=(result.basis==="image" ? "视觉模型解读\n" : result.basis==="text" ? "依据框内及附近原文\n" : "")+result.answer;
          else output.textContent=result.selected_text || result.nearby_text || "此区域暂无可读取文字";
        } catch(error) { if(id===revision && seq===request) output.textContent=error.message; }
        finally {if(id===revision && seq===request) {buttons.forEach(b=>b.disabled=false); reflow();}}
      }
      host.querySelector("[data-text]").onclick=()=>load("explain");
      host.querySelector("[data-vision]").onclick=()=>load("vision");
      host.querySelector("select").onchange=()=>load("preview");
      load("preview");
    }
    drawBtn.onclick=()=>arm(!armed);
    pages.addEventListener("pointerdown",event=>{
      const node=event.target.closest(".paper-pdf-page");
      if(!armed || !node || event.button!==0) return;
      event.preventDefault(); const mark=document.createElement("div");mark.className="region-drag";node.append(mark);
      const bounds=node.getBoundingClientRect();drag={node,mark,bounds,start:point(event,bounds),pointer:event.pointerId};
      node.setPointerCapture(event.pointerId);
    },{signal});
    pages.addEventListener("pointermove",event=>{
      if(!drag || event.pointerId!==drag.pointer) return;
      const [x,y]=point(event,drag.bounds),[a,b]=drag.start;
      Object.assign(drag.mark.style,{left:Math.min(x,a)*100+"%",top:Math.min(y,b)*100+"%",width:Math.abs(x-a)*100+"%",height:Math.abs(y-b)*100+"%"});
    },{signal});
    pages.addEventListener("pointercancel",()=>{drag?.mark.remove(); drag=null;arm(false);},{signal});
    pages.addEventListener("pointerup",event=>{
      if(!drag || event.pointerId!==drag.pointer) return;
      event.preventDefault();
      const [x,y]=point(event,drag.bounds),[a,b]=drag.start,page=Number(drag.node.dataset.page);
      drag.mark.remove();drag=null;arm(false);
      if(Math.abs(x-a)<.006 || Math.abs(y-b)<.006) return toast("请拖出一个较大的矩形");
      preview(page,[Math.min(a,x),Math.min(b,y),Math.max(a,x),Math.max(b,y)]);
    },{signal});
    marks.onclick=async()=>{
      const page=currentPage, id=show(`<strong>第 ${page} 页笔记标注</strong><div data-marks>正在核对标注…</div>`);
      const box=host.querySelector("[data-marks]");
      try {
        const result=await api(root+"/reading/annotations?page="+page);
        if(id!==revision || !host.isConnected) return;
        box.textContent=result.items.length ? "" : "这一页尚无带原文位置的个人标注";
        for(const item of result.items){
          const row=document.createElement("p"), link=document.createElement("button"), open=document.createElement("button");
          link.className=open.className="text-button"; link.textContent=item.quote.slice(0,80);open.textContent="打开笔记";
          link.onclick=async()=>{
            try {
              const params = new URLSearchParams({page,start:item.start,end:item.end,parser_id:item.parser_id,parser_version:item.parser_version,highlight:true});
              const data=await api(root+"/evidence?"+params);
              if(id===revision) viewer()?.highlight(page,data.highlight.rects,data.highlight.granularity);
            } catch(error) {toast(error.message);}
          };
          open.onclick=()=>window.ResearchNotes.openExisting(item.note_id);
          row.append(link, open);box.append(row);
        }
      } catch(error) {if(id===revision)box.textContent=error.message;}
    };
    pages.addEventListener("scroll",reflow,{passive:true,signal});
    window.addEventListener("resize",reflow,{signal});
    document.addEventListener("keydown",event=>{if(event.key==="Escape" && !document.querySelector("dialog[open]") && (armed || anchor)) close();},{signal});
    document.addEventListener("pointerdown",event=>{if(anchor && !host.hidden && !host.contains(event.target)) close();},{signal});
    const resize = typeof ResizeObserver === "function" ? new ResizeObserver(reflow) : null;
    resize?.observe(host); resize?.observe(pages);
    return {page:number=>{currentPage=number;}, close, destroy(){close();events.abort();resize?.disconnect();}};
  }
  return {bind};
})();
