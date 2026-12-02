// The reader and captured notes use the same final, inline citation numbers.
function answerCitationIds(answer) {
  if (Array.isArray(answer.statements)) {
    return new Set(answer.statements.filter(s => s.kind === "source_fact")
      .flatMap(s => s.evidence_ids || []).map(Number));
  }
  const body = String(answer.answer || "").split(/^\s*(?:#{1,6}\s*)?(?:Sources|参考来源|引用来源)\s*[:：]?\s*$/im)[0];
  return new Set([...body.matchAll(/\[(\d+)\]/g)].map(match => Number(match[1])));
}

// Lightweight source-grounded note capture, inspired by Open Notebook.
// A saved AI answer is always a personal draft, never an approved Wiki fact.
window.ResearchNotes = (() => {
  let items = [], editing = null, draft = null, busy = false, request = 0, bound = false;
  let linkedPages = new Map(), candidates = [], candidateRequest = 0, searchTimer, editorRequest = 0;
  let workspaceRequest = 0, workspaceDetailRequest = 0, workspaceOffset = 0, workspaceTotal = 0;
  let workspaceSelected = null, workspaceNote = null, workspaceTimer;
  const workspaceLimit = 20;
  const kinds = {literature_fact:"文献事实", interpretation:"个人理解", hypothesis:"研究假设", experiment_proposal:"实验建议"};
  const pageTypes = {paper:"论文", method:"方法", dataset:"数据集", topic:"主题"};
  const el = id => document.getElementById(id);
  const escaped = value => escapeHTML(value);
  const noteURL = id => "/api/research-notes/" + encodeURIComponent(id);

  function citationFromAnswer(answer) {
    const used = answerCitationIds(answer);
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

  function answerExcerpts(value) {
    if (value.statements?.length) {
      return value.statements.filter(row => row.text?.trim()).map(row => {
        const ids = row.kind === "source_fact" ? [...new Set(row.evidence_ids || [])] : [];
        return row.text.trim() + ids.filter(id => !row.text.includes("[" + id + "]")).map(id => " [" + id + "]").join("");
      });
    }
    return String(value.answer || "").split(/^\s*(?:#{1,6}\s*)?(?:Sources|参考来源|引用来源)\s*[:：]?\s*$/im)[0]
      .split(/\n\s*\n/).map(p => p.trim()).filter(p => p && !/^#{1,6} [^\n]*$/.test(p));
  }

  function pickExcerpt() {
    if (!draft?.answer) return;
    const choice = el("note-excerpt").value;
    draft.selected_only = choice !== "";
    const content = draft.selected_only ? draft.excerpts[Number(choice)] : draft.answer.answer;
    const used = answerCitationIds({answer:content});
    const all = citationFromAnswer(draft.answer);
    draft.citations = draft.selected_only ? all.filter(c => used.has(c.citation_index)) : all;
    el("research-note-content").value = content;
    showEvidence(flattened(draft.citations));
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

  function renderWikiLinks() {
    el("note-wiki-selected").innerHTML = [...linkedPages.values()].map(page => {
      const name = escaped(page.display_title || page.title);
      const link = page.available === false
        ? '<span>' + name + ' <small>暂不可用</small></span>'
        : '<a target="_blank" rel="noopener noreferrer" href="/#wiki/' + escaped(encodeURIComponent(page.stable_id)) +
          '" title="在新标签页打开">' + name + ' ↗</a>';
      return '<li><small>' + escaped(pageTypes[page.type]) + '</small>' + link +
        '<button type="button" data-unlink-page="' + escaped(page.stable_id) +
        '" aria-label="移除关联 ' + name + '">移除</button></li>';
    }).join("") || '<li class="muted">尚未关联知识页</li>';
    el("note-wiki-results").innerHTML = candidates.map(page => {
      const selected = linkedPages.has(page.stable_id);
      return '<li><button type="button" data-link-page="' + escaped(page.stable_id) + '"' +
        (selected ? ' disabled' : '') + '><small>' + escaped(pageTypes[page.type]) + '</small><span>' +
        escaped(page.display_title || page.title) + '</span><span>' + (selected ? '已添加' : '添加') + '</span></button></li>';
    }).join("");
  }

  function searchWiki(debounce = false) {
    const ticket = ++candidateRequest;
    clearTimeout(searchTimer);
    candidates = [];
    renderWikiLinks();
    const status = el("note-wiki-status");
    status.textContent = "正在查找知识页…";
    const lookup = async () => {
      try {
        const q = encodeURIComponent(el("note-wiki-query").value.trim());
        const type = encodeURIComponent(el("note-wiki-type").value);
        const result = await api("/api/wiki/pages?limit=25&q=" + q + "&type=" + type);
        if (ticket !== candidateRequest) return;
        candidates = result.items.filter(page => page.stable_id && Object.hasOwn(pageTypes, page.type));
        status.textContent = !candidates.length ? "没有匹配的知识页。" :
          result.total > result.items.length ? "显示前 25 页，可输入关键词缩小范围。" : "";
        renderWikiLinks();
      } catch (error) {
        if (ticket === candidateRequest) status.textContent = "查找失败，重新搜索可重试。" + error.message;
      }
    };
    if (debounce) searchTimer = setTimeout(lookup, 200);
    else return lookup();
  }

  function renderSuggestions(note) {
    const pages = (note.wiki_pages || []).filter(p => p.available && ["method","dataset","topic"].includes(p.type));
    const visible = note.id && note.note_kind === "literature_fact";
    el("note-suggestion-panel").classList.toggle("hidden", !visible);
    el("note-suggestion-target").innerHTML = pages.map(p => '<option value="' + escaped(p.stable_id) + '">' +
      escaped(p.title) + '</option>').join("");
    el("note-propose").disabled = !pages.length;
    el("note-suggestion-feedback").textContent = visible && !pages.length ? "先关联并保存一个方法、数据集或主题页。" : "";
    el("note-suggestions").innerHTML = (note.wiki_suggestions || []).map(s => {
      const links = s.evidence_refs.map(ref => '<p><a target="_blank" rel="noopener noreferrer" href="' +
        escaped(evidenceLink(ref)) + '">' + escaped(ref.source_title) + ' · 第 ' + Number(ref.page_number) +
        ' 页 ↗</a><br>' + escaped(ref.quote) + '</p>').join("");
      return '<details><summary>' + escaped(s.entity_title) + ' · ' + ({accepted:"已确认",stale:"预览已过期",pending:"待核对"}[s.status] || "") +
        '</summary><p>' + escaped(s.statement) + '</p>' + links +
        (s.status !== "pending" ? '' : '<button type="button" class="secondary" data-confirm-suggestion="' +
          escaped(s.id) + '">确认将这条知识写入 Wiki</button>') + '</details>';
    }).join("");
  }

  async function reviewSuggestion(id = "") {
    if (!editing || busy) return;
    const note = draft, feedback = el("note-suggestion-feedback"), target = el("note-suggestion-target").value;
    if (el("research-note-content").value !== note.content || el("note-kind").value !== note.note_kind ||
        [...linkedPages.keys()].sort().join(",") !== note.wiki_pages.map(p => p.stable_id).sort().join(",")) {
      feedback.textContent = "请先保存本次编辑，再核对更新建议。";
      return;
    }
    busy = true; el("research-note-form").inert = true;
    const url = noteURL(editing);
    try {
      const result = await api(url + "/wiki-suggestions" + (id ? "/" + encodeURIComponent(id) + "/confirm" : ""),
        {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(id ? {confirm:true} : {entity_id:target})});
      const latest = await api(url);
      if (draft !== note) return;
      draft.wiki_suggestions = latest.wiki_suggestions;
      renderSuggestions(draft);
      el("note-suggestion-target").value = target;
      feedback.textContent = id ? "这条知识已确认，可在关联 Wiki 查看。" :
        result.items.length ? "展开建议，核对陈述及对应原文。" : "未找到与选段引用位置精确对应、可新增的已支持 Claim。";
    } catch (error) { feedback.textContent = error.message; }
    finally { busy = false; el("research-note-form").inert = false; }
  }

  function openEditor(value) {
    if (!el("research-note-dialog")) return;
    ++editorRequest;
    ++candidateRequest;
    linkedPages = new Map((value.wiki_pages || []).map(page => [page.stable_id, page]));
    candidates = [];
    el("note-wiki-picker").open = false;
    el("note-wiki-query").value = el("note-wiki-type").value = "";
    el("note-wiki-status").textContent = el("research-note-error").textContent = "";
    renderWikiLinks();
    editing = value.id || null;
    draft = value;
    el("note-kind").value = value.note_kind || "interpretation";
    value.excerpts = value.answer ? answerExcerpts(value.answer) : [];
    el("note-excerpt-field").classList.toggle("hidden", !value.excerpts.length);
    el("note-excerpt").innerHTML = '<option value="">完整回答</option>' +
      value.excerpts.map((row,i) => '<option value="' + i + '">第 ' + (i+1) + ' 段 · ' +
        escaped(row.slice(0,55)) + '</option>').join("");
    el("note-excerpt").value = "";
    renderSuggestions(value);
    el("research-note-heading").textContent = editing ? "编辑研究笔记" : "保存研究笔记";
    el("research-note-title").value = value.title || "";
    el("research-note-content").value = value.content || "";
    const fromAI = value.origin === "ai";
    el("research-note-status").textContent = fromAI ?
      (editing ? "AI 来源 · 可编辑的个人草稿；原始回答和证据快照保持不变。" :
        "来源：科研问答 · AI 草稿，尚未经人工核验。") :
      !editing && value.citations?.length ?
        "原文选摘 · 保存时逐条回到原件核对；笔记不会直接写入正式知识区。" :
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
    ++editorRequest;
    ++candidateRequest;
    clearTimeout(searchTimer);
    const dialog = el("research-note-dialog");
    if (typeof dialog.close === "function") dialog.close();
    else dialog.removeAttribute("open");
    editing = null;
    draft = null;
  }

  async function openExisting(id) {
    const current = ++editorRequest;
    try {
      const note = await api(noteURL(id));
      if (current === editorRequest) openEditor(note);
    } catch (error) { if (current === editorRequest) toast("读取笔记失败：" + error.message); }
  }

  function renderList() {
    el("research-note-count").textContent = String(items.length);
    el("research-note-list").innerHTML = items.length ? items.map(note =>
      '<button type="button" class="research-note-entry" data-research-note="' + escaped(note.id) + '">' +
      '<strong>' + escaped(note.title) + '</strong><small>' +
      (kinds[note.note_kind] || "个人理解") + " · " + (note.origin === "ai" ? "AI 草稿" : "人工笔记") + ' · ' +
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

  async function previewWorkspace(id) {
    const current = ++workspaceDetailRequest;
    workspaceSelected = id;
    workspaceNote = null;
    const pane = el("notes-workspace-detail");
    if (!pane) return;
    pane.textContent = "正在读取笔记…";
    try {
      const note = await api(noteURL(id));
      if (current !== workspaceDetailRequest) return;
      workspaceNote = note;
      const refs = (note.evidence_refs || []).map(ref => '<li>' + escaped(ref.source_title || "论文") +
        ' · 第 ' + escaped(ref.page_number) + ' 页 · ' + escaped(ref.char_start) + '–' + escaped(ref.char_end) +
        (ref.source_available ? ' <a href="' + escaped(evidenceLink(ref)) + '" target="_blank" rel="noopener">查看原文 ↗</a>' : ' · 原件暂不可用') + '</li>').join("");
      const links = (note.wiki_pages || []).map(p => '<li>' + (p.available ?
        '<a href="/#wiki/' + encodeURIComponent(p.stable_id) + '" target="_blank" rel="noopener">' + escaped(p.title) + ' ↗</a>' :
        escaped(p.title) + ' · 暂不可用') + '</li>').join("");
      pane.innerHTML = '<div class="section-head"><div><h2>' + escaped(note.title) + '</h2><p class="muted">' +
        escaped(kinds[note.note_kind] || "个人理解") + ' · ' + escaped(formatDate(note.updated_at)) +
        '</p></div><div class="top-actions"><button class="secondary" data-workspace-action="export">导出 Markdown</button><button class="primary" data-workspace-action="edit">编辑笔记</button></div></div>' +
        '<div class="note-workspace-content"></div><details open class="wiki-supplement"><summary>原文证据快照</summary><ul>' +
        (refs || "<li>暂无原文证据</li>") + '</ul></details><details class="wiki-supplement"><summary>关联知识页</summary><ul>' +
        (links || "<li>暂无关联</li>") + '</ul></details><p class="muted">个人研究笔记，不自动进入正式知识区。</p>';
      const body = pane.querySelector(".note-workspace-content");
      body.innerHTML = renderMarkdown(note.content, false);
    } catch (error) {
      if (current === workspaceDetailRequest) pane.textContent = "读取笔记失败：" + error.message;
    }
  }

  async function refreshWorkspace(resetPage = false) {
    const list = el("notes-workspace-list");
    if (!list) return;
    if (resetPage) workspaceOffset = 0;
    const current = ++workspaceRequest;
    const params = new URLSearchParams({limit:String(workspaceLimit), offset:String(workspaceOffset), q:el("notes-workspace-search").value.trim()});
    if (el("notes-workspace-kind").value) params.set("kind", el("notes-workspace-kind").value);
    try {
      const response = await api("/api/research-notes?" + params.toString());
      if (current !== workspaceRequest) return;
      workspaceTotal = response.total ?? 0;
      if (workspaceOffset && workspaceOffset >= workspaceTotal) {
        workspaceOffset = Math.max(0, Math.floor((workspaceTotal - 1) / workspaceLimit) * workspaceLimit);
        return refreshWorkspace();
      }
      const rows = response.items || [];
      el("notes-workspace-count").textContent = String(workspaceTotal);
      el("notes-workspace-prev").disabled = workspaceOffset === 0;
      el("notes-workspace-next").disabled = workspaceOffset + workspaceLimit >= workspaceTotal;
      list.innerHTML = rows.length ? rows.map(note =>
        '<button type="button" class="research-note-entry" data-workspace-note="' + escaped(note.id) + '"><strong>' +
        escaped(note.title) + '</strong><small>' + escaped(kinds[note.note_kind] || "个人理解") +
        ' · ' + (note.evidence_count || 0) + ' 处原文 · ' + escaped(formatDate(note.updated_at)) + '</small></button>').join("") :
        '<p class="muted">没有符合条件的研究笔记。</p>';
      if (rows.length) {
        await previewWorkspace(rows.some(row => row.id === workspaceSelected) ? workspaceSelected : rows[0].id);
      } else {
        ++workspaceDetailRequest; workspaceSelected = workspaceNote = null;
        el("notes-workspace-detail").textContent = "暂无笔记。可从论文精读或科研问答中保存，也可手动新建。";
      }
    } catch (error) {
      if (current === workspaceRequest) list.textContent = "读取笔记失败：" + error.message;
    }
  }

  function exportWorkspaceNote() {
    if (!workspaceNote) return;
    const note = workspaceNote;
    const provenance = (note.evidence_refs || []).map(ref => {
      const path = evidenceLink(ref);
      const locator = ref.source_available && path ? " · [返回原文](" + new URL(paperEvidenceHref(path), location.href).href +
        ") · [定位数据](" + new URL(path, location.href).href + ")" : "";
      return "- [" + ref.citation_index + "] " + ref.source_title + " · p." + ref.page_number + " · " +
        ref.char_start + "–" + ref.char_end + " · " + ref.source_id + locator + "\n\n" +
        ref.evidence_text.split(/\r?\n/).map(line => "  > " + line).join("\n");
    }).join("\n\n");
    const pages = (note.wiki_pages || []).map(page => "- " + page.title + (page.available ?
      " · [打开知识页](" + new URL("/#wiki/" + encodeURIComponent(page.stable_id), location.href).href + ")" :
      " · 暂不可用")).join("\n");
    const content = "# " + note.title + "\n\n" + (kinds[note.note_kind] || "个人理解") + "\n\n" + note.content +
      "\n\n## 原文证据快照\n\n" + (provenance || "暂无") + (pages ? "\n\n## 关联知识页\n\n" + pages : "") + "\n";
    const url = URL.createObjectURL(new Blob([content], {type:"text/markdown;charset=utf-8"}));
    const anchor = document.createElement("a");
    anchor.href = url; anchor.download = "research-note-" + note.id + ".md"; anchor.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  function reset() {
    request += 1;
    workspaceRequest += 1;
    workspaceDetailRequest += 1;
    clearTimeout(workspaceTimer);
    workspaceOffset = workspaceTotal = 0;
    workspaceSelected = workspaceNote = null;
    if (el("notes-workspace-list")) el("notes-workspace-list").textContent = "";
    if (el("notes-workspace-detail")) el("notes-workspace-detail").textContent = "请选择研究笔记。";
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
    const feedback = el("research-note-error");
    if (!title || !content) { feedback.textContent = "请输入研究笔记标题和内容。"; return; }
    feedback.textContent = "";
    const keys = [...linkedPages.keys()];
    const oldKeys = new Set((draft.wiki_pages || []).map(page => page.stable_id));
    const linksChanged = keys.length !== oldKeys.size || keys.some(key => !oldKeys.has(key));
    busy = true; el("research-note-form").inert = true; el("research-note-submit").disabled = true;
    try {
      if (editing) {
        await api(noteURL(editing), {method:"PATCH",headers:{"Content-Type":"application/json"},
          body:JSON.stringify({title,content,...(el("note-kind").value !== (draft.note_kind || "interpretation") ?
            {note_kind:el("note-kind").value} : {}),...(linksChanged ? {wiki_page_keys:keys} : {})})});
      } else {
        await api("/api/research-notes", {method:"POST",headers:{"Content-Type":"application/json"},
          body:JSON.stringify({title,content,origin:draft.origin || "human",note_kind:el("note-kind").value,
            selected_only:Boolean(draft.selected_only),
            research_mode:draft.research_mode || "normal",question:draft.question || "",citations:draft.citations || [],wiki_page_keys:keys})});
      }
      closeEditor();
      document.dispatchEvent(new Event("research-notes-changed"));
      toast("研究笔记已保存到本地");
      void refresh();
      if (el("view-notes")?.classList.contains?.("active")) void refreshWorkspace();
    } catch (error) { feedback.textContent = "保存失败。" + error.message; }
    finally { busy = false; el("research-note-form").inert = false; el("research-note-submit").disabled = false; }
  }

  async function remove() {
    if (!editing || busy || !window.confirm("确定删除这条研究笔记吗？此操作不会删除原论文。")) return;
    busy = true; el("research-note-form").inert = true;
    try {
      await api(noteURL(editing),{method:"DELETE"});
      closeEditor();
      document.dispatchEvent(new Event("research-notes-changed"));
      toast("研究笔记已删除");
      void refresh();
      if (el("view-notes")?.classList.contains?.("active")) void refreshWorkspace();
    } catch (error) { el("research-note-error").textContent = "删除失败。" + error.message; }
    finally { busy = false; el("research-note-form").inert = false; }
  }

  function answerAction(value, host) {
    if (!host || !value || !value.answer?.trim() ||
        !["llm", "local_evidence", "model_knowledge", "augmented_answer", "partial_answer"].includes(value.mode)) return;
    const holder = document.createElement("div");
    holder.className = "research-note-save";
    holder.innerHTML = '<button type="button" class="secondary">保存为研究笔记</button>' +
      '<small>保存为个人研究草稿，保留正文引用及其原文位置。</small>';
    holder.querySelector("button").addEventListener("click", () => {
      const question = value.question || el("ask-question").textContent || "科研问答";
      openEditor({origin:"ai", answer:value, title:question.slice(0,200), content:value.answer,
        question, research_mode:value.research_mode || "normal", citations:citationFromAnswer(value)});
    });
    host.appendChild(holder);
  }

  function bind() {
    if (bound || !el("research-note-form")) return;
    bound = true;
    el("note-excerpt").addEventListener("change", pickExcerpt);
    el("note-propose").addEventListener("click", () => reviewSuggestion());
    el("note-suggestions").addEventListener("click", event => {
      const button = event.target.closest("[data-confirm-suggestion]");
      if (button) reviewSuggestion(button.dataset.confirmSuggestion);
    });
    el("research-note-form").addEventListener("submit", submit);
    el("notes-workspace-new")?.addEventListener("click", () => openEditor({origin:"human",title:"",content:"",citations:[]}));
    el("notes-workspace-search")?.addEventListener("input", () => {
      clearTimeout(workspaceTimer);
      workspaceTimer = setTimeout(() => refreshWorkspace(true), 250);
    });
    el("notes-workspace-kind")?.addEventListener("change", () => refreshWorkspace(true));
    el("notes-workspace-prev")?.addEventListener("click", () => { workspaceOffset = Math.max(0, workspaceOffset - workspaceLimit); refreshWorkspace(); });
    el("notes-workspace-next")?.addEventListener("click", () => { if (workspaceOffset + workspaceLimit < workspaceTotal) { workspaceOffset += workspaceLimit; refreshWorkspace(); } });
    el("notes-workspace-list")?.addEventListener("click", event => {
      const button = event.target.closest("[data-workspace-note]");
      if (button) previewWorkspace(button.dataset.workspaceNote);
    });
    el("notes-workspace-detail")?.addEventListener("click", event => {
      const action = event.target.closest("[data-workspace-action]")?.dataset.workspaceAction;
      if (action === "edit" && workspaceSelected) openExisting(workspaceSelected);
      if (action === "export") exportWorkspaceNote();
    });
    el("research-note-new").addEventListener("click", () =>
      openEditor({origin:"human",title:"",content:"",citations:[]}));
    el("research-note-list").addEventListener("click", event => {
      const button = event.target.closest("[data-research-note]");
      if (button) openExisting(button.dataset.researchNote);
    });
    el("research-note-close").addEventListener("click", closeEditor);
    el("research-note-cancel").addEventListener("click", closeEditor);
    el("research-note-dialog").addEventListener("cancel", event => {
      event.preventDefault();
      if (!busy) closeEditor();
    });
    el("research-note-delete").addEventListener("click", remove);
    el("note-wiki-picker").addEventListener("toggle", () => {
      if (draft && el("note-wiki-picker").open) searchWiki();
    });
    el("note-wiki-type").addEventListener("change", () => searchWiki());
    el("note-wiki-query").addEventListener("input", () => searchWiki(true));
    el("note-wiki-query").addEventListener("keydown", event => {
      if (event.key === "Enter" && !event.isComposing) { event.preventDefault(); searchWiki(); }
    });
    el("note-wiki-selected").addEventListener("click", event => {
      const button = event.target.closest("[data-unlink-page]");
      if (!button || busy) return;
      linkedPages.delete(button.dataset.unlinkPage);
      renderWikiLinks();
    });
    el("note-wiki-results").addEventListener("click", event => {
      const button = event.target.closest("[data-link-page]");
      const page = candidates.find(item => item.stable_id === button?.dataset.linkPage);
      if (!page || busy) return;
      linkedPages.set(page.stable_id, page);
      renderWikiLinks();
    });
  }

  return {bind,refresh,refreshWorkspace,reset,answerAction,openExisting,compose:openEditor};
})();
