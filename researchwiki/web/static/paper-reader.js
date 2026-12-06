// Paged original-text reader for the Paper Wiki. PDF.js is vendored under
// /assets/vendor/pdfjs and loaded only when a paper is opened beside its original.
window.PaperReader = (() => {
  const base = "/assets/vendor/pdfjs/";
  let library = null;

  function pdfjs() {
    library ||= import(base + "pdf.min.mjs").then(module => {
      module.GlobalWorkerOptions.workerSrc = base + "pdf.worker.min.mjs";
      return module;
    });
    return library;
  }

  function mount(host, url, {onPage, onSelect, onDestroy, initialPage = 1} = {}) {
    let task = null, doc = null, destroyed = false, zoom = 1, width = 0, current = 1;
    let observer = null, resizeTimer = null, highlightTicket = 0;
    const slots = [], sizes = [];
    host.innerHTML = '<div class="empty-state">正在加载 PDF…</div>';

    function fitScale(index) {
      const available = Math.max(240, host.clientWidth - 28);
      return available / sizes[index].width * zoom;
    }

    function cancel(slot) {
      slot.textTask?.cancel();
      slot.textTask = null;
      slot.node.querySelector(".paper-text-layer")?.remove();
      slot.task?.cancel();
      slot.task = null;
      slot.scale = 0;
    }

    async function draw(index) {
      const slot = slots[index], scale = fitScale(index);
      if (destroyed || slot.scale === scale) return;
      cancel(slot);
      slot.scale = scale;
      try {
        const page = await doc.getPage(index + 1);
        if (destroyed || slot.scale !== scale) return;
        const ratio = window.devicePixelRatio || 1;
        const viewport = page.getViewport({scale: scale * ratio});
        const canvas = document.createElement("canvas");
        canvas.width = Math.floor(viewport.width);
        canvas.height = Math.floor(viewport.height);
        canvas.style.width = Math.floor(viewport.width / ratio) + "px";
        canvas.style.height = Math.floor(viewport.height / ratio) + "px";
        slot.task = page.render({canvas, viewport});
        await slot.task.promise;
        if (destroyed || slot.scale !== scale) return;
        slot.task = null;
        slot.node.querySelector("canvas")?.remove();
        slot.node.prepend(canvas);
        const lib = await pdfjs();
        const viewportCSS = page.getViewport({scale});
        const layer = document.createElement("div");
        layer.className = "paper-text-layer";
        layer.style.setProperty("--total-scale-factor", viewportCSS.scale * page.userUnit);
        slot.node.append(layer);
        const textTask = new lib.TextLayer({textContentSource:page.streamTextContent(), container:layer, viewport:viewportCSS});
        slot.textTask = textTask;
        try { await textTask.render(); }
        catch { layer.remove(); }
        finally { if (slot.textTask === textTask) slot.textTask = null; }
      } catch (error) {
        if (error?.name !== "RenderingCancelledException" && !destroyed) {
          slot.scale = 0;
          slot.node.dataset.error = "这一页渲染失败";
        }
      }
    }

    function layout() {
      slots.forEach((slot, index) => {
        const scale = fitScale(index);
        slot.node.style.width = Math.floor(sizes[index].width * scale) + "px";
        slot.node.style.height = Math.floor(sizes[index].height * scale) + "px";
        if (slot.scale && slot.scale !== scale) {
          cancel(slot);
          slot.node.querySelector("canvas")?.remove();
        }
      });
      observer?.disconnect();
      observer = new IntersectionObserver(entries => entries.forEach(entry => {
        if (entry.isIntersecting) draw(Number(entry.target.dataset.index));
      }), {root: host, rootMargin: "800px 0px"});
      slots.forEach(slot => observer.observe(slot.node));
    }

    function report() {
      const top = host.scrollTop + host.clientHeight * 0.3;
      let index = 0;
      while (index + 1 < slots.length && slots[index + 1].node.offsetTop <= top) index++;
      if (index + 1 !== current || !report.started) {
        report.started = true;
        current = index + 1;
        onPage?.(current, slots.length);
      }
    }

    function pickText(event) {
      if (event?.defaultPrevented || host.classList.contains("is-selecting-region")) return;
      const selection = window.getSelection();
      if (!selection?.rangeCount || selection.isCollapsed) return;
      const range = selection.getRangeAt(0);
      const layer = range.startContainer.parentElement?.closest(".paper-text-layer");
      if (!layer || !host.contains(layer) || !layer.contains(range.endContainer)) return;
      const quote = selection.toString().trim();
      if (!quote) return;
      if (quote.length > 4000) return toast("每次最多选取 4000 个字符");
      const box = range.getBoundingClientRect(), page = layer.parentElement.getBoundingClientRect();
      const clamp = value => Math.max(0, Math.min(1, value));
      const rect = [clamp((box.left-page.left)/page.width), clamp((box.top-page.top)/page.height),
                    clamp((box.right-page.left)/page.width), clamp((box.bottom-page.top)/page.height)];
      onSelect?.({page:Number(layer.parentElement.dataset.page), quote, rect});
    }

    function goTo(number, flash = true) {
      if (!slots.length) return;
      const index = Math.min(slots.length, Math.max(1, Number(number) || 1)) - 1;
      host.scrollTo({top: slots[index].node.offsetTop - 10, behavior: "smooth"});
      if (!flash) return;
      slots.forEach(slot => slot.node.classList.remove("is-target"));
      slots[index].node.classList.add("is-target");
      setTimeout(() => slots[index]?.node.classList.remove("is-target"), 1800);
    }

    function clearHighlight() {
      ++highlightTicket;
      slots.forEach(slot => slot.node.querySelector(".paper-pdf-highlight")?.remove());
    }

    function highlight(number, rects, granularity) {
      clearHighlight();
      const ticket = highlightTicket;
      return ready.then(() => {
        if (destroyed || ticket !== highlightTicket || !slots[number - 1]) return;
        const slot = slots[number - 1];
        const valid = (Array.isArray(rects) ? rects : []).filter(r =>
          Array.isArray(r) && r.length === 4 && r.every(n => Number.isFinite(n) && n >= 0 && n <= 1)
          && r[2] > r[0] && r[3] > r[1]);
        if (!valid.length || !["text", "block"].includes(granularity)) { goTo(number); return; }
        const layer = document.createElement("div");
        layer.className = "paper-pdf-highlight " + (granularity === "block" ? "is-block" : "is-text");
        layer.setAttribute("aria-hidden", "true");
        for (const [x0,y0,x1,y1] of valid) {
          const mark = document.createElement("span");
          Object.assign(mark.style, {left: x0*100+"%", top: y0*100+"%", width: (x1-x0)*100+"%", height: (y1-y0)*100+"%"});
          layer.append(mark);
        }
        slot.node.append(layer);
        const top = Math.min(...valid.map(r => r[1]));
        host.scrollTo({top: Math.max(0, slot.node.offsetTop + slot.node.offsetHeight * top - 45), behavior:"smooth"});
      });
    }

    const ready = pdfjs().then(async lib => {
      if (destroyed) return 0;
      task = lib.getDocument({url, cMapUrl: base + "cmaps/", cMapPacked: true,
        standardFontDataUrl: base + "standard_fonts/", wasmUrl: base + "wasm/", iccUrl: base + "iccs/",
        isEvalSupported: false, enableXfa: false});
      doc = await task.promise;
      if (destroyed) return 0;
      host.replaceChildren();
      for (let number = 1; number <= doc.numPages; number++) {
        const page = await doc.getPage(number);
        if (destroyed) return 0;
        const viewport = page.getViewport({scale: 1});
        sizes.push({width: viewport.width, height: viewport.height});
        const node = document.createElement("div");
        node.className = "paper-pdf-page";
        node.dataset.index = String(number - 1);
        node.dataset.page = String(number);
        host.append(node);
        slots.push({node, scale: 0, task: null});
      }
      width = host.clientWidth;
      layout();
      if (slots[initialPage - 1]) host.scrollTop = Math.max(0, slots[initialPage - 1].node.offsetTop - 10);
      report();
      host.addEventListener("pointerup", pickText);
      host.addEventListener("keyup", pickText);
      host.addEventListener("scroll", report, {passive: true});
      if (typeof ResizeObserver === "function") {
        const resize = new ResizeObserver(() => {
          clearTimeout(resizeTimer);
          resizeTimer = setTimeout(() => {
            if (destroyed || Math.abs(host.clientWidth - width) < 8) return;
            width = host.clientWidth;
            layout();
          }, 160);
        });
        resize.observe(host);
        slots.resize = resize;
      }
      return doc.numPages;
    }).catch(error => {
      if (!destroyed) host.innerHTML = `<div class="empty-state">PDF 加载失败：${escapeHTML(error?.message || error)}</div>`;
      return 0;
    });

    return {
      ready,
      goTo: number => ready.then(() => goTo(number)),
      clearHighlight,
      highlight,
      step: delta => ready.then(() => goTo(current + delta, false)),
      zoom: direction => ready.then(() => {
        const page = current;
        zoom = Math.min(3, Math.max(0.5, Math.round((zoom + direction * 0.15) * 100) / 100));
        layout();
        goTo(page, false);
      }),
      destroy() {
        destroyed = true;
        onDestroy?.();
        clearHighlight();
        clearTimeout(resizeTimer);
        observer?.disconnect();
        slots.resize?.disconnect();
        slots.forEach(cancel);
        host.removeEventListener("scroll", report);
        host.removeEventListener("pointerup", pickText);
        host.removeEventListener("keyup", pickText);
        task?.destroy();
      },
    };
  }

  return {mount};
})();
