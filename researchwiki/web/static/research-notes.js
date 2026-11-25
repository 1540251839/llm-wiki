// Lightweight source-grounded note capture, inspired by Open Notebook.
// A saved AI answer is always a personal draft, never an approved Wiki fact.
window.ResearchNotes = (() => {
  let items = [], editing = null, draft = null, busy = false, request = 0, bound = false;
  const el = id => document.getElementById(id);
  const escaped = value => escapeHTML(value);
  const noteURL = id => "/api/research-notes/" + encodeURIComponent(id);

  function citationFromAnswer(answer) {
    const used = new Set([...String(answer.answer || "").matchAll(/\[(\d+)\]/g)].map(m => Number(m[1])));
    return (answer.sources || []).filter(s => used.has(Number(s.citation_index))).map(source => ({
      citation_index: Number(source.citation_index),
      title: source.title || "",
      provenance: (source.provenance || []).map(ref => ({
        source_id: ref.source_id, page_number: ref.page_number, char_start: ref.char_start,
        char_end: ref.char_end, parser_id: ref.parser_id, parser_version: ref.parser_version,
        evidence_text: ref.evidence_text
      }))
    }));
  }

  function flattened(citations) {
    return (citations || []).flatMap(group => (group.provenance || []).map(ref => ({
      ...ref, citation_index: group.citation_index,
      source_title: group.title || ref.name || ref.original_name || ref.source_id,
      source_available: true
    })));
  }

  function evidenceLink(ref) {
    if (!/^[0-9a-f]{64}$/.test(String(ref.source_id || "")) ||
        !Number.isInteger(Number(ref.page_number)) || Number(ref.page_number) < 1) return "";
    const start = Number(ref.char_start), end = Number(ref.char_end);
    if (!Number.isInteger(start) || !Number.isInteger(end) || start < 0 || end <= start) return "";
    return "/api/documents/" + ref.source_id + "/evidence?page=" + ref.page_number +
      "&start=" + start + "&end=" + end +
      (ref.parser_id ? "&parser_id=" + encodeURIComponent(ref.parser_id) : "") +
      (ref.parser_version ? "&parser_version=" + encodeURIComponent(ref.parser_version) : "");
  }

  function showEvidence(refs) {
    el("research-note-citation-count").textContent = String(refs.length);
    el("research-note-citations").innerHTML = refs.length ? refs.map(ref => {
      const link = ref.source_available !== false ? evidenceLink(ref) : "";
      const title = ref.source_title || ref.name || ref.source_id || "未知来源";
      return '<div class="research-note-reference"><strong>[' + Number(ref.citation_index) + '] ' +
        escaped(title) + '</strong><small>第 ' + Number(ref.page_number) + ' 页 · 原文位置 ' +
        Number(ref.char_start) + '–' + Number(ref.char_end) + '</small>' +
        (link ? '<a href="' + escaped(link) + '" target="_blank" rel="noopener noreferrer">打开原文证据 ↗</a>' :
          '<small>来源已失效或没有可核验的定位</small>') +
        '<details><summary>保存时的证据摘录</summary><p>' + escaped(ref.evidence_text || "") + '</p></details></div>';
    }).join("") : '<p class="muted">无可回查原文。笔记仅用于个人思考，不作为论文证据。</p>';
  }

  function openEditor(value) {
    if (!el("research-note-dialog")) return;
    editing = value.id || null;
    draft = value;
    el("research-note-heading").textContent = editing ? "编辑研究笔记" : "保存研究笔记";
    el("research-note-title").value = value.title || "";
    el("research-note-content").value = value.content || "";
    const fromAI = value.origin === "ai";
    el("research-note-status").textContent = fromAI ?
      (editing ? "AI 来源 · 可编辑的个人草稿；原始回答和证据快照保持不变。" :
        "来源：科研问答 · AI 草稿，尚未经人工核验。") :
      "人工笔记 · 仅用于个人研究积累";
    el("research-note-delete").classList.toggle("hidden", !editing);
    const refs = editing ? (value.evidence_refs || []) : flattened(value.citations || []);
    showEvidence(refs);
    const dialog = el("research-note-dialog");
    if (typeof dialog.showModal === "function") dialog.showModal();
    else dialog.setAttribute("open", "");
    el("research-note-title").focus();
  }

  function closeEditor() {
    const dialog = el("research-note-dialog");
    if (typeof dialog.close === "function") dialog.close();
    else dialog.removeAttribute("open");
    editing = null;
    draft = null;
  }

  async function openExisting(id) {
    try { openEditor(await api(noteURL(id))); }
    catch (error) { toast("读取笔记失败：" + error.message); }
  }

  function renderList() {
    el("research-note-count").textContent = String(items.length);
    el("research-note-list").innerHTML = items.length ? items.map(note =>
      '<button type="button" class="research-note-entry" data-research-note="' + escaped(note.id) + '">' +
      '<strong>' + escaped(note.title) + '</strong><small>' +
      (note.origin === "ai" ? "AI 草稿" : "人工笔记") + ' · ' +
      (note.evidence_count || 0) + ' 处原文 · ' + escaped(formatDate(note.updated_at)) +
      '</small></button>').join("") :
      '<p class="muted">暂无研究笔记。可手动创建，或在回答完成后保存。</p>';
  }

  async function refresh() {
    if (!el("research-note-list")) return;
    const current = ++request;
    try {
      const response = await api("/api/research-notes?limit=100");
      if (current !== request) return;
      items = response.items || [];
      renderList();
      el("research-note-count").textContent = String(response.total ?? items.length);
    } catch (error) {
      if (current === request) el("research-note-list").textContent = "读取笔记失败：" + error.message;
    }
  }

  function reset() {
    request += 1;
    items = [];
    closeEditor();
    if (el("research-note-list")) {
      el("research-note-list").textContent = "正在读取当前资料库的研究笔记…";
      el("research-note-count").textContent = "0";
    }
  }

  async function submit(event) {
    event.preventDefault();
    if (busy || !draft) return;
    const title = el("research-note-title").value.trim();
    const content = el("research-note-content").value.trim();
    if (!title || !content) { toast("研究笔记标题和内容不能为空"); return; }
    busy = true; el("research-note-submit").disabled = true;
    try {
      if (editing) {
        await api(noteURL(editing), {method:"PATCH",headers:{"Content-Type":"application/json"},
          body:JSON.stringify({title,content})});
      } else {
        await api("/api/research-notes", {method:"POST",headers:{"Content-Type":"application/json"},
          body:JSON.stringify({title,content,origin:draft.origin || "human",
            question:draft.question || "",citations:draft.citations || []})});
      }
      closeEditor();
      toast("研究笔记已保存到本地");
      await refresh();
    } catch (error) { toast("保存失败：" + error.message); }
    finally { busy = false; el("research-note-submit").disabled = false; }
  }

  async function remove() {
    if (!editing || busy || !window.confirm("确定删除这条研究笔记吗？此操作不会删除原论文。")) return;
    busy = true;
    try {
      await api(noteURL(editing),{method:"DELETE"});
      closeEditor();
      toast("研究笔记已删除");
      await refresh();
    } catch (error) { toast("删除失败：" + error.message); }
    finally { busy = false; }
  }

  function answerAction(value, host) {
    if (!host || !value || !value.answer?.trim() ||
        !["llm", "local_evidence"].includes(value.mode)) return;
    const holder = document.createElement("div");
    holder.className = "research-note-save";
    holder.innerHTML = '<button type="button" class="secondary">保存为研究笔记</button>' +
      '<small>保留原文出处；不会把 AI 结论自动写入事实 Wiki。</small>';
    holder.querySelector("button").addEventListener("click", () => {
      const question = value.question || el("ask-question").textContent || "科研问答";
      openEditor({origin:"ai", title:question.slice(0,200), content:value.answer,
        question, citations:citationFromAnswer(value)});
    });
    host.appendChild(holder);
  }

  function bind() {
    if (bound || !el("research-note-form")) return;
    bound = true;
    el("research-note-form").addEventListener("submit", submit);
    el("research-note-new").addEventListener("click", () =>
      openEditor({origin:"human",title:"",content:"",citations:[]}));
    el("research-note-list").addEventListener("click", event => {
      const button = event.target.closest("[data-research-note]");
      if (button) openExisting(button.dataset.researchNote);
    });
    el("research-note-close").addEventListener("click", closeEditor);
    el("research-note-cancel").addEventListener("click", closeEditor);
    el("research-note-delete").addEventListener("click", remove);
  }

  return {bind,refresh,reset,answerAction};
})();
